"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

import requests

from openpilot.sunnypilot.dashcam import runtime


# what params_keys.h registers for the DashcamUpload* keys
PARAM_DEFAULTS = {
  "DashcamUpload": False,
  "DashcamUploadWifiOnly": True,
  "DashcamUploadDailyGB": 5,
  "DashcamUploadRateMBps": 8,
  "DashcamUploadScope": 1,
  "DashcamUploadExpiryDays": 7,
  "DashcamUploadInclude": {"logs": True, "fcamera": True, "ecamera": True, "dcamera": True, "qcamera": False},
  "RecordFront": False,
}


class FakeParams:
  """Mimics openpilot.common.params.Params, including return_default and JSON-as-dict."""

  def __init__(self, data=None, defaults=None):
    self.data = dict(data or {})
    self.defaults = dict(PARAM_DEFAULTS if defaults is None else defaults)

  def get(self, key, block=False, return_default=False):
    if key in self.data:
      return self.data[key]
    return self.defaults.get(key) if return_default else None

  def get_bool(self, key, block=False):
    value = self.get(key, return_default=True)
    if isinstance(value, bytes):
      return value == b"1"
    if isinstance(value, str):
      return value == "1"
    return bool(value)

  def put(self, key, value, block=False):
    self.data[key] = value


class FakeResponse:
  def __init__(self, status_code=200, payload=None, text=""):
    self.status_code = status_code
    self.payload = payload
    self.text = text
    self.request = type("R", (), {"headers": {}})()

  def json(self):
    if isinstance(self.payload, Exception):
      raise self.payload
    return self.payload


class FakeSession:
  def __init__(self, responses=None):
    self.responses = list(responses or [])
    self.calls = []
    self.on_call = None

  def _do(self, method, url, **kwargs):
    self.calls.append((method, url, kwargs))
    if self.on_call is not None:
      self.on_call(method, url, kwargs)
    if not self.responses:
      raise AssertionError(f"unexpected {method} {url}")
    item = self.responses.pop(0)
    if isinstance(item, Exception):
      raise item
    return item

  def get(self, url, **kwargs):
    return self._do("GET", url, **kwargs)

  def post(self, url, **kwargs):
    return self._do("POST", url, **kwargs)

  def put(self, url, **kwargs):
    return self._do("PUT", url, **kwargs)


class FakeClock:
  def __init__(self):
    self.t = 0.0
    self.slept = 0.0

  def __call__(self):
    return self.t

  def sleep(self, seconds):
    self.t += seconds
    self.slept += seconds


def fresh_profile(host="https://api.konik.ai", route_files=False):
  return runtime.BackendProfile(host=host, auth="header", batch_ok=True, whitelist=True,
                                route_files=route_files, expiry_max_days=30,
                                detected_at=time.time())  # noqa: TID251


def base_params(**overrides):
  data = {
    "DashcamUpload": True,
    "DashcamUploadWifiOnly": True,
    "DashcamUploadDailyGB": 5,
    "DashcamUploadRateMBps": 8,
    "DashcamUploadScope": 1,
    "DashcamUploadExpiryDays": 7,
    "DashcamUploadInclude": json.dumps({"logs": True, "fcamera": True, "ecamera": False,
                                        "dcamera": False, "qcamera": False}),
    "RecordFront": True,
  }
  data.update(overrides)
  params = FakeParams(data)
  runtime.save_profile(params, fresh_profile())
  return params


def make_segment(root, name="0000000d--41757d063e--9", files=None):
  files = files or {"rlog.zst": 100, "fcamera.hevc": 50}
  path = os.path.join(root, name)
  os.makedirs(path, exist_ok=True)
  for filename, size in files.items():
    with open(os.path.join(path, filename), "wb") as f:
      f.write(b"\0" * size)
  route_id, index = name.rsplit("--", 1)
  return runtime.Segment(name=name, route_id=route_id, index=int(index), path=path, preserved=False)


