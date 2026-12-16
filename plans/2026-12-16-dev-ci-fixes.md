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

- [x] Create this plan and commit it first (`plan: ...`).
- [x] Production code `ty`/codespell fixes (4 files above); add `assertIn` to `.codespellignore`.
- [x] Convert the 6 pytest modules to `unittest.TestCase` (`tmp_path` -> `tempfile.TemporaryDirectory`,
      `monkeypatch` -> `unittest.mock.patch` / `patch.dict`, `pytest.raises` -> `assertRaises`,
      `pytest.approx` -> `assertAlmostEqual`, `parametrize` -> `openpilot.common.parameterized.parameterized`,
      `caplog` -> `assertLogs`, `pytest.skip` -> `skipTest`, fixtures -> `setUp`/helpers).
- [x] Convert `sentry/tests/test_runtime.py` and `test_params_keys.py` to unittest; fix their `ty` findings
      (`FakeSubMaster.data: dict[str, Any]`, `read_heartbeat` `None` handling, `Uploader.params` assignment).
- [x] Fix `sentry/tests/test_process_config.py`: `setUp`/`tearDown` save and restore `process_config.PC`;
      `test_pc_host_never_starts_sentry_processes` uses `patch.object(process_config, "PC", True)`;
      `FakeParams(Params)` in the sentry and dashcam `test_process_config.py`; non-None sort key helpers in
      `dashcam/tests/test_selection.py`.
- [x] Independent review rounds (deepseek-v4.1-flash and glm-5.3-flash), fix findings, re-review.
- [x] Commit, push `dev`, verify the GitHub Actions run: run 49803001995 green (`static analysis`,
      `unit tests`, `opendbc tests`), cereal validation run 49803000829 green.

## Verification

- [x] Local lint: `uvx ruff==0.16.7 check openpilot --quiet` exit 0; `uvx ty==0.0.80 check` on the changed files
      "All checks passed" (a full-repo local ty run only shows 18 pre-existing Windows/openpilot-resolution
      artifacts in unrelated files); `uvx codespell==2.4.3 openpilot/sunnypilot openpilot/system
      --ignore-words=.codespellignore` clean.
- [x] Local test run where the Windows workstation can import the modules: test_params_keys 1, test_policy 20,
      test_ring 12 (2 xattr skips), test_runtime 10, test_status 7, test_storage 10, test_upload 28, dashcam
      test_backend 31, test_selection 47 passed; sentry test_process_config / test_qlog_patch and dashcam
      test_process_config / test_runtime cannot import on Windows (openpilot.cereal abort, fcntl missing) and
      are verified by the GitHub Actions run on `dev`.
- [x] Privacy scan of the changed files: no personal data, no paths outside the repository.
- [x] Plan-match check: diff touches only the files listed in Scope.
- [x] Independent subagent review round 1 (deepseek-v4.1-flash, glm-5.3-flash): no bugs. Applied nits: narrowed
      the try/except in the test_ring uploader test so assertions run unconditionally, added the
      `unittest.main()` guard to test_runtime.py and test_params_keys.py, moved the test_qlog_patch temp dir
      into the single test that uses it. Accepted without change: `assertAlmostEqual` places=7 (float64 data),
      opt-in `use_shm_root` helper, ty ignore comments, bare `assert` in untouched helpers.
- [x] Independent subagent review round 2 (deepseek-v4.1-flash, glm-5.3-flash): APPROVED, no bugs.
- [x] GitHub Actions run on `dev` (run 49803001995): `static analysis` green, `unit tests` green (1952 passed,
      52 skipped, 1 xfailed, 0 failed, 0 collection errors - 112 more tests than before), `opendbc tests` green,
      `cereal validation` green.

## Status

- [x] in progress
- [x] done
