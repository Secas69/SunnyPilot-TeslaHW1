"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

import pytest
import requests

from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.mapbox import (
  HOLD_DISTANCE, HOLD_TIME, MONTHLY_REQUEST_LIMIT, REQUEST_INTERVAL, RETRY_DELAY, MapboxSpeedLimit, normalize_requests,
)

KMH_TO_MS = 1 / 3.6
START = (52.5, 13.4)
# the API needs a two point trace, so the first position only primes it and the second one queries
POSITION = (START[0] + 30.0 / 111_000.0, START[1])
POSITION_AHEAD = (START[0] + 60.0 / 111_000.0, START[1])
FAR_AWAY = (START[0] + (HOLD_DISTANCE * 3) / 111_000.0, START[1])
FAR_AWAY_AHEAD = (START[0] + (HOLD_DISTANCE * 3 + 30.0) / 111_000.0, START[1])


class FakeResponse:
  def __init__(self, payload, status=200):
    self.payload = payload
    self.status_code = status

  def raise_for_status(self):
    if self.status_code >= 400:
      raise requests.HTTPError("failed")

  def json(self):
    return self.payload


def speed_payload(kmh=50.0):
  return {"matchings": [{"legs": [{"annotation": {"maxspeed": [{"speed": kmh, "unit": "km/h"}]}}]}]}


class FakeClient:
  def __init__(self, payload=None, status=200):
    self.payload = payload if payload is not None else speed_payload()
    self.status = status
    self.calls = []

  def __call__(self, url, params=None, timeout=None):
    self.calls.append((url, params))
    return FakeResponse(self.payload, self.status)


def make_client(http=None, budget=None):
  return MapboxSpeedLimit(http_get=http, save_budget=budget)


def prime(client, now=0.0):
  """The first position only starts the trace, it never queries."""
  client.update(START, 20.0, now=now)


def lookup(client, position, now, v_ego=20.0):
  """Submits a lookup and collects the worker's answer on the following cycle."""
  client.update(position, v_ego, now=now)
  if client._future is not None:
    # the planner never waits - the test does, so the assertion below is deterministic
    client._future.result()
  return client.update(position, v_ego, now=now + 0.1)


def test_unavailable_without_a_token():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "", None)

  assert client.update(START, 20.0, now=0.0) == 0.0
  assert not http.calls


def test_disabled_even_with_a_token():
  http = FakeClient()
  client = make_client(http)
  client.configure(False, "token", None)

  assert client.update(START, 20.0, now=0.0) == 0.0
  assert not http.calls


def test_first_position_only_primes_the_trace():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)

  assert not http.calls


def test_parses_the_limit():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  limit = lookup(client, POSITION, now=REQUEST_INTERVAL)

  assert limit == pytest.approx(50 * KMH_TO_MS)
  assert len(http.calls) == 1

  url, params = http.calls[0]
  assert url.count(";") == 1, "the map matching API needs a two point trace"
  assert params["access_token"] == "token"
  assert params["annotations"] == "maxspeed"
  assert params["overview"] == "full", "maxspeed is only annotated with a full overview"


def test_rate_limits_requests():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)
  lookup(client, POSITION_AHEAD, now=REQUEST_INTERVAL * 1.2)

  assert len(http.calls) == 1


def test_holds_the_result_near_the_position():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)
  limit = lookup(client, POSITION_AHEAD, now=HOLD_TIME / 2)

  assert len(http.calls) == 1
  assert limit == pytest.approx(50 * KMH_TO_MS)


def test_requeries_after_moving_far():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)
  # moving far restarts the trace, the following position queries again
  client.update(FAR_AWAY, 20.0, now=REQUEST_INTERVAL * 2)
  lookup(client, FAR_AWAY_AHEAD, now=REQUEST_INTERVAL * 3)

  assert len(http.calls) == 2


def test_requeries_after_the_hold_time():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)
  lookup(client, POSITION_AHEAD, now=HOLD_TIME * 2)

  assert len(http.calls) == 2


def test_no_lookups_while_standing():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert client.update(POSITION, 0.0, now=REQUEST_INTERVAL) == 0.0
  assert not http.calls


def test_no_limit_answer_is_held_too():
  http = FakeClient({"matchings": [{"legs": [{"annotation": {"maxspeed": [{"none": True}]}}]}]})
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0
  # the same stretch is not asked again within the hold window
  assert lookup(client, POSITION_AHEAD, now=REQUEST_INTERVAL * 2) == 0.0
  assert len(http.calls) == 1


