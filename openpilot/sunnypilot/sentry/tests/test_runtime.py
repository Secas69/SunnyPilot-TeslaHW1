import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from openpilot.sunnypilot.sentry import ring
from openpilot.sunnypilot.sentry.runtime import (
  BATTERY_REPEAT_NS, DEVICE_TTL_NS, PANDA_TTL_NS, SAMPLE_TTL_NS,
  SentryRuntime, _bool_param, _int_param,
)
from openpilot.sunnypilot.sentry.storage import EventIndex

ROUTE = "0000001a--0123456789"
BASE_NS = 100_000_000_000
STEP_NS = 100_000_000


class FakeParams:
  def __init__(self, data=None):
    self.data = dict(data or {})

  def get(self, key, block=False, return_default=False):
    return self.data.get(key)

  def get_bool(self, key, block=False):
    value = self.data.get(key)
    if isinstance(value, (bytes, bytearray)):
      value = bytes(value).decode("utf-8", "replace")
    if isinstance(value, str):
      return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)

  def put(self, key, dat, block=False):
    self.data[key] = dat

  def remove(self, key):
    self.data.pop(key, None)


class FakeSubMaster:
  SERVICES = ("accelerometer", "deviceState", "pandaStates", "peripheralState")

  def __init__(self):
    self.updated = dict.fromkeys(self.SERVICES, False)
    self.seen = dict.fromkeys(self.SERVICES, True)
    self.alive = dict.fromkeys(self.SERVICES, True)
    self.valid = dict.fromkeys(self.SERVICES, True)
    self.logMonoTime = dict.fromkeys(self.SERVICES, 0)
    self.recv_time = dict.fromkeys(self.SERVICES, 0.0)
    self.data: dict[str, Any] = {
      "accelerometer": SimpleNamespace(timestamp=0, acceleration=SimpleNamespace(v=[0.0, 0.0, 9.8])),
      "deviceState": SimpleNamespace(started=False, carBatteryCapacityUwh=1000),
      "pandaStates": [SimpleNamespace(ignitionLine=False, ignitionCan=False, pandaType="panda")],
      "peripheralState": SimpleNamespace(pandaType="panda", voltage=12400),
    }
    self.sock = {}
    self.updates = 0

  def update(self, timeout=0):
    self.updates += 1

  def __getitem__(self, name):
    return self.data[name]


class FakeXattrs:
  def __init__(self):
    self.store = {}

  def get(self, path, name):
    return self.store.get((str(path), name))

  def set(self, path, name, value):
    self.store[(str(path), name)] = bytes(value)

  def remove(self, path, name):
    self.store.pop((str(path), name), None)


class FakePublisher:
  def __init__(self):
    self.payloads = []

  def publish(self, payload):
    self.payloads.append(dict(payload))


class FakeClock:
  def __init__(self, mono_ns=BASE_NS, wall_ns=BASE_NS):
    self.mono_ns = int(mono_ns)
    self.wall_ns = int(wall_ns)

  def mono(self):
    return self.mono_ns

  def boot(self):
    return self.mono_ns

  def wall(self):
    return self.wall_ns

  def advance(self, ns=STEP_NS):
    self.mono_ns += int(ns)
    self.wall_ns += int(ns)

  def advance_wall(self, ns):
    self.wall_ns += int(ns)


class Harness:
  def __init__(self, tmp_path, *, log_root=None, mark_park=True, current_route=None):
    self.root = str(tmp_path)
    self.log_root = str(log_root) if log_root is not None else self.root
    data = {"SentryEnabled": True, "IsOffroad": True}
    if current_route is not None:
      data["CurrentRoute"] = current_route
    self.params = FakeParams(data)
    self.messages = FakeSubMaster()
    self.clock = FakeClock()
    self.xattrs = FakeXattrs()
    self.publisher = FakePublisher()
    self.index = EventIndex(self.root)
    if mark_park:
      for _, _, _, path in ring.iter_segments(self.log_root):
        self.xattrs.set(path, ring.SENTRY_ATTR_NAME, ring.ATTR_VALUE)
    self.runtime = SentryRuntime(
      self.params, self.messages,
      mono_clock=self.clock.mono, boot_clock_fn=self.clock.boot, wall_clock=self.clock.wall,
      root=self.root, log_root=self.log_root, index=self.index, publisher=self.publisher,
      get_xattr=self.xattrs.get, set_xattr=self.xattrs.set, remove_xattr=self.xattrs.remove,
    )

  def set_fresh(self, now=None):
    now = self.clock.mono_ns if now is None else now
    for name in ("deviceState", "pandaStates", "peripheralState"):
      self.messages.logMonoTime[name] = now
      self.messages.recv_time[name] = now / 1e9

  def tick(self, *, advance_ns=STEP_NS, sample=True, z=9.8, stamps=None):
    self.clock.advance(advance_ns)
    now = self.clock.mono_ns
    self.set_fresh(now)
    if stamps:
      for name, stamp in stamps.items():
        self.messages.logMonoTime[name] = stamp
    if sample:
      self.messages.updated["accelerometer"] = True
      event = self.messages.data["accelerometer"]
      event.timestamp = now
      event.acceleration.v = [0.0, 0.0, float(z)]
      self.messages.logMonoTime["accelerometer"] = now
      self.messages.recv_time["accelerometer"] = now / 1e9
    else:
      self.messages.updated["accelerometer"] = False
    return self.runtime.tick()


