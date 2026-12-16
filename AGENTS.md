# AGENTS.md

Binding instructions for AI coding agents working in this repository. Read this file and
[`docs/AI_POLICY.md`](docs/AI_POLICY.md) before changing anything. An explicit instruction from the user
overrides these rules; everything else here applies on both branches (`master` and `dev`).

## What this repository is

- A fork of [sunnypilot/sunnypilot](https://github.com/sunnypilot/sunnypilot) (a fork of
  [commaai/openpilot](https://github.com/commaai/openpilot)) that adds **Tesla Hardware 1 (AP1)** support.
- Branches: `master` (mostly stable) and `dev` (newest work) are the two maintained buildable source
  branches; an old `ports-test` branch is still on the remote. There are no `*-prebuilt` branches.
- The README ("Ai summary of everything below") summarizes what the fork is, where its parts come from,
  what was changed and how it works. Keep it in sync with reality.
- Submodules that carry fork code:
  - `opendbc_repo` -> https://github.com/Secas69/opendbc branch `hw1` (sunnypilot/opendbc master plus the
    Tesla HW1 patch set, angle-steering anchor, 14 car ports). Car interfaces, DBC files, safety-model
    parameters and vehicle tests belong there.
  - `panda` -> https://github.com/Secas69/panda branch `f4` (sunnyhaibin/panda plus the deprecated F4
    device constants for old white/black pandas). The panda submodule has no stm32f4 board; `Panda.flash()`
    refuses deprecated F4 hardware and `pandad.flash_panda` skips it with a warning.
  - All other submodules are upstream (sunnypilot/msgq, commaai/rednose, commaai/teleoprtc,
    sunnypilot/tinygrad, sunnypilot/neural-network-data).
- Fork code in this repository:
  - `openpilot/sunnypilot/selfdrive/controls/lib/speed_limit_controller/` - FrogPilot Speed Limit
    Controller port (`dev`)
  - `openpilot/sunnypilot/speed_limit_reader/` - camera sign reader, ONNX on CPU (`dev`)
  - `openpilot/sunnypilot/selfdrive/controls/lib/angle_engagement.py` - lateral engagement gate and
    blocked-steering monitor (`dev`)
  - `openpilot/sunnypilot/dashcam/` - automatic dashcam upload (`dev`)
  - `openpilot/sunnypilot/sentry/` - Sentry Mode (`dev`)
  - `openpilot/pitstop/` - local web UI (PitStop), on both branches
  - `tools/op.sh`, `tools/forks.conf` - `op fork` helpers

## Hard rules

### 1. Never commit personal data or paths outside the repository

- No personal data in code, comments, docs, plans, tests, fixtures, commit messages, branch names or PRs:
  no real names, private email addresses, phone numbers, addresses, GPS/location data, device serials or
  dongle IDs, route IDs from real drives, tokens, API keys, passwords or other credentials.
- No paths outside this repository: no absolute paths from a local machine (drive letters, home
  directories, workspace or scratch directories), no temp files or downloaded archives. Use repo-relative
  paths or placeholders such as `<device-ip>` and `/data`.
- Public GitHub handles and repository names that are already part of the README or source attribution
  (e.g. `Secas69`, `xnor-tech`, `P6g9YHK6`, `FrogAi`, `cristianku`, `sunnypilot`, `commaai`) are not
  personal data and may be used.
- User-supplied tokens (e.g. the optional Mapbox token) live in device parameters at runtime; they are
  never written to code, tests, logs, docs or commits.
- Scan `git diff` for these patterns before every commit.
- Driving-fix evidence (dongle ID, route logs) goes into the PR or issue text only, never into a committed
  file or commit message.

### 2. Plan first and commit the plan

- Every task, no matter how small, starts with a plan in `plans/YYYY-MM-DD-<short-topic>.md`. Use the
  template in [`plans/README.md`](plans/README.md): goal, scope, steps, verification, status.
- Commit the plan before implementing (`plan: <topic>`). A plan-only commit contains no code and needs no
  code review.
- Plans follow the same privacy rule as commits: no personal data and no paths outside the repository
  (see rule 1).
- Never edit or delete a plan written by someone else - another agent, another task or a human. Each task
  writes its own plan file; only the author of that plan updates it.
- Update the plan checklist and status as work lands. If the work has to differ from the plan, update the
  plan first and state why.

### 3. Check the work against the plan before every commit

- Diff the work against the plan: every step done, nothing outside the declared scope, verification
  criteria met.
- If work and plan disagree, either fix the work or amend the plan with the reason. Never commit a
  mismatching state silently.

### 4. Mandatory independent review before any commit or pull request

- Every code change must be reviewed by at least one independent subagent (not the one that wrote the
  change) before it is committed or a PR is opened. Documentation changes follow the same flow when they
  change rules, README or build/CI docs.
- Give the reviewer the plan, the full diff and the test/lint results. Record the reviewer and verdict in
  the plan.
