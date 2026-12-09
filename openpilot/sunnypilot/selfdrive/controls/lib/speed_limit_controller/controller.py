"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

FrogPilot's speed limit controller logic (https://github.com/FrogAi/FrogPilot, MIT licensed), ported
onto the sources this fork has: the car's own dashboard limit, the map data from mapd, the camera
sign reader and the navigation route. It resolves one limit, adds a per-band offset and decides
whether it may change the set speed right now - the planner only takes its target when it may.
"""
import time

from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.mapbox import MapboxSpeedLimit
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.common import (
  CAMERA_MAX_AGE, CONFIRM_DELTA, CONFIRM_SPEED_THRESHOLD, CONFIRM_TIMEOUT, LOOKAHEAD_MIN_SPEED, MAP_MAX_AGE, MIN_LIMIT,
  NAV_MAX_AGE, OFFSET_BANDS, PRIORITY_SOURCES, Fallback, Override, PriorityMode, SpeedLimitSource,
)

PARAM_RELOAD_INTERVAL = 1.0  # s
NUM_OFFSET_BANDS = len(OFFSET_BANDS[True])
OVERRIDE_MARGIN = 0.5  # m/s, how far past the target the driver has to be before it counts as an override


def _enum(value, enum_cls, default):
  """Parse an int parameter into one of this module's IntEnums, falling back to a sane default."""
  try:
    return enum_cls(int(value))
  except (TypeError, ValueError):
    return enum_cls(default)


def _int_param(params: Params, key: str, default: int = 0) -> int:
  try:
    return int(params.get(key, return_default=True))
  except (TypeError, ValueError):
    return default


def _float_param(params: Params, key: str, default: float = 0.0) -> float:
  try:
    return float(params.get(key, return_default=True))
  except (TypeError, ValueError):
    return default


def _message(sm, service: str):
  """Messages can be missing (e.g. the longitudinal maneuver harness passes a plain dict)."""
  try:
    return sm[service]
  except (KeyError, IndexError):
    return None


def _fresh(sm, service: str, max_age: float | None = None, check_alive: bool = True) -> bool:
  if check_alive:
    alive = getattr(sm, "alive", None)
    if alive is not None and not alive.get(service, False):
      return False
  if max_age is not None:
    recv_time = getattr(sm, "recv_time", None)
    if recv_time is not None and time.monotonic() - recv_time.get(service, 0.0) > max_age:
      return False
  return True


def _priority_source(value, default):
  """Parse an int parameter into the source the settings panel's picker stores.

  The picker stores an index into PRIORITY_SOURCES, which is not the cereal enum's own order."""
  try:
    index = int(value)
  except (TypeError, ValueError):
    return default
  return PRIORITY_SOURCES[index] if 0 <= index < len(PRIORITY_SOURCES) else default