def test_stops_at_the_monthly_budget():
  local = time.localtime()
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", {"year": local.tm_year, "month": local.tm_mon, "total_requests": MONTHLY_REQUEST_LIMIT})

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0
  assert not http.calls


def test_budget_resets_in_a_new_month():
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", {"year": 1999, "month": 1, "total_requests": MONTHLY_REQUEST_LIMIT})

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == pytest.approx(50 * KMH_TO_MS)
  assert len(http.calls) == 1


def test_counts_requests_for_the_budget():
  saved = []
  http = FakeClient()
  client = make_client(http, saved.append)
  client.configure(True, "token", None)

  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)

  assert saved and saved[-1]["total_requests"] == 1


def test_error_response_retries_later():
  http = FakeClient(status=500)
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0
  assert len(http.calls) == 1
  # inside the retry delay nothing is submitted
  lookup(client, POSITION_AHEAD, now=REQUEST_INTERVAL + RETRY_DELAY / 2)
  assert len(http.calls) == 1
  lookup(client, POSITION_AHEAD, now=REQUEST_INTERVAL + RETRY_DELAY + 1.0)
  assert len(http.calls) == 2


def test_failed_refresh_does_not_return_the_old_limit():
  client = make_client(FakeClient())
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == pytest.approx(50 * KMH_TO_MS)

  client._http_get = FakeClient(status=500)
  assert client.update(FAR_AWAY, 20.0, now=HOLD_TIME * 2) == 0.0
  assert lookup(client, FAR_AWAY_AHEAD, now=HOLD_TIME * 2 + REQUEST_INTERVAL) == 0.0


def test_rejected_token_stops_lookups():
  http = FakeClient(status=401)
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0
  assert client.blocked
  client.update(FAR_AWAY, 20.0, now=HOLD_TIME * 2)
  lookup(client, FAR_AWAY_AHEAD, now=HOLD_TIME * 3)
  assert len(http.calls) == 1


def test_a_new_token_clears_the_block():
  http = FakeClient(status=401)
  client = make_client(http)
  client.configure(True, "token", None)
  prime(client)
  lookup(client, POSITION, now=REQUEST_INTERVAL)
  assert client.blocked

  client.configure(True, "other-token", None)
  assert not client.blocked


def test_unknown_maxspeed_is_no_limit():
  http = FakeClient({"matchings": [{"legs": [{"annotation": {"maxspeed": [{"unknown": True}]}}]}]})
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0


def test_malformed_maxspeed_is_no_limit():
  http = FakeClient({"matchings": [{"legs": [{"annotation": {"maxspeed": [None]}}]}]})
  client = make_client(http)
  client.configure(True, "token", None)

  prime(client)
  assert lookup(client, POSITION, now=REQUEST_INTERVAL) == 0.0


def test_trace_keeps_accumulating_at_planner_rate():
  """The planner asks 20 times a second; the trace must still grow past the minimum distance."""
  http = FakeClient()
  client = make_client(http)
  client.configure(True, "token", None)

  # 10 m/s from a standstill, one planner cycle every 50 ms
  position = START
  now = 0.0
  for _ in range(60):  # 3 s
    position = (position[0] + (10.0 * 0.05) / 111_000.0, position[1])
    client.update(position, 10.0, now=now)
    now += 0.05
    if client._future is not None:
      client._future.result()
  client.update(position, 10.0, now=now)

  assert http.calls, "a lookup must happen once the car moved more than the minimum trace distance"


def test_normalize_requests():
  assert normalize_requests(None) == {}
  assert normalize_requests("") == {}
  assert normalize_requests("not json") == {}
  assert normalize_requests({"year": 2026, "month": 12, "total_requests": 3}) == {"year": 2026, "month": 12, "total_requests": 3}
  assert normalize_requests('{"year": 2026, "month": 12, "total_requests": 3}') == {"year": 2026, "month": 12, "total_requests": 3}
  assert normalize_requests({"year": "2026", "month": "12", "total_requests": "3"}) == {"year": 2026, "month": 12, "total_requests": 3}
  assert normalize_requests({"year": 2026}) == {}
  assert normalize_requests([1, 2, 3]) == {}