def make_runtime(root, params, session, clock=None):
  clock = clock if clock is not None else FakeClock()
  def fixed_now():
    return datetime(2026, 1, 2, 12, 0, 0)

  now = fixed_now
  rt = runtime.DashcamRuntime(params, "dongle123", root=root, session=session, now=now,
                              monotonic=clock, sleep=clock.sleep,
                              state_root_override=os.path.join(root, "state"))
  rt._cached_token = "tok"
  return rt


class DailyUsageTest(unittest.TestCase):
  def test_add_and_json(self):
    now = datetime(2026, 1, 1, 23, 0, 0)
    usage = runtime.DailyUsage(None, now)
    usage.add(100, now)
    self.assertEqual(usage.bytes, 100)
    self.assertEqual(usage.date, "2026-01-01")
    raw = usage.to_json()
    self.assertEqual(json.loads(raw), {"date": "2026-01-01", "bytes": 100})

  def test_date_rollover(self):
    day1 = datetime(2026, 1, 1, 23, 0, 0)
    usage = runtime.DailyUsage(None, day1)
    usage.add(500, day1)
    day2 = datetime(2026, 1, 2, 0, 5, 0)
    self.assertEqual(usage.remaining(1000, day2), 1000)
    self.assertEqual(usage.bytes, 0)
    usage.add(300, day2)
    self.assertEqual(usage.bytes, 300)
    self.assertEqual(usage.date, "2026-01-02")

  def test_remaining(self):
    now = datetime(2026, 1, 1, 12, 0, 0)
    usage = runtime.DailyUsage(b'{"date": "2026-01-01", "bytes": 750}', now)
    self.assertEqual(usage.remaining(1000, now), 250)
    self.assertEqual(usage.remaining(500, now), 0)

  def test_malformed_raw(self):
    now = datetime(2026, 1, 1, 12, 0, 0)
    for raw in (b"not json", b"[1, 2]", b'{"date": 5, "bytes": "x"}', b'{"bytes": -1}'):
      usage = runtime.DailyUsage(raw, now)
      self.assertEqual(usage.date, "2026-01-01")
      self.assertEqual(usage.bytes, 0)

  def test_json_schema(self):
    now = datetime(2026, 1, 1, 12, 0, 0)
    data = json.loads(runtime.DailyUsage(None, now).to_json())
    self.assertEqual(set(data), {"date", "bytes"})
    self.assertIsInstance(data["date"], str)
    self.assertIsInstance(data["bytes"], int)


class ThrottledChunksTest(unittest.TestCase):
  def test_rate_limits_and_chunks(self):
    size = 980_000  # ~1 MB
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, "file.bin")
      with open(path, "wb") as f:
        f.write(b"x" * size)

      clock = FakeClock()
      chunks = list(runtime.throttled_chunks(path, 100_000, clock=clock, sleep=clock.sleep))

      self.assertEqual(sum(len(c) for c in chunks), size)
      self.assertAlmostEqual(clock.slept, 9.8, delta=0.01)

  def test_unlimited(self):
    size = 700_000
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, "file.bin")
      with open(path, "wb") as f:
        f.write(b"y" * size)

      clock = FakeClock()
      chunks = list(runtime.throttled_chunks(path, None, clock=clock, sleep=clock.sleep))
      self.assertEqual(sum(len(c) for c in chunks), size)
      self.assertEqual(clock.slept, 0.0)


class StateJsonTest(unittest.TestCase):
  def test_keys_and_types(self):
    raw = runtime.state_json(paused=True, reason="nope", today_bytes=-5, budget_bytes=100,
                             date="2026-01-02", uploaded=3, pending=4, last_file="rlog.zst",
                             last_error="", last_error_at=12.5, backend_host="https://api.konik.ai",
                             backend_name="konik")
    data = json.loads(raw)
    self.assertEqual(set(data), {"paused", "reason", "today_bytes", "budget_bytes", "date",
                                 "uploaded", "pending", "last_file", "last_error", "last_error_at",
                                 "backend_host", "backend_name"})
    self.assertTrue(data["paused"])
    self.assertEqual(data["today_bytes"], 0)
    self.assertIsInstance(data["budget_bytes"], int)
    self.assertIsInstance(data["uploaded"], int)
    self.assertIsInstance(data["pending"], int)
    self.assertIsInstance(data["date"], str)
    self.assertIsInstance(data["backend_host"], str)


