"""Sentry event index stored as a small JSON file in the sentry state directory."""
from __future__ import annotations

import json
import os
import tempfile
import time
import uuid
from collections.abc import Iterable
from contextlib import contextmanager

try:
  import fcntl
except ImportError:
  fcntl = None

MAX_EVENTS = 64
EVENTS_FILE = "events.json"
KINDS = ("warning", "alarm", "battery")
_HEX = "0123456789abcdef"


def state_root() -> str:
  env_root = os.getenv("SENTRY_STATE_ROOT")
  if env_root:
    return env_root
  try:
    from openpilot.common.hardware import PC
    from openpilot.common.hardware.hw import Paths
    if not PC:
      return "/data/sunnypilot/sentry"
    return os.path.join(Paths.comma_home(), "sunnypilot", "sentry")
  except Exception:
    return os.path.join(os.path.expanduser("~"), "sunnypilot", "sentry")


def _is_int(value) -> bool:
  return isinstance(value, int) and not isinstance(value, bool)


def _valid_event_id(value) -> bool:
  return isinstance(value, str) and len(value) == 32 and all(c in _HEX for c in value)


def _valid_event(entry) -> bool:
  if not isinstance(entry, dict):
    return False
  if not _valid_event_id(entry.get("eventId")):
    return False
  if entry.get("kind") not in KINDS:
    return False
  wall = entry.get("wallTimeNs")
  mono = entry.get("monoTimeNs")
  if not _is_int(wall) or wall < 0:
    return False
  if not _is_int(mono) or mono < 0:
    return False
  if not isinstance(entry.get("route"), str):
    return False
  segments = entry.get("segments")
  if not isinstance(segments, list):
    return False
  if not all(_is_int(s) and s >= 0 for s in segments):
    return False
  if not isinstance(entry.get("uploaded"), bool):
    return False
  return True


def _normalize_event(entry: dict) -> dict:
  return {
    "eventId": entry["eventId"],
    "kind": entry["kind"],
    "wallTimeNs": entry["wallTimeNs"],
    "monoTimeNs": entry["monoTimeNs"],
    "route": entry["route"],
    "segments": list(entry["segments"]),
    "uploaded": entry["uploaded"],
  }


class EventIndex:
  def __init__(self, root: str | None = None, *, wall_clock=time.time_ns,
               mono_clock=time.monotonic_ns, id_factory=None):
    self.root = root if root is not None else state_root()
    self.path = os.path.join(self.root, EVENTS_FILE)
    self._wall_clock = wall_clock
    self._mono_clock = mono_clock
    self._id_factory = id_factory if id_factory is not None else (lambda: uuid.uuid4().hex)

  @contextmanager
  def _locked(self):
    if fcntl is None:
      yield
      return
    os.makedirs(self.root, exist_ok=True)
    lock_path = os.path.join(self.root, ".events.lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
      fcntl.flock(fd, fcntl.LOCK_EX)
      yield
    finally:
      try:
        fcntl.flock(fd, fcntl.LOCK_UN)
      finally:
        os.close(fd)

  def load(self) -> dict:
    try:
      with open(self.path, encoding="utf-8") as f:
        raw = json.load(f)
    except Exception:
      return {"version": 1, "events": []}
    if not isinstance(raw, dict):
      return {"version": 1, "events": []}
    raw_events = raw.get("events")
    if not isinstance(raw_events, list):
      return {"version": 1, "events": []}
    events = []
    for entry in raw_events:
      if _valid_event(entry):
        events.append(_normalize_event(entry))
    return {"version": 1, "events": events}

  def save(self, data: dict) -> None:
    os.makedirs(self.root, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{EVENTS_FILE}.", suffix=".tmp", dir=self.root)
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, separators=(",", ":"), sort_keys=False))
      os.replace(tmp_path, self.path)
    except BaseException:
      try:
        if os.path.exists(tmp_path):
          os.unlink(tmp_path)
      except OSError:
        pass
      raise

  def record(self, kind: str, route: str, segments, *, event_id: str | None = None,
             wall_time_ns: int | None = None, mono_time_ns: int | None = None,
             uploaded: bool = False) -> dict:
    if kind not in KINDS:
      raise ValueError(f"invalid sentry event kind: {kind!r}")
    if segments is None or isinstance(segments, (str, bytes)):
      raise ValueError("segments must be an iterable of non-negative integers")
    if _is_int(segments) and not isinstance(segments, bool):
      raw_segments = [segments]
    else:
      try:
        raw_segments = list(segments)
      except TypeError as e:
        raise ValueError("segments must be an iterable of non-negative integers") from e
    clean_segments = []
    for s in raw_segments:
      if not _is_int(s) or s < 0:
        raise ValueError(f"invalid segment: {s!r}")
      clean_segments.append(s)
    clean_segments = sorted(set(clean_segments))

    eid = event_id if event_id is not None else self._id_factory()
    entry = {
      "eventId": str(eid),
      "kind": kind,
      "wallTimeNs": int(wall_time_ns if wall_time_ns is not None else self._wall_clock()),
      "monoTimeNs": int(mono_time_ns if mono_time_ns is not None else self._mono_clock()),
      "route": str(route),
      "segments": clean_segments,
      "uploaded": bool(uploaded),
    }

    with self._locked():
      data = self.load()
      events = data["events"]
      events.append(entry)
      if len(events) > MAX_EVENTS:
        order = sorted(range(len(events)), key=lambda i: events[i]["wallTimeNs"])
        drop = set(order[:len(events) - MAX_EVENTS])
        events = [e for i, e in enumerate(events) if i not in drop]
      self.save({"version": 1, "events": events})
    return entry

  def mark_uploaded(self, event_id: str) -> bool:
    with self._locked():
      data = self.load()
      changed = False
      for event in data["events"]:
        if event["eventId"] == event_id and not event["uploaded"]:
          event["uploaded"] = True
          changed = True
      if changed:
        self.save(data)
    return changed

  def delete(self, event_id: str) -> bool:
    with self._locked():
      data = self.load()
      events = [e for e in data["events"] if e["eventId"] != event_id]
      removed = len(events) != len(data["events"])
      if removed:
        self.save({"version": 1, "events": events})
    return removed

  def mark_uploaded_many(self, event_ids: Iterable[str]) -> list[str]:
    try:
      wanted = set(event_ids)
    except TypeError:
      return []
    if not wanted:
      return []
    with self._locked():
      data = self.load()
      changed: list[str] = []
      for event in data["events"]:
        eid = event["eventId"]
        if eid in wanted and not event["uploaded"]:
          event["uploaded"] = True
          changed.append(eid)
      if changed:
        self.save(data)
    return changed

  def recent_battery(self, now_ns: int | None = None,
                     window_ns: int = 3600 * 1_000_000_000) -> bool:
    now = int(now_ns if now_ns is not None else self._wall_clock())
    for event in self.load()["events"]:
      if event["kind"] == "battery":
        age = now - event["wallTimeNs"]
        if 0 <= age <= window_ns:
          return True
    return False

  def snapshot(self) -> dict:
    data = self.load()
    pending = sum(1 for e in data["events"] if not e["uploaded"] and e.get("kind") != "battery")
    return {"version": 1, "events": data["events"], "pending": pending}