- Fix every reported bug and have the fix reviewed again. As long as any reviewer reports unresolved
  bugs, do not commit and do not open a PR. Only a clean "no bugs" verdict unlocks the commit/PR.
- Run the relevant tests and lint locally before asking for review; do not outsource catching broken code
  to the reviewer.

## Branches, submodules and upstream updates

- Do not rewrite published history, force-push or delete branches/tags without an explicit user request.
- New work goes to `dev` unless the user says otherwise. `master` only receives tested changes - either
  the same commits applied/cherry-picked to `master` or a deliberate merge; never promote unreviewed `dev`
  features to `master`.
- sunnypilot rewrites its own `master` history. Never rebase old fork commits; update by merging a fresh
  sunnypilot `master` into `dev` (Tesla HW1 side wins collisions, upstream wins where it fixed the same
  thing), then update `master`, then rebase the opendbc `hw1` branch onto sunnypilot/opendbc `master` and
  bump the submodule pin.
- Submodule changes: commit the change in the submodule repository first (`Secas69/opendbc` `hw1` or
  `Secas69/panda` `f4`), then commit the submodule pointer bump here in the same task. Never commit a
  pointer bump without the matching submodule commit.
- Do not change panda safety C code unless the task explicitly requires it. Safety stays the authority and
  existing safety limits must not be loosened. Upstream panda safety changes are separate and
  upstream-first (firmware build plus bench test).
- Do not move vendored models to LFS or change `.lfsconfig`: the sign-reader ONNX files
  (`openpilot/sunnypilot/speed_limit_reader/assets/models/`) and the driver monitoring model
  (`openpilot/selfdrive/modeld/models/dmonitoring_model_tinygrad.pkl`) are plain blobs on purpose, the LFS
  download endpoint is a read-only mirror.
- Licences: keep attribution and `openpilot/sunnypilot/speed_limit_reader/assets/models/NOTICE.md` intact.
  The sign-reader weights are CC BY-NC-SA 4.0 (non-commercial); the FrogPilot SLC port is MIT.
- Do not run destructive device commands (delete `/data`, flash, `op fork`, factory reset) without explicit
  user approval.

## Tests, lint and build

- Lint: `scripts/lint/lint.sh` (or `op lint`). Checks: ruff, `ty`, dependency budget, indentation, large
  files (>120 KB, exempt: vendored models and `openpilot/pitstop/static`), codespell, shell checks.
  `scripts/lint/lint.sh --fast` skips the slow `ty` and `codespell` checks.
- Unit tests: `tools/op.sh test` (runs `tools/test_runner.py`, unittest based). A subset:
  `tools/test_runner.py openpilot/path/to/tests/` or `tools/test_runner.py -k <pattern>`.
- Build: `scons` on a dev machine, `op setup` then `op build` on a comma device.
- Safety tests (e.g. Tesla, BYD, Nissan, PSA) are host-side unittest suites in
  `opendbc_repo/opendbc/safety/tests/` (`python -m unittest discover -s .`, wrapper `test.sh`); CI runs the
  Tesla suite.
- CI is `.github/workflows/tests.yaml` (static analysis, unit tests, opendbc tests: angle steering and Tesla
  safety; on `master` only the Tesla safety suite until the opendbc pin is bumped) and
  `.github/workflows/cereal_validation.yaml` (cereal schema against upstream). Pushes and pull requests that
  only touch `**.md`, `docs/**` or `plans/**` run no workflow.
- Dependency budget: `scripts/lint/check_dependencies.py` allows 95 dependencies; raising it requires an
  explicit justification in that file.
- Do not add dependencies casually; prefer the standard library and existing packages.

## Code and commit style

- Python 3.12 (`.python-version`), 2-space indentation, max line length 160, ruff rules in `pyproject.toml`.
  C/C++ follows the existing SCons layout.
- Keep fork code consistent with the surrounding style; do not reformat unrelated files.
- Repository files, comments, docs and commit messages are in English.
- Commit messages: `<area>: <imperative summary>`, then a body explaining what and why. Examples of areas:
  `slc:`, `angle steering:`, `dashcam:`, `sentry:`, `docs:`, `ci:`, `plan:`, `README:`, `opendbc:`,
  `tools/op:`.
- AI-assisted commits add an `Assisted-by: <tool/model>` trailer (repository convention for agents;
  `docs/AI_POLICY.md` makes it optional for human contributors).
- Follow `docs/AI_POLICY.md`: no AI-generated images, diagrams or videos in issues or PRs - if a picture is
  needed, make a Paint sketch instead.
- Never commit generated artifacts, caches, logs, build output or stray temp files.
- Documentation: update the README "Ai summary of everything below" section (bold lead-ins: What this
  fork is / Where everything comes from / What I did / How it works) when features or sources change.
- Report honestly: mark anything you did not run or verify as unverified. Never claim tests passed if they
  were not run.
