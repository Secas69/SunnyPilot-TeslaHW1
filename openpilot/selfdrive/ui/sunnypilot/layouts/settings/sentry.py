"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import os

import raylib_nb as rl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.multilang import tr
from openpilot.system.ui.sunnypilot.widgets.list_view import (LineSeparatorSP, option_item_sp,
                                                              simple_button_item_sp, toggle_item_sp)
from openpilot.system.ui.widgets import Widget
from openpilot.system.ui.widgets.scroller_tici import Scroller

MB_PER_MIN_WITHOUT_CABIN = 158
MB_PER_MIN_WITH_CABIN = 231
DEFAULT_KEEP_MINUTES = 10
KEEP_MINUTES_MIN = 5
KEEP_MINUTES_MAX = 60

STATE_TEXT = {
  "armed": lambda: tr("Armed"),
  "disabled": lambda: tr("Off"),
  "disabled_onroad": lambda: tr("Not armed (onroad)"),
  "disabled_ignition": lambda: tr("Not armed (ignition)"),
  "low_voltage": lambda: tr("Low voltage"),
  "unavailable": lambda: tr("Waiting"),
  "sensor_unavailable": lambda: tr("Waiting for motion sensor"),
}


def _int_param(key: str, default: int = 0) -> int:
  """Read an INT parameter defensively; a missing/foreign value must not crash the panel."""
  try:
    return int(ui_state.params.get(key, return_default=True))
  except (TypeError, ValueError):
    return default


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


def _cabin_enabled() -> bool:
  try:
    return bool(ui_state.params.get_bool("SentryRecordCabin"))
  except Exception:
    return False


def _free_bytes(path: str = "/data") -> int | None:
  try:
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize
  except (OSError, AttributeError):
    return None


def _keep_gb(value: int) -> float:
  rate_mb = MB_PER_MIN_WITH_CABIN if _cabin_enabled() else MB_PER_MIN_WITHOUT_CABIN
  return value * rate_mb * 1e6 / 1e9


def _keep_base_text() -> str:
  return tr("Older parked segments are deleted automatically; the same space rule as for normal drives still applies.")


def _keep_description() -> str:
  base = _keep_base_text()
  value = _int_param("SentryKeepMinutes", DEFAULT_KEEP_MINUTES)
  est = _keep_gb(value)
  free_bytes = _free_bytes()
  if free_bytes is not None and est * 1e9 > free_bytes:
    free = free_bytes / 1e9
    return base + " " + (tr("Estimated {:.1f} GB exceeds the {:.1f} GB free on /data. ") +
                          tr("The device may delete older drives or parked segments to make room.")).format(est, free)
  return base


def _keep_label(value: int) -> str:
  return f"{value} min ≈ {_keep_gb(value):.1f} GB"


def _status_text() -> str:
  state = _param_dict("SentryState")
  if not state:
    return tr("No status yet")

  state_name = state.get("state")
  if isinstance(state_name, str) and state_name:
    if state_name == "arming":
      remaining_raw = state.get("remaining", 0)
      try:
        remaining = int(remaining_raw) if remaining_raw is not None else 0
      except (TypeError, ValueError):
        remaining = 0
      text = tr("Arming · {}s").format(max(0, remaining))
    elif state_name in STATE_TEXT:
      text = STATE_TEXT[state_name]()
    else:
      text = state_name
  else:
    text = tr("No status yet")

  route = state.get("route")
  if isinstance(route, str) and route:
    text += tr(" · Route {}").format(route)

  events = state.get("events")
  if isinstance(events, int) and not isinstance(events, bool):
    text += tr(" · {} events").format(events)

  pending = state.get("pending_upload")
  if isinstance(pending, int) and not isinstance(pending, bool):
    text += tr(" · {} uploads pending").format(pending)

  return text


def _status_hint() -> str:
  return tr("Live state of the parked sentry recorder.")