class SpeedLimitController:
  def __init__(self, params: Params | None = None):
    self.params = params or Params()

    self.enabled = False
    self.test_info = False
    self.is_metric = False

    self.active = False
    self.pending = False
    self.limit = 0.0
    self.target = 0.0
    self.would_target = 0.0
    self.source = SpeedLimitSource.none
    self.limits: dict[int, float] = {}

    self.priority_mode = PriorityMode.order
    self.priorities = list(PRIORITY_SOURCES)
    self.offsets = [0] * NUM_OFFSET_BANDS
    self.confirm_lower = False
    self.confirm_higher = False
    self.fallback = Fallback.keep_last
    self.lookahead_higher = 8.0
    self.lookahead_lower = 5.0
    self.match_on_engage = False
    self.override = Override.keep_speed

    self.previous_limit = 0.0
    self.overridden_speed = 0.0
    self.denied_target = 0.0

    self.mapbox = MapboxSpeedLimit(save_budget=self._save_mapbox_budget)
    self.mapbox_limit = 0.0

    self._pending_target = 0.0
    self._pending_source = SpeedLimitSource.none
    self._pending_since = 0.0
    self._engaged_prev = False
    self._experimental_requested = False
    self._param_time = -1e9

    self._load_params()

  # ------------------------------------------------------------------ state

  @property
  def actuating(self) -> bool:
    """True when this controller is the one that may change the set speed (Test Info only shows)."""
    return self.enabled and not self.test_info

  def reset(self) -> None:
    self.active = False
    self.pending = False
    self.limit = 0.0
    self.target = 0.0
    self.would_target = 0.0
    self.source = SpeedLimitSource.none
    self.limits = {}
    self.overridden_speed = 0.0
    self.denied_target = 0.0
    self._pending_target = 0.0
    self._pending_source = SpeedLimitSource.none
    self._pending_since = 0.0
    self._experimental_requested = False

  # ------------------------------------------------------------------ parameters

  def _load_params(self) -> None:
    now = time.monotonic()
    if now - self._param_time < PARAM_RELOAD_INTERVAL:
      return
    self._param_time = now

    self.enabled = self.params.get_bool("SLCEnabled")
    self.test_info = self.params.get_bool("SLCTestInfo") if self.enabled else False
    self.is_metric = self.params.get_bool("IsMetric")

    self.priority_mode = _enum(self.params.get("SLCPriorityMode", return_default=True), PriorityMode, PriorityMode.order)
    priorities = []
    for index in range(1, 5):
      raw = self.params.get(f"SLCPriority{index}", return_default=True)
      priorities.append(_priority_source(raw, PRIORITY_SOURCES[index - 1]))
    self.priorities = priorities

    self.offsets = [_int_param(self.params, f"SLCOffset{index}") for index in range(1, NUM_OFFSET_BANDS + 1)]
    self.confirm_lower = self.params.get_bool("SLCConfirmLower")
    self.confirm_higher = self.params.get_bool("SLCConfirmHigher")
    self.fallback = _enum(self.params.get("SLCFallback", return_default=True), Fallback, Fallback.keep_last)
    self.lookahead_higher = _float_param(self.params, "SLCLookaheadHigher", 8.0)
    self.lookahead_lower = _float_param(self.params, "SLCLookaheadLower", 5.0)
    self.match_on_engage = self.params.get_bool("SLCMatchOnEngage")
    self.override = _enum(self.params.get("SLCOverride", return_default=True), Override, Override.keep_speed)
    self.previous_limit = _float_param(self.params, "SLCPreviousLimit", 0.0)
    self.mapbox.configure(self.params.get_bool("SLCUseMapbox"), self.params.get("MapboxPublicKey"),
                          self.params.get("MapboxRequests"))

  # ------------------------------------------------------------------ sources

  def _save_mapbox_budget(self, requests: dict) -> None:
    # a JSON parameter takes the dict directly; json.dumps() would fail the param type check
    self.params.put("MapboxRequests", requests)

  @staticmethod
  def _gps_position(sm):
    for service in ("gpsLocation", "gpsLocationExternal"):
      gps = _message(sm, service)
      if gps is not None and getattr(gps, "hasFix", False):
        return float(gps.latitude), float(gps.longitude)
    return None

  def offset(self, limit: float) -> float:
    """Offset for this limit's band, in m/s. The stored values are km/h or mph, matching the display."""
    displayed = limit * (CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH)
    bands = OFFSET_BANDS[self.is_metric]
    index = next((i for i, upper in enumerate(bands) if 0 < displayed < upper), None)
    if index is None:
      return 0.0
    return self.offsets[index] * (CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS)

  def _camera_limit(self, sm) -> float:
    # age only: the model publishes irregularly by design, so its liveness flag flaps
    message = _message(sm, "speedLimitReading")
    if message is None or not _fresh(sm, "speedLimitReading", CAMERA_MAX_AGE, check_alive=False):
      return 0.0
    return max(float(message.speedLimit), 0.0)

  def _map_limit(self, sm, v_ego: float) -> float:
    map_data = _message(sm, "liveMapDataSP")
    if map_data is None or not _fresh(sm, "liveMapDataSP", MAP_MAX_AGE):
      return 0.0
    limit = float(map_data.speedLimit) if map_data.speedLimitValid else 0.0

    if map_data.speedLimitAheadValid and float(map_data.speedLimitAhead) >= MIN_LIMIT:
      ahead = float(map_data.speedLimitAhead)
      reference = limit if limit >= MIN_LIMIT else self.target
      lookahead = self.lookahead_higher if ahead > reference else self.lookahead_lower
      distance = float(map_data.speedLimitAheadDistance)
      if 0.0 <= distance < lookahead * max(v_ego, LOOKAHEAD_MIN_SPEED):
        limit = ahead

    return limit if limit >= MIN_LIMIT else 0.0

  def _collect_limits(self, sm, v_ego: float) -> dict[int, float]:
    limits: dict[int, float] = {}

    car_state_sp = _message(sm, "carStateSP")
    if car_state_sp is not None and float(car_state_sp.speedLimit) >= MIN_LIMIT:
      limits[SpeedLimitSource.car] = float(car_state_sp.speedLimit)

    map_limit = self._map_limit(sm, v_ego)
    if map_limit >= MIN_LIMIT:
      limits[SpeedLimitSource.map] = map_limit

    camera_limit = self._camera_limit(sm)
    if camera_limit >= MIN_LIMIT:
      limits[SpeedLimitSource.camera] = camera_limit

    nav_instruction = _message(sm, "navInstruction")
    if nav_instruction is not None and _fresh(sm, "navInstruction", NAV_MAX_AGE):
      nav_limit = float(nav_instruction.speedLimit)
      if nav_limit >= MIN_LIMIT:
        limits[SpeedLimitSource.navigation] = nav_limit

    return limits

  def _select(self, limits: dict[int, float]) -> tuple[int, float]:
    if not limits:
      return SpeedLimitSource.none, 0.0
    if self.priority_mode == PriorityMode.highest:
      source = max(limits, key=lambda s: limits[s])
    elif self.priority_mode == PriorityMode.lowest:
      source = min(limits, key=lambda s: limits[s])
    else:
      source = next((source for source in self.priorities if source in limits), SpeedLimitSource.none)
      if source == SpeedLimitSource.none:
        source = next(iter(limits))
    return source, limits[source]

  def _fallback(self, long_enabled: bool) -> tuple[int, float]:
    if self.fallback == Fallback.keep_last and self.previous_limit >= MIN_LIMIT:
      return self.source, self.previous_limit
    if self.fallback == Fallback.experimental and self.actuating and long_enabled and not self._experimental_requested:
      # FrogPilot hands the unknown-limit case to experimental mode
      self._experimental_requested = True
      cloudlog.info("speed limit controller: no limit known, requesting experimental mode")
      self.params.put_bool("ExperimentalMode", True)
    return SpeedLimitSource.none, 0.0

  # ------------------------------------------------------------------ confirmation

  def _needs_confirmation(self, desired_target: float) -> bool:
    displayed = self.target * (CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH)
    if displayed < CONFIRM_SPEED_THRESHOLD[self.is_metric]:
      return True  # always ask in the low speed range
    return self.confirm_lower if desired_target < self.target else self.confirm_higher

  def _update_target(self, desired_target: float, source: int, sm, long_enabled: bool, engaged_rising: bool) -> None:
    if self.target < MIN_LIMIT or (engaged_rising and self.match_on_engage):
      self._accept(desired_target, source)
      return

    if abs(desired_target - self.target) < CONFIRM_DELTA:
      self.source = source
      self.pending = False
      self.denied_target = 0.0
      return

    if abs(desired_target - self.denied_target) < CONFIRM_DELTA:
      self.pending = False
      return

    if not self._needs_confirmation(desired_target):
      self._accept(desired_target, source)
      return

    if not self.pending or abs(desired_target - self._pending_target) >= CONFIRM_DELTA:
      self._pending_target = desired_target
      self._pending_source = source
      self._pending_since = time.monotonic()
      self.pending = True
      return

    car_state = _message(sm, "carState")
    gas_pressed = bool(car_state is not None and car_state.gasPressed)
    brake_pressed = bool(car_state is not None and car_state.brakePressed)
    accepted = gas_pressed and long_enabled
    denied = brake_pressed or time.monotonic() - self._pending_since >= CONFIRM_TIMEOUT
    if accepted:
      self._accept(self._pending_target, self._pending_source)
    elif denied:
      self.denied_target = self._pending_target
      self._pending_target = 0.0
      self._pending_source = SpeedLimitSource.none
      self.pending = False

  def _accept(self, target: float, source: int) -> None:
    self.target = target
    self.source = source
    self.pending = False
    self.denied_target = 0.0
    self._pending_target = 0.0
    self._pending_source = SpeedLimitSource.none
    self._pending_since = 0.0

  # ------------------------------------------------------------------ override

  def _update_override(self, sm, v_ego: float, long_enabled: bool) -> None:
    if self.override != Override.keep_speed or not long_enabled or self.target < MIN_LIMIT:
      self.overridden_speed = 0.0
      return

    car_state = _message(sm, "carState")
    gas_pressed = bool(car_state is not None and car_state.gasPressed)

    if gas_pressed and v_ego > self.target + OVERRIDE_MARGIN:
      self.overridden_speed = max(self.overridden_speed, v_ego)
    elif not self.pending and self.overridden_speed and self.target >= self.overridden_speed - OVERRIDE_MARGIN:
      # only an accepted limit clears the override - a pending one has not been agreed to yet
      self.overridden_speed = 0.0

  # ------------------------------------------------------------------ update

  def update(self, sm, v_ego: float, long_enabled: bool) -> None:
    self._load_params()

    if not self.enabled:
      self.reset()
      self._engaged_prev = long_enabled
      return

    engaged_rising = long_enabled and not self._engaged_prev
    self._engaged_prev = long_enabled

    limits = self._collect_limits(sm, v_ego)
    self.limits = limits
    source, limit = self._select(limits)
    if limit < MIN_LIMIT:
      # Mapbox only fills the gap when no configured source knows a limit, and only while the
      # controller is allowed to act: Test Info must not send positions or spend the budget
      self.mapbox_limit = self.mapbox.update(self._gps_position(sm), v_ego) if self.actuating else 0.0
      if self.mapbox_limit >= MIN_LIMIT:
        source, limit = SpeedLimitSource.mapbox, self.mapbox_limit
      else:
        source, limit = self._fallback(long_enabled)
    else:
      self.mapbox_limit = 0.0

    if limit < MIN_LIMIT:
      # no source knows a limit and the fallback did not supply one: drop the target so it cannot linger
      self.limit = 0.0
      self.would_target = 0.0
      self.source = SpeedLimitSource.none
      self.target = 0.0
      self.overridden_speed = 0.0
      self.pending = False
      self.active = False
      self.denied_target = 0.0
      self._pending_target = 0.0
      self._pending_source = SpeedLimitSource.none
      self._pending_since = 0.0
      return

    self.limit = limit
    self.would_target = limit + self.offset(limit)

    if not self.actuating:
      # Test Info only reports what it would set - it must not leave state behind that applies later
      self.target = 0.0
      self.overridden_speed = 0.0
      self.pending = False
      self.source = source
      self.active = False
      return

    if abs(limit - self.previous_limit) >= 0.1:
      self.previous_limit = limit
      self.params.put("SLCPreviousLimit", float(limit))

    self._update_target(self.would_target, source, sm, long_enabled, engaged_rising)
    self._update_override(sm, v_ego, long_enabled)
    # pending only means "waiting for the driver's ok" - the accepted target keeps applying meanwhile
    self.active = long_enabled and self.target >= MIN_LIMIT

  @property
  def applied_target(self) -> float:
    """The set speed this controller wants right now, including an override the driver is holding."""
    if self.target < MIN_LIMIT:
      return 0.0
    return max(self.target, self.overridden_speed)
