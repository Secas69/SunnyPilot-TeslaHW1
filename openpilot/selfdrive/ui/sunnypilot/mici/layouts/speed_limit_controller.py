"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Compact UI panel for the FrogPilot speed limit controller. Same parameters as the big UI panel, only
the Test Info preview is missing: there is no room for a second sign on this screen.
"""
from collections.abc import Callable

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigMultiParamToggle, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.widgets.scroller import NavScroller

SOURCE_OPTIONS = [tr("car"), tr("map"), tr("camera"), tr("navigation")]
PRIORITY_MODE_OPTIONS = [tr("priority order"), tr("always highest"), tr("always lowest")]
FALLBACK_OPTIONS = [tr("keep last limit"), tr("set speed"), tr("experimental mode")]
OVERRIDE_OPTIONS = [tr("keep speed"), tr("reset to limit")]

OFFSET_VALUES = list(range(-20, 31))
LOOKAHEAD_VALUES = list(range(1, 21))

OFFSET_BANDS = {
  True: ("0-29 km/h", "30-49 km/h", "50-59 km/h", "60-79 km/h", "80-99 km/h", "100-119 km/h", "120-140 km/h"),
  False: ("0-24 mph", "25-34 mph", "35-44 mph", "45-54 mph", "55-64 mph", "65-74 mph", "75-99 mph"),
}


class ParamCycleButton(BigButton):
  """Steps through a list of int values and stores the current one in a parameter.

  The compact widget set has no number picker, and BigMultiParamToggle stores the option index rather
  than the value, which does not match parameters like the per-band offsets."""

  def __init__(self, text: str, param: str, values: list[int], label: Callable[[int], str], description: str = ""):
    self.param = param
    self.values = values
    self.label = label
    self._params = Params()

    super().__init__(text, "", description=description)
    self._refresh()
    self.set_click_callback(self._cycle)

  def _current(self) -> int:
    try:
      return int(self._params.get(self.param, return_default=True))
    except (TypeError, ValueError):
      return self.values[0]

  def _refresh(self) -> None:
    self.set_value(self.label(self._current()))

  def _cycle(self) -> None:
    current = self._current()
    index = self.values.index(current) if current in self.values else -1
    self._params.put(self.param, self.values[(index + 1) % len(self.values)], block=True)
    self._refresh()


class SpeedLimitControllerLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._is_metric = ui_state.is_metric
    bands = OFFSET_BANDS[self._is_metric]

    self.enable_toggle = BigParamControl(
      tr("speed limit control"), "SLCEnabled",
      description=tr("FrogPilot's speed limit controller: its own sources, offsets and confirm logic. " +
                     "The Test Info preview is only available on the full screen."))

    self.priority_mode = BigMultiParamToggle(tr("source selection"), "SLCPriorityMode", PRIORITY_MODE_OPTIONS)
    self.priorities = [BigMultiParamToggle(tr("source priority ") + str(index + 1), f"SLCPriority{index + 1}", SOURCE_OPTIONS)
                       for index in range(4)]

    self.offsets = [ParamCycleButton(band, f"SLCOffset{index + 1}", OFFSET_VALUES, self._offset_label)
                    for index, band in enumerate(bands)]

    self.fallback = BigMultiParamToggle(tr("fallback speed"), "SLCFallback", FALLBACK_OPTIONS)
    self.confirm_lower = BigParamControl(tr("confirm lower limits"), "SLCConfirmLower")
    self.confirm_higher = BigParamControl(tr("confirm higher limits"), "SLCConfirmHigher")

    self.lookahead_higher = ParamCycleButton(tr("higher limit lookahead"), "SLCLookaheadHigher", LOOKAHEAD_VALUES,
                                             lambda value: f"{value} s")
    self.lookahead_lower = ParamCycleButton(tr("lower limit lookahead"), "SLCLookaheadLower", LOOKAHEAD_VALUES,
                                            lambda value: f"{value} s")

    self.match_on_engage = BigParamControl(tr("match speed limit on engage"), "SLCMatchOnEngage")
    self.override = BigMultiParamToggle(tr("override speed"), "SLCOverride", OVERRIDE_OPTIONS)

    self._scroller.add_widgets([
      self.enable_toggle,
      self.priority_mode,
      *self.priorities,
      *self.offsets,
      self.fallback,
      self.confirm_lower,
      self.confirm_higher,
      self.lookahead_higher,
      self.lookahead_lower,
      self.match_on_engage,
      self.override,
    ])

  @staticmethod
  def _offset_label(value: int) -> str:
    return f"{value} {tr('km/h') if ui_state.is_metric else tr('mph')}"

  def _update_state(self):
    super()._update_state()

    # the panel is built once at UI start, so follow the metric toggle instead of freezing its labels
    if ui_state.is_metric != self._is_metric:
      self._is_metric = ui_state.is_metric
      for button, band in zip(self.offsets, OFFSET_BANDS[self._is_metric], strict=True):
        button.set_text(band)
        button.set_value(self._offset_label(button._current()))
