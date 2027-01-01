---
name: image-compile
description: Compile a consumer repository's image slots with qontinui-studio — allocate a worktree of the repo, run `studio compile` against its frontend/image-slots specs (generate, choose, write derivatives and studio-manifest.json through the D5/D6/D7 gates), then commit only the publish dir and the app's recompiled design record and open the PR with the evidence studio wrote. Studio runs no git or gh; this session does. Argument is the compile target id (targets/<id>.yaml).
---

# image-compile

Plan `2026-10-13-image-generation-and-visual-judgment` Phase 19. The argument is
a compile target id: `targets/<id>.yaml` in the qontinui-studio project, naming
the repository (`owner/name`), where its slot specs live in a checkout
(`slots_dir`) and where derivatives land (`publish_dir`).

## Steps

1. Allocate a worktree of the target's repository — never a bare `git worktree
   add`, never the primary checkout:

   ```bash
   bash <workspace-root>/qontinui-claude-config/scripts/allocate-worktree.sh \
     --root <workspace-root> --repo <repo name> --intent "studio compile: <slot or reason>"
   ```

   W is the path it prints for that repo, B the branch.
2. From the qontinui-studio checkout (`poetry install` first if needed):

   ```bash
   poetry run studio compile --target <id> --slots <W>/<slots_dir> --json
   ```

   Add `--slot <slot id>` to compile only some slots, `--dry-run` to see the plan
   first. Set `STUDIO_IMAGEGEN_DIR` to a qontinui checkout's `docker/imagegen`
   when a slot names a LoRA or uses the fleet's own facade: without it those
   inputs read UNKNOWN and nothing is generated for them.
3. Act on the exit code, as it is:
   - `0`: every slot is compiled, fresh or selected.
   - `7`: work for you. `awaiting_alt_text`: open the slot's derivative files the
     report lists, write a factual alt text for exactly that image, save
     `{"<slot id>": {"asset_sha256": "<pick asset_sha256>", "text": "..."}}`
     outside W and run again with `--alt-texts <file>` (the batch resumes; nothing
     is regenerated). `awaiting_authoring` / `authored_stale` / `authored_invalid`:
     write `<W>/<slots_dir>/<slot>.svg` to the report's `authoring` contract
     (viewBox, `data-slot-spec-sha256`, the `<metadata>` marker, colours only
     `currentColor` / `var(--qontinui-*)`). `icon_unknown`: name a lucide icon for
     the slot in the target.
   - `2`: a gate refused (D5/D6/D7, or a `foreign_file`): report the gate and its
     detail; never copy files by hand.
   - `3`: generation deferred or failed (the host's bulk window, `busy`): run
     again later; the batch resumes.
   - `6`: image generation is switched off or refused (`image_generation_off`,
     `image_generation_local_only`, `gateway_has_no_image_route`). Stop.
   - `8`: some slot's state is UNKNOWN (an unreadable input). Report it as
     UNKNOWN, never as fresh.
4. When the report says `files_written: true`: in W, `git status` must show
   changes only under `<publish_dir>` (and any SVG you authored under
   `<slots_dir>`). Then run "Recompile the app's design record" below, commit
   those files with the record, push B, and open the PR with the evidence as its
   body:

   ```bash
   gh pr create --base main --head B --title "feat(images): ..." \
     --body-file <studio root>/.studio/compile/<id>/evidence.md
   ```

   The merge train lands it like any other PR. Never merge it yourself.
5. When nothing was written, hand the worktree back:
   `bash <workspace-root>/qontinui-claude-config/scripts/allocate-worktree.sh --done --path <W> --abandon`.

## Recompile the app's design record

An app that keeps its style and media in the design-kit layout lists every
published slot in `design/compiled.json`, which it compiles from
`studio-manifest.json`. A publish changes that manifest, so the record is stale
and the app's `design-kit compile --check` fails until it is compiled again. APP
is the directory that holds both `<slots_dir>` and `design/` (in qontinui-web:
`<W>/frontend`). When `<APP>/design/compiled.json` does not exist, the app has
no record: skip this. Otherwise, with the kit version the app pins:

```bash
kit=$(mktemp -d)
cp <APP>/design/kit/package.json <APP>/design/kit/package-lock.json "$kit"/
npm ci --prefix "$kit" --no-audit --no-fund
(cd <APP> && "$kit"/node_modules/.bin/design-kit compile --root . --out src/config)
```

`--out` is the app's own: take it from its CI step that runs `compile --check`
(in qontinui-web, `.github/workflows/design-guide.yml`). `git status` must now
also show `<APP>/design/compiled.json`, and no other new change. Commit it with
the slots. If the compile exits non-zero, or changes another file, report it and
open no PR.

## Unattended (`<id> --changed --unattended [--imagegen-dir <dir>]`)

The overnight re-render. `studio compile-schedule --target <id> --install`
registers a runner-scheduler task that is only a clock: each night it runs
`studio compile-dispatch`, which registers a coord gate whose continuation is
this skill with these arguments and `required_capabilities: ["svc:imagegen",
"gpu:cuda"]` (plan Phase 25 step 2). Coord placed you on a device that
advertises both, and allocated a qontinui-studio worktree as your working
directory (call it S) so this skill resolved. Nobody reads your output live:
follow these steps exactly, and every path that stops after step 1 — a
refusal, an exit code that says stop, nothing written, or the PR opened — ends
with the FINAL step. Never stop without it.

0. WS is this device's workspace root: the directory holding
   `qontinui-claude-config`. Coord asked the runner for a qontinui-studio
   worktree as your working directory (S). When the runner granted one, S is
   `<WS>/<allocation dir>/<agent>/qontinui-studio` and WS is three levels above
   it; when it fell back (worktree mode off, or the acquire failed), your
   working directory is WS itself. Decide which by looking: WS is the first of
   your working directory and its third ancestor that holds
   `qontinui-claude-config/scripts/allocate-worktree.sh`. If neither does,
   report it and stop (nothing is allocated yet). Then confirm
   `<WS>/qontinui-studio/pyproject.toml` exists; if not, report it and stop. P
   is `<WS>/qontinui-studio` (the primary studio checkout: its `.studio/` holds
   this device's library); read `<P>/targets/<id>.yaml` for the target's
   `repo`, `slots_dir` and `publish_dir`. S, when there is one, was
   allocated for this session by coord's continuation, not by you: never
   change it and never `--done` it — its hand-back is the runner's and coord's,
   not this procedure's.
1. Run exactly once:
   `bash <WS>/qontinui-claude-config/scripts/allocate-worktree.sh --root <WS> --repo <repo name> --intent "studio compile --changed: overnight image-slot re-render for <repo>"`.
   W is the path and B the branch on its line for the repo. If it refuses,
   report its message and go to the FINAL step.
1b. With `--imagegen-dir <dir>` given, the manifest is pinned there: allocate
   nothing for it (IMG = that dir). Otherwise run exactly once the same
   command with `--repo qontinui`; Q is the path on its line and
   IMG = `<Q>/docker/imagegen` (origin/main: the image licence manifest and
   recipes the recipe and LoRA axes are read from). If it refuses, go to the
   FINAL step: without the manifest those axes are UNKNOWN. Either way, if
   `<IMG>/manifest.yaml` does not exist, report it and go to the FINAL step.
2. From P run:
   `poetry run --quiet studio --root <P> compile --target <id> --slots <W>/<slots_dir> --changed --imagegen-dir <IMG> --json`.
   It writes `<P>/.studio/compile/<id>/report.json` and `evidence.md`. FIRST,
   if the report's `exit_code` is 7 and some slot is `awaiting_alt_text`: open
   each such slot's derivative files listed in the report, write one factual alt
   text per slot describing exactly that image, save them as
   `{"<slot id>": {"asset_sha256": "<the slot pick asset_sha256>", "text": "<alt text>"}}`
   in a file outside W, and run the step 2 command once more with
   `--alt-texts <that file>`. Leave every other status for an interactive
   session; do not author SVGs or change icons. The exit code says why nothing
   more happened (6 = image generation switched off or refused; 3 = deferred,
   busy or failed, resumed on a later run), but it does not decide what you do
   next: step 3 does.
3. In W, run `git status --porcelain -- <publish_dir>`. If it prints nothing,
   W's publish dir is the same as its HEAD: go to the FINAL step. Otherwise go
   to step 4 (whatever the exit code: a refusal can come after slots were
   written).
4. In W, run `git status`: only files under `<publish_dir>` may have changed; if
   anything else changed, report it and go to the FINAL step. Then run
   "Recompile the app's design record" above (if it fails, go to the FINAL
   step). Stage only `<publish_dir>` and, when it changed,
   `<APP>/design/compiled.json`, commit with the message
   `feat(images): re-render stale image slots (studio compile --changed)`, push
   with `git push -u origin B`, and open the PR with
   `gh pr create --base main --head B --title "feat(images): re-render stale image slots for <id>" --body-file <P>/.studio/compile/<id>/evidence.md`.
   Report the PR URL.

FINAL (on every path): with `A` = `bash <WS>/qontinui-claude-config/scripts/allocate-worktree.sh --root <WS> --done --path`:
if you opened the PR from W, run `A <W>`; otherwise `A <W> --abandon`. If Q was
allocated, `A <Q> --abandon` (you never change Q). Never merge the PR, never
force-push, never touch a file outside W except the alt-text JSON and the
temporary directory the design kit is installed in, and never
run studio compile without `--changed`.
