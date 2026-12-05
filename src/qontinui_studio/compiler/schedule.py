"""The overnight re-render (plan 2026-10-13 Phase 19 step 6; placed by coord
since Phase 25 step 2): one task per compile target, named
``image-compile-<target>``, in the Qontinui RUNNER's own scheduler — never an
OS cron, a systemd timer or a CI schedule.

A change to the imagery treatment, an exemplar set or a house LoRA (or a
recipe) leaves bindings stale; ``studio compile --changed`` finds exactly
those and re-renders them as a BULK job, which the image facade defers outside
its bulk window (a typed ``deferred``; the batch resumes on the next run).

The task is only the CLOCK. Nightly it spawns a short agent session (a
``RemoteAgent`` task, the same shape as the weekly pulse's) whose one action is
``studio compile-dispatch --target <id>``: that registers a coord gate whose
continuation runs ``/image-compile <id> --changed --unattended`` and requests
``required_capabilities`` ``svc:imagegen`` + ``gpu:cuda``
(:mod:`qontinui_studio.compiler.dispatch`). Coord places the compile session on
a device that serves image generation — not on whichever runner the clock
fired on — and the skill's Unattended section is the procedure that session
follows (allocate worktrees, compile, open the PR, hand back).

Studio itself runs no git or gh; the placed session does, as the plan's step
4 requires. The image-generation dial governs every provider call that run
makes, so ``off`` stops it before any.

Registration mirrors :mod:`qontinui_studio.pulse_schedule` (the task NAME is
the upsert key; ``--check`` reports drift; an unanswered runner is UNKNOWN).
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass
from typing import Any

from qontinui_studio.compiler.dispatch import REQUIRED_CAPABILITIES
from qontinui_studio.compiler.target import CompileTarget
from qontinui_studio.pulse_schedule import EXIT_USAGE, ScheduleError

TASK_PREFIX = "image-compile-"
#: 02:30 local, nightly: inside the facade's bulk window, where it does not
#: defer bulk work. Outside it the facade answers ``deferred`` and the batch
#: resumes on the next run.
DEFAULT_CRON = "30 2 * * *"
#: The launcher session runs one command and reports it.
MAX_TURNS = 10
TIMEOUT_SECONDS = 15 * 60


def task_name(target: CompileTarget) -> str:
    return f"{TASK_PREFIX}{target.id}"


def nightly_cron(at: str) -> str:
    """``--at HH:MM`` -> a daily 5-field cron (the runner adds seconds)."""
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", at)
    if not m:
        raise ScheduleError(EXIT_USAGE, f"--at must be HH:MM (24 h, local), got {at!r}")
    return f"{int(m.group(2))} {int(m.group(1))} * * *"


@dataclass(frozen=True)
class CompileTask:
    """The task body ``studio compile-schedule`` installs for one target."""

    target: CompileTarget
    # The studio checkout the launcher session runs `poetry run studio` in.
    working_directory: str
    # The studio project (`--root`): targets/ is read from it.
    studio_root: str
    cron: str = DEFAULT_CRON
    enabled: bool = True
    # A pinned image licence manifest directory, passed through to the placed
    # session: a path on the device coord places it on. None: that session
    # allocates a qontinui worktree at origin/main each run and reads it there.
    imagegen_dir: str | None = None

    @property
    def name(self) -> str:
        return task_name(self.target)

    @property
    def description(self) -> str:
        return (
            f"Overnight image-slot re-render for {self.target.repo} (plan "
            "2026-10-13-image-generation-and-visual-judgment, Phase 19 step 6, placed by coord "
            "per Phase 25 step 2): `studio compile-dispatch` asks coord to run /image-compile "
            f"--changed on a device advertising {', '.join(REQUIRED_CAPABILITIES)}. Managed by "
            "qontinui-studio `studio compile-schedule`; --check reports an edit made here as "
            "drift and --install reverts it."
        )

    def command(self) -> str:
        cmd = [
            "poetry",
            "run",
            "--quiet",
            "studio",
            "--root",
            self.studio_root,
            "compile-dispatch",
            "--target",
            self.target.id,
        ]
        if self.imagegen_dir is not None:
            cmd += ["--imagegen-dir", self.imagegen_dir]
        return shlex.join(cmd)

    def prompt(self) -> str:
        return " ".join(
            [
                f"You launch the nightly image-slot re-render of {self.target.repo} (studio "
                f"compile target '{self.target.id}'). You do NOT compile here: coord places the "
                "compile session on a device that serves image generation.",
                f"From this working directory run exactly once: {self.command()} .",
                "Report its output and exit code verbatim (0 = dispatched, 2 = UNKNOWN, 3 = "
                "refused, 5 = an earlier dispatch still waits for a capable device) and stop. "
                "Never retry it, never run studio compile, never touch git.",
            ]
        )

    def task(self) -> dict[str, Any]:
        return {
            "task_type": "RemoteAgent",
            "prompt": self.prompt(),
            "working_directory": self.working_directory,
            "max_turns": MAX_TURNS,
            "timeout_seconds": TIMEOUT_SECONDS,
        }

    def common(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "schedule": {"type": "Cron", "value": self.cron},
            "task": self.task(),
            "skipIfCompleted": False,
            "autoFixOnFailure": False,
            "catchUpPolicy": "run_once",
        }

    def create_body(self) -> dict[str, Any]:
        return self.common()

    def update_body(self) -> dict[str, Any]:
        return {**self.common(), "enabled": self.enabled}


def dry_run(intended: CompileTask) -> str:
    return "\n".join(
        [
            f"create (no task named {intended.name} yet): POST /scheduler/tasks",
            json.dumps(intended.create_body(), indent=2),
            "update (an existing task): PUT /scheduler/tasks/<id>",
            json.dumps(intended.update_body(), indent=2),
        ]
    )
