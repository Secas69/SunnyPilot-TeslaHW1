"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.cereal import custom
from openpilot.sunnypilot import IntEnumBase

SpeedLimitSource = custom.LongitudinalPlanSP.SpeedLimit.Source

# The source picker in the settings panel stores these indices in SLCPriority1..4.
PRIORITY_SOURCES = (SpeedLimitSource.car, SpeedLimitSource.map, SpeedLimitSource.camera, SpeedLimitSource.navigation)


class PriorityMode(IntEnumBase):
  order = 0
  highest = 1
  lowest = 2


class Fallback(IntEnumBase):
  keep_last = 0
  set_speed = 1
  # falls back to openpilot's own speed choice; autospeed is always on since openpilot 1.0
  experimental = 2


class Override(IntEnumBase):
  keep_speed = 0
  reset_to_limit = 1


# Upper bounds of the offset bands in the displayed unit, like FrogPilot's OFFSET_MAP_METRIC/IMPERIAL.
OFFSET_BANDS = {
  True: (30, 50, 60, 80, 100, 120, 141),  # km/h
  False: (25, 35, 45, 55, 65, 75, 100),  # mph
}

# Below this displayed limit every change asks for confirmation, above it only the configured direction does.
CONFIRM_SPEED_THRESHOLD = {True: 80, False: 50}  # km/h, mph
CONFIRM_TIMEOUT = 30.  # s
CONFIRM_DELTA = 1.0  # m/s, changes smaller than this are applied without asking

MIN_LIMIT = 1.0  # m/s, anything below counts as "no limit"
MAP_MAX_AGE = 10.  # s, map data older than this is ignored
NAV_MAX_AGE = 10.  # s, navigation limits older than this are ignored
CAMERA_MAX_AGE = 10.  # s, older camera readings are ignored
LOOKAHEAD_MIN_SPEED = 1.0  # m/s, lookahead needs a speed to convert seconds into distance
