"""Sentry status state parameter and shared-memory heartbeat helpers."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time

from .storage import state_root

TTL_NS = 1_500_000_000
RESUME_SKEW_NS = 5_000_000
PARAM_KEY = "SentryState"
HEARTBEAT_FILE = "status.json"


def boot_id() -> str:
  try:
    with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as f:
      return f.read().strip()
  except Exception:
    return ""


def boot_clock() -> int:
  fn = getattr(time, "clock_gettime_ns", None)
  clk = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
  if fn is not None and clk is not None:
    try:
      return fn(clk)
    except OSError:
      return time.monotonic_ns()
  return time.monotonic_ns()


def heartbeat_dir(root: str | None = None) -> str:
  shm_base = os.getenv("SENTRY_SHM_ROOT")
  if not shm_base:
    try:
      from openpilot.common.hardware.hw import Paths
      shm_base = Paths.shm_path()
    except Exception:
      shm_base = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
  namespace_source = root if root is not None else state_root()
  namespace = hashlib.sha256(str(namespace_source).encode()).hexdigest()[:24]
  return os.path.join(shm_base, f"sunnypilot-sentry-{namespace}")


def write_heartbeat(payload: dict, *, root: str | None = None,
                    mono_clock=time.monotonic_ns, boot_clock_fn=boot_clock,
                    boot_fn=boot_id) -> bool:
  try:
    value = dict(payload)
    value["stamp"] = mono_clock()
    value["bootStamp"] = boot_clock_fn()
    value["boot"] = boot_fn()
    if not value["boot"]:
      return False
    directory = heartbeat_dir(root)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
      os.chmod(directory, 0o700)
    except OSError:
      pass
    fd, tmp_path = tempfile.mkstemp(prefix=".status.", suffix=".tmp", dir=directory)
    try:
      with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(value, separators=(",", ":"), sort_keys=False))
      os.replace(tmp_path, os.path.join(directory, HEARTBEAT_FILE))
    except BaseException:
      try:
        if os.path.exists(tmp_path):
          os.unlink(tmp_path)
      except OSError:
        pass
      raise
    return True
  except OSError:
    return False
  except Exception:
    return False


def read_heartbeat(*, root: str | None = None, mono_clock=time.monotonic_ns,
                   boot_clock_fn=boot_clock, boot_fn=boot_id) -> dict | None:
  try:
    path = os.path.join(heartbeat_dir(root), HEARTBEAT_FILE)
    with open(path, encoding="utf-8") as f:
      data = json.load(f)
    if not isinstance(data, dict):
      return None
    boot = data.get("boot")
    expected_boot = boot_fn()
    if not isinstance(boot, str) or not boot or not expected_boot or boot != expected_boot:
      return None
    stamp = data.get("stamp")
    boot_stamp = data.get("bootStamp")
    if not isinstance(stamp, int) or isinstance(stamp, bool):
      return None
    if not isinstance(boot_stamp, int) or isinstance(boot_stamp, bool):
      return None
    mono_age = mono_clock() - stamp
    boot_age = boot_clock_fn() - boot_stamp
    if not (0 <= mono_age <= TTL_NS):
      return None
    if not (0 <= boot_age <= TTL_NS):
      return None
    if abs(boot_age - mono_age) > RESUME_SKEW_NS:
      return None
    return data
  except Exception:
    return None


def make_state(*, state: str, remaining: int | None = None, recording: bool = False,
               route: str | None = None, events: int = 0, pending_upload: int = 0,
               error: str | None = None, ts: float | None = None) -> dict:
  ts_value = round(time.time(), 3) if ts is None else float(ts)  # noqa: TID251
  return {
    "state": str(state),
    "remaining": None if remaining is None else int(remaining),
    "recording": bool(recording),
    "route": None if route is None else str(route),
    "events": int(events),
    "pending_upload": int(pending_upload),
    "error": None if error is None else str(error),
    "ts": ts_value,
  }


class StatusPublisher:
  def __init__(self, params, *, root: str | None = None, param_key: str = PARAM_KEY,
               throttle_s: float = 1.0, clock=time.time, mono_clock=time.monotonic_ns,  # noqa: TID251
               boot_clock_fn=boot_clock, boot_fn=boot_id, heartbeat_root: str | None = None):
    self.params = params
    self.root = root
    self.param_key = param_key
    self.throttle_s = float(throttle_s)
    self.clock = clock
    self.mono_clock = mono_clock
    self.boot_clock_fn = boot_clock_fn
    self.boot_fn = boot_fn
    self.heartbeat_root = heartbeat_root
    self._last_payload: dict | None = None
    self._last_param_at: float | None = None
    self._current: dict | None = None

  def publish(self, payload: dict) -> None:
    now = self.clock()
    fields = dict(payload)
    fields["ts"] = now
    try:
      state = make_state(**fields)
    except TypeError:
      state = make_state(state=str(fields.get("state", "unknown")), ts=now)
    write_heartbeat(state, root=self.heartbeat_root, mono_clock=self.mono_clock,
                    boot_clock_fn=self.boot_clock_fn, boot_fn=self.boot_fn)
    without_ts = {k: v for k, v in state.items() if k != "ts"}
    changed = self._last_payload != without_ts
    due = self._last_param_at is None or (now - self._last_param_at) >= self.throttle_s
    if changed and due:
      try:
        self.params.put(self.param_key, state, block=False)
        self._last_payload = without_ts
        self._last_param_at = now
        self._current = dict(state)
      except Exception:
        pass

  def current(self) -> dict | None:
    return None if self._current is None else dict(self._current)
