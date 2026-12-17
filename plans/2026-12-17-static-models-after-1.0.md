# Static models after the openpilot 1.0 update

Date: 2026-12-17
Branches: dev

## Goal

After the openpilot 1.0 update (tinygrad_repo pin `8ece463716190a5ccc93d6a0f3894b97f726eae2`), the stock
(Default) `modeld` and `dmonitoringmodeld` start again on every install:

- the vendored driver monitoring model is compiled for the current tinygrad pin;
- the static provisioning picks the newest default model bundle for the checkout's tinygrad pin
  (Scarab) instead of the first matching one (CD210) and provisions the legacy stock driving model even
  on installs that never had it, without blocking updates when that optional download fails;
- the models manager provisions the stock driving model while offroad whenever the stock runner is
  active, so a normal updater update also repairs an existing install whose running updater still used
  the old skip logic.

## Scope

- Files:
  - `openpilot/selfdrive/modeld/models/dmonitoring_model_tinygrad.pkl` (plain blob, replaced with the
    December 09, 2026 driver monitoring model built for tinygrad pin `8ece463716190a5c...`)
  - `openpilot/sunnypilot/models/static_provisioning.py`
  - `openpilot/sunnypilot/models/manager.py`
  - `openpilot/sunnypilot/models/tests/test_static_provisioning.py` (new)
  - `README.md` (AI summary fix note)
- Submodules: none.
- Out of scope: Blendful correction math, Blendful settings dialog and warning, UI model labels,
  opendbc/panda, big/chestnut model provisioning.

## Steps

- [x] Replace `dmonitoring_model_tinygrad.pkl` with the driver monitoring model for the current
      tinygrad pin (sha256 `4fee69e4069c77a8e1cc41e1b39105c0de1e313cc9dfe02b8605c0137dee5329`).
- [x] `static_provisioning`: `_bundle_for_tinygrad` selects the newest matching bundle by parsed
      `build_time` (ISO offsets and numeric values); add a shared atomic refresh helper and
      `ensure_stock_model(checkout_dir)`; always try to provision the stock driving model when it is
      missing/incompatible, and block an update on a refresh failure only when the running checkout
      already carried that model kind (for the small model additionally only while the active runner is
      stock, so a tinygrad bundle-runner install that keeps the small model only as a Default fallback is
      never blocked). `_running_model_path` returning `None` still fails closed.
- [x] `models/manager`: while offroad and the active runner is stock, provision the stock driving model
      once per process (skip while a bundle download is queued, latch only `ok`/`refreshed`, retry with a
      300 s cooldown after failures or inconclusive outcomes).
- [x] Unit tests for bundle selection (newest, offsets, numeric/missing, ties, inheritance), atomic plain
      download failure, update provisioning policies (all quadrants plus fail-closed, dm warps missing),
      and the stock model provisioning trigger (latch, cooldown retry, skip while queued/other runner).
- [x] Update the README AI summary fix note.
- [x] Run lint and unit tests.
- [x] Independent review by both subagents (`deepseek-v4.1-flash` and `glm-5.3-flash`); fix findings and
      re-review until both report no bugs.
- [x] Plan-match and privacy check, commit the code, push `dev` (code commit `a17aa2458`).
- [x] Update the device at `<device-ip>` through the normal updater and verify: new commit installed,
      both static models load with the current tinygrad pin, offroad processes stable, stock `modeld`
      and `dmonitoringmodeld` start without crashing.

## Verification

- [x] Tests/lint: `uvx ruff check` passes on all changed Python files; 71 unit tests pass on the device
      (new `test_static_provisioning.py` 29 tests plus existing `test_default_model` and
      `test_manager_download`, 2 skipped). `_LOAD_DRIVING` and `_LOAD_DM` both load the downloaded
      current-pin defaults on the device with `_try_load`.
- [x] Plan-match check: diff only touches the files in Scope; reviewed after all findings.
- [x] Independent subagent review:
      Round 1: `deepseek-v4.1-flash` CHANGES REQUESTED (atomic plain download, subsequent-update policy
      regression, test gaps, minor queued-download latency); `glm-5.3-flash` CHANGES REQUESTED (atomic
      download, inconclusive-outcome latch, build_time string comparison, test gaps, state init style).
      Fixed: atomic temp-file download + cleanup; small-model refresh failure blocks only when the running
      checkout carried the model and the active runner is stock; fail-closed None path; parsed build_time
      key; manager latches only ok/refreshed and retries on inconclusive; state in `__init__`; added
      regression tests for every finding.
      Round 2: `deepseek-v4.1-flash` NO BUGS; `glm-5.3-flash` NO BUGS. Non-blocking notes: the stock
      small driving warps are build artifacts (present on built devices; the defaults manifest carries no
      warps to provision), and naive ISO build_time values would use local time (manifest uses Z/offset).
- [x] Device: triggered the normal updater on `<device-ip>`; the running old updater finalized `a17aa2458`
      with outcomes `{"small": "unused", "dm": "ok"}`, then installed and rebooted. After the swap the
      new models manager provisioned the Scarab stock driving model on boot (log: `stock driving model
      ready: refreshed`). Verified `driving_tinygrad.pkl` sha256 `6345693a...` (79749232 bytes) and
      `dmonitoring_model_tinygrad.pkl` sha256 `4fee69e4...`; `ensure_stock_model()` returns `ok`,
      `_try_load(..., _LOAD_DM)` returns `ok`, and the real `modeld.ModelState(1928, 1208, False)` and
      `dmonitoringmodeld.ModelState(1928, 1208)` constructors complete without crashing. Manager state
      shows no process that should run as not running; onroad drive remains to be observed on the next drive.

## Status

- [ ] in progress
- [x] done (onroad drive check pending the next drive)
