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
- Submodules: none touched. The new `opendbc tests` job only reads `opendbc_repo/opendbc/car/tests/test_angle_*.py`
  and `opendbc_repo/opendbc/safety/tests/test_tesla.py`.
- Out of scope: fixing the currently failing dev checks (ty diagnostics, codespell hits, sentry tests that
  import pytest, failing `sentry/tests/test_process_config.py`), any change in the `Secas69/opendbc` or
  `Secas69/panda` repositories, missing workflow files that only exist upstream (`docs.yaml`, `release.yaml`,
  ...).

## Steps

- [x] Create this plan and commit it first (`plan: ...`).
- [ ] `.github/workflows/tests.yaml`:
  - [ ] delete the jobs `build_release`, `build_mac`, `process_replay`, `simulator_driving`, `create_ui_report`;
  - [ ] add `paths-ignore` for `**.md`, `docs/**`, `plans/**` on `push` and `pull_request`;
  - [ ] drop the unused `workflow_call` / `run_number` input and simplify the concurrency group;
  - [ ] use `runs-on: ubuntu-24.04` for all kept jobs and drop the dead `nsc` runner condition and
        `commaai/openpilot` / `sunnypilot/sunnypilot` guards;
  - [ ] cache `~/.cache/uv` for the jobs that run `./tools/op.sh setup`;
  - [ ] sane timeouts (`static analysis` 5 min, `Build openpilot` 20 min, `Run unit tests` 20 min instead
        of 999);
  - [ ] add job `opendbc tests` running the fork's angle steering tests
        (`opendbc.car.tests.test_angle_safety_params`, `opendbc.car.tests.test_angle_steering_engage`,
        `opendbc.car.tests.test_angle_steering_scenarios`) and the Tesla safety suite
        (`opendbc.safety.tests.test_tesla`) with `.venv/bin/python -m unittest` after `./tools/op.sh setup`.
- [ ] `.github/workflows/cereal_validation.yaml`:
  - [ ] trigger on `push` for `master` and `dev` and on `pull_request`, each with `paths:
        ['openpilot/cereal/**', 'opendbc_repo']`;
  - [ ] drop `workflow_call` / `run_number` and simplify the concurrency group;
  - [ ] `actions/checkout@v6` -> `@v7`.
- [ ] `AGENTS.md`: update the safety-test and CI lines to describe the kept checks.
- [ ] `README.md`: update the "What I did" CI sentence.
- [ ] Independent subagent review (deepseek-v4.1-flash and glm-5.3-flash), fix findings, re-review.
- [ ] Push `dev`, check the GitHub Actions run of `dev` (new job, timings, skipped jobs).
- [ ] Cherry-pick the plan and CI commits to `master`, push `master`, check the run there.

## Verification

- [ ] Both workflow files parse and pass `actionlint` (no syntax or expression errors).
- [ ] New `opendbc tests` commands run locally with the repo venv: angle steering tests (81 tests, 1
      skipped because the libsafety smoke build needs a C compiler and cffi on the host).
- [ ] Tesla safety test and the new job in total: verified in the GitHub Actions run on `dev` (not runnable
      on the Windows workstation, marked as CI-verified only).
- [ ] Tests/lint: workflow files are not covered by `scripts/lint/lint.sh`; no Python code changed.
- [ ] Privacy scan of the changed files: no personal data, no paths outside the repository.
- [ ] Plan-match check: diff touches exactly the files in Scope.
- [ ] Independent subagent review (reviewer, verdict): pending
- [ ] GitHub Actions run on `dev` and `master`: pending

## Status

- [ ] in progress
- [ ] done