class TickTest(unittest.TestCase):
  def test_nominal_upload(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp)
      params = base_params()
      urls = [{"url": "https://api.konik.ai/connectincoming/dongle/1"},
              {"url": "https://api.konik.ai/connectincoming/dongle/2"}]
      session = FakeSession([FakeResponse(200, payload=urls),
                             FakeResponse(200), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr") as setxattr:
        rt.tick(1, False)

      methods = [call[0] for call in session.calls]
      self.assertEqual(methods, ["POST", "PUT", "PUT"])
      self.assertEqual(setxattr.call_count, 2)
      for call in setxattr.call_args_list:
        self.assertEqual(call.args[1], runtime.UPLOAD_ATTR_NAME)
        self.assertEqual(call.args[2], runtime.UPLOAD_ATTR_VALUE)
      self.assertEqual(rt.uploaded, 2)
      self.assertEqual(rt.usage.bytes, 150)
      usage = params.data[runtime.USAGE_PARAM]
      self.assertEqual(usage["bytes"], 150)
      state = params.data[runtime.STATE_PARAM]
      self.assertEqual(state["uploaded"], 2)
      self.assertEqual(state["today_bytes"], 150)

  def test_412_pauses_and_stops_network(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp)
      params = base_params()
      session = FakeSession([FakeResponse(412, text="upload limit reached")])
      rt = make_runtime(tmp, params, session)

      rt.tick(1, False)
      self.assertTrue(rt.paused)
      state = params.data[runtime.STATE_PARAM]
      self.assertTrue(state["paused"])
      self.assertEqual(state["reason"], "upload limit reached")

      calls_before = len(session.calls)
      rt.tick(1, False)
      self.assertEqual(len(session.calls), calls_before)

  def test_put_retries_twice_then_succeeds(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 64})
      params = base_params()
      clock = FakeClock()
      ok_url = [{"url": "https://api.konik.ai/connectincoming/dongle/1"}]
      session = FakeSession([
        FakeResponse(200, payload=ok_url), requests.exceptions.ConnectionError("boom"),
        FakeResponse(200, payload=ok_url), requests.exceptions.ConnectionError("boom"),
        FakeResponse(200, payload=ok_url), FakeResponse(200),
      ])
      rt = make_runtime(tmp, params, session, clock=clock)

      with mock.patch.object(runtime, "setxattr"):
        rt.tick(1, False)
        self.assertEqual(rt.uploaded, 0)
        self.assertEqual(rt.usage.bytes, 0)

        clock.t = 31.0
        rt.tick(1, False)
        self.assertEqual(rt.uploaded, 0)

        clock.t = 152.0
        rt.tick(1, False)

      put_calls = [c for c in session.calls if c[0] == "PUT"]
      self.assertEqual(len(put_calls), 3)
      self.assertEqual(rt.uploaded, 1)
      self.assertEqual(rt.usage.bytes, 64)

  def test_vanished_file_is_skipped(self):
    with tempfile.TemporaryDirectory() as tmp:
      segment = make_segment(tmp, files={"rlog.zst": 32})
      target = os.path.join(segment.path, "rlog.zst")
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}])])

      def on_call(method, url, kwargs):
        if method == "POST" and os.path.exists(target):
          os.remove(target)

      session.on_call = on_call
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr") as setxattr:
        rt.tick(1, False)

      methods = [call[0] for call in session.calls]
      self.assertNotIn("PUT", methods)
      self.assertEqual(setxattr.call_count, 0)
      self.assertEqual(rt.uploaded, 0)


