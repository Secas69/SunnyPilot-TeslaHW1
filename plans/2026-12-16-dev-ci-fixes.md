# Fix the failing dev checks: ty, codespell and the sentry tests

Date: 2026-12-16
Branches: dev only (all affected files are dev-only; the `master` copy of `input_dialog.py` does not have the
ty finding and `master` is green)

## Goal

Make `static analysis` and `unit tests` green on `dev` without changing feature behaviour: fix the `ty`
diagnostics and codespell hits, convert the pytest-style sentry tests (and the silently uncollected
`test_runtime.py` / `test_params_keys.py`) to unittest so the repo's unittest runner actually runs them, and
fix the broken test harness of `sentry/tests/test_process_config.py`.

## Scope

- Production code:
  - `openpilot/system/ui/sunnypilot/widgets/input_dialog.py` (Layout `Literal` annotation)
  - `openpilot/sunnypilot/dashcam/backend.py` (`_usable_url` as `TypeGuard[str]`)
  - `openpilot/sunnypilot/dashcam/selection.py` (`cast` for the sort key, codespell `tage`)
  - `openpilot/sunnypilot/sentry/ring.py` (`cast` for the sort keys)
- Tests:
  - `openpilot/sunnypilot/sentry/tests/test_policy.py`, `test_qlog_patch.py`, `test_ring.py`, `test_status.py`,
    `test_storage.py`, `test_upload.py` (pytest style -> unittest)
  - `openpilot/sunnypilot/sentry/tests/test_runtime.py`, `test_params_keys.py` (plain `def test_*` -> unittest,
    plus the `ty` findings there)
  - `openpilot/sunnypilot/sentry/tests/test_process_config.py` (`setUp`/`tearDown` for `process_config.PC`,
    `setup_method` -> `setUp`, `FakeParams(Params)`)
  - `openpilot/sunnypilot/dashcam/tests/test_process_config.py` (`FakeParams(Params)`)
  - `openpilot/sunnypilot/dashcam/tests/test_selection.py` (non-None sort key helpers)
- Config: `.codespellignore` (`assertIn`)
- Plan: `plans/2026-12-16-dev-ci-fixes.md` (this plan)
- Out of scope: behaviour changes in the sentry/dashcam/UI code, `master`, submodules, adding a pytest
  dependency, deleting tests, `test_runtime.py` functional coverage changes beyond the conversion.

## Steps

- [ ] Create this plan and commit it first (`plan: ...`).
- [ ] Production code `ty`/codespell fixes (4 files above); add `assertIn` to `.codespellignore`.
- [ ] Convert the 6 pytest modules to `unittest.TestCase` (`tmp_path` -> `tempfile.TemporaryDirectory`,
      `monkeypatch` -> `unittest.mock.patch` / `patch.dict`, `pytest.raises` -> `assertRaises`,
      `pytest.approx` -> `assertAlmostEqual`, `parametrize` -> `openpilot.common.parameterized.parameterized`,
      `caplog` -> `assertLogs`, `pytest.skip` -> `skipTest`, fixtures -> `setUp`/helpers).
- [ ] Convert `sentry/tests/test_runtime.py` and `test_params_keys.py` to unittest; fix their `ty` findings
      (`FakeSubMaster.data: dict[str, Any]`, `read_heartbeat` `None` handling, `Uploader.params` assignment).
- [ ] Fix `sentry/tests/test_process_config.py`: `setUp`/`tearDown` save and restore `process_config.PC`;
      `test_pc_host_never_starts_sentry_processes` uses `patch.object(process_config, "PC", True)`;
      `FakeParams(Params)` in the sentry and dashcam `test_process_config.py`; non-None sort key helpers in
      `dashcam/tests/test_selection.py`.
- [ ] Independent review rounds (deepseek-v4.1-flash and glm-5.3-flash), fix findings, re-review.
- [ ] Commit, push `dev`, verify the GitHub Actions run (static analysis and unit tests green).

## Verification

- [ ] Local lint: `uvx ruff==0.16.7 check openpilot --quiet`, `uvx ty==0.0.80 check openpilot`,
      `uvx codespell==2.4.3 <files> --ignore-words=.codespellignore`.
- [ ] Local test run where the Windows workstation can import the modules (the local partial venv cannot
      import `openpilot.cereal`, so the sentry tests that pull it in cannot run locally); the GitHub Actions
      run on `dev` is authoritative for the converted tests.
- [ ] Privacy scan of the changed files: no personal data, no paths outside the repository.
- [ ] Plan-match check: diff touches only the files listed in Scope.
- [ ] Independent subagent review (reviewer, verdict):
- [ ] GitHub Actions run on `dev`: `static analysis` and `unit tests` green.

## Status

- [ ] in progress
- [ ] done