def make_segments(root, indices=(0, 1, 2), route=ROUTE):
  paths = []
  for index in indices:
    path = os.path.join(str(root), f"{route}--{index}")
    os.makedirs(path, exist_ok=True)
    paths.append(path)
  return paths


def arm_runtime(h):
  states = []
  for _ in range(1000):
    decision = h.tick()
    states.append(decision.state)
    if decision.state == "armed":
      return decision, states
  raise AssertionError("runtime did not arm")


def trigger_warning(h):
  events = []
  for index in range(10):
    decision = h.tick(z=10.0 if index % 2 == 0 else 9.8)
    events.append(decision.event)
  assert events[-1] == "warning"
  return events


class TestRuntime(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  def test_bool_and_int_param_parsing(self):
    params = FakeParams({
      "B1": b"1", "B0": b"0", "BTrue": "true", "BFalse": "false",
      "I": b"57", "IStr": "80", "IBool": True,
    })
    self.assertIs(_bool_param(params, "B1"), True)
    self.assertIs(_bool_param(params, "B0"), False)
    self.assertIs(_bool_param(params, "BTrue"), True)
    self.assertIs(_bool_param(params, "BFalse"), False)
    self.assertIs(_bool_param(params, "missing", True), True)
    self.assertEqual(_int_param(params, "I", 40, 5, 1000), 57)
    self.assertEqual(_int_param(params, "IStr", 40, 5, 1000), 80)
    self.assertEqual(_int_param(params, "IBool", 40, 5, 1000), 40)
    self.assertEqual(_int_param(params, "missing", 40, 5, 1000), 40)
    self.assertEqual(_int_param(FakeParams({"I": "9999"}), "I", 40, 5, 1000), 1000)
    self.assertEqual(_int_param(FakeParams({"I": "1"}), "I", 40, 5, 1000), 5)

  def test_arming_requires_ninety_seconds_and_missing_or_stale_samples_rearm(self):
    h = Harness(self.tmp_path)
    _, states = arm_runtime(h)
    self.assertEqual(states[0], "arming")
    self.assertTrue(all(state == "arming" for state in states[:-1]))
    self.assertEqual(states[-1], "armed")
    self.assertEqual(len(states), 901)

    # Feed a sample whose timestamp is older than SAMPLE_TTL_NS.
    h.clock.advance(STEP_NS)
    now = h.clock.mono_ns
    h.set_fresh(now)
    h.messages.updated["accelerometer"] = True
    accel = h.messages.data["accelerometer"]
    accel.timestamp = now - SAMPLE_TTL_NS - 1
    accel.acceleration.v = [0.0, 0.0, 9.8]
    h.messages.logMonoTime["accelerometer"] = now
    h.messages.recv_time["accelerometer"] = now / 1e9
    self.assertEqual(h.runtime.tick().state, "sensor_unavailable")

    # A fresh sample after the unavailable sample starts arming from zero.
    self.assertEqual(h.tick().state, "arming")

    # Stop providing accelerometer updates; pending polls only preserve the countdown until the
    # last sample exceeds 0.5 s and then report sensor_unavailable.
    missing_states = []
    for _ in range(6):
      missing_states.append(h.tick(sample=False).state)
    self.assertIn("sensor_unavailable", missing_states)
    self.assertEqual(missing_states[-1], "sensor_unavailable")

    self.assertEqual(h.tick().state, "arming")
    _, rearm_states = arm_runtime(h)
    self.assertEqual(rearm_states[-1], "armed")
    self.assertTrue(all(state == "arming" for state in rearm_states[:-1]))

  def test_gates_disable_and_fail_closed(self):
    h = Harness(self.tmp_path)
    self.assertEqual(h.tick().state, "arming")

    h.params.data["SentryEnabled"] = False
    self.assertEqual(h.tick().state, "disabled")
    h.params.data["SentryEnabled"] = True
    self.assertEqual(h.tick().state, "arming")

    h.params.data["IsOffroad"] = False
    self.assertEqual(h.tick().state, "disabled_onroad")
    h.params.data["IsOffroad"] = True
    self.assertEqual(h.tick().state, "arming")

    h.messages.data["deviceState"].started = True
    self.assertEqual(h.tick().state, "disabled_onroad")
    h.messages.data["deviceState"].started = False
    self.assertEqual(h.tick().state, "arming")

    h.messages.data["pandaStates"][0].ignitionLine = True
    self.assertEqual(h.tick().state, "disabled_ignition")
    h.messages.data["pandaStates"][0].ignitionLine = False
    h.messages.data["pandaStates"][0].ignitionCan = True
    self.assertEqual(h.tick().state, "disabled_ignition")
    h.messages.data["pandaStates"][0].ignitionCan = False
    self.assertEqual(h.tick().state, "arming")

    h.messages.data["peripheralState"].voltage = 11800
    self.assertEqual(h.tick().state, "low_voltage")
    h.messages.data["peripheralState"].voltage = 12400
    h.messages.data["deviceState"].carBatteryCapacityUwh = 0
    self.assertEqual(h.tick().state, "low_voltage")
    h.messages.data["deviceState"].carBatteryCapacityUwh = 1000
    self.assertEqual(h.tick().state, "arming")

    stale_device = Harness(self.tmp_path / "stale_device")
    now_after = stale_device.clock.mono_ns + 2_000_000_000
    self.assertEqual(
      stale_device.tick(advance_ns=2_000_000_000,
                        stamps={"deviceState": now_after - DEVICE_TTL_NS - 1}).state,
      "unavailable",
    )

    stale_panda = Harness(self.tmp_path / "stale_panda")
    now_after = stale_panda.clock.mono_ns + 2_000_000_000
    self.assertEqual(
      stale_panda.tick(advance_ns=2_000_000_000,
                       stamps={"pandaStates": now_after - PANDA_TTL_NS - 1}).state,
      "unavailable",
    )

  def test_warning_event_marks_route_segments_and_late_segment(self):
    make_segments(self.tmp_path, (0, 1, 2))
    h = Harness(self.tmp_path)
    arm_runtime(h)
    trigger_warning(h)

    events = h.index.load()["events"]
    self.assertEqual(len(events), 1)
    event = events[0]
    self.assertEqual(event["kind"], "warning")
    self.assertEqual(event["route"], ROUTE)
    self.assertEqual(event["segments"], [1, 2, 3])

    p1 = os.path.join(h.root, f"{ROUTE}--1")
    p2 = os.path.join(h.root, f"{ROUTE}--2")
    p3 = os.path.join(h.root, f"{ROUTE}--3")
    self.assertEqual(h.xattrs.get(p1, ring.SENTRY_KEEP_ATTR_NAME), ring.ATTR_VALUE)
    self.assertEqual(h.xattrs.get(p2, ring.SENTRY_KEEP_ATTR_NAME), ring.ATTR_VALUE)
    self.assertFalse(os.path.isdir(p3))

    os.makedirs(p3, exist_ok=True)
    for _ in range(12):
      h.tick(z=9.8)
    self.assertEqual(h.xattrs.get(p3, ring.SENTRY_KEEP_ATTR_NAME), ring.ATTR_VALUE)

  def test_status_payload_fields_and_pending_upload(self):
    make_segments(self.tmp_path, (0, 1, 2))
    h = Harness(self.tmp_path)
    arm_runtime(h)
    trigger_warning(h)
    for _ in range(12):
      h.tick(z=9.8)

    self.assertTrue(h.publisher.payloads)
    payload = h.publisher.payloads[-1]
    self.assertEqual(set(payload.keys()), {
      "state", "remaining", "recording", "route", "events", "pending_upload", "error", "ts",
    })
    keep = ring.list_keep_segments(h.root, get_xattr=h.xattrs.get)
    self.assertEqual(len(keep), 2)
    self.assertEqual(payload["pending_upload"], 2)
    self.assertEqual(payload["events"], 1)
    self.assertEqual(payload["route"], ROUTE)
    self.assertIs(payload["recording"], True)
    self.assertIsNone(payload["error"])
    self.assertIsInstance(payload["ts"], float)

  def test_battery_warning_hold_dedupe_and_recovery(self):
    h = Harness(self.tmp_path)
    h.messages.data["peripheralState"].voltage = 12000

    for _ in range(65):
      h.tick(advance_ns=1_000_000_000)
    events = [event for event in h.index.load()["events"] if event["kind"] == "battery"]
    self.assertEqual(len(events), 1)
    self.assertIs(h.runtime.battery_warned, True)

    # Recovery hysteresis clears battery_warned at >= cutoff + 4 tenths.
    h.messages.data["peripheralState"].voltage = 12300
    h.tick(advance_ns=1_000_000_000)
    self.assertIs(h.runtime.battery_warned, False)
    self.assertIsNone(h.runtime.battery_low_since)

    # A second qualifying low voltage within one hour is suppressed by wall-time dedupe.
    h.messages.data["peripheralState"].voltage = 12000
    for _ in range(65):
      h.tick(advance_ns=1_000_000_000)
    events = [event for event in h.index.load()["events"] if event["kind"] == "battery"]
    self.assertEqual(len(events), 1)
    self.assertIs(h.runtime.battery_warned, True)

    # Outside the repeat window a new battery event is recorded.
    h.clock.advance_wall(BATTERY_REPEAT_NS + 1)
    h.messages.data["peripheralState"].voltage = 12300
    h.tick(advance_ns=1_000_000_000)
    self.assertIs(h.runtime.battery_warned, False)
    h.messages.data["peripheralState"].voltage = 12000
    for _ in range(65):
      h.tick(advance_ns=1_000_000_000)
    events = [event for event in h.index.load()["events"] if event["kind"] == "battery"]
    self.assertEqual(len(events), 2)
    self.assertGreater(events[1]["wallTimeNs"], events[0]["wallTimeNs"])

  def test_maintenance_marks_newest_park_route(self):
    make_segments(self.tmp_path, (0, 1))
    h = Harness(self.tmp_path)
    h.tick()

    for index in (0, 1):
      path = os.path.join(h.root, f"{ROUTE}--{index}")
      self.assertEqual(h.xattrs.get(path, ring.SENTRY_ATTR_NAME), ring.ATTR_VALUE)

  def test_distinct_state_and_log_roots(self):
    state = self.tmp_path / "state"
    realdata = self.tmp_path / "realdata"
    h = Harness(state, log_root=realdata, mark_park=False)
    make_segments(realdata, (0, 1, 2))
    arm_runtime(h)
    trigger_warning(h)
    for _ in range(12):
      h.tick(z=9.8)

    events_path = os.path.join(str(state), "events.json")
    self.assertTrue(os.path.isfile(events_path))
    self.assertFalse(os.path.exists(os.path.join(str(realdata), "events.json")))

    events = h.index.load()["events"]
    self.assertTrue(any(event["kind"] == "warning" and event["route"] == ROUTE for event in events))
    for index in (1, 2):
      path = os.path.join(str(realdata), f"{ROUTE}--{index}")
      self.assertEqual(h.xattrs.get(path, ring.SENTRY_KEEP_ATTR_NAME), ring.ATTR_VALUE)

    keep = ring.list_keep_segments(str(realdata), get_xattr=h.xattrs.get)
    payload = h.publisher.payloads[-1]
    self.assertEqual(payload["pending_upload"], len(keep))
    self.assertEqual(len(keep), 2)

  def test_stale_drive_route_not_marked_or_cleaned(self):
    state = self.tmp_path / "state"
    realdata = self.tmp_path / "realdata"
    old_route = "00000009--aaaaaaaaaa"
    new_route = "0000001a--bbbbbbbbbb"
    old_paths = make_segments(realdata, (0, 1), route=old_route)
    h = Harness(state, log_root=realdata, mark_park=False, current_route=old_route)
    h.tick()
    for path in old_paths:
      self.assertIsNone(h.xattrs.get(path, ring.SENTRY_ATTR_NAME))

    new_paths = make_segments(realdata, (0, 1), route=new_route)
    h.tick(advance_ns=1_000_000_000)
    for path in new_paths:
      self.assertEqual(h.xattrs.get(path, ring.SENTRY_ATTR_NAME), ring.ATTR_VALUE)
    for path in old_paths:
      self.assertIsNone(h.xattrs.get(path, ring.SENTRY_ATTR_NAME))

  def test_restart_during_park_session_keeps_locked_route(self):
    state = self.tmp_path / "state"
    realdata = self.tmp_path / "realdata"
    old_route = "00000009--aaaaaaaaaa"
    park_route = "0000001a--bbbbbbbbbb"
    old_paths = make_segments(realdata, (0, 1), route=old_route)
    park_paths = make_segments(realdata, (2,), route=park_route)
    with open(os.path.join(park_paths[0], "rlog.lock"), "wb"):
      pass
    h = Harness(state, log_root=realdata, mark_park=False, current_route=old_route)
    h.tick()

    for path in park_paths:
      self.assertEqual(h.xattrs.get(path, ring.SENTRY_ATTR_NAME), ring.ATTR_VALUE)
    for path in old_paths:
      self.assertIsNone(h.xattrs.get(path, ring.SENTRY_ATTR_NAME))
    self.assertEqual(h.runtime._park_route(), park_route)


if __name__ == "__main__":
  unittest.main()
