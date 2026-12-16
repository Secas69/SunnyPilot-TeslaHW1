"""Tests for sentry qlog patching."""

import json
import logging
import tempfile
import unittest
from pathlib import Path

import capnp
import zstandard as zstd

from openpilot.cereal import log
from openpilot.sunnypilot.sentry.qlog_patch import (
  patch_qlog_bytes,
  patch_qlog_file,
  read_car_fingerprint,
  read_position,
)

INIT_MONO_NS = 5_000_000_000
INIT_WALL_NS = 1_700_000_000_000_000_000
SEGMENT_START_NS = 5_100_000_000
ORIGINAL_DEVICE_STATE_NS = 5_100_100_000
ORIGINAL_SELFDRIVE_STATE_NS = 5_100_200_000
SEGMENT_END_NS = 5_160_000_000


class FakeParams:
  def __init__(self, values=None):
    self.values = values or {}

  def get(self, key):
    return self.values.get(key)


def _make_init_event(log_mono_time=INIT_MONO_NS):
  event = log.Event.new_message()
  event.logMonoTime = log_mono_time
  init = event.init("initData")
  init.wallTimeNanos = INIT_WALL_NS
  init.version = "test"
  init.deviceType = "tizi"
  init.dongleId = "test"
  return event


def _make_sentinel_event(log_mono_time, sentinel_type):
  event = log.Event.new_message()
  event.logMonoTime = log_mono_time
  sentinel = event.init("sentinel")
  sentinel.type = sentinel_type
  return event


def _make_device_state_event(log_mono_time=ORIGINAL_DEVICE_STATE_NS):
  event = log.Event.new_message()
  event.logMonoTime = log_mono_time
  device_state = event.init("deviceState")
  device_state.started = False
  device_state.startedMonoTime = 0
  return event


def _make_selfdrive_state_event(log_mono_time=ORIGINAL_SELFDRIVE_STATE_NS, alert_text="original"):
  event = log.Event.new_message()
  event.logMonoTime = log_mono_time
  state = event.init("selfdriveState")
  state.enabled = False
  state.active = False
  state.state = "disabled"
  state.alertText1 = alert_text
  return event


def _make_car_params_event(log_mono_time=5_100_050_000, fingerprint="ORIGINAL"):
  event = log.Event.new_message()
  event.logMonoTime = log_mono_time
  car_params = event.init("carParams")
  car_params.carFingerprint = fingerprint
  return event


def _build_qlog(events=None):
  if events is None:
    events = [
      _make_init_event(),
      _make_sentinel_event(SEGMENT_START_NS, "startOfSegment"),
      _make_device_state_event(),
      _make_selfdrive_state_event(),
      _make_sentinel_event(SEGMENT_END_NS, "endOfSegment"),
    ]
  payload = b"".join(event.to_bytes() for event in events)
  return zstd.ZstdCompressor(level=3).compress(payload)


def _decompress(data):
  obj = zstd.ZstdDecompressor().decompressobj()
  raw = obj.decompress(data)
  assert obj.eof
  return raw


def _parse_events_raw(raw):
  events = []
  try:
    for event in log.Event.read_multiple_bytes(raw):
      events.append(event)
  except capnp.KjException:
    pass
  return events


def _parse_patched(data):
  return _parse_events_raw(_decompress(data))


def _find_by_which_and_time(events, which, log_mono_time):
  matches = [e for e in events if e.which() == which and e.logMonoTime == log_mono_time]
  assert len(matches) == 1
  return matches[0]


