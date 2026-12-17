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

- [ ] Replace `dmonitoring_model_tinygrad.pkl` with the driver monitoring model for the current
      tinygrad pin (sha256 `4fee69e4069c77a8e1cc41e1b39105c0de1e313cc9dfe02b8605c0137dee5329`).
- [ ] `static_provisioning`: `_bundle_for_tinygrad` selects the newest matching bundle by `build_time`;
      add a shared refresh helper and `ensure_stock_model(checkout_dir)`; always try to provision the
      stock driving model when it is missing/incompatible, and only block an update on a refresh failure
      when the running checkout already carried that model.
- [ ] `models/manager`: while offroad and the active runner is stock, provision the stock driving model
      once per process (skip while a bundle download is queued, retry with a cooldown after failures).
- [ ] Unit tests for bundle selection, update provisioning policies and the stock model provisioning
      trigger.
- [ ] Update the README AI summary fix note.
- [ ] Run lint and unit tests.
- [ ] Independent review by both subagents (`deepseek-v4.1-flash` and `glm-5.3-flash`); fix findings and
      re-review until both report no bugs.
- [ ] Plan-match and privacy check, commit the code, push `dev`.
- [ ] Update the device at `<device-ip>` through the normal updater and verify: new commit installed,
      both static models load with the current tinygrad pin, offroad processes stable, stock `modeld`
      and `dmonitoringmodeld` start without crashing.

## Verification

- [ ] Tests/lint:
- [ ] Plan-match check:
- [ ] Independent subagent review:
- [ ] Device:

## Status

- [ ] in progress
- [ ] done