class ShouldRunTest(unittest.TestCase):
  def test_matrix(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = base_params()
      rt = make_runtime(tmp, params, FakeSession())

      params.data["DashcamUpload"] = False
      rt.reload_settings()
      self.assertEqual(rt.should_run(1, False), (False, "disabled"))

      params.data["DashcamUpload"] = True
      params.data["DashcamUploadWifiOnly"] = True
      rt.reload_settings()
      # 4 = cell4G, 1 = wifi, 6 = ethernet, 0 = none
      self.assertEqual(rt.should_run(4, False), (False, "metered"))
      self.assertEqual(rt.should_run(1, True), (False, "metered"))
      self.assertEqual(rt.should_run(0, False), (False, "offline"))

      self.assertEqual(rt.should_run(1, False), (True, ""))
      self.assertEqual(rt.should_run(6, False), (True, ""))

      params.data["DashcamUploadDailyGB"] = 1
      rt.usage.bytes = 1_000_000_000
      rt.reload_settings()
      self.assertEqual(rt.should_run(1, False), (False, "budget"))

      # 0 means "no daily limit", so the same usage does not stop anything
      params.data["DashcamUploadDailyGB"] = 0
      rt.reload_settings()
      self.assertEqual(rt.should_run(1, False), (True, ""))


class ParamRegistryTest(unittest.TestCase):
  """A fresh device has no DashcamUpload* files yet: the registered defaults must apply."""

  def test_unset_params_use_registered_defaults(self):
    with tempfile.TemporaryDirectory() as tmp:
      rt = make_runtime(tmp, FakeParams({}), FakeSession())
      self.assertFalse(rt.enabled)
      self.assertTrue(rt.wifi_only)
      self.assertEqual(rt.scope, 1)
      self.assertEqual(rt.daily_gb, 5)
      self.assertEqual(rt.rate_mbps, 8)
      self.assertEqual(rt.expiry_days, 7)
      self.assertFalse(rt.record_front)
      self.assertEqual(rt.include, {"logs": True, "fcamera": True, "ecamera": True,
                                    "dcamera": True, "qcamera": False})
      # the master switch is off by default, so nothing runs at all
      self.assertEqual(rt.should_run(1, False), (False, "disabled"))

  def test_wifi_only_default_blocks_cellular(self):
    with tempfile.TemporaryDirectory() as tmp:
      params = FakeParams({"DashcamUpload": True})
      rt = make_runtime(tmp, params, FakeSession())
      self.assertTrue(rt.wifi_only)
      self.assertEqual(rt.should_run(4, False), (False, "metered"))
      self.assertEqual(rt.should_run(1, True), (False, "metered"))
      self.assertEqual(rt.should_run(1, False), (True, ""))

  def test_json_params_are_written_as_dicts(self):
    # Params.put raises TypeError for a str on a JSON key, so the runtime must hand over dicts
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr"):
        rt.tick(1, False)

      self.assertIsInstance(params.data[runtime.STATE_PARAM], dict)
      self.assertIsInstance(params.data[runtime.USAGE_PARAM], dict)
      self.assertEqual(params.data[runtime.USAGE_PARAM]["bytes"], 32)


class BackendCacheTest(unittest.TestCase):
  def test_in_memory_profile_avoids_repeated_detection(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      responses = []
      for _ in range(2):
        responses += [FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]), FakeResponse(200)]
      session = FakeSession(responses)
      rt = make_runtime(tmp, params, session)
      rt._apply_profile(fresh_profile())

      with mock.patch.object(runtime, "setxattr"):
        for _ in range(2):
          rt.tick(1, False)

      # two POST + two PUT and not a single backend detection request in between
      self.assertEqual([call[0] for call in session.calls], ["POST", "PUT", "POST", "PUT"])
      self.assertEqual(len([call for call in session.calls if call[0] == "GET"]), 0)


class DailyUsageDictTest(unittest.TestCase):
  def test_accepts_dict_from_params(self):
    now = datetime(2026, 1, 1, 12, 0, 0)
    usage = runtime.DailyUsage({"date": "2026-01-01", "bytes": 400}, now)
    self.assertEqual(usage.bytes, 400)
    self.assertEqual(usage.remaining(1000, now), 600)
    self.assertEqual(usage.to_dict(), {"date": "2026-01-01", "bytes": 400})



