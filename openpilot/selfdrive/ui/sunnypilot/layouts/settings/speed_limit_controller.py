"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from collections.abc import Callable
from enum import IntEnum

import pyray as rl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.sunnypilot.widgets.input_dialog import InputDialogSP
from openpilot.system.ui.sunnypilot.widgets.list_view import (LineSeparatorSP, multiple_button_item_sp, option_item_sp,
                                                              simple_button_item_sp, toggle_item_sp)
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.network import NavButton
from openpilot.system.ui.widgets.scroller_tici import Scroller

# The indices of this list are what SLCPriority1..4 store; the controller maps them onto cereal sources.
SLC_PRIORITY_SOURCES = [tr("Car"), tr("Map"), tr("Camera"), tr("Navigation")]
SLC_PRIORITY_MODE_BUTTONS = [tr("Priority Order"), tr("Always Highest"), tr("Always Lowest")]
SLC_FALLBACK_BUTTONS = [tr("Keep Last Limit"), tr("Set Speed"), tr("Experimental Mode")]
SLC_OVERRIDE_BUTTONS = [tr("Keep Speed"), tr("Reset To Limit")]

SLC_PRIORITY_MODE_DESCRIPTIONS = [
  tr("Priority Order: Use the first source from the list below that reports a limit."),
  tr("Always Highest: Use the highest limit any source reports."),
  tr("Always Lowest: Use the lowest limit any source reports."),
]
SLC_FALLBACK_DESCRIPTIONS = [
  tr("Keep Last Limit: Stay on the last known limit, even one from an earlier drive."),
  tr("Set Speed: Drive your own set speed where no limit is known."),
  tr("Experimental Mode: Let openpilot pick the speed where no limit is known."),
]
SLC_OVERRIDE_DESCRIPTIONS = [
  tr("Keep Speed: After pressing the gas past the limit, stay at that speed until you disengage or the limit rises."),
  tr("Reset To Limit: Drop back to the limit plus offset once you release the gas."),
]

OFFSET_BANDS = {
  True: ("0 - 29", "30 - 49", "50 - 59", "60 - 79", "80 - 99", "100 - 119", "120 - 140"),  # km/h
  False: ("0 - 24", "25 - 34", "35 - 44", "45 - 54", "55 - 64", "65 - 74", "75 - 99"),  # mph
}


class PanelType(IntEnum):
  MAIN = 0
  OFFSETS = 1
  PRIORITY = 2


def _unit() -> str:
  return tr("km/h") if ui_state.is_metric else tr("mph")


def _int_param(key: str) -> int:
  """Read an INT parameter defensively; a missing/foreign value must not crash the panel."""
  try:
    return int(ui_state.params.get(key, return_default=True))
  except (TypeError, ValueError):
    return 0


class SpeedLimitControllerOffsetsLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()

    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)

    items = []
    for i in range(1, 8):
      items.append(option_item_sp(
        title=lambda idx=i: f"{OFFSET_BANDS[ui_state.is_metric][idx - 1]} {_unit()}",
        param=f"SLCOffset{i}",
        min_value=-20,
        max_value=30,
        description="",
        label_callback=lambda value: f"{value} {_unit()}",
      ))

    self._scroller = Scroller(items, line_separator=True, spacing=0)

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()

    content_rect = rl.Rectangle(rect.x, rect.y + self._back_button.rect.height + 40, rect.width,
                                rect.height - self._back_button.rect.height - 40)
    self._scroller.render(content_rect)

  def show_event(self):
    self._scroller.show_event()


class SpeedLimitControllerPriorityLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()

    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)

    self._priority_mode = multiple_button_item_sp(
      title=lambda: tr("Source Selection"),
      description=self._get_priority_mode_description,
      buttons=SLC_PRIORITY_MODE_BUTTONS,
      param="SLCPriorityMode",
      button_width=330,
    )

    self._priorities = []
    for i in range(1, 5):
      self._priorities.append(multiple_button_item_sp(
        title=lambda idx=i: tr("Source Priority {}").format(idx),
        description="",
        buttons=SLC_PRIORITY_SOURCES,
        param=f"SLCPriority{i}",
        button_width=220,
      ))

    items = [self._priority_mode, LineSeparatorSP(40), *self._priorities]
    self._scroller = Scroller(items, line_separator=True, spacing=0)

  @staticmethod
  def _get_priority_mode_description() -> str:
    mode = _int_param("SLCPriorityMode")
    if 0 <= mode < len(SLC_PRIORITY_MODE_DESCRIPTIONS):
      return SLC_PRIORITY_MODE_DESCRIPTIONS[mode]
    return ""

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()

    content_rect = rl.Rectangle(rect.x, rect.y + self._back_button.rect.height + 40, rect.width,
                                rect.height - self._back_button.rect.height - 40)
    self._scroller.render(content_rect)

  def show_event(self):
    self._scroller.show_event()
    self._priority_mode.show_description(True)


