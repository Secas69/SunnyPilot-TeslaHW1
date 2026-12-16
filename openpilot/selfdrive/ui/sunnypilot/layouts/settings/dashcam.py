"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
from collections.abc import Callable
from enum import IntEnum

import raylib_nb as rl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.sunnypilot.widgets.input_dialog import InputDialogSP
from openpilot.system.ui.sunnypilot.widgets.list_view import (LineSeparatorSP, multiple_button_item_sp, option_item_sp,
                                                              simple_button_item_sp, toggle_item_sp)
from openpilot.system.ui.widgets import DialogResult, Widget
from openpilot.system.ui.widgets.network import NavButton
from openpilot.system.ui.widgets.scroller_tici import Scroller
from openpilot.sunnypilot.dashcam.backend import backend_name
from openpilot.sunnypilot.dashcam.selection import parse_limit_value

DEFAULT_INCLUDE = {"logs": True, "fcamera": True, "ecamera": True, "dcamera": True, "qcamera": False}

# upper bounds for the typed limits; 0 always means "no limit"
DAILY_GB_MAX = 9999
RATE_MBPS_MAX = 999

SCOPE_TITLES = [lambda: tr("Last Route Only"), lambda: tr("Backlog"), lambda: tr("Preserve Only")]
SCOPE_DESCRIPTIONS = [
  lambda: tr("Only the most recent drive. Older drives stay on the device and are eventually deleted to free space."),
  lambda: tr("Every finished drive still stored on the device, newest first."),
  lambda: tr("Only drives you protected with Preserve."),
]


class PanelType(IntEnum):
  MAIN = 0
  SCOPE = 1
  FILES = 2
  LIMITS = 3


def _int_param(key: str) -> int:
  """Read an INT parameter defensively; a missing/foreign value must not crash the panel."""
  try:
    return int(ui_state.params.get(key, return_default=True))
  except (TypeError, ValueError):
    return 0


def _param_dict(key: str) -> dict:
  """Read a JSON parameter as a dict; a missing/malformed value becomes an empty dict."""
  try:
    value = ui_state.params.get(key, return_default=True)
  except Exception:
    return {}

  if isinstance(value, bytes):
    try:
      value = value.decode("utf-8")
    except UnicodeDecodeError:
      return {}
  if isinstance(value, str):
    try:
      value = json.loads(value)
    except (TypeError, ValueError):
      return {}
  return value if isinstance(value, dict) else {}


def _backend_name(host: str) -> str:
  return backend_name(host)


def _backend_text() -> str:
  profile = _param_dict("DashcamUploadBackend")
  state = _param_dict("DashcamUploadState")
  host = profile.get("host")
  if not isinstance(host, str) or not host:
    return tr("Backend: not detected yet")

  text = tr("Backend: {} ({})").format(_backend_name(host), host)
  if state.get("paused"):
    reason = state.get("reason")
    if isinstance(reason, str) and reason:
      text += tr(" · Paused: {}").format(reason)
    else:
      text += tr(" · Paused")
  return text


def _backend_hint() -> str:
  state = _param_dict("DashcamUploadState")
  if state.get("paused"):
    # the backend text is reported verbatim, its meaning (no Prime, maintenance, auth) is not guessed
    reason = state.get("reason")
    if isinstance(reason, str) and reason:
      return tr("The backend is not accepting uploads right now: {}").format(reason)
    return tr("The backend is not accepting uploads right now.")
  return tr("Upload backend and its current state, detected automatically from the configured API host.")


def _as_int(value) -> int:
  if isinstance(value, bool):
    return int(value)
  if isinstance(value, int):
    return max(0, value)
  try:
    return max(0, int(value))
  except (TypeError, ValueError):
    return 0


def _limit_text(param: str, unit: str) -> str:
  value = _as_int(ui_state.params.get(param, return_default=True))
  if value <= 0:
    return tr("Off")
  return f"{value} {unit}"


def _status_text() -> str:
  state = _param_dict("DashcamUploadState")
  uploaded = _as_int(state.get("uploaded"))
  pending = _as_int(state.get("pending"))
  today_gb = _as_int(state.get("today_bytes")) / 1e9
  budget_gb = _as_int(ui_state.params.get("DashcamUploadDailyGB", return_default=True))
  if budget_gb > 0:
    limit_text = tr("of {} GB").format(budget_gb)
  else:
    limit_text = tr("no daily limit")
  text = tr("{} uploaded · {} pending · {} GB today {}").format(uploaded, pending, f"{today_gb:.1f}", limit_text)

  last_error = state.get("last_error")
  if isinstance(last_error, str) and last_error:
    text += tr(" · Last error: {}").format(last_error)
  return text


def _status_hint() -> str:
  return tr("Progress for this session and today. Pending files are counted at most every 30 seconds.")


def _dcamera_description() -> str:
  if ui_state.params.get_bool("RecordFront"):
    return tr("Upload the driver camera video (dcamera.hevc) from drives recorded with the driver camera.")
  return tr("<b>Driver camera recording is disabled.</b> No dcamera files are created and nothing is uploaded for it. "
            + "Enable 'Record and Upload Driver Camera' in the toggles if you want to upload driver camera videos.")


