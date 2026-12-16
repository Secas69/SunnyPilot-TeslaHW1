import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpilot.sunnypilot.sentry.status import (RESUME_SKEW_NS, TTL_NS, StatusPublisher,
                                                heartbeat_dir, make_state, read_heartbeat,
                                                write_heartbeat)


class FakeParams:
  def __init__(self):
    self.data = {}
    self.put_calls = []
    self.fail_put = False

  def get(self, key, block=False, return_default=False):
    return self.data.get(key)

  def put(self, key, dat, block=False):
    if self.fail_put:
      raise RuntimeError("put failed")
    self.data[key] = dat
    self.put_calls.append((key, dat, block))


class TestStatus(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  def use_shm_root(self):
    root = self.tmp_path / "shm"
    self.enterContext(patch.dict(os.environ, {"SENTRY_SHM_ROOT": str(root)}))
    return root

  def test_make_state_keys_and_defaults(self):
    state = make_state(state="armed", remaining=120, recording=True, route="r", events=2,
                       pending_upload=1, error="none", ts=12.5)
    assert list(state.keys()) == ["state", "remaining", "recording", "route", "events",
                                  "pending_upload", "error", "ts"]
    assert state == {
      "state": "armed",
      "remaining": 120,
      "recording": True,
      "route": "r",
      "events": 2,
      "pending_upload": 1,
      "error": "none",
      "ts": 12.5,
    }
    defaulted = make_state(state="idle")
    assert defaulted["remaining"] is None
    assert defaulted["route"] is None
    assert defaulted["error"] is None
    assert defaulted["recording"] is False
    assert defaulted["events"] == 0
    assert defaulted["pending_upload"] == 0
    assert isinstance(defaulted["ts"], float)
    assert defaulted["ts"] == round(defaulted["ts"], 3)

  def test_heartbeat_rw_and_validation(self):
    self.use_shm_root()
    root = str(self.tmp_path / "state")
    now = {"mono": 1_000_000_000, "boot": 5_000_000_000}
    def mono():
      return now["mono"]

    def boot_clock():
      return now["boot"]

    def boot():
      return "boot-123"

    assert write_heartbeat({"state": "armed"}, root=root, mono_clock=mono,
                           boot_clock_fn=boot_clock, boot_fn=boot) is True
    hb = read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock, boot_fn=boot)
    assert hb is not None
    assert hb["state"] == "armed"
    assert hb["stamp"] == now["mono"]
    assert hb["bootStamp"] == now["boot"]
    assert hb["boot"] == "boot-123"

    # exactly at TTL is still valid, beyond TTL expired
    now["mono"] += TTL_NS
    now["boot"] += TTL_NS
    assert read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock, boot_fn=boot) is not None
    now["mono"] += 1
    now["boot"] += 1
    assert read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock, boot_fn=boot) is None

    # wrong boot id rejected
    now["mono"] = 1_000_000_000
    now["boot"] = 5_000_000_000
    assert read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock,
                          boot_fn=lambda: "other-boot") is None

    # empty boot id is not written and not accepted
    assert write_heartbeat({"state": "x"}, root=root, mono_clock=mono,
                           boot_clock_fn=boot_clock, boot_fn=lambda: "") is False

    # resume skew larger than 5 ms rejected
    now["mono"] = 1_000_000_000 + 100_000_000
    now["boot"] = 5_000_000_000 + 100_000_000 + RESUME_SKEW_NS + 1
    assert read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock, boot_fn=boot) is None
    now["boot"] = 5_000_000_000 + 100_000_000 + RESUME_SKEW_NS
    assert read_heartbeat(root=root, mono_clock=mono, boot_clock_fn=boot_clock, boot_fn=boot) is not None

  def test_heartbeat_missing_or_corrupt(self):
    self.use_shm_root()
    root = str(self.tmp_path / "state")
    assert read_heartbeat(root=root, boot_fn=lambda: "b") is None
    path = os.path.join(heartbeat_dir(root), "status.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
      f.write("not json")
    assert read_heartbeat(root=root, boot_fn=lambda: "b") is None

  def test_heartbeat_dir_namespace(self):
    self.enterContext(patch.dict(os.environ, {"SENTRY_SHM_ROOT": str(self.tmp_path)}))
    a = heartbeat_dir("/a")
    b = heartbeat_dir("/b")
    assert a != b
    assert os.path.dirname(a) == str(self.tmp_path)
    assert os.path.basename(a).startswith("sunnypilot-sentry-")
    assert len(os.path.basename(a)) == len("sunnypilot-sentry-") + 24

  def test_publisher_throttle_and_heartbeat(self):
    self.use_shm_root()
    params = FakeParams()
    wall = {"t": 100.0}
    mono = {"t": 1_000_000_000}
    boot = {"t": 2_000_000_000}
    hb_root = str(self.tmp_path / "heartbeat-root")
    pub = StatusPublisher(
      params,
      param_key="SentryState",
      throttle_s=1.0,
      clock=lambda: wall["t"],
      mono_clock=lambda: mono["t"],
      boot_clock_fn=lambda: boot["t"],
      boot_fn=lambda: "boot-a",
      heartbeat_root=hb_root,
    )
    assert pub.current() is None

    payload = {"state": "armed", "remaining": 60, "recording": False, "route": "r",
               "events": 1, "pending_upload": 2, "error": None}
    pub.publish(payload)
    assert len(params.put_calls) == 1
    key, state, block = params.put_calls[0]
    assert key == "SentryState"
    assert block is False
    assert state["state"] == "armed"
    assert state["ts"] == 100.0
    assert pub.current() == state
    hb1 = read_heartbeat(root=hb_root, mono_clock=lambda: mono["t"],
                         boot_clock_fn=lambda: boot["t"], boot_fn=lambda: "boot-a")
    assert hb1 is not None and hb1["state"] == "armed"
    assert hb1["stamp"] == mono["t"]

    # same payload within throttle: param not rewritten, heartbeat still updated
    wall["t"] = 100.5
    mono["t"] += 50_000_000
    boot["t"] += 50_000_000
    pub.publish(payload)
    assert len(params.put_calls) == 1
    hb2 = read_heartbeat(root=hb_root, mono_clock=lambda: mono["t"],
                         boot_clock_fn=lambda: boot["t"], boot_fn=lambda: "boot-a")
    assert hb2 is not None and hb2["stamp"] == mono["t"]
    assert hb2["stamp"] > hb1["stamp"]

    # a changed payload within the throttle window waits until the throttle elapsed
    wall["t"] = 100.7
    mono["t"] += 20_000_000
    boot["t"] += 20_000_000
    changed = dict(payload, state="alarm", remaining=10)
    pub.publish(changed)
    assert len(params.put_calls) == 1

    wall["t"] = 102.0
    mono["t"] += 1_300_000_000
    boot["t"] += 1_300_000_000
    pub.publish(changed)
    assert len(params.put_calls) == 2
    assert params.data["SentryState"]["state"] == "alarm"
    assert params.data["SentryState"]["ts"] == 102.0

    # same payload once throttle elapsed is still not rewritten (write only on change)
    wall["t"] = 103.5
    pub.publish(changed)
    assert len(params.put_calls) == 2
    assert params.data["SentryState"]["ts"] == 102.0

    # another change within the throttle window waits until the throttle elapsed
    changed_again = dict(changed, state="armed", remaining=None)
    wall["t"] = 102.4
    pub.publish(changed_again)
    assert len(params.put_calls) == 2
    wall["t"] = 103.6
    mono["t"] += 700_000_000
    boot["t"] += 700_000_000
    pub.publish(changed_again)
    assert len(params.put_calls) == 3
    assert params.data["SentryState"]["state"] == "armed"
    assert params.data["SentryState"]["ts"] == 103.6

  def test_publisher_handles_unexpected_payload_keys(self):
    self.use_shm_root()
    params = FakeParams()
    hb_root = str(self.tmp_path / "hb")
    pub = StatusPublisher(params, clock=lambda: 5.0, mono_clock=lambda: 1, boot_clock_fn=lambda: 1,
                          boot_fn=lambda: "b", heartbeat_root=hb_root)
    pub.publish({"state": "armed", "unexpected_key": 1})
    assert params.put_calls and params.data["SentryState"]["state"] == "armed"
    hb = read_heartbeat(root=hb_root, mono_clock=lambda: 1,
                        boot_clock_fn=lambda: 1, boot_fn=lambda: "b")
    assert hb is not None and hb["state"] == "armed"

  def test_publisher_swallows_param_errors(self):
    self.use_shm_root()
    params = FakeParams()
    params.fail_put = True
    hb_root = str(self.tmp_path / "hb")
    pub = StatusPublisher(params, mono_clock=lambda: 1, boot_clock_fn=lambda: 1,
                          boot_fn=lambda: "b", heartbeat_root=hb_root)
    pub.publish({"state": "armed"})
    assert pub.current() is None
    hb = read_heartbeat(root=hb_root, mono_clock=lambda: 1,
                        boot_clock_fn=lambda: 1, boot_fn=lambda: "b")
    assert hb is not None and hb["state"] == "armed"


if __name__ == "__main__":
  unittest.main()
