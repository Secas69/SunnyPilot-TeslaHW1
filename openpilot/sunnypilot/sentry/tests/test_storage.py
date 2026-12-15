import json
import os

import pytest

from openpilot.sunnypilot.sentry import storage
from openpilot.sunnypilot.sentry.storage import EventIndex, MAX_EVENTS


def _clock_seq(values):
  it = iter(values)
  return lambda: next(it)


def test_record_load_and_lookup(tmp_path):
  idx = EventIndex(tmp_path, wall_clock=lambda: 1000, mono_clock=lambda: 2000,
                   id_factory=lambda: "a" * 32)
  entry = idx.record("warning", "route-a", [2, 1, 2], uploaded=False)
  assert entry == {
    "eventId": "a" * 32,
    "kind": "warning",
    "wallTimeNs": 1000,
    "monoTimeNs": 2000,
    "route": "route-a",
    "segments": [1, 2],
    "uploaded": False,
  }
  data = idx.load()
  assert data == {"version": 1, "events": [entry]}
  assert idx.mark_uploaded("a" * 32) is True
  assert idx.mark_uploaded("a" * 32) is False
  assert idx.load()["events"][0]["uploaded"] is True
  assert idx.delete("a" * 32) is True
  assert idx.delete("a" * 32) is False
  assert idx.load()["events"] == []


def test_invalid_kind_and_segments(tmp_path):
  idx = EventIndex(tmp_path)
  with pytest.raises(ValueError):
    idx.record("bogus", "r", [0])
  with pytest.raises(ValueError):
    idx.record("alarm", "r", [-1])
  with pytest.raises(ValueError):
    idx.record("alarm", "r", [True])


def test_mark_uploaded_many(tmp_path):
  idx = EventIndex(tmp_path, id_factory=iter(["a" * 32, "b" * 32, "c" * 32]).__next__)
  idx.record("warning", "r1", [0])
  idx.record("alarm", "r1", [1])
  idx.record("battery", "r2", [2], uploaded=True)
  changed = idx.mark_uploaded_many(["a" * 32, "c" * 32, "missing"])
  assert changed == ["a" * 32]
  events = {e["eventId"]: e for e in idx.load()["events"]}
  assert events["a" * 32]["uploaded"] is True
  assert events["b" * 32]["uploaded"] is False
  assert events["c" * 32]["uploaded"] is True
  assert idx.mark_uploaded_many(["a" * 32]) == []


def test_cap_keeps_newest_stable_ties(tmp_path):
  idx = EventIndex(tmp_path)
  ids = []
  for i in range(MAX_EVENTS + 5):
    eid = f"{i:032x}"
    ids.append(eid)
    idx.record("warning", "r", [i], event_id=eid, wall_time_ns=100 + i)
  events = idx.load()["events"]
  assert len(events) == MAX_EVENTS
  assert [e["eventId"] for e in events] == ids[5:]

  tie_idx = EventIndex(tmp_path / "ties")
  for i in range(MAX_EVENTS + 3):
    tie_idx.record("warning", "r", [0], event_id=f"{i:032x}", wall_time_ns=50)
  tie_events = tie_idx.load()["events"]
  assert len(tie_events) == MAX_EVENTS
  # stable ties drop the earliest inserted entries
  assert [e["eventId"] for e in tie_events] == [f"{i:032x}" for i in range(3, MAX_EVENTS + 3)]


def test_corrupt_and_malformed_recovery(tmp_path):
  idx = EventIndex(tmp_path)
  assert idx.load() == {"version": 1, "events": []}
  idx.path = tmp_path / "events.json"
  with open(idx.path, "w", encoding="utf-8") as f:
    f.write("{not json")
  assert idx.load() == {"version": 1, "events": []}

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
  assert idx.load()["events"] == [good]


def test_atomic_save_no_temp_leftovers(tmp_path, monkeypatch):
  idx = EventIndex(tmp_path)
  idx.record("warning", "r", [0])
  entries = sorted(name for name in os.listdir(tmp_path) if name not in (".events.lock", storage.EVENTS_FILE))
  assert entries == []
  assert storage.EVENTS_FILE in os.listdir(tmp_path)
  with open(idx.path, encoding="utf-8") as f:
    assert " " not in f.read()

  def boom(*args, **kwargs):
    raise OSError("replace failed")

  monkeypatch.setattr(storage.os, "replace", boom)
  with pytest.raises(OSError):
    idx.save({"version": 1, "events": []})
  assert set(os.listdir(tmp_path)) <= {".events.lock", storage.EVENTS_FILE}
  assert not any(name.endswith(".tmp") for name in os.listdir(tmp_path))


def test_recent_battery_window(tmp_path):
  idx = EventIndex(tmp_path)
  idx.record("warning", "r", [0], wall_time_ns=1_000)
  assert idx.recent_battery(now_ns=1_500, window_ns=1_000) is False
  idx.record("battery", "r", [0], wall_time_ns=2_000)
  assert idx.recent_battery(now_ns=1_999, window_ns=1_000) is False
  assert idx.recent_battery(now_ns=2_000, window_ns=1_000) is True
  assert idx.recent_battery(now_ns=3_000, window_ns=1_000) is True
  assert idx.recent_battery(now_ns=3_001, window_ns=1_000) is False
  assert idx.recent_battery(now_ns=5_000, window_ns=10_000) is True


def test_snapshot_pending(tmp_path):
  idx = EventIndex(tmp_path)
  assert idx.snapshot() == {"version": 1, "events": [], "pending": 0}
  idx.record("warning", "r", [0])
  idx.record("alarm", "r", [1], uploaded=True)
  idx.record("battery", "r", [])
  snap = idx.snapshot()
  assert snap["pending"] == 1
  assert len(snap["events"]) == 3


def test_mutations_leave_no_temp_files(tmp_path):
  idx = EventIndex(tmp_path, id_factory=lambda: "a" * 32)
  idx.record("warning", "r", [0])
  idx.mark_uploaded("a" * 32)
  idx.mark_uploaded_many(["a" * 32])
  idx.delete("a" * 32)
  leftovers = [name for name in os.listdir(tmp_path) if name.endswith(".tmp")]
  assert leftovers == []
  assert set(os.listdir(tmp_path)) <= {".events.lock", storage.EVENTS_FILE}
  assert storage.EVENTS_FILE in os.listdir(tmp_path)


def test_state_root_env_override(tmp_path, monkeypatch):
  monkeypatch.setenv("SENTRY_STATE_ROOT", str(tmp_path / "override"))
  assert storage.state_root() == str(tmp_path / "override")
  assert EventIndex().root == str(tmp_path / "override")
