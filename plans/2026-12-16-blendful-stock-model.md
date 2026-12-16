# Blendful with the Default (stock) model

Date: 2026-12-16
Branches: dev

## Goal

Blendful works with the Default (stock) model as well as with custom tinygrad models. Enabling Blendful while the Default
model is active first shows a confirmation popup that warns the user that this combination is not intended by the sunnypilot
developers. The popup has two buttons and both buttons ignore input for one second so the warning cannot be dismissed before
it was read.

## Scope

- `openpilot/selfdrive/modeld/modeld.py`: run the Blendful lane-centering correction in the stock modeld action path and
  publish the `modelDataV2SP.blendful*` fields, matching `openpilot/sunnypilot/modeld_v2/modeld.py`.
- `openpilot/selfdrive/ui/sunnypilot/ui_state.py`: expose whether the launched runner is the stock runner.
- `openpilot/selfdrive/ui/sunnypilot/layouts/settings/models.py`: allow the Blendful toggle for the stock runner, intercept
  enabling it with the warning dialog, update the Blendful description text.
- `openpilot/system/ui/widgets/confirm_dialog.py`: optional button cooldown for `ConfirmDialog` (buttons disabled and
  Enter/Escape blocked until the cooldown elapsed).
- Tests: `openpilot/selfdrive/modeld/tests/test_modeld_blendful.py` (stock action path applies the Blendful callback),
  `openpilot/selfdrive/ui/sunnypilot/tests/test_blendful_stock_warning.py` (warning gate and dialog cooldown behavior).
- Submodules: none.
- Out of scope: the mici (small-screen UI) keeps the custom-model-only gate, the sunnylink settings page capability gate is
  unchanged, no changes to `openpilot/sunnypilot/modeld_v2/` and no changes to the Blendful math. Switching an already
  enabled Blendful from a custom model to the Default model keeps it enabled without a second prompt.

## Steps

- [x] Commit this plan first (`plan: blendful with stock model`).
- [x] Stock modeld: add an optional Blendful callback to `get_action_from_model`, create `Blendful` in `main`, read the
      `Blendful` param periodically, pass the callback to `get_action_from_model` and publish the `modelDataV2SP` Blendful
      fields.
- [x] UI state: track `active_runner_stock` next to `active_runner_tinygrad`.
- [x] ConfirmDialog: add an optional button cooldown (default 0) that disables both buttons and blocks the Enter/Escape
      shortcuts until it elapsed.
- [x] Models layout: enable the Blendful toggle for the tinygrad and stock runners; on enabling with the stock runner revert
      the toggle, push the warning popup (`Cancel` / `Enable anyway`, 1 second button cooldown) and only write
      `Blendful = True` on confirm; keep the direct enable for the tinygrad runner; update the description text.
- [x] Add unit tests for the stock action callback and the warning gate / dialog cooldown.
- [x] Run lint and tests.
- [x] Independent review by both subagents (`deepseek-v4.1-flash` and `glm-5.3-flash`); fix findings and re-review until
      both report no bugs.
- [x] Plan-match check, commit the code, push `dev`.
- [x] Deploy on the device at `<device-ip>` (fetch and check out `dev`), restart the UI and check on the device with the
      real raylib widgets in headless mode: the Blendful toggle is enabled with the Default model, enabling with the stock
      runner reverts the toggle and pushes the warning dialog, both buttons are disabled at t=0 and ignore a callback,
      they are enabled at t=1.05s, cancel leaves `Blendful` off, confirm writes `Blendful = True` and `_update_state`
      shows the toggle on and enabled. The onroad stock modeld publish and renderer draw were not executed because the
      device was offroad; the stock action path is covered by the on-device unit test.

## Verification

- [x] Tests/lint: `uvx ruff check` passes on all changed files; `uvx ty check` passes on the new UI test file (Windows host
      cannot import raylib_nb/tinygrad); on the device all 11 new tests pass and the existing `test_blendful.py` tests
      pass (12 passed together with the new stock modeld test).
- [x] Plan-match check: diff touches only the files in Scope plus the two new tests.
- [x] Independent subagent review: round 1 `deepseek-v4.1-flash` NO BUGS, `glm-5.3-flash` found a `ty` error in the new UI
      test (mock assert methods on `dialog._callback`); fixed by returning the callback mock from `_make_dialog`. Round 2
      both reviewers: NO BUGS.
- [x] Device checks: deployed `d1a335a1e`, UI process restarted without new errors, real `ConfirmDialog` and `ModelsLayout`
      flow verified headless on the device (see Steps). Onroad stock modeld output remains to be checked on the next drive.

## Status

- [ ] in progress
- [x] done (onroad stock modeld check pending the next drive)