def _qcamera_description() -> str:
  if ui_state.params.get_bool("RecordAudio"):
    return tr("Audio is not uploaded separately. It is part of qcamera.ts and is uploaded together with it.")
  return tr("Audio is disabled and qcamera.ts is uploaded without sound. "
            + "If you do not want camera clips at all, disable 'Quantized Camera'.")


class IncludeActions:
  """Read/merge/write helper for the DashcamUploadInclude JSON parameter."""

  def __init__(self):
    self._params = ui_state.params

  def read(self) -> dict[str, bool]:
    raw = self._read_raw()
    include = dict(DEFAULT_INCLUDE)
    if isinstance(raw, dict):
      for key, default in DEFAULT_INCLUDE.items():
        value = raw.get(key, default)
        include[key] = value if isinstance(value, bool) else default
    return include

  def set(self, key: str, value: bool) -> None:
    if key not in DEFAULT_INCLUDE:
      return
    # never store dcamera while the driver camera is not being recorded
    if key == "dcamera" and value and not self._params.get_bool("RecordFront"):
      value = False

    include = self.read()
    include[key] = value
    # the stored selection never contains dcamera while the driver camera is off
    if not self._params.get_bool("RecordFront"):
      include["dcamera"] = False
    self._params.put("DashcamUploadInclude", include)

  def _read_raw(self):
    try:
      value = self._params.get("DashcamUploadInclude", return_default=True)
    except Exception:
      return None
    if isinstance(value, bytes):
      try:
        value = value.decode("utf-8")
      except UnicodeDecodeError:
        return None
    if isinstance(value, str):
      try:
        value = json.loads(value)
      except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


class DashcamScopeLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()

    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)

    self._scope = multiple_button_item_sp(
      title=lambda: tr("Scope"),
      description=self._scope_description,
      buttons=SCOPE_TITLES,
      param="DashcamUploadScope",
      button_width=330,
    )

    self._scroller = Scroller([self._scope], line_separator=True, spacing=0)

  @staticmethod
  def _scope_description() -> str:
    scope = _int_param("DashcamUploadScope")
    if 0 <= scope < len(SCOPE_DESCRIPTIONS):
      return SCOPE_DESCRIPTIONS[scope]()
    return ""

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()

    content_rect = rl.Rectangle(rect.x, rect.y + self._back_button.rect.height + 40, rect.width,
                                rect.height - self._back_button.rect.height - 40)
    self._scroller.render(content_rect)

  def show_event(self):
    self._scroller.show_event()
    self._scope.show_description(True)


class DashcamFilesLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()

    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)

    self._include = IncludeActions()
    self._toggles = {}
    include = self._include.read()

    specs = (
      ("logs", lambda: tr("Logs"), lambda: tr("Upload the drive log (rlog.zst or rlog.bz2)."), True),
      ("fcamera", lambda: tr("Front Camera"), lambda: tr("Upload the main road camera video (fcamera.hevc)."), True),
      ("ecamera", lambda: tr("Wide Camera"), lambda: tr("Upload the wide road camera video (ecamera.hevc)."), True),
      ("dcamera", lambda: tr("Driver Camera"), _dcamera_description, lambda: ui_state.params.get_bool("RecordFront")),
      ("qcamera", lambda: tr("Quantized Camera"), _qcamera_description, True),
    )

    items = []
    for key, title, description, enabled in specs:
      item = toggle_item_sp(
        title=title,
        description=description,
        initial_state=include[key],
        callback=lambda state, k=key: self._include.set(k, state),
        enabled=enabled,
      )
      self._toggles[key] = item
      items.append(item)

    self._scroller = Scroller(items, line_separator=True, spacing=0)

  def _sync_toggles(self) -> None:
    include = self._include.read()
    for key, item in self._toggles.items():
      # the driver camera toggle shows the effective state while recording is off
      item.action_item.set_state(include[key] and (key != "dcamera" or ui_state.params.get_bool("RecordFront")))

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()

    content_rect = rl.Rectangle(rect.x, rect.y + self._back_button.rect.height + 40, rect.width,
                                rect.height - self._back_button.rect.height - 40)
    self._scroller.render(content_rect)

  def show_event(self):
    self._scroller.show_event()
    self._sync_toggles()
    for item in self._toggles.values():
      item.show_description(True)


