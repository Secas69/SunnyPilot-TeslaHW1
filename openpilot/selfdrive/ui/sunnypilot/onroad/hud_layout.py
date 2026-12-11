"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Placement of the sunnypilot onroad overlays, kept out of the widgets so it can be checked with the
same numbers the renderers use.
"""
from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad.driver_state import BTN_SIZE

SLC_SIGN_GAP = 14  # between the driver monitoring icon and the FrogPilot Test Info sign


def driver_monitor_center(rect_x: float, rect_y: float, rect_width: float, rect_height: float,
                          rhd: bool, dev_ui_offset: float) -> tuple[float, float]:
  """Centre of the driver monitoring icon: the bottom corner on the driver's side."""
  offset = UI_BORDER_SIZE + BTN_SIZE // 2
  x = rect_x + (rect_width - offset if rhd else offset)
  y = rect_y + rect_height - offset - dev_ui_offset
  return x, y


def slc_sign_center(rect_x: float, rect_y: float, rect_width: float, rect_height: float, radius: float,
                    rhd: bool, dev_ui_offset: float) -> tuple[float, float]:
  """Centre of the Test Info sign: at the bottom, next to the driver monitoring icon.

  The icon sits in the bottom corner of the driver's side, so the sign goes to its right on left hand
  drive cars and mirrored to its left on right hand drive cars. It stays at the icon's height, which
  also keeps it clear of the bottom of the road view (the icon already accounts for the developer UI).
  """
  dm_x, dm_y = driver_monitor_center(rect_x, rect_y, rect_width, rect_height, rhd, dev_ui_offset)
  direction = -1.0 if rhd else 1.0
  return dm_x + direction * (BTN_SIZE / 2 + SLC_SIGN_GAP + radius), dm_y
