"""
Copyright (c) 2021-, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

from unittest import mock

from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.ui.sunnypilot.layouts.settings import models
from openpilot.selfdrive.ui.sunnypilot.layouts.settings.models import ModelsLayout
from openpilot.system.ui.widgets import DialogResult, confirm_dialog
from openpilot.system.ui.widgets.confirm_dialog import ConfirmDialog


class TestConfirmDialogCooldown(OpenpilotTestCase):
  @staticmethod
  def _make_dialog(cooldown_until: float = 100.0) -> tuple[ConfirmDialog, mock.MagicMock]:
    dialog = object.__new__(ConfirmDialog)
    dialog._cooldown_until = cooldown_until
    callback = mock.MagicMock()
    dialog._callback = callback
    return dialog, callback

  def test_buttons_ready_after_cooldown(self):
    dialog, _ = self._make_dialog()
    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=99.0):
      self.assertFalse(dialog._buttons_ready())
    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=100.0):
      self.assertTrue(dialog._buttons_ready())

  def test_confirm_callback_ignored_during_cooldown(self):
    dialog, callback = self._make_dialog()
    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=99.0), \
         mock.patch.object(confirm_dialog.gui_app, "pop_widget") as pop_widget:
      dialog._confirm_button_callback()
    callback.assert_not_called()
    pop_widget.assert_not_called()

    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=101.0), \
         mock.patch.object(confirm_dialog.gui_app, "pop_widget") as pop_widget:
      dialog._confirm_button_callback()
    pop_widget.assert_called_once_with()
    callback.assert_called_once_with(DialogResult.CONFIRM)

  def test_cancel_callback_ignored_during_cooldown(self):
    dialog, callback = self._make_dialog()
    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=99.0), \
         mock.patch.object(confirm_dialog.gui_app, "pop_widget") as pop_widget:
      dialog._cancel_button_callback()
    callback.assert_not_called()
    pop_widget.assert_not_called()

    with mock.patch.object(confirm_dialog.time, "monotonic", return_value=101.0), \
         mock.patch.object(confirm_dialog.gui_app, "pop_widget") as pop_widget:
      dialog._cancel_button_callback()
    pop_widget.assert_called_once_with()
    callback.assert_called_once_with(DialogResult.CANCEL)


class TestModelsBlendfulToggle(OpenpilotTestCase):
  @staticmethod
  def _make_layout() -> ModelsLayout:
    layout = object.__new__(ModelsLayout)
    layout.blendful_toggle = mock.MagicMock()
    return layout

  def test_tinygrad_enable_writes_directly(self):
    layout = self._make_layout()
    params = mock.MagicMock()
    with mock.patch.object(models.ui_state, "params", params), \
         mock.patch.object(models.ui_state, "active_runner_tinygrad", True), \
         mock.patch.object(models.ui_state, "active_runner_stock", False), \
         mock.patch.object(models, "ConfirmDialog") as dialog_cls, \
         mock.patch.object(models.gui_app, "push_widget") as push_widget:
      layout._on_blendful_toggled(True)
    params.put_bool.assert_called_once_with("Blendful", True)
    dialog_cls.assert_not_called()
    push_widget.assert_not_called()
    layout.blendful_toggle.action_item.set_state.assert_not_called()

  def test_stock_enable_pushes_warning_and_waits(self):
    layout = self._make_layout()
    params = mock.MagicMock()
    with mock.patch.object(models.ui_state, "params", params), \
         mock.patch.object(models.ui_state, "active_runner_tinygrad", False), \
         mock.patch.object(models.ui_state, "active_runner_stock", True), \
         mock.patch.object(models, "ConfirmDialog") as dialog_cls, \
         mock.patch.object(models.gui_app, "push_widget") as push_widget:
      layout._on_blendful_toggled(True)
    layout.blendful_toggle.action_item.set_state.assert_called_once_with(False)
    params.put_bool.assert_not_called()
    dialog_cls.assert_called_once()
    self.assertEqual(dialog_cls.call_args.kwargs.get("button_cooldown"), 1.0)
    push_widget.assert_called_once_with(dialog_cls.return_value)

  def test_warning_result_confirm_writes_cancel_does_not(self):
    layout = self._make_layout()
    params = mock.MagicMock()
    with mock.patch.object(models.ui_state, "params", params):
      layout._on_blendful_warning_result(DialogResult.CONFIRM)
    params.put_bool.assert_called_once_with("Blendful", True)

    params.reset_mock()
    with mock.patch.object(models.ui_state, "params", params):
      layout._on_blendful_warning_result(DialogResult.CANCEL)
    params.put_bool.assert_not_called()

  def test_disable_always_writes_false(self):
    layout = self._make_layout()
    params = mock.MagicMock()
    with mock.patch.object(models.ui_state, "params", params), \
         mock.patch.object(models.ui_state, "active_runner_tinygrad", True), \
         mock.patch.object(models.ui_state, "active_runner_stock", True):
      layout._on_blendful_toggled(False)
    params.put_bool.assert_called_once_with("Blendful", False)

  def test_unsupported_runner_reverts_without_writing(self):
    layout = self._make_layout()
    params = mock.MagicMock()
    with mock.patch.object(models.ui_state, "params", params), \
         mock.patch.object(models.ui_state, "active_runner_tinygrad", False), \
         mock.patch.object(models.ui_state, "active_runner_stock", False), \
         mock.patch.object(models, "ConfirmDialog") as dialog_cls, \
         mock.patch.object(models.gui_app, "push_widget") as push_widget:
      layout._on_blendful_toggled(True)
    layout.blendful_toggle.action_item.set_state.assert_called_once_with(False)
    params.put_bool.assert_not_called()
    dialog_cls.assert_not_called()
    push_widget.assert_not_called()