class DashcamLimitsLayout(Widget):
  def __init__(self, back_btn_callback: Callable):
    super().__init__()

    self._back_button = NavButton(tr("Back"))
    self._back_button.set_click_callback(back_btn_callback)

    self._daily_budget = simple_button_item_sp(
      button_text=lambda: tr("Daily Budget: {}").format(_limit_text("DashcamUploadDailyGB", "GB")),
      button_width=720,
      callback=lambda: self._edit_limit("DashcamUploadDailyGB", DAILY_GB_MAX, tr("Daily Budget"),
                                        tr("0 = no limit. Uploads pause until the next day once the budget is used up.")),
    )

    self._rate_limit = simple_button_item_sp(
      button_text=lambda: tr("Upload Rate: {}").format(_limit_text("DashcamUploadRateMBps", "MB/s")),
      button_width=720,
      callback=lambda: self._edit_limit("DashcamUploadRateMBps", RATE_MBPS_MAX, tr("Upload Rate"),
                                        tr("0 = no limit. A lower value leaves bandwidth for the normal uploader.")),
    )

    self._expiry = option_item_sp(
      title=lambda: tr("Link Expiry"),
      param="DashcamUploadExpiryDays",
      min_value=1,
      max_value=30,
      description=lambda: tr("How many days the upload links stay valid. The backend may cap this value."),
      label_callback=lambda value: "{} {}".format(value, tr("d")),
    )

    self._scroller = Scroller([self._daily_budget, self._rate_limit, self._expiry], line_separator=True, spacing=0)

  @staticmethod
  def _edit_limit(param: str, maximum: int, title: str, hint: str):
    current = _as_int(ui_state.params.get(param, return_default=True))

    def on_confirm(result: DialogResult, text: str):
      value = parse_limit_value(text, maximum)
      if value is None or result != DialogResult.CONFIRM:
        return
      ui_state.params.put(param, value)

    InputDialogSP(title, hint, current_text=str(current), callback=on_confirm, layout="numbers").show()

  def _render(self, rect: rl.Rectangle):
    self._back_button.set_position(self._rect.x, self._rect.y + 20)
    self._back_button.render()

    content_rect = rl.Rectangle(rect.x, rect.y + self._back_button.rect.height + 40, rect.width,
                                rect.height - self._back_button.rect.height - 40)
    self._scroller.render(content_rect)

  def show_event(self):
    self._scroller.show_event()
    for item in (self._daily_budget, self._rate_limit, self._expiry):
      item.show_description(True)


class DashcamLayout(Widget):
  """Settings panel for the automatic dashcam upload feature."""

  def __init__(self):
    super().__init__()

    self._current_panel = PanelType.MAIN

    self._scope_layout = DashcamScopeLayout(lambda: self._set_current_panel(PanelType.MAIN))
    self._files_layout = DashcamFilesLayout(lambda: self._set_current_panel(PanelType.MAIN))
    self._limits_layout = DashcamLimitsLayout(lambda: self._set_current_panel(PanelType.MAIN))

    self._scroller = Scroller(self._initialize_items(), line_separator=True, spacing=0)

  def _initialize_items(self):
    self._master_toggle = toggle_item_sp(
      title=lambda: tr("Dashcam Upload"),
      description=lambda: tr("Uploads the full camera and log files of each drive to your cloud account. "
                             + "Uploads while driving only happen when Onroad Uploads is also enabled. "
                             + "If Onroad Uploads is off, uploads only happen while parked."),
      param="DashcamUpload",
    )

    self._backend_item = simple_button_item_sp(
      button_text=_backend_text,
      button_width=1000,
      enabled=False,
    )
    self._backend_item.set_description(_backend_hint)

    self._scope_button = simple_button_item_sp(
      button_text=lambda: tr("Scope"),
      button_width=1000,
      callback=lambda: self._set_current_panel(PanelType.SCOPE),
    )

    self._files_button = simple_button_item_sp(
      button_text=lambda: tr("File Types"),
      button_width=1000,
      callback=lambda: self._set_current_panel(PanelType.FILES),
    )

    self._limits_button = simple_button_item_sp(
      button_text=lambda: tr("Limits"),
      button_width=1000,
      callback=lambda: self._set_current_panel(PanelType.LIMITS),
    )

    self._status_item = simple_button_item_sp(
      button_text=_status_text,
      button_width=1000,
      enabled=False,
    )
    self._status_item.set_description(_status_hint)

    return [
      self._master_toggle,
      LineSeparatorSP(40),
      self._backend_item,
      self._scope_button,
      self._files_button,
      self._limits_button,
      LineSeparatorSP(40),
      self._status_item,
    ]

  def _set_current_panel(self, panel: PanelType):
    self._current_panel = panel
    if panel == PanelType.SCOPE:
      self._scope_layout.show_event()
    elif panel == PanelType.FILES:
      self._files_layout.show_event()
    elif panel == PanelType.LIMITS:
      self._limits_layout.show_event()

  def _render(self, rect: rl.Rectangle):
    if self._current_panel == PanelType.SCOPE:
      self._scope_layout.render(rect)
      return
    if self._current_panel == PanelType.FILES:
      self._files_layout.render(rect)
      return
    if self._current_panel == PanelType.LIMITS:
      self._limits_layout.render(rect)
      return

    self._scroller.render(rect)

  def show_event(self):
    self._current_panel = PanelType.MAIN
    self._scroller.show_event()
    # the master switch also lives on the device page, so re-read it whenever this panel opens
    self._master_toggle.action_item.set_state(ui_state.params.get_bool("DashcamUpload"))
    for item in (self._master_toggle, self._backend_item, self._status_item):
      item.show_description(True)

  def hide_event(self):
    self._current_panel = PanelType.MAIN
    self._scroller.hide_event()