class SpeedLimitControllerLayout(Widget):
  """
  Settings panel for the FrogPilot speed limit controller logic.

  Ported from FrogPilot (https://github.com/FrogAi/FrogPilot#-speed-limit-controller-slc), MIT licensed.
  The whole panel only exists while SLCEnabled is on; every value set here is a persistent parameter and
  therefore survives turning the master switch off and on again.
  """

  def __init__(self):
    super().__init__()

    self._current_panel = PanelType.MAIN

    self._offsets_layout = SpeedLimitControllerOffsetsLayout(lambda: self._set_current_panel(PanelType.MAIN))
    self._priority_layout = SpeedLimitControllerPriorityLayout(lambda: self._set_current_panel(PanelType.MAIN))

    self._scroller = Scroller(self._initialize_items(), line_separator=True, spacing=0)

  def _initialize_items(self):
    self._master_toggle = toggle_item_sp(
      title=lambda: tr("Enable FrogPilot Speed Limit Controller Logic"),
      description=lambda: tr("Separate speed limit controller with its own sources, offsets and confirm logic."),
      param="SLCEnabled",
    )

    self._test_info_toggle = toggle_item_sp(
      title=lambda: tr("Test Info"),
      description=lambda: tr("Shows what the controller would set as a second speed limit sign, without changing speed."),
      param="SLCTestInfo",
    )

    self._offsets_button = simple_button_item_sp(
      button_text=lambda: tr("Speed Limit Offsets"),
      button_width=720,
      callback=lambda: self._set_current_panel(PanelType.OFFSETS),
    )

    self._priority_button = simple_button_item_sp(
      button_text=lambda: tr("Source Priority"),
      button_width=720,
      callback=lambda: self._set_current_panel(PanelType.PRIORITY),
    )

    self._mapbox_toggle = toggle_item_sp(
      title=lambda: tr("Use Mapbox as Fallback"),
      description=lambda: tr("Looks the limit up online when no source knows one, with your own Mapbox key. "
                            + "Each lookup sends a short trace of your recent positions to Mapbox."),
      param="SLCUseMapbox",
    )

    self._mapbox_key_button = simple_button_item_sp(
      button_text=lambda: tr("Mapbox Public Key"),
      button_width=720,
      callback=self._edit_mapbox_key,
      enabled=lambda: ui_state.params.get_bool("SLCUseMapbox"),
    )

    self._fallback = multiple_button_item_sp(
      title=lambda: tr("Fallback Speed"),
      description=self._get_fallback_description,
      buttons=SLC_FALLBACK_BUTTONS,
      param="SLCFallback",
      button_width=300,
    )

    self._confirm_lower = toggle_item_sp(
      title=lambda: tr("Confirm Lower Limits"),
      description=lambda: tr("Ask before switching to a lower speed limit. Gas accepts, brake denies."),
      param="SLCConfirmLower",
    )

    self._confirm_higher = toggle_item_sp(
      title=lambda: tr("Confirm Higher Limits"),
      description=lambda: tr("Ask before switching to a higher speed limit. Gas accepts, brake denies."),
      param="SLCConfirmHigher",
    )

    self._lookahead_higher = option_item_sp(
      title=lambda: tr("Higher Limit Lookahead"),
      param="SLCLookaheadHigher",
      min_value=1,
      max_value=20,
      description=lambda: tr("Start speeding up this many seconds before a higher limit. Map data only."),
      label_callback=lambda value: f"{value} s",
    )

    self._lookahead_lower = option_item_sp(
      title=lambda: tr("Lower Limit Lookahead"),
      param="SLCLookaheadLower",
      min_value=1,
      max_value=20,
      description=lambda: tr("Start slowing down this many seconds before a lower limit. Map data only."),
      label_callback=lambda value: f"{value} s",
    )

    self._match_on_engage = toggle_item_sp(
      title=lambda: tr("Match Speed Limit on Engage"),
      description=lambda: tr("Start at the speed limit plus offset when engaging without resuming an earlier set speed."),
      param="SLCMatchOnEngage",
    )

    self._override = multiple_button_item_sp(
      title=lambda: tr("Override Speed"),
      description=self._get_override_description,
      buttons=SLC_OVERRIDE_BUTTONS,
      param="SLCOverride",
      button_width=330,
    )

    return [
      self._master_toggle,
      self._test_info_toggle,
      LineSeparatorSP(40),
      self._offsets_button,
      self._priority_button,
      LineSeparatorSP(40),
      self._mapbox_toggle,
      self._mapbox_key_button,
      LineSeparatorSP(40),
      self._fallback,
      self._confirm_lower,
      self._confirm_higher,
      LineSeparatorSP(40),
      self._lookahead_higher,
      self._lookahead_lower,
      self._match_on_engage,
      self._override,
    ]

  @staticmethod
  def _get_fallback_description() -> str:
    fallback = _int_param("SLCFallback")
    if 0 <= fallback < len(SLC_FALLBACK_DESCRIPTIONS):
      return SLC_FALLBACK_DESCRIPTIONS[fallback]
    return ""

  @staticmethod
  def _get_override_description() -> str:
    override = _int_param("SLCOverride")
    if 0 <= override < len(SLC_OVERRIDE_DESCRIPTIONS):
      return SLC_OVERRIDE_DESCRIPTIONS[override]
    return ""

  @staticmethod
  def _edit_mapbox_key():
    current = ui_state.params.get("MapboxPublicKey") or ""
    InputDialogSP(tr("Mapbox Public Key"), tr("Public token from account.mapbox.com"),
                  current_text=current, param="MapboxPublicKey").show()

  def _set_current_panel(self, panel: PanelType):
    self._current_panel = panel
    if panel == PanelType.OFFSETS:
      self._offsets_layout.show_event()
    elif panel == PanelType.PRIORITY:
      self._priority_layout.show_event()

  def _render(self, rect: rl.Rectangle):
    if self._current_panel == PanelType.OFFSETS:
      self._offsets_layout.render(rect)
      return
    if self._current_panel == PanelType.PRIORITY:
      self._priority_layout.render(rect)
      return

    self._scroller.render(rect)

  def show_event(self):
    self._current_panel = PanelType.MAIN
    self._scroller.show_event()
    # the master switch also lives on the cruise page, so re-read it whenever this panel opens
    self._master_toggle.action_item.set_state(ui_state.params.get_bool("SLCEnabled"))
    self._test_info_toggle.action_item.set_state(ui_state.params.get_bool("SLCTestInfo"))
    for item in (self._master_toggle, self._test_info_toggle, self._fallback, self._override, self._mapbox_toggle):
      item.show_description(True)

  def hide_event(self):
    self._current_panel = PanelType.MAIN
    self._scroller.hide_event()
