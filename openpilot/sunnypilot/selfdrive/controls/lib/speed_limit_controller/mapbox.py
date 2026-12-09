"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Mapbox gap filler for the speed limit controller.

Ported from FrogPilot (MIT). When none of the configured sources knows a speed limit, this asks
Mapbox's map matching API for the limit of the current road. It uses the user's own public token,
rate limits itself, keeps a monthly request budget (wall clock, so it survives reboots) and holds an
answer while the car stays near the position it was queried for - including a "no limit here" answer,
so derestricted roads do not burn the budget.

The request runs on a worker thread: the planner's update loop must never block on the network, so a
lookup is submitted and its result is collected on one of the following cycles.

This fork's mapd has no way ids, so the hold is distance based instead of way based.
"""
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.navd.helpers import maxspeed_to_ms

MATCH_URL = "https://api.mapbox.com/matching/v5/mapbox/driving"
REQUEST_INTERVAL = 5.0  # s, minimum time between two lookups
RETRY_DELAY = 10.0  # s, wait this long after a failed lookup
MONTHLY_REQUEST_LIMIT = 100_000  # Mapbox's free monthly allowance
HOLD_DISTANCE = 200.0  # m, re-query once the car moved this far
HOLD_TIME = 60.0  # s, and at most this long
MIN_SPEED = 1.0  # m/s, lookups only make sense while moving
MIN_TRACE_DISTANCE = 1.0  # m, the map matching API needs a two point trace
REJECTED_STATUS = (401, 403)  # the token is not accepted; asking again cannot help


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  radius = 6371000.0
  phi1, phi2 = math.radians(lat1), math.radians(lat2)
  d_phi = math.radians(lat2 - lat1)
  d_lambda = math.radians(lon2 - lon1)
  a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
  return 2 * radius * math.asin(math.sqrt(a))


def normalize_requests(raw) -> dict:
  """The budget lives in a JSON parameter, which this fork hands back as a dict already."""
  if isinstance(raw, dict):
    data = raw
  else:
    try:
      data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
      data = {}
  if not isinstance(data, dict):
    return {}
  try:
    return {"year": int(data["year"]), "month": int(data["month"]), "total_requests": int(data["total_requests"])}
  except (KeyError, TypeError, ValueError):
    return {}


class MapboxSpeedLimit:
  def __init__(self, http_get=None, save_budget=None):
    self._http_get = http_get or requests.get
    self._save_budget = save_budget or (lambda requests: None)
    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slc-mapbox")
    self._future = None
    self._future_position = None
    self._future_generation = -1
    self._generation = 0

    self.enabled = False
    self.token = ""
    self.limit = 0.0  # m/s
    self.requests = {}  # {"year": int, "month": int, "total_requests": int}
    self.blocked = False  # the token was rejected, stop asking
    self.exhausted_logged = False

    self._last_query_time = -1e9
    self._retry_time = 0.0
    self._query_position = None
    self._query_time = 0.0
    self._trace_start = None

  def configure(self, enabled: bool, token: str, requests_json) -> None:
    if (token or "") != self.token or bool(enabled) != self.enabled:
      # a lookup that is still in flight belongs to the old configuration: its answer (a rejected
      # token, a failure, a limit) must not be applied to the new one
      self._generation += 1
      self.blocked = False
      self.exhausted_logged = False
      # a cached answer and a pending retry belong to the old configuration as well
      self.limit = 0.0
      self._query_position = None
      self._trace_start = None
      self._retry_time = 0.0

    self.enabled = enabled
    self.token = token or ""
    self.requests = normalize_requests(requests_json)

  @property
  def available(self) -> bool:
    return self.enabled and bool(self.token) and not self.blocked

  def _in_hold_window(self, position, now: float) -> bool:
    if self._query_position is None:
      return False
    if now - self._query_time > HOLD_TIME:
      return False
    if position is not None and distance_m(*self._query_position, *position) > HOLD_DISTANCE:
      return False
    return True

  def _budget_available(self) -> bool:
    local = time.localtime()
    if self.requests.get("year") != local.tm_year or self.requests.get("month") != local.tm_mon:
      return True
    return self.requests.get("total_requests", 0) < MONTHLY_REQUEST_LIMIT

  def _count_request(self) -> None:
    local = time.localtime()
    if self.requests.get("year") != local.tm_year or self.requests.get("month") != local.tm_mon:
      self.requests = {"year": local.tm_year, "month": local.tm_mon, "total_requests": 0}
    self.requests["total_requests"] = self.requests.get("total_requests", 0) + 1
    self._save_budget(self.requests)

  @staticmethod
  def _parse_maxspeed(maxspeed) -> float:
    if not isinstance(maxspeed, dict) or maxspeed.get("none") or maxspeed.get("unknown"):
      return 0.0
    try:
      return float(maxspeed_to_ms(maxspeed))
    except (KeyError, TypeError, ValueError):
      return 0.0

  def _request(self, trace: str, params: dict) -> tuple[str, float | str]:
    """Runs on the worker thread; never raises, the planner loop collects the outcome."""
    try:
      response = self._http_get(f"{MATCH_URL}/{trace}.json", params=params, timeout=10)
      if response.status_code in REJECTED_STATUS:
        return "rejected", ""
      response.raise_for_status()
      payload = response.json()
      # the last leg ends at the current point, which is the limit that matters here
      maxspeed = payload["matchings"][0]["legs"][-1]["annotation"]["maxspeed"][-1]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, requests.RequestException) as e:
      return "failed", type(e).__name__
    return "ok", MapboxSpeedLimit._parse_maxspeed(maxspeed)

  def _submit(self, position: tuple[float, float], now: float) -> None:
    """Starts a lookup for a short trace, or primes the trace when it cannot be built yet."""
    start = self._trace_start
    if start is None:
      self._trace_start = position
      return

    distance = distance_m(*start, *position)
    if distance < MIN_TRACE_DISTANCE:
      # not moved far enough for a valid trace yet, keep the start
      return
    if distance > HOLD_DISTANCE:
      # too far apart to be one road: start a new trace here
      self._trace_start = position
      return

    trace = f"{start[1]:.6f},{start[0]:.6f};{position[1]:.6f},{position[0]:.6f}"
    params = {
      "access_token": self.token,
      "annotations": "maxspeed",
      "overview": "full",  # Mapbox only returns the maxspeed annotation with a full overview
      "radiuses": f"{int(min(distance, 25.0))};25",
    }

    # a failed or superseded lookup must never resurrect an answer from the position we just left
    self.limit = 0.0
    self._query_position = None

    self._last_query_time = now
    self._count_request()
    self._future_position = position
    self._future_generation = self._generation
    self._future = self._executor.submit(self._request, trace, params)

  def _collect(self, now: float) -> None:
    if self._future is None or not self._future.done():
      return

    future, position, generation = self._future, self._future_position, self._future_generation
    self._future = None
    self._future_position = None
    self._future_generation = -1

    try:
      status, value = future.result()
    except Exception:  # the worker must not raise, but a lookup can never take the planner down
      status, value = "failed", "Exception"

    if generation != self._generation:
      # the token or the switch changed while this lookup was in flight
      return

    if status == "rejected":
      # never log the exception text here: the URL contains the position and the user's token
      self.blocked = True
      cloudlog.error("speed limit controller: mapbox rejected the public key, stopping lookups")
      return

    if status == "failed":
      cloudlog.warning(f"speed limit controller: mapbox lookup failed ({value})")
      self._retry_time = now + RETRY_DELAY
      return

    self.limit = float(value)
    # cache even a "no limit" answer, so the same stretch is not asked again every few seconds
    self._query_position = position
    self._query_time = now
    self._trace_start = position

  def update(self, position: tuple[float, float] | None, v_ego: float, now: float | None = None) -> float:
    """Returns the fallback limit in m/s, or 0 when Mapbox cannot provide one (right now)."""
    now = time.monotonic() if now is None else now

    # always collect, so a finished lookup is retired even when the feature was just switched off
    self._collect(now)

    if not self.available:
      self.limit = 0.0
      return 0.0

    if self._in_hold_window(position, now):
      return self.limit

    if position is None or v_ego < MIN_SPEED:
      return 0.0

    if self._future is not None:
      # one lookup at a time, and the planner loop never waits for it
      return 0.0

    if now - self._last_query_time < REQUEST_INTERVAL or now < self._retry_time:
      return 0.0

    if not self._budget_available():
      if not self.exhausted_logged:
        self.exhausted_logged = True
        cloudlog.warning("speed limit controller: mapbox monthly request budget is used up")
      return 0.0

    self._submit(position, now)
    return 0.0