class ThrottledBodyTest(unittest.TestCase):
  def test_body_is_measurable(self):
    # requests only sends a plain Content-Length (instead of Transfer-Encoding: chunked) when the
    # body has a length; chunked is rejected by the upload endpoint with 400 Bad Request
    with tempfile.TemporaryDirectory() as tmp:
      path = os.path.join(tmp, "file.bin")
      size = 600_000
      with open(path, "wb") as f:
        f.write(b"z" * size)

      body = runtime.ThrottledBody(path, None)
      self.assertEqual(len(body), size)
      self.assertEqual(sum(len(c) for c in body), size)
      self.assertEqual(sum(len(c) for c in body), size)  # iterating twice reads the file twice


class QueuedWorkerTest(unittest.TestCase):
  def test_repeated_upload_counts_as_done(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]),
                             FakeResponse(403, text="Queued Worker")])
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr") as setxattr:
        rt.tick(1, False)

      self.assertEqual(rt.uploaded, 1)
      self.assertEqual(setxattr.call_count, 1)
      self.assertEqual(rt.usage.bytes, 32)
      self.assertEqual(rt.last_error, "")

  def test_is_already_queued(self):
    self.assertTrue(runtime.is_already_queued(403, "Queued Worker"))
    self.assertTrue(runtime.is_already_queued(403, "queued worker"))
    self.assertFalse(runtime.is_already_queued(403, "forbidden"))
    self.assertFalse(runtime.is_already_queued(404, "Queued Worker"))



class UrlMatchTest(unittest.TestCase):
  def test_opaque_urls_are_accepted(self):
    self.assertTrue(runtime.url_matches_file("https://api.konik.ai/connectincoming/d/abc?sig=1", "rlog.zst"))

  def test_matching_filename(self):
    self.assertTrue(runtime.url_matches_file(
      "https://api.konik.ai/connectincoming/d/0000000d--41757d063e/0/rlog.zst?sig=1", "rlog.zst"))

  def test_other_known_filename_is_rejected(self):
    # the backend answered with another file's URL: uploading this file would corrupt the cloud copy
    self.assertFalse(runtime.url_matches_file(
      "https://api.konik.ai/connectincoming/d/0000000d--41757d063e/0/fcamera.hevc?sig=1", "rlog.zst"))


class UploadEdgeCaseTest(unittest.TestCase):
  def test_empty_file_is_tagged_without_put(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 0})
      params = base_params()
      session = FakeSession()
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr") as setxattr:
        rt.tick(1, False)

      self.assertEqual([call[0] for call in session.calls], [])
      self.assertEqual(setxattr.call_count, 1)
      self.assertEqual(rt.uploaded, 1)
      self.assertEqual(rt.uploaded, 1)
      self.assertEqual(rt.usage.bytes, 0)

  def test_url_for_another_file_is_not_uploaded(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[
        {"url": "https://api.konik.ai/connectincoming/d/r/0/fcamera.hevc"}])])
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr") as setxattr:
        rt.tick(1, False)

      self.assertEqual([call[0] for call in session.calls], ["POST"])
      self.assertEqual(setxattr.call_count, 0)
      self.assertEqual(rt.uploaded, 0)
      self.assertIn("does not match", rt.last_error)

  def test_setxattr_failure_does_not_resend_every_tick(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)

      with mock.patch.object(runtime, "setxattr", side_effect=OSError("no xattr support")):
        rt.tick(1, False)
        rt.tick(1, False)

      self.assertEqual([call[0] for call in session.calls], ["POST", "PUT"])
      self.assertEqual(rt.uploaded, 1)

  def test_server_error_backs_off(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(500, text="boom"),
                             FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)

      rt.tick(1, False)
      self.assertEqual([call[0] for call in session.calls], ["POST"])

      # a second tick one second later must not hammer the backend
      rt.tick(1, False)
      self.assertEqual([call[0] for call in session.calls], ["POST"])

      # ... but after the cooldown it tries again
      rt._monotonic = lambda: runtime.URLS_BACKOFF + 10.0
      rt.tick(1, False)
      self.assertEqual([call[0] for call in session.calls], ["POST", "POST", "PUT"])

  def test_state_is_only_written_when_it_changes(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)

      writes = []
      real_put = params.put

      def counting_put(key, value, block=False):
        if key == runtime.STATE_PARAM:
          writes.append(dict(value))
        real_put(key, value, block=block)

      params.put = counting_put
      # a real xattr write, so the second tick has nothing left to do
      rt.tick(1, False)
      rt.tick(1, False)

      self.assertEqual(len(writes), 1)