class TestQlogPatch(unittest.TestCase):
  def test_roundtrip_injects_synthetic_events(self):
    patched = patch_qlog_bytes(
      _build_qlog(),
      latitude=52.16,
      longitude=11.63,
      event_kind="alarm",
      car_fingerprint="TESLA_MODEL_S_HW1",
    )
    events = _parse_patched(patched)

    self.assertEqual(sum(1 for e in events if e.which() == "initData"), 1)
    sentinel_types = [e.sentinel.type for e in events if e.which() == "sentinel"]
    self.assertIn("startOfSegment", sentinel_types)
    self.assertIn("endOfSegment", sentinel_types)
    self.assertEqual(sum(1 for e in events if e.which() == "deviceState"), 2)
    self.assertEqual(sum(1 for e in events if e.which() == "selfdriveState"), 2)

    gps_event = _find_by_which_and_time(events, "gpsLocationExternal", SEGMENT_START_NS)
    gps = gps_event.gpsLocationExternal
    self.assertAlmostEqual(gps.latitude, 52.16, places=7)
    self.assertAlmostEqual(gps.longitude, 11.63, places=7)
    self.assertIs(gps.hasFix, True)
    self.assertEqual(gps.flags, 1)
    self.assertEqual(gps.source, "ublox")
    expected_unix_ms = (INIT_WALL_NS + (SEGMENT_START_NS - INIT_MONO_NS)) // 1_000_000
    self.assertEqual(gps.unixTimestampMillis, expected_unix_ms)

    device_event = _find_by_which_and_time(events, "deviceState", SEGMENT_START_NS + 1)
    self.assertIs(device_event.deviceState.started, True)
    self.assertEqual(device_event.deviceState.startedMonoTime, SEGMENT_START_NS)

    state_event = _find_by_which_and_time(events, "selfdriveState", SEGMENT_START_NS + 2)
    state = state_event.selfdriveState
    self.assertIs(state.enabled, False)
    self.assertIs(state.active, False)
    self.assertEqual(state.state, "disabled")
    self.assertEqual(state.alertStatus, "critical")
    self.assertEqual(state.alertSize, "full")
    self.assertEqual(state.alertText1, "Sentry alarm")
    self.assertEqual(state.alertText2, "Motion detected while parked")

    car_event = _find_by_which_and_time(events, "carParams", SEGMENT_START_NS + 3)
    self.assertEqual(car_event.carParams.carFingerprint, "TESLA_MODEL_S_HW1")

    times = [e.logMonoTime for e in events]
    self.assertEqual(times, sorted(times))

  def test_event_kind_warning_sets_user_prompt(self):
    events = _parse_patched(patch_qlog_bytes(_build_qlog(), event_kind="warning"))
    state_event = _find_by_which_and_time(events, "selfdriveState", SEGMENT_START_NS + 2)
    state = state_event.selfdriveState
    self.assertEqual(state.alertStatus, "userPrompt")
    self.assertEqual(state.alertSize, "mid")
    self.assertEqual(state.alertText1, "Sentry warning")
    self.assertEqual(state.alertText2, "Motion detected while parked")

  def test_event_kind_none_sets_normal(self):
    events = _parse_patched(patch_qlog_bytes(_build_qlog(), event_kind=None))
    state_event = _find_by_which_and_time(events, "selfdriveState", SEGMENT_START_NS + 2)
    state = state_event.selfdriveState
    self.assertEqual(state.alertStatus, "normal")
    self.assertEqual(state.alertSize, "none")
    self.assertEqual(state.alertText1, "Sentry mode")
    self.assertEqual(state.alertText2, "Recording while parked")

  def test_existing_car_params_preserved(self):
    events = [
      _make_init_event(),
      _make_sentinel_event(SEGMENT_START_NS, "startOfSegment"),
      _make_car_params_event(fingerprint="ORIGINAL"),
      _make_sentinel_event(SEGMENT_END_NS, "endOfSegment"),
    ]
    parsed = _parse_patched(patch_qlog_bytes(
      _build_qlog(events),
      event_kind="alarm",
      car_fingerprint="TESLA_MODEL_S_HW1",
    ))
    car_events = [e for e in parsed if e.which() == "carParams"]
    self.assertEqual(len(car_events), 1)
    self.assertEqual(car_events[0].carParams.carFingerprint, "ORIGINAL")

  def test_no_gps_event_without_coordinates(self):
    events = _parse_patched(patch_qlog_bytes(_build_qlog(), latitude=None, longitude=None, event_kind="alarm"))
    self.assertFalse(any(e.which() == "gpsLocationExternal" for e in events))

  def test_patch_qlog_file_writes_atomic_output(self):
    with tempfile.TemporaryDirectory() as tmp:
      tmp_path = Path(tmp)
      src = tmp_path / "src.qlog.zst"
      dst = tmp_path / "nested" / "dst.qlog.zst"
      src.write_bytes(_build_qlog())

      result = patch_qlog_file(
        str(src),
        str(dst),
        latitude=52.16,
        longitude=11.63,
        event_kind="alarm",
        car_fingerprint="TESLA_MODEL_S_HW1",
      )
      self.assertIs(result, True)
      self.assertTrue(dst.exists())
      self.assertFalse((tmp_path / "nested" / "dst.qlog.zst.tmp").exists())

      events = _parse_patched(dst.read_bytes())
    self.assertTrue(any(e.which() == "gpsLocationExternal" for e in events))
    self.assertTrue(any(e.which() == "carParams" and e.carParams.carFingerprint == "TESLA_MODEL_S_HW1" for e in events))

  def test_truncated_zstd_tolerated(self):
    compressed = _build_qlog()
    truncated = compressed[:max(1, len(compressed) - 7)]
    try:
      patched = patch_qlog_bytes(
        truncated,
        latitude=52.16,
        longitude=11.63,
        event_kind="warning",
        car_fingerprint="TESLA_MODEL_S_HW1",
      )
    except ValueError:
      return
    events = _parse_patched(patched)
    self.assertTrue(events)
    self.assertTrue(any(e.which() == "initData" for e in events))

  def test_start_of_route_sentinel_used_as_segment_start(self):
    segment_start_ns = 5_100_300_000
    events = [
      _make_init_event(),
      _make_sentinel_event(segment_start_ns, "startOfRoute"),
      _make_device_state_event(segment_start_ns + 100_000),
      _make_selfdrive_state_event(segment_start_ns + 200_000),
      _make_sentinel_event(SEGMENT_END_NS, "endOfSegment"),
    ]
    parsed = _parse_patched(patch_qlog_bytes(
      _build_qlog(events),
      latitude=52.16,
      longitude=11.63,
      event_kind="alarm",
    ))

    gps_event = _find_by_which_and_time(parsed, "gpsLocationExternal", segment_start_ns)
    gps = gps_event.gpsLocationExternal
    expected_unix_ms = (INIT_WALL_NS + (segment_start_ns - INIT_MONO_NS)) // 1_000_000
    self.assertEqual(gps.unixTimestampMillis, expected_unix_ms)

    device_event = _find_by_which_and_time(parsed, "deviceState", segment_start_ns + 1)
    self.assertEqual(device_event.deviceState.startedMonoTime, segment_start_ns)

  def test_truncated_zstd_logs_warning_while_patching(self):
    compressed = _build_qlog()
    truncated = compressed + compressed[:max(1, len(compressed) - 7)]
    with self.assertLogs("openpilot.sunnypilot.sentry.qlog_patch", level=logging.WARNING) as cm:
      patched = patch_qlog_bytes(
        truncated,
        latitude=52.16,
        longitude=11.63,
        event_kind="warning",
        car_fingerprint="TESLA_MODEL_S_HW1",
      )
    self.assertTrue(patched)
    self.assertTrue(any(record.levelno == logging.WARNING for record in cm.records))
    events = _parse_patched(patched)
    self.assertTrue(events)
    self.assertTrue(any(e.which() == "initData" for e in events))

  def test_empty_qlog_raises_value_error(self):
    empty = zstd.ZstdCompressor(level=3).compress(b"")
    with self.assertRaises(ValueError):
      patch_qlog_bytes(empty, event_kind="alarm")

  def test_read_position_fused_str(self):
    params = FakeParams({"LastGPSPositionFused": json.dumps({"latitude": 52.16, "longitude": 11.63})})
    position = read_position(params)
    if position is None:
      self.fail("expected a position")
    self.assertAlmostEqual(position[0], 52.16, places=7)
    self.assertAlmostEqual(position[1], 11.63, places=7)

  def test_read_position_fused_bytes(self):
    params = FakeParams({"LastGPSPositionFused": json.dumps({"latitude": 48.1, "longitude": 11.5}).encode()})
    position = read_position(params)
    if position is None:
      self.fail("expected a position")
    self.assertAlmostEqual(position[0], 48.1, places=7)
    self.assertAlmostEqual(position[1], 11.5, places=7)

  def test_read_position_fallback_json_bytes(self):
    params = FakeParams({
      "LastGPSPositionFused": "not json",
      "LastGPSPosition": json.dumps({"latitude": 40.0, "longitude": -74.0}).encode(),
    })
    position = read_position(params)
    if position is None:
      self.fail("expected a position")
    self.assertAlmostEqual(position[0], 40.0, places=7)
    self.assertAlmostEqual(position[1], -74.0, places=7)

  def test_read_position_fallback_capnp_event(self):
    event = log.Event.new_message()
    event.logMonoTime = SEGMENT_START_NS
    gps = event.init("gpsLocationExternal")
    gps.latitude = 52.16
    gps.longitude = 11.63
    gps.hasFix = True

    params = FakeParams({
      "LastGPSPositionFused": b"{invalid",
      "LastGPSPosition": event.to_bytes(),
    })
    position = read_position(params)
    if position is None:
      self.fail("expected a position")
    self.assertAlmostEqual(position[0], 52.16, places=7)
    self.assertAlmostEqual(position[1], 11.63, places=7)

  def test_read_position_missing_returns_none(self):
    self.assertIsNone(read_position(FakeParams()))

  def test_read_car_fingerprint_missing_returns_none(self):
    self.assertIsNone(read_car_fingerprint(FakeParams()))

  def test_read_car_fingerprint_from_car_params(self):
    try:
      from opendbc.car import structs
    except Exception:
      self.skipTest("opendbc unavailable")

    raw = structs.CarParams.new_message(carFingerprint="TESLA_MODEL_S_HW1").to_bytes()
    params = FakeParams({"CarParamsPersistent": raw})
    self.assertEqual(read_car_fingerprint(params), "TESLA_MODEL_S_HW1")


if __name__ == "__main__":
  unittest.main()