class SentryLayout(Widget):
  """Settings panel for the parked sentry mode."""

  def __init__(self):
    super().__init__()
    self._scroller = Scroller(self._initialize_items(), line_separator=True, spacing=0)

  def _initialize_items(self):
    self._master_toggle = toggle_item_sp(
      title=tr("Sentry Mode"),
      description=tr("Records continuously while parked; only segments around events are uploaded. ")
                  + tr("Device still shuts down at 11.8 V and after MaxTimeOffroad."),
      param="SentryEnabled",
    )

    self._status_item = simple_button_item_sp(
      button_text=_status_text,
      button_width=1000,
      enabled=False,
    )
    self._status_item.set_description(_status_hint)

    self._sensitivity = option_item_sp(
      title=tr("Sensitivity"),
      param="SentrySensitivity",
      min_value=5,
      max_value=1000,
      description=tr("Acceleration change per 10 Hz sample that counts as motion. Lower is more sensitive."),
      value_change_step=5,
      label_callback=lambda v: f"{v / 1000:.3f} m/s²",
      label_width=300,
      inline=True,
    )

    self._warning = option_item_sp(
      title=tr("Warning after"),
      param="SentryWarningTenths",
      min_value=1,
      max_value=100,
      description=tr("Number of motion samples within the window before a warning is recorded."),
      value_change_step=1,
      label_callback=lambda v: f"{v / 10:.1f} s",
      label_width=300,
      inline=True,
    )

    self._record_cabin = toggle_item_sp(
      title=tr("Record cabin while parked"),
      description=tr("Sentry camera records the cabin while parked, independent of the normal driver-camera setting. "
                     + "Change applies at the next Sentry start while parked."),
      param="SentryRecordCabin",
    )

    self._record_audio = toggle_item_sp(
      title=tr("Record audio while parked"),
      description=tr("Sentry audio records the microphone while parked, independent of the normal audio setting. "
                     + "Change applies at the next Sentry start while parked."),
      param="SentryRecordAudio",
    )

    self._keep_minutes = option_item_sp(
      title=tr("Keep parked video"),
      param="SentryKeepMinutes",
      min_value=KEEP_MINUTES_MIN,
      max_value=KEEP_MINUTES_MAX,
      description=_keep_description,
      value_change_step=1,
      label_callback=_keep_label,
      label_width=360,
      inline=True,
    )

    self._upload = toggle_item_sp(
      title=tr("Upload sentry events"),
      description=tr("Uploads only the segments around warning/alarm events to your cloud account, while parked. "
                     + "Needs Wi-Fi unless metered uploads are off."),
      param="SentryUpload",
    )

    self._upload_daily_gb = option_item_sp(
      title=tr("Sentry upload daily budget"),
      param="SentryUploadDailyGB",
      min_value=0,
      max_value=999,
      description=tr("0 = no daily limit. Uploads pause until the next day once the budget is used up."),
      value_change_step=1,
      label_callback=lambda v: tr("Off") if v <= 0 else f"{v} GB",
      label_width=300,
      inline=True,
    )

    self._description_items = (
      self._master_toggle,
      self._status_item,
      self._sensitivity,
      self._warning,
      self._record_cabin,
      self._record_audio,
      self._keep_minutes,
      self._upload,
      self._upload_daily_gb,
    )

    return [
      self._master_toggle,
      LineSeparatorSP(40),
      self._status_item,
      LineSeparatorSP(40),
      self._sensitivity,
      self._warning,
      self._record_cabin,
      self._record_audio,
      self._keep_minutes,
      LineSeparatorSP(40),
      self._upload,
      self._upload_daily_gb,
    ]

  def _render(self, rect: rl.Rectangle):
    self._scroller.render(rect)

  def show_event(self):
    self._scroller.show_event()
    self._master_toggle.action_item.set_state(ui_state.params.get_bool("SentryEnabled"))
    for item in self._description_items:
      item.show_description(True)

  def hide_event(self):
    self._scroller.hide_event()