class PauseRetryTest(unittest.TestCase):
  def test_pause_is_probed_again_after_cooldown(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      # 412 on the batch request, then the four backend detection probes of the forced refresh
      session = FakeSession([FakeResponse(412, text="not now"),
                             # the forced re-detection after the cooldown
                             FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]),
                             FakeResponse(200, payload=[{"url": "https://api.konik.ai/Invalid"}]),
                             FakeResponse(401, payload={"error": "unauthorized"}),
                             FakeResponse(200, payload={"url": "https://api.konik.ai/x", "headers": {}}),
                             # then the upload of the pending file
                             FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"}]),
                             FakeResponse(200)])
      clock = FakeClock()
      rt = make_runtime(tmp, params, session, clock=clock)

      rt.tick(1, False)
      self.assertTrue(rt.paused)
      ticks_after_pause = len(session.calls)
      self.assertEqual(ticks_after_pause, 1)

      # still paused: no traffic at all
      clock.t = 60.0
      rt.tick(1, False)
      self.assertEqual(len(session.calls), 1)

      # after the cooldown the backend is probed again and the pause is lifted
      clock.t = runtime.PAUSE_RETRY + 1.0
      rt.tick(1, False)
      self.assertFalse(rt.paused)
      self.assertEqual(rt.pause_reason, "")
      self.assertGreater(len(session.calls), 1)


class GiveUpTtlTest(unittest.TestCase):
  def test_given_up_file_returns_after_the_ttl(self):
    with tempfile.TemporaryDirectory() as tmp:
      segment = make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      clock = FakeClock()
      rt = make_runtime(tmp, params, FakeSession(), clock=clock)
      rt._apply_profile(fresh_profile())

      path = os.path.join(segment.path, "rlog.zst")
      self.assertTrue(rt._segment_candidates(segment, rt.include) != [])
      rt._refuse(path)
      self.assertTrue(rt._given_up(path))
      self.assertEqual(rt._segment_candidates(segment, rt.include), [])

      clock.t = runtime.GIVE_UP_TTL + 1.0
      self.assertFalse(rt._given_up(path))
      self.assertNotEqual(rt._segment_candidates(segment, rt.include), [])



class LinkChangeTest(unittest.TestCase):
  def test_batch_stops_when_the_link_turns_metered(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32, "fcamera.hevc": 32})
      params = base_params()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/x"},
                                                       {"url": "https://api.konik.ai/y"}]),
                             FakeResponse(200), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)
      rt._apply_profile(fresh_profile())

      state = {"network": (1, False)}

      def provider():
        return state["network"]

      rt.network_state_provider = provider

      def after_first_upload(*_args, **_kwargs):
        # the phone hotspot kicks in after the first file
        state["network"] = (4, True)

      with mock.patch.object(runtime, "setxattr", side_effect=after_first_upload):
        rt.tick(1, False)

      # the first file went out, the second one must not start on a metered link
      self.assertEqual([call[0] for call in session.calls], ["POST", "PUT"])
      self.assertEqual(rt.uploaded, 1)



