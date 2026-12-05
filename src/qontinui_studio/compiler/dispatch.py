"""Placing the overnight compile session on a device that serves image
generation (plan 2026-10-13-image-generation-and-visual-judgment, Phase 25
step 2).

The nightly ``image-compile-<target>`` runner-scheduler task
(:mod:`qontinui_studio.compiler.schedule`) is only the CLOCK. Whatever runner
it fires on, its session runs ``studio compile-dispatch`` and nothing else;
the compile session itself is launched by COORD, on a device coord chooses:

1. ``POST /coord/work-units/upsert`` ``{slug: "image-compile-<target>"}`` —
   the anchor every nightly dispatch of that target hangs off;
2. ``POST /coord/work-units/<slug>/register-gate`` with a ``time_elapsed``
   predicate that clears a minute after registration and a ``run_skill``
   continuation (``/image-compile <target> --changed --unattended``) carrying
   ``required_capabilities`` :data:`REQUIRED_CAPABILITIES`;
3. a read-back of that gate (``GET /coord/agent-gates?gate_id=``), so a
   registration is reported only once coord serves it.

At clearance coord dispatches the continuation only to a device whose runner
heartbeat advertises EVERY required token (exact-string containment against
``coord.devices.capabilities``). ``svc:imagegen`` is advertised by a runner
whose local OpenAI-images endpoint lists an image alias (qontinui-runner#2352);
``gpu:cuda`` by one with a CUDA-capable NVIDIA GPU (qontinui-runner
``fleet/computer/gpu.rs``). With no such device online, coord raises a notify
alert naming the missing tokens instead of spawning on a device that would run
the compile against no image service. The registering device is only a
PREFERENCE coord honours when it qualifies.

Why a gate and not ``POST /agents/spawn``: that door takes the same
``required_capabilities`` but admits only an operator (SSO) bearer, and the
scheduled run holds a device credential. The gate door admits a device JWT.

The continuation's ``repos: ["qontinui-studio"]`` makes coord allocate a studio
worktree as the session's working directory on the placed device, so the
project skill ``/image-compile`` resolves there and runs the procedure on that
device's own workspace — no path from the registering device travels.

Writes go only to the tenant PROVEN to own the target repository
(:func:`qontinui_studio.device_auth.prove_owner`); an unproven owner gets no
write.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from qontinui_studio.compiler.target import CompileTarget
from qontinui_studio.device_auth import Credential, DeviceCredentials, prove_owner
from qontinui_studio.gateway import runner_url
from qontinui_studio.imagegen_policy import PRODUCTION_COORD, coord_base_url

#: What an asset session needs from the device it runs on. Spelling is a WIRE
#: CONTRACT with the runner heartbeat (``fleet/imagegen_probe.rs``
#: ``IMAGEGEN_CAPABILITY``; ``fleet/computer/gpu.rs`` ``CUDA_CAPABILITY``) and
#: coord matches it by exact string, so a respelling silently un-targets every
#: dispatch — and dropping one places compiles on devices that cannot serve them.
REQUIRED_CAPABILITIES: tuple[str, ...] = ("svc:imagegen", "gpu:cuda")

SKILL = "image-compile"
STUDIO_REPO = "qontinui-studio"
WORK_UNIT_PREFIX = "image-compile-"
#: The gate clears this long after registration. Non-zero on purpose: a gate
#: born cleared drops its continuation (coord's
#: ``continuation_dropped_born_cleared``).
CLEAR_AFTER_SECS = 60
TIMEOUT_S = 30.0

EXIT_OK, EXIT_UNKNOWN, EXIT_REFUSED, EXIT_USAGE, EXIT_PENDING = 0, 2, 3, 4, 5

# coord registration warnings (``gates/registration_warning.rs``) this door acts on.
DROPPED_PREFIX = "continuation_dropped_"
DUPLICATE_PENDING = "continuation_duplicates_pending:"
UNSURE_PREFIXES = ("continuation_twin_suspected:", "continuation_unconfirmed_dedup_hit:")


def work_unit_slug(target: CompileTarget) -> str:
    return f"{WORK_UNIT_PREFIX}{target.id}"


def imagegen_dir_problem(imagegen_dir: str | None) -> str | None:
    """Why a pinned ``--imagegen-dir`` cannot travel, or None. Coord joins a
    ``run_skill``'s args with spaces into the spawned prompt, so a path with
    whitespace would reach the placed session split in two."""
    if imagegen_dir is None:
        return None
    if not imagegen_dir.strip() or any(c.isspace() for c in imagegen_dir):
        return f"--imagegen-dir {imagegen_dir!r} is blank or holds whitespace"
    return None


def skill_args(target: CompileTarget, imagegen_dir: str | None) -> list[str]:
    args = [target.id, "--changed", "--unattended"]
    if imagegen_dir is not None:
        args += ["--imagegen-dir", imagegen_dir]
    return args


def brief(target: CompileTarget) -> str:
    return "\n".join(
        [
            "Plan: 2026-10-13-image-generation-and-visual-judgment",
            f"Why: nightly re-render of stale image slots of {target.repo} (compile target "
            f"'{target.id}'), placed by coord on a device advertising "
            f"{', '.join(REQUIRED_CAPABILITIES)}.",
            f"Resource-keys: {work_unit_slug(target)}, {target.repo}",
            "Tried: nothing yet — follow the skill's Unattended section exactly; never merge. "
            "If /image-compile does not resolve (the runner gave you no studio worktree), "
            "read <workspace root>/qontinui-studio/.claude/skills/image-compile/SKILL.md and "
            "follow its Unattended section with the same arguments.",
        ]
    )


def continuation(target: CompileTarget, imagegen_dir: str | None = None) -> dict[str, Any]:
    """The continuation coord stores verbatim and dispatches at clearance."""
    return {
        "action": "run_skill",
        "skill": SKILL,
        "args": skill_args(target, imagegen_dir),
        "hint": brief(target),
        "required_capabilities": list(REQUIRED_CAPABILITIES),
        "repos": [STUDIO_REPO],
    }


def predicate(now: datetime) -> dict[str, Any]:
    return {
        "kind": "time_elapsed",
        "since": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "duration_secs": CLEAR_AFTER_SECS,
    }


def phase_name(now: datetime) -> str:
    return f"nightly studio compile --changed {now.astimezone(UTC).strftime('%Y-%m-%dT%H:%MZ')}"


def register_body(
    target: CompileTarget, now: datetime, imagegen_dir: str | None = None
) -> dict[str, Any]:
    return {
        "predicate": predicate(now),
        "phase_name": phase_name(now),
        "continuation_spawn": continuation(target, imagegen_dir),
        "gate_class": "routine-review",
    }


@dataclass(frozen=True)
class DispatchOutcome:
    code: int
    message: str
    gate_id: str | None = None


def _error(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    if isinstance(body, dict):
        detail = body.get("error") or body.get("detail") or body.get("message")
        if detail:
            return f"HTTP {resp.status_code} {detail}"
    return f"HTTP {resp.status_code}"


class CoordDispatcher:
    """Registers one nightly dispatch for one target through coord's device
    gate door, and reads it back."""

    def __init__(
        self,
        coord_url: str | None = None,
        http: httpx.Client | None = None,
        jwt_file: Path | None = None,
        runner: Callable[[], str] = runner_url,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.coord_url = (coord_url or coord_base_url()).rstrip("/")
        self.http = http or httpx.Client(timeout=TIMEOUT_S)
        refusal = None
        if self.coord_url != PRODUCTION_COORD:
            refusal = (
                f"the runner mints for production, and {self.coord_url} is not production coord"
            )
        self.credentials = DeviceCredentials(self.http, refusal, jwt_file=jwt_file, runner=runner)
        self.clock = clock

    def _post(self, cred: Credential, path: str, body: dict[str, Any]) -> httpx.Response:
        return self.http.post(
            f"{self.coord_url}{path}",
            json=body,
            headers={"Authorization": f"Bearer {cred.token}"},
        )

    def dispatch(self, target: CompileTarget, imagegen_dir: str | None = None) -> DispatchOutcome:
        proof = prove_owner(self.http, self.coord_url, target.repo, self.credentials)
        if proof.credential is None:
            # An unanswered owner probe is an outage, not a refusal.
            code = EXIT_UNKNOWN if proof.unknown else EXIT_REFUSED
            return DispatchOutcome(code, f"no dispatch: {proof.note}")
        cred = proof.credential
        slug = work_unit_slug(target)
        now = self.clock()
        try:
            unit = self._post(
                cred,
                "/coord/work-units/upsert",
                {"slug": slug, "title": f"Nightly image-slot re-render: {target.repo}"},
            )
            if unit.status_code not in (200, 201):
                return DispatchOutcome(
                    EXIT_REFUSED if 400 <= unit.status_code < 500 else EXIT_UNKNOWN,
                    f"work-unit upsert {slug}: {_error(unit)}",
                )
            resp = self._post(
                cred,
                f"/coord/work-units/{quote(slug, safe='')}/register-gate",
                register_body(target, now, imagegen_dir),
            )
        except httpx.HTTPError as e:
            return DispatchOutcome(
                EXIT_UNKNOWN, f"coord did not answer ({type(e).__name__}); dispatch UNKNOWN"
            )
        if resp.status_code not in (200, 201):
            return DispatchOutcome(
                EXIT_REFUSED if 400 <= resp.status_code < 500 else EXIT_UNKNOWN,
                f"register-gate: {_error(resp)}",
            )
        try:
            body = resp.json()
        except ValueError:
            return DispatchOutcome(EXIT_UNKNOWN, "register-gate answered no JSON; dispatch UNKNOWN")
        gate_id = body.get("gate_id") if isinstance(body, dict) else None
        if not isinstance(gate_id, str) or not gate_id:
            return DispatchOutcome(EXIT_UNKNOWN, "register-gate returned no gate_id; UNKNOWN")
        verdict = body.get("initial_verdict")
        if verdict in ("misconfigured", "failed"):
            return DispatchOutcome(
                EXIT_REFUSED,
                f"gate {gate_id} registered but can never clear ({verdict}: "
                f"{body.get('initial_verdict_reason')}); nothing will be dispatched",
                gate_id,
            )
        warnings = [w for w in body.get("warnings") or [] if isinstance(w, str)]
        dropped = [w for w in warnings if w.startswith(DROPPED_PREFIX)]
        if dropped:
            return DispatchOutcome(
                EXIT_REFUSED,
                f"gate {gate_id}: coord dropped the continuation: {dropped[0]}",
                gate_id,
            )
        if any(w.startswith(DUPLICATE_PENDING) for w in warnings):
            # An earlier night's continuation is still waiting for a capable
            # device; stacking another would run the compile twice once one
            # comes back. Take this one back.
            return self._withdraw_duplicate(cred, gate_id, warnings)
        unsure = [w for w in warnings if w.startswith(UNSURE_PREFIXES)]
        if unsure:
            return DispatchOutcome(
                EXIT_UNKNOWN,
                f"gate {gate_id}: coord could not confirm the continuation is armed once: "
                + "; ".join(unsure),
                gate_id,
            )
        return self._read_back(cred, gate_id, warnings)

    def _withdraw_duplicate(
        self, cred: Credential, gate_id: str, warnings: list[str]
    ) -> DispatchOutcome:
        reason = "an earlier nightly dispatch is still pending a capable device"
        try:
            resp = self._post(cred, f"/coord/gates/{gate_id}/withdraw", {"reason": reason})
        except httpx.HTTPError as e:
            return DispatchOutcome(
                EXIT_UNKNOWN,
                f"gate {gate_id} duplicates a pending dispatch and its withdraw did not answer "
                f"({type(e).__name__}); two compiles may run",
                gate_id,
            )
        if resp.status_code not in (200, 201, 204):
            return DispatchOutcome(
                EXIT_UNKNOWN,
                f"gate {gate_id} duplicates a pending dispatch and its withdraw answered "
                f"{_error(resp)}; two compiles may run",
                gate_id,
            )
        # Not a success: a night whose compile never runs must not read green.
        try:
            row = resp.json()
        except ValueError:
            row = None
        state = row.get("verdict") if isinstance(row, dict) else None
        if state is not None and state != "withdrawn":
            return DispatchOutcome(
                EXIT_UNKNOWN,
                f"gate {gate_id} duplicates a pending dispatch and its withdraw left it {state!r}; "
                "two compiles may run",
                gate_id,
            )
        return DispatchOutcome(
            EXIT_PENDING,
            f"NOT STACKED: {reason}, so no compile is placed tonight (gate {gate_id} withdrawn; "
            "if this repeats, no device advertising "
            f"{', '.join(REQUIRED_CAPABILITIES)} has come online; coord: "
            + "; ".join(w for w in warnings if w.startswith(DUPLICATE_PENDING))
            + ")",
            gate_id,
        )

    def _read_back(self, cred: Credential, gate_id: str, warnings: list[str]) -> DispatchOutcome:
        try:
            resp = self.http.get(
                f"{self.coord_url}/coord/agent-gates",
                params={"gate_id": gate_id},
                headers={"Authorization": f"Bearer {cred.token}"},
            )
        except httpx.HTTPError as e:
            return DispatchOutcome(
                EXIT_UNKNOWN,
                f"gate {gate_id} read-back did not answer ({type(e).__name__})",
                gate_id,
            )
        if resp.status_code != 200:
            return DispatchOutcome(
                EXIT_UNKNOWN, f"gate {gate_id} read-back: {_error(resp)}", gate_id
            )
        try:
            body = resp.json()
        except ValueError:
            return DispatchOutcome(EXIT_UNKNOWN, f"gate {gate_id} read-back: no JSON", gate_id)
        rows = body.get("gates") if isinstance(body, dict) else None
        row = next(
            (
                r
                for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict) and r.get("gate_id") == gate_id
            ),
            None,
        )
        if row is None:
            return DispatchOutcome(
                EXIT_UNKNOWN, f"gate {gate_id} is not served by the read-back; UNKNOWN", gate_id
            )
        served = row.get("continuation_spawn")
        problem = served_continuation_problem(served)
        if problem is not None:
            return DispatchOutcome(EXIT_UNKNOWN, f"gate {gate_id} is served {problem}", gate_id)
        note = f" (coord: {'; '.join(warnings)})" if warnings else ""
        return DispatchOutcome(
            EXIT_OK,
            f"DISPATCHED gate {gate_id}: coord places /{SKILL} on a device advertising "
            f"{', '.join(REQUIRED_CAPABILITIES)} once it clears (~{CLEAR_AFTER_SECS}s); with "
            f"none online it raises a notify alert instead{note}",
            gate_id,
        )


def served_continuation_problem(served: object) -> str | None:
    """Why the continuation coord SERVES for the gate is not the one this
    dispatch needs, or None when it is: a ``run_skill`` of ``image-compile``
    requiring exactly :data:`REQUIRED_CAPABILITIES`."""
    if not isinstance(served, dict):
        return f"with no continuation ({served!r})"
    if served.get("action") != "run_skill" or served.get("skill") != SKILL:
        return f"with a continuation that is not run_skill {SKILL}: {served!r}"
    caps = served.get("required_capabilities")
    if not isinstance(caps, list) or sorted(caps) != sorted(REQUIRED_CAPABILITIES):
        return f"with required_capabilities {caps!r}, not {list(REQUIRED_CAPABILITIES)}"
    return None
