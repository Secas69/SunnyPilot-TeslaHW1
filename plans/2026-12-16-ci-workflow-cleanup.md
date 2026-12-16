# CI workflow cleanup

Date: 2026-12-16
Branches: dev and master

## Goal

The CI checks should be useful for this fork only: keep the cheap checks that can actually fail here (static
analysis, unit tests), add a check for the fork's own opendbc changes (angle steering tests and the Tesla
safety suite), drop the jobs that are dead, redundant or permanently cancelled in a fork (macOS build, release
build, process replay, simulator driving, UI report), and stop running the full build on documentation-only
pushes.

## Scope

- Files:
  - `.github/workflows/tests.yaml`
  - `.github/workflows/cereal_validation.yaml`
  - `AGENTS.md` (CI and safety-tests paragraph)
  - `README.md` ("What I did" CI sentence)
  - `plans/2026-12-16-ci-workflow-cleanup.md` (this plan)
- Submodules: none touched. The `opendbc tests` job only runs tests of the pinned `opendbc_repo` commit
  (`opendbc.car.tests.test_angle_*` on `dev`, `opendbc.safety.tests.test_tesla` on both branches).
- Out of scope: fixing the currently failing dev checks (ty diagnostics, codespell hits, sentry tests that
  import pytest, failing `sentry/tests/test_process_config.py`), any change in the `Secas69/opendbc` or
  `Secas69/panda` repositories, bumping the `master` opendbc pin, missing workflow files that only exist
  upstream (`docs.yaml`, `release.yaml`, ...).

## Steps

- [x] Create this plan and commit it first (`plan: ...`).
- [x] `.github/workflows/tests.yaml`:
  - [x] delete the jobs `build_release`, `build_mac`, `process_replay`, `simulator_driving`, `create_ui_report`;
  - [x] add `paths-ignore` for `**.md`, `docs/**`, `plans/**` on `push` and `pull_request`;
  - [x] drop the unused `workflow_call` / `run_number` input and use the concurrency group
        `${{ github.workflow }}-${{ github.ref }}-${{ github.event_name }}` (per PR via
        `refs/pull/<n>/merge`, superseded pushes of the same branch cancel each other);
  - [x] use `runs-on: ubuntu-24.04` for all jobs and drop the dead `nsc` runner condition and
        `commaai/openpilot` / `sunnypilot/sunnypilot` guards;
  - [x] cache `~/.cache/uv` and `~/.local/share/uv` for the jobs that run `./tools/op.sh setup`;
  - [x] timeouts: job level 20 (`static analysis`), 90 (`unit tests`), 30 (`opendbc tests`); steps 5
        (`Static analysis`), 40 (`Build openpilot`), 30 (`Run unit tests`), 10 each in `opendbc tests`;
  - [x] add job `opendbc tests`: angle steering tests (`opendbc.car.tests.test_angle_safety_params`,
        `opendbc.car.tests.test_angle_steering_engage`, `opendbc.car.tests.test_angle_steering_scenarios`) and
        the Tesla safety suite (`opendbc.safety.tests.test_tesla`) via `.venv/bin/python -m unittest`. The
        angle step is guarded with `hashFiles('opendbc_repo/opendbc/car/tests/test_angle_safety_params.py') != ''`
        so the same workflow also works on `master`, whose opendbc pin predates the angle tests.
- [x] `.github/workflows/cereal_validation.yaml`: trigger on `push` (`master`, `dev`) and `pull_request` with
      `paths-ignore` (`**.md`, `docs/**`, `plans/**`), so a submodule pointer bump always runs it; drop
      `workflow_call` / `run_number`; concurrency group as above; `actions/checkout@v6` -> `@v7`; job
      timeout 15.
- [x] `AGENTS.md`: update the safety-test and CI paragraph (including the `master` angle-test note and
      "pushes and pull requests that only touch `**.md`, `docs/**` or `plans/**` run no workflow").
- [x] `README.md`: update the "What I did" CI sentence (adds the cereal schema check).
- [x] First independent review (deepseek-v4.1-flash and glm-5.3-flash), findings fixed, re-review.
- [x] Independent review round 3: APPROVED by deepseek-v4.1-flash and glm-5.3-flash.
- [x] Push `dev`, Actions run 49793742396: `opendbc tests` green (angle steering 2 s, Tesla safety 2 s); the
      workflow only starts `static analysis`, `unit tests` and `opendbc tests`.
- [x] Apply the plan and CI commits to `master`, push, run 49795145931 green: `static analysis` and `unit tests`
      pass, `opendbc tests` passes with the angle step skipped on master's older opendbc pin. The tests.yaml
      cherry-pick conflicted; the resolution took the dev version of the file unchanged.

## Verification

- [x] Both workflow files parse and pass `actionlint` 1.7.12 (no syntax or expression errors).
- [x] Angle steering tests run locally with the repo venv: 81 tests, 1 skipped (the libsafety smoke build
      needs a C compiler and cffi, which the partial local Windows venv lacks).
- [x] Tests/lint: no Python code changed. Verified by the GitHub Actions runs on `dev` (run 49793742396) and
      `master` (run 49795145931): the Tesla safety suite passes on both, unit tests and static analysis pass on
      `master`; on `dev` they fail with exactly the same pre-existing findings as before the change (72 ty
      diagnostics, 4 codespell hits, 5 failed tests and 6 collection errors).
- [x] Privacy scan of the changed files: no personal data, no paths outside the repository.
- [x] Plan-match check: diff touches exactly the files in Scope.
- [x] Review round 1 (deepseek-v4.1-flash, glm-5.3-flash): findings were (a) `master`'s opendbc pin has no
      angle tests, (b) missing job-level timeouts, (c) tight build/test timeouts, (d) uv cache missing
      `~/.local/share/uv`, (e) AGENTS/README wording, (f) `opendbc_repo` as positive path filter for submodule
      bumps. All fixed. The reported concurrency "bug" was checked and is none: for `pull_request` events
      `github.ref` is `refs/pull/<n>/merge`, and cancelling superseded pushes of the same branch is intended.
- [x] Review round 2 (deepseek-v4.1-flash, glm-5.3-flash): (a) a missing `cffi` in the CI venv was reported
      and refuted: root `uv.lock` depends on `comma-deps-raylib`, which requires `cffi` (the local Windows
      venv is a partial install that also lacks `comma-deps-raylib`); (b) the `master` variant had no
      implementation -> fixed with the `hashFiles` guard on the angle step; (c) `unit_tests` job timeout
      raised to 90; (d) this plan updated to the final design.
- [x] Review round 3: APPROVED by deepseek-v4.1-flash and glm-5.3-flash (hashFiles guard and `cffi` via
      `comma-deps-raylib` verified).
- [x] GitHub Actions runs: `dev` run 49793742396 (opendbc tests green, the two known dev failures unchanged),
      `master` run 49795145931 (all three jobs green), cereal validation green on both pushes.

## Status

- [x] in progress
- [x] done