class LegacyPathTest(unittest.TestCase):
  """batch_ok=False is the comma/legacy fallback: it must never crash the tick."""

  def _runtime(self, tmp, session, clock=None):
    params = base_params()
    rt = make_runtime(tmp, params, session, clock=clock)
    rt._apply_profile(runtime.BackendProfile(host="https://api.commadotai.com", auth="header",
                                             batch_ok=False, whitelist=False, route_files=False,
                                             expiry_max_days=30, detected_at=time.time()))  # noqa: TID251
    return rt

  def test_412_pauses_without_crashing(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      session = FakeSession([FakeResponse(412, text="no prime")])
      rt = self._runtime(tmp, session)

      rt.tick(1, False)  # must not raise

      self.assertTrue(rt.paused)
      self.assertEqual(rt.pause_reason, "no prime")
      self.assertEqual([call[0] for call in session.calls], ["GET"])

  def test_network_error_backs_off(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      session = FakeSession([requests.exceptions.ConnectionError("down"),
                             FakeResponse(200, text="not json at all")])
      rt = self._runtime(tmp, session)

      rt.tick(1, False)  # must not raise
      self.assertEqual(rt.uploaded, 0)

      # the cooldown prevents a second request one tick later
      rt.tick(1, False)
      self.assertEqual([call[0] for call in session.calls], ["GET"])

  def test_legacy_url_and_headers_are_used_for_the_put(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      session = FakeSession([FakeResponse(200, payload={"url": "https://s3.example.com/rlog.zst",
                                                       "headers": {"Authorization": "JWT x"}}),
                             FakeResponse(200)])
      rt = self._runtime(tmp, session)

      with mock.patch.object(runtime, "setxattr"):
        rt.tick(1, False)

      self.assertEqual([call[0] for call in session.calls], ["GET", "PUT"])
      put_headers = session.calls[1][2]["headers"]
      self.assertEqual(put_headers.get("Authorization"), "JWT x")
      self.assertEqual(rt.uploaded, 1)


class ClientErrorBackoffTest(unittest.TestCase):
  def test_429_backs_off(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession([FakeResponse(429, text="slow down")])
      rt = make_runtime(tmp, params, session)
      rt._apply_profile(fresh_profile())

      rt.tick(1, False)
      rt.tick(1, False)
      self.assertEqual([call[0] for call in session.calls], ["POST"])


class QuietPauseTest(unittest.TestCase):
  def test_pause_retry_does_not_probe_on_a_forbidden_link(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32})
      params = base_params()
      session = FakeSession()
      clock = FakeClock()
      rt = make_runtime(tmp, params, session, clock=clock)
      rt._apply_profile(fresh_profile())
      rt.paused = True
      rt.pause_reason = "no prime"
      rt._pause_retry_at = 0.0

      clock.t = runtime.PAUSE_RETRY + 1.0
      rt.tick(4, False)   # cellular: paused probes must not touch the network
      self.assertTrue(rt.paused)
      self.assertEqual(len(session.calls), 0)



class UnlimitedBudgetTest(unittest.TestCase):
  def test_zero_budget_means_no_limit(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 32, "fcamera.hevc": 32})
      params = base_params(DashcamUploadDailyGB=0)
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/a"},
                                                       {"url": "https://api.konik.ai/b"}]),
                             FakeResponse(200), FakeResponse(200)])
      rt = make_runtime(tmp, params, session)
      rt._apply_profile(fresh_profile())
      rt.usage.bytes = 10 ** 12   # far beyond any budget

      self.assertIsNone(rt._budget_left())
      self.assertEqual(rt.should_run(1, False), (True, ""))

      with mock.patch.object(runtime, "setxattr"):
        rt.tick(1, False)

      self.assertEqual(rt.uploaded, 2)
      state = params.data[runtime.STATE_PARAM]
      self.assertEqual(state["budget_bytes"], 0)

  def test_zero_rate_means_no_throttle(self):
    with tempfile.TemporaryDirectory() as tmp:
      make_segment(tmp, files={"rlog.zst": 4096})
      params = base_params(DashcamUploadRateMBps=0)
      clock = FakeClock()
      session = FakeSession([FakeResponse(200, payload=[{"url": "https://api.konik.ai/a"}]), FakeResponse(200)])
      rt = make_runtime(tmp, params, session, clock=clock)
      rt._apply_profile(fresh_profile())

      with mock.patch.object(runtime, "setxattr"):
        rt.tick(1, False)

      self.assertEqual(rt.uploaded, 1)
      self.assertEqual(clock.slept, 0.0)


if __name__ == "__main__":
  unittest.main()
