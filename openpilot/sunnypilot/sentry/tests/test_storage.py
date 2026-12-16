import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpilot.sunnypilot.sentry import storage
from openpilot.sunnypilot.sentry.storage import EventIndex, MAX_EVENTS


def _clock_seq(values):
  it = iter(values)
  return lambda: next(it)


class TestStorage(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  def test_record_load_and_lookup(self):
    idx = EventIndex(str(self.tmp_path), wall_clock=lambda: 1000, mono_clock=lambda: 2000,
                     id_factory=lambda: "a" * 32)
    entry = idx.record("warning", "route-a", [2, 1, 2], uploaded=False)
    self.assertEqual(entry, {
      "eventId": "a" * 32,
      "kind": "warning",
      "wallTimeNs": 1000,
      "monoTimeNs": 2000,
      "route": "route-a",
      "segments": [1, 2],
      "uploaded": False,
    })
    data = idx.load()
    self.assertEqual(data, {"version": 1, "events": [entry]})
    self.assertIs(idx.mark_uploaded("a" * 32), True)
    self.assertIs(idx.mark_uploaded("a" * 32), False)
    self.assertIs(idx.load()["events"][0]["uploaded"], True)
    self.assertIs(idx.delete("a" * 32), True)
    self.assertIs(idx.delete("a" * 32), False)
    self.assertEqual(idx.load()["events"], [])

  def test_invalid_kind_and_segments(self):
    idx = EventIndex(str(self.tmp_path))
    with self.assertRaises(ValueError):
      idx.record("bogus", "r", [0])
    with self.assertRaises(ValueError):
      idx.record("alarm", "r", [-1])
    with self.assertRaises(ValueError):
      idx.record("alarm", "r", [True])

  def test_mark_uploaded_many(self):
    idx = EventIndex(str(self.tmp_path), id_factory=iter(["a" * 32, "b" * 32, "c" * 32]).__next__)
    idx.record("warning", "r1", [0])
    idx.record("alarm", "r1", [1])
    idx.record("battery", "r2", [2], uploaded=True)
    changed = idx.mark_uploaded_many(["a" * 32, "c" * 32, "missing"])
    self.assertEqual(changed, ["a" * 32])
    events = {e["eventId"]: e for e in idx.load()["events"]}
    self.assertIs(events["a" * 32]["uploaded"], True)
    self.assertIs(events["b" * 32]["uploaded"], False)
    self.assertIs(events["c" * 32]["uploaded"], True)
    self.assertEqual(idx.mark_uploaded_many(["a" * 32]), [])

  def test_cap_keeps_newest_stable_ties(self):
    idx = EventIndex(str(self.tmp_path))
    ids = []
    for i in range(MAX_EVENTS + 5):
      eid = f"{i:032x}"
      ids.append(eid)
      idx.record("warning", "r", [i], event_id=eid, wall_time_ns=100 + i)
    events = idx.load()["events"]
    self.assertEqual(len(events), MAX_EVENTS)
    self.assertEqual([e["eventId"] for e in events], ids[5:])

    tie_idx = EventIndex(str(self.tmp_path / "ties"))
    for i in range(MAX_EVENTS + 3):
      tie_idx.record("warning", "r", [0], event_id=f"{i:032x}", wall_time_ns=50)
    tie_events = tie_idx.load()["events"]
    self.assertEqual(len(tie_events), MAX_EVENTS)
    # stable ties drop the earliest inserted entries
    self.assertEqual([e["eventId"] for e in tie_events], [f"{i:032x}" for i in range(3, MAX_EVENTS + 3)])

  def test_corrupt_and_malformed_recovery(self):
    idx = EventIndex(str(self.tmp_path))
    self.assertEqual(idx.load(), {"version": 1, "events": []})
    idx.path = str(self.tmp_path / "events.json")
    with open(idx.path, "w", encoding="utf-8") as f:
      f.write("{not json")
    self.assertEqual(idx.load(), {"version": 1, "events": []})

    good = {
      "eventId": "0123456789abcdef0123456789abcdef",
      "kind": "alarm",
      "wallTimeNs": 10,
      "monoTimeNs": 20,
      "route": "route",
      "segments": [0, 1],
      "uploaded": False,
    }
    bad = [
      "not-a-dict",
      {**good, "eventId": "ABC"},
      {**good, "eventId": "A" * 32},
      {**good, "kind": "other"},
      {**good, "wallTimeNs": -1},
      {**good, "monoTimeNs": True},
      {**good, "route": 5},
      {**good, "segments": [0, "1"]},
      {**good, "uploaded": 1},
    ]
    with open(idx.path, "w", encoding="utf-8") as f:
      json.dump({"version": 1, "events": [good, *bad]}, f)
    self.assertEqual(idx.load()["events"], [good])

  def test_atomic_save_no_temp_leftovers(self):
    idx = EventIndex(str(self.tmp_path))
    idx.record("warning", "r", [0])
    entries = sorted(name for name in os.listdir(self.tmp_path) if name not in (".events.lock", storage.EVENTS_FILE))
    self.assertEqual(entries, [])
    self.assertIn(storage.EVENTS_FILE, os.listdir(self.tmp_path))
    with open(idx.path, encoding="utf-8") as f:
      self.assertNotIn(" ", f.read())

    def boom(*args, **kwargs):
      raise OSError("replace failed")

    with patch.object(storage.os, "replace", boom):
      with self.assertRaises(OSError):
        idx.save({"version": 1, "events": []})
    self.assertTrue(set(os.listdir(self.tmp_path)) <= {".events.lock", storage.EVENTS_FILE})
    self.assertFalse(any(name.endswith(".tmp") for name in os.listdir(self.tmp_path)))

  def test_recent_battery_window(self):
    idx = EventIndex(str(self.tmp_path))
    idx.record("warning", "r", [0], wall_time_ns=1_000)
    self.assertIs(idx.recent_battery(now_ns=1_500, window_ns=1_000), False)
    idx.record("battery", "r", [0], wall_time_ns=2_000)
    self.assertIs(idx.recent_battery(now_ns=1_999, window_ns=1_000), False)
    self.assertIs(idx.recent_battery(now_ns=2_000, window_ns=1_000), True)
    self.assertIs(idx.recent_battery(now_ns=3_000, window_ns=1_000), True)
    self.assertIs(idx.recent_battery(now_ns=3_001, window_ns=1_000), False)
    self.assertIs(idx.recent_battery(now_ns=5_000, window_ns=10_000), True)

  def test_snapshot_pending(self):
    idx = EventIndex(str(self.tmp_path))
    self.assertEqual(idx.snapshot(), {"version": 1, "events": [], "pending": 0})
    idx.record("warning", "r", [0])
    idx.record("alarm", "r", [1], uploaded=True)
    idx.record("battery", "r", [])
    snap = idx.snapshot()
    self.assertEqual(snap["pending"], 1)
    self.assertEqual(len(snap["events"]), 3)

  def test_mutations_leave_no_temp_files(self):
    idx = EventIndex(str(self.tmp_path), id_factory=lambda: "a" * 32)
    idx.record("warning", "r", [0])
    idx.mark_uploaded("a" * 32)
    idx.mark_uploaded_many(["a" * 32])
    idx.delete("a" * 32)
    leftovers = [name for name in os.listdir(self.tmp_path) if name.endswith(".tmp")]
    self.assertEqual(leftovers, [])
    self.assertTrue(set(os.listdir(self.tmp_path)) <= {".events.lock", storage.EVENTS_FILE})
    self.assertIn(storage.EVENTS_FILE, os.listdir(self.tmp_path))

  def test_state_root_env_override(self):
    override = self.tmp_path / "override"
    with patch.dict(os.environ, {"SENTRY_STATE_ROOT": str(override)}):
      self.assertEqual(storage.state_root(), str(override))
      self.assertEqual(EventIndex().root, str(override))


if __name__ == "__main__":
  unittest.main()
