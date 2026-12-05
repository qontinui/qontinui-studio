"""``studio compile-dispatch`` (plan 2026-10-13 Phase 25 step 2): the nightly
compile session is launched by coord on a device advertising ``svc:imagegen``
and ``gpu:cuda``, through the device gate door. Coord is mocked (respx); an
unanswered or unread-back registration is UNKNOWN, never dispatched."""

from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from click.testing import CliRunner

from qontinui_studio.compiler import dispatch as cd
from qontinui_studio.compiler.target import CompileTarget, load_target

from .compile_support import TARGET

COORD = "https://coord.test"
OWNER = f"{COORD}/pr-merge/qontinui%2Fqontinui-web/0/author-session"
UPSERT = f"{COORD}/coord/work-units/upsert"
REGISTER = f"{COORD}/coord/work-units/image-compile-web/register-gate"
READ = f"{COORD}/coord/agent-gates"
GATE = "6f2c1f0e-1111-4222-8333-944455556666"
NOW = datetime(2026, 12, 6, 2, 30, tzinfo=UTC)


def _jwt(exp: float) -> str:
    def part(d: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': exp, 'tenant_id': 't'})}.sig"


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COORD_DEVICE_JWT", _jwt(time.time() + 3600))


@pytest.fixture
def target(tmp_path: Path) -> CompileTarget:
    (tmp_path / "targets").mkdir()
    (tmp_path / "targets" / "web.yaml").write_text(TARGET)
    return load_target(tmp_path / "targets" / "web.yaml", tmp_path)


def _dispatcher(tmp_path: Path) -> cd.CoordDispatcher:
    return cd.CoordDispatcher(
        coord_url=COORD,
        http=httpx.Client(),
        jwt_file=tmp_path / "absent-jwt",
        clock=lambda: NOW,
    )


def _served(body: dict[str, object]) -> httpx.Response:
    cont = body["continuation_spawn"]
    return httpx.Response(200, json={"gates": [{"gate_id": GATE, "continuation_spawn": cont}]})


# ---- the capability contract ------------------------------------------------------


def test_asset_sessions_require_exactly_imagegen_and_cuda() -> None:
    # The wire contract with the runner heartbeat (fleet/imagegen_probe.rs
    # IMAGEGEN_CAPABILITY, fleet/computer/gpu.rs CUDA_CAPABILITY). Dropping either
    # token lets coord place a compile on a device that serves no image model.
    assert set(cd.REQUIRED_CAPABILITIES) == {"svc:imagegen", "gpu:cuda"}
    assert len(cd.REQUIRED_CAPABILITIES) == 2


def test_the_continuation_asks_coord_to_place_the_compile_by_capability(
    target: CompileTarget,
) -> None:
    body = cd.register_body(target, NOW)
    cont = body["continuation_spawn"]
    assert sorted(cont["required_capabilities"]) == ["gpu:cuda", "svc:imagegen"]
    assert cont["action"] == "run_skill" and cont["skill"] == "image-compile"
    assert cont["args"] == ["web", "--changed", "--unattended"]
    # The studio worktree is the placed session's cwd, so the project skill resolves.
    assert cont["repos"] == ["qontinui-studio"]
    # No device of the registering machine is pinned: coord chooses by capability.
    assert "target_device_id" not in cont and "pin" not in cont
    # Never born cleared: a born-cleared gate drops its continuation.
    assert body["predicate"] == {
        "kind": "time_elapsed",
        "since": "2026-12-06T02:30:00Z",
        "duration_secs": cd.CLEAR_AFTER_SECS,
    }
    assert cd.CLEAR_AFTER_SECS > 0
    assert body["phase_name"] == "nightly studio compile --changed 2026-12-06T02:30Z"
    assert "Plan: 2026-10-13-image-generation-and-visual-judgment" in cont["hint"]
    # The fallback when the runner gave no studio worktree and the skill cannot resolve.
    assert "qontinui-studio/.claude/skills/image-compile/SKILL.md" in cont["hint"]
    pinned = cd.register_body(target, NOW, "/m/docker/imagegen")["continuation_spawn"]
    assert pinned["args"] == [
        "web",
        "--changed",
        "--unattended",
        "--imagegen-dir",
        "/m/docker/imagegen",
    ]


# ---- the door ----------------------------------------------------------------------


@respx.mock
def test_a_dispatch_sends_the_capabilities_and_is_reported_only_once_read_back(
    tmp_path: Path, target: CompileTarget
) -> None:
    respx.get(OWNER).mock(return_value=httpx.Response(200, json={}))
    upsert = respx.post(UPSERT).mock(
        return_value=httpx.Response(200, json={"work_unit_id": "u", "slug": "image-compile-web"})
    )
    sent: dict[str, object] = {}

    def accept(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(
            201, json={"gate_id": GATE, "warnings": [], "initial_verdict": "open"}
        )

    def read(request: httpx.Request) -> httpx.Response:
        assert request.url.params["gate_id"] == GATE
        return _served(sent)

    register = respx.post(REGISTER).mock(side_effect=accept)
    respx.get(READ).mock(side_effect=read)
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == cd.EXIT_OK and out.gate_id == GATE, out.message
    assert json.loads(upsert.calls[0].request.content)["slug"] == "image-compile-web"
    # What actually went over the wire carries both tokens.
    caps = sent["continuation_spawn"]["required_capabilities"]  # type: ignore[index]
    assert sorted(caps) == ["gpu:cuda", "svc:imagegen"]
    assert register.calls[0].request.headers["Authorization"].startswith("Bearer ")


@respx.mock
def test_a_gate_served_without_the_capabilities_is_not_reported_dispatched(
    tmp_path: Path, target: CompileTarget
) -> None:
    respx.get(OWNER).mock(return_value=httpx.Response(200, json={}))
    respx.post(UPSERT).mock(return_value=httpx.Response(200, json={"work_unit_id": "u"}))
    respx.post(REGISTER).mock(
        return_value=httpx.Response(201, json={"gate_id": GATE, "initial_verdict": "open"})
    )
    respx.get(READ).mock(
        return_value=httpx.Response(
            200,
            json={
                "gates": [
                    {
                        "gate_id": GATE,
                        "continuation_spawn": {"required_capabilities": ["svc:imagegen"]},
                    }
                ]
            },
        )
    )
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == cd.EXIT_UNKNOWN and "required_capabilities" in out.message


@respx.mock
def test_an_unproven_owner_gets_no_dispatch(tmp_path: Path, target: CompileTarget) -> None:
    respx.get(OWNER).mock(return_value=httpx.Response(404, json={}))
    register = respx.post(REGISTER).mock(return_value=httpx.Response(201, json={}))
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == cd.EXIT_REFUSED and "no dispatch" in out.message
    assert not register.called


@respx.mock
@pytest.mark.parametrize(
    ("answer", "code", "why"),
    [
        (
            httpx.Response(
                201,
                json={
                    "gate_id": GATE,
                    "initial_verdict": "open",
                    "warnings": ["continuation_dropped_born_cleared: [check_intent] x"],
                },
            ),
            cd.EXIT_REFUSED,
            "dropped the continuation",
        ),
        (
            httpx.Response(
                201,
                json={"gate_id": GATE, "initial_verdict": "misconfigured", "warnings": []},
            ),
            cd.EXIT_REFUSED,
            "can never clear",
        ),
        (httpx.Response(201, json={"warnings": []}), cd.EXIT_UNKNOWN, "no gate_id"),
        (httpx.Response(400, json={"error": "invalid_continuation"}), cd.EXIT_REFUSED, "400"),
        (httpx.Response(503, json={}), cd.EXIT_UNKNOWN, "503"),
    ],
)
def test_a_registration_that_cannot_dispatch_is_never_reported_dispatched(
    tmp_path: Path, target: CompileTarget, answer: httpx.Response, code: int, why: str
) -> None:
    respx.get(OWNER).mock(return_value=httpx.Response(200, json={}))
    respx.post(UPSERT).mock(return_value=httpx.Response(200, json={"work_unit_id": "u"}))
    respx.post(REGISTER).mock(return_value=answer)
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == code and why in out.message


@respx.mock
def test_an_unanswered_coord_is_unknown(tmp_path: Path, target: CompileTarget) -> None:
    respx.get(OWNER).mock(return_value=httpx.Response(200, json={}))
    respx.post(UPSERT).mock(side_effect=httpx.ConnectError("down"))
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == cd.EXIT_UNKNOWN and "UNKNOWN" in out.message


def test_compile_dispatch_dry_run_cli(studio_root: Path) -> None:
    from qontinui_studio.cli import main

    (studio_root / "targets").mkdir()
    (studio_root / "targets" / "web.yaml").write_text(TARGET)
    r = CliRunner().invoke(main, ["--root", str(studio_root), "compile-dispatch", "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "/coord/work-units/image-compile-web/register-gate" in r.output
    assert '"svc:imagegen"' in r.output and '"gpu:cuda"' in r.output


# ---- what the read-back must prove ------------------------------------------------


def _armed(tmp_path: Path, served: object, warnings: list[str] | None = None) -> cd.DispatchOutcome:
    respx.get(OWNER).mock(return_value=httpx.Response(200, json={}))
    respx.post(UPSERT).mock(return_value=httpx.Response(200, json={"work_unit_id": "u"}))
    respx.post(REGISTER).mock(
        return_value=httpx.Response(
            201, json={"gate_id": GATE, "initial_verdict": "open", "warnings": warnings or []}
        )
    )
    respx.get(READ).mock(
        return_value=httpx.Response(
            200, json={"gates": [{"gate_id": GATE, "continuation_spawn": served}]}
        )
    )
    return _dispatcher(tmp_path).dispatch(_load(tmp_path))


def _load(tmp_path: Path) -> CompileTarget:
    d = tmp_path / "t"
    (d / "targets").mkdir(parents=True, exist_ok=True)
    (d / "targets" / "web.yaml").write_text(TARGET)
    return load_target(d / "targets" / "web.yaml", d)


GOOD = {
    "action": "run_skill",
    "skill": "image-compile",
    "required_capabilities": ["svc:imagegen", "gpu:cuda"],
}


@respx.mock
@pytest.mark.parametrize(
    "served",
    [
        None,
        "run /image-compile web",
        {"action": "run_skill", "skill": "image-compile"},
        {**GOOD, "required_capabilities": []},
        {**GOOD, "required_capabilities": ["svc:imagegen", "gpu:cuda", "os:linux"]},
        {**GOOD, "skill": "something-else"},
        {**GOOD, "action": "notify_only"},
    ],
)
def test_a_dispatch_is_reported_only_when_coord_serves_the_capability_bound_continuation(
    tmp_path: Path, served: object
) -> None:
    out = _armed(tmp_path, served)
    assert out.code == cd.EXIT_UNKNOWN and out.gate_id == GATE, out.message


@respx.mock
def test_the_good_served_continuation_is_dispatched_and_carries_coords_warnings(
    tmp_path: Path,
) -> None:
    note = "time_elapsed_counts_from_registration: [check_intent] the clock started"
    out = _armed(tmp_path, GOOD, [note])
    assert out.code == cd.EXIT_OK and "DISPATCHED" in out.message and note in out.message


@respx.mock
@pytest.mark.parametrize(
    "warning",
    [
        "continuation_twin_suspected: [check_intent] x",
        "continuation_unconfirmed_dedup_hit: [verify_before_relying] Do NOT re-register",
    ],
)
def test_a_continuation_coord_cannot_confirm_is_unknown(tmp_path: Path, warning: str) -> None:
    out = _armed(tmp_path, GOOD, [warning])
    assert out.code == cd.EXIT_UNKNOWN and warning in out.message


@respx.mock
def test_a_night_with_a_dispatch_still_pending_withdraws_instead_of_stacking(
    tmp_path: Path,
) -> None:
    withdraw = respx.post(f"{COORD}/coord/gates/{GATE}/withdraw").mock(
        return_value=httpx.Response(200, json={})
    )
    out = _armed(tmp_path, GOOD, ["continuation_duplicates_pending: [check_intent] 1 pending"])
    assert out.code == cd.EXIT_PENDING and out.message.startswith("NOT STACKED"), out.message
    assert withdraw.called and "reason" in json.loads(withdraw.calls[0].request.content)


@respx.mock
def test_a_stacked_dispatch_whose_withdraw_fails_is_unknown(tmp_path: Path) -> None:
    respx.post(f"{COORD}/coord/gates/{GATE}/withdraw").mock(
        return_value=httpx.Response(403, json={"error": "not_registrant"})
    )
    out = _armed(tmp_path, GOOD, ["continuation_duplicates_pending: [check_intent] 1 pending"])
    assert out.code == cd.EXIT_UNKNOWN and "two compiles may run" in out.message


@respx.mock
@pytest.mark.parametrize(
    "probe",
    [httpx.Response(503, json={}), httpx.ConnectError("down")],
)
def test_an_owner_probe_with_no_answer_is_unknown_not_refused(
    tmp_path: Path, target: CompileTarget, probe: object
) -> None:
    route = respx.get(OWNER)
    if isinstance(probe, Exception):
        route.mock(side_effect=probe)
    else:
        route.mock(return_value=probe)
    out = _dispatcher(tmp_path).dispatch(target)
    assert out.code == cd.EXIT_UNKNOWN, out.message


@pytest.mark.parametrize("bad", ["/mnt/My Drive/imagegen", " ", "/a\tb"])
def test_a_pinned_manifest_with_whitespace_cannot_travel(studio_root: Path, bad: str) -> None:
    from qontinui_studio.cli import main

    assert cd.imagegen_dir_problem(bad) is not None
    assert cd.imagegen_dir_problem("/m/docker/imagegen") is None
    (studio_root / "targets").mkdir()
    (studio_root / "targets" / "web.yaml").write_text(TARGET)
    r = CliRunner().invoke(
        main, ["--root", str(studio_root), "compile-dispatch", "--dry-run", "--imagegen-dir", bad]
    )
    assert r.exit_code == cd.EXIT_USAGE and "whitespace" in r.output


@respx.mock
def test_a_withdraw_that_leaves_the_gate_open_is_unknown(tmp_path: Path) -> None:
    respx.post(f"{COORD}/coord/gates/{GATE}/withdraw").mock(
        return_value=httpx.Response(200, json={"gate_id": GATE, "verdict": "open"})
    )
    out = _armed(tmp_path, GOOD, ["continuation_duplicates_pending: [check_intent] 1 pending"])
    assert out.code == cd.EXIT_UNKNOWN and "two compiles may run" in out.message
