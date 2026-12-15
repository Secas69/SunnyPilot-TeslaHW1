"""Sentry runtime daemon: authority gates, arming policy, events, status and park ring maintenance."""

from __future__ import annotations

import math
import os
import re
import signal
import sys
import threading
import time

from . import ring
from .policy import Decision, Inputs, MotionSample, SentryPolicy, Settings
from .status import StatusPublisher, boot_clock, make_state
from .storage import EventIndex, state_root

TICK_SECONDS = 0.1
DEVICE_TTL_NS = 1_500_000_000
PERIPHERAL_TTL_NS = 1_500_000_000
PANDA_TTL_NS = 300_000_000
SAMPLE_TTL_NS = 500_000_000
RESUME_SKEW_NS = 5_000_000
BATTERY_WARNING_TENTHS = 2
BATTERY_RECOVERED_TENTHS = 4
BATTERY_HOLD_NS = 60_000_000_000
BATTERY_CRITICAL_HOLD_NS = 10_000_000_000
BATTERY_REPEAT_NS = 3_600_000_000_000
BATTERY_CUTOFF_TENTHS = 118
MAINTENANCE_INTERVAL_NS = 1_000_000_000
SENSITIVITY_DEFAULT = 40
WARNING_DEFAULT = 10
KEEP_MINUTES_DEFAULT = 10

_ROUTE_RE = re.compile(r"^[0-9a-f]{8}--[0-9a-f]{10}$")


def default_log_root() -> str:
  try:
    from openpilot.common.hardware.hw import Paths
    return Paths.log_root()
  except Exception:
    return os.environ.get("SENTRY_LOG_ROOT", "/data/media/0/realdata")


def _log_exception(msg: str) -> None:
  try:
    from openpilot.common.swaglog import cloudlog
    cloudlog.exception(msg)
    return
  except ImportError:
    pass
  except Exception:
    pass
  try:
    print(msg, file=sys.stderr)
  except Exception:
    pass


def _raw_param(params, key, default=None):
  try:
    return params.get(key, return_default=True)
  except TypeError:
    try:
      return params.get(key)
    except Exception:
      return default
  except Exception:
    return default


def _bool_param(params, key, default=False) -> bool:
  value = _raw_param(params, key, None)
  if value is None:
    return bool(default)
  if isinstance(value, bool):
    return value
  if isinstance(value, (bytes, bytearray)):
    try:
      text = bytes(value).decode("utf-8", "replace").strip().lower()
    except Exception:
      return bool(default)
    return text in ("1", "true", "yes", "on")
  if isinstance(value, str):
    return value.strip().lower() in ("1", "true", "yes", "on")
  if isinstance(value, int):
    return value != 0
  return bool(default)


def _int_param(params, key, default, lo, hi) -> int:
  value = _raw_param(params, key, None)
  if value is None:
    raw = default
  elif isinstance(value, bool):
    raw = default
  elif isinstance(value, (bytes, bytearray)):
    try:
      raw = int(bytes(value).decode("utf-8", "replace").strip())
    except (TypeError, ValueError):
      raw = default
  else:
    try:
      raw = int(value)
    except (TypeError, ValueError, OverflowError):
      raw = default
  return max(lo, min(hi, raw))


class SentryRuntime:
  def __init__(self, params, messages, *, mono_clock=time.monotonic_ns, boot_clock_fn=None,
               wall_clock=time.time_ns, root: str | None = None, log_root: str | None = None,
               index=None, publisher=None, get_xattr=None, set_xattr=None, remove_xattr=None):
    self.params = params
    self.messages = messages
    self.mono_clock = mono_clock
    self.boot_clock_fn = boot_clock if boot_clock_fn is None else boot_clock_fn
    self.wall_clock = wall_clock
    self.log_root = log_root if log_root is not None else (root if root is not None else default_log_root())
    self.root = self.log_root
    self._state_root = root if root is not None else state_root()
    self.index = EventIndex(self._state_root) if index is None else index
    self.publisher = publisher
    self.get_xattr = get_xattr
    self.set_xattr = set_xattr
    self.remove_xattr = remove_xattr
    self._ignored_routes: set[str] = self._snapshot_stale_routes()

    self.policy = SentryPolicy()
    self.last_settings_key = None
    self.device_after_mono_ns = mono_clock()
    self.sensor_after_mono_ns = self.device_after_mono_ns
    self.last_pair_offset_ns: int | None = None
    self.last_sample_ns = 0
    self.battery_low_since: int | None = None
    self.battery_warned = False
    self.power: tuple[int | None, int | None] = (None, None)
    self.error: str | None = None
    self._events: list[dict] = []
    self._pending = 0
    self.last_maintenance_ns = -(1 << 62)

  @staticmethod
  def _paths_have_lock(paths) -> bool:
    for path in paths:
      try:
        if any(str(entry).endswith(".lock") for entry in os.listdir(path)):
          return True
      except OSError:
        continue
    return False

  def _snapshot_stale_routes(self) -> set[str]:
    routes: dict[str, list[str]] = {}
    try:
      for _, route, _, path in ring.iter_segments(self.log_root):
        routes.setdefault(route, []).append(path)
    except Exception:
      return set()
    ignored: set[str] = set()
    for route, paths in routes.items():
      try:
        marked = any(ring.is_park_segment(path, root=self.log_root, get_xattr=self.get_xattr)
                     for path in paths)
      except Exception:
        marked = False
      if not marked and not self._paths_have_lock(paths):
        ignored.add(route)
    return ignored

  def _clocks(self) -> tuple[int, int] | None:
    before = self.mono_clock()
    boot = self.boot_clock_fn()
    after = self.mono_clock()
    if after < before or after - before > RESUME_SKEW_NS:
      self.device_after_mono_ns = after
      self.sensor_after_mono_ns = after
      self.last_pair_offset_ns = None
      self.policy = SentryPolicy(self.policy.settings)
      return None
    offset = boot - (before + after) // 2
    if self.last_pair_offset_ns is not None and abs(offset - self.last_pair_offset_ns) > RESUME_SKEW_NS:
      self.device_after_mono_ns = after
      self.sensor_after_mono_ns = after
      self.last_pair_offset_ns = None
      self.policy = SentryPolicy(self.policy.settings)
    self.last_pair_offset_ns = offset
    return after, boot

  def _fresh(self, name: str, *, now_mono_ns: int, now_boot_ns: int, ttl_ns: int,
             boot_stamped: bool) -> bool:
    sm = self.messages
    seen = bool(sm.seen[name])
    alive = bool(sm.alive[name])
    valid = bool(sm.valid[name])
    stamp = int(sm.logMonoTime[name])
    receipt = int(sm.recv_time[name] * 1e9)
    if not (seen and alive and valid and stamp > 0 and receipt > 0):
      return False
    age = (now_boot_ns - stamp) if boot_stamped else (now_mono_ns - stamp)
    return 0 <= age <= ttl_ns and 0 <= now_mono_ns - receipt <= ttl_ns

  def _authority(self) -> tuple[bool, bool, bool, bool, int]:
    self.power = (None, None)
    clocks = self._clocks()
    if clocks is None:
      return False, False, False, False, self.mono_clock()
    now_ns, boot_ns = clocks
    sm = self.messages
    params = self.params

    fallback_offroad = bool(_bool_param(params, "IsOffroad") and not _bool_param(params, "DoShutdown"))
    try:
      pandas = sm["pandaStates"]
      known = bool(pandas) and all(str(p.pandaType) != "unknown" for p in pandas)
      ignition_off = known and not any(bool(p.ignitionLine or p.ignitionCan) for p in pandas)

      try:
        started = bool(sm["deviceState"].started)
      except (AttributeError, KeyError, TypeError, ValueError):
        started = False
      offroad = _bool_param(params, "IsOffroad") and not _bool_param(params, "DoShutdown") and not started

      device_ok = (self._fresh("deviceState", now_mono_ns=now_ns, now_boot_ns=boot_ns,
                               ttl_ns=DEVICE_TTL_NS, boot_stamped=False) and
                   int(sm.logMonoTime["deviceState"]) > self.device_after_mono_ns and not started)
      panda_fresh = self._fresh("pandaStates", now_mono_ns=now_ns, now_boot_ns=boot_ns,
                                ttl_ns=PANDA_TTL_NS, boot_stamped=True)
      device_fresh = bool(known and device_ok and panda_fresh)

      peripheral = sm["peripheralState"]
      voltage_fresh = (self._fresh("peripheralState", now_mono_ns=now_ns, now_boot_ns=boot_ns,
                                   ttl_ns=PERIPHERAL_TTL_NS, boot_stamped=True) and
                       str(peripheral.pandaType) != "unknown")
      voltage_mv = int(peripheral.voltage)
      if voltage_fresh:
        self.power = (round(voltage_mv / 100), BATTERY_CUTOFF_TENTHS)
      else:
        self.power = (None, None)
      voltage_ok = bool(voltage_fresh and voltage_mv > BATTERY_CUTOFF_TENTHS * 100 and
                        int(sm["deviceState"].carBatteryCapacityUwh) > 0)
      return bool(offroad), bool(ignition_off), bool(voltage_ok), bool(device_fresh), now_ns
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
      return fallback_offroad, False, False, False, now_ns

  def _sample(self, now_ns: int) -> MotionSample | None:
    sm = self.messages
    try:
      if not (sm.updated["accelerometer"] and sm.seen["accelerometer"] and
              sm.alive["accelerometer"] and sm.valid["accelerometer"]):
        return None
      event = sm["accelerometer"]
      stamp = int(event.timestamp)
      envelope = int(sm.logMonoTime["accelerometer"])
      receipt = int(sm.recv_time["accelerometer"] * 1e9)
      if (stamp <= max(self.last_sample_ns, self.sensor_after_mono_ns) or
          not 0 < stamp <= envelope <= now_ns or
          now_ns - stamp > SAMPLE_TTL_NS or now_ns - envelope > SAMPLE_TTL_NS or
          not 0 <= now_ns - receipt <= SAMPLE_TTL_NS):
        return None
      values = tuple(float(v) for v in event.acceleration.v)
      if len(values) != 3 or any(not math.isfinite(v) for v in values):
        return None
      sample = MotionSample(stamp / 1e9, values)
      self.last_sample_ns = stamp
      return sample
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
      return None

  def _current_route_param(self) -> str | None:
    raw = _raw_param(self.params, "CurrentRoute", None)
    route = None
    if isinstance(raw, (bytes, bytearray)):
      try:
        route = bytes(raw).decode("utf-8", "replace")
      except Exception:
        route = None
    elif isinstance(raw, str):
      route = raw
    if isinstance(route, str):
      candidate = route.strip()
      if _ROUTE_RE.match(candidate):
        return candidate
    return None

  def _park_route(self) -> str | None:
    candidate = self._current_route_param()
    if candidate and candidate not in self._ignored_routes:
      return candidate
    try:
      for _, route, _, _ in ring.iter_segments(self.log_root):
        if route not in self._ignored_routes:
          return route
    except Exception:
      return None
    return None

  def _current_route(self) -> str | None:
    return self._park_route()

  def _refresh_events(self) -> None:
    try:
      self._events = self.index.load()["events"]
    except Exception as e:
      _log_exception("sentry runtime refresh events failed")
      self.error = str(e)[:200]

  def _battery_warning(self, parked: bool, now_ns: int) -> None:
    voltage, cutoff = self.power
    if not parked or voltage is None or cutoff is None:
      self.battery_low_since = None
      return
    if voltage >= cutoff + BATTERY_RECOVERED_TENTHS:
      self.battery_warned = False
    if voltage > cutoff + BATTERY_WARNING_TENTHS or self.battery_warned:
      self.battery_low_since = None
      return
    if self.battery_low_since is None:
      self.battery_low_since = now_ns
    hold = BATTERY_CRITICAL_HOLD_NS if voltage <= cutoff else BATTERY_HOLD_NS
    if now_ns - self.battery_low_since < hold:
      return
    self.battery_warned = True
    self.battery_low_since = None
    try:
      if self.index.recent_battery(self.wall_clock()):
        return
    except Exception as e:
      self.error = str(e)[:200]
      return
    try:
      route = self._park_route()
      self.index.record("battery", route or "", [], wall_time_ns=self.wall_clock(), mono_time_ns=now_ns)
    except Exception as e:
      self.error = str(e)[:200]
      return
    self._refresh_events()

  def tick(self) -> Decision:
    self.messages.update(0)
    params = self.params
    sens = _int_param(params, "SentrySensitivity", SENSITIVITY_DEFAULT, 5, 1000)
    warn = _int_param(params, "SentryWarningTenths", WARNING_DEFAULT, 1, 100)
    key = (sens, warn)
    if key != self.last_settings_key:
      self.policy = SentryPolicy(Settings(sensitivity=sens / 1000.0, warning_time_seconds=warn / 10.0))
      self.last_settings_key = key

    active = _bool_param(params, "SentryEnabled")
    offroad, ignition_off, voltage_ok, device_fresh, now_ns = self._authority()
    sample = self._sample(now_ns) if active else None
    sm = self.messages
    try:
      sample_pending = bool(not sm.updated["accelerometer"] and sm.seen["accelerometer"] and
                            sm.alive["accelerometer"] and sm.valid["accelerometer"])
    except Exception:
      sample_pending = False
    decision = self.policy.update(now_ns / 1e9, Inputs(active, offroad, voltage_ok, device_fresh,
                                                       ignition_off, sample, sample_pending))

    route = self._park_route()
    seg = ring.current_segment(self.log_root, route) if route else None

    if decision.event in ("warning", "alarm"):
      segments = sorted({max(0, seg - 1), seg, seg + 1}) if seg is not None else []
      try:
        self.index.record(decision.event, route or "", segments,
                          wall_time_ns=self.wall_clock(), mono_time_ns=now_ns)
      except Exception as e:
        self.error = str(e)[:200]
      self._refresh_events()
      try:
        ring.sync_event_marks(self.log_root, self._events, set_xattr=self.set_xattr, get_xattr=self.get_xattr)
      except Exception as e:
        self.error = str(e)[:200]

    self._battery_warning(active and offroad and ignition_off and device_fresh, now_ns)

    if now_ns - self.last_maintenance_ns >= MAINTENANCE_INTERVAL_NS:
      self.last_maintenance_ns = now_ns
      route = self._park_route()
      try:
        if route:
          ring.mark_park_route(self.log_root, route, set_xattr=self.set_xattr, get_xattr=self.get_xattr)
          self._refresh_events()
          ring.sync_event_marks(self.log_root, self._events, set_xattr=self.set_xattr,
                                get_xattr=self.get_xattr)
          keep_minutes = ring.clamp_keep_minutes(
            _int_param(params, "SentryKeepMinutes", KEEP_MINUTES_DEFAULT, 5, 60))
          ring.cleanup_park_segments(self.log_root, keep_minutes, now=self.wall_clock() / 1e9,
                                     get_xattr=self.get_xattr, remove_xattr=self.remove_xattr)
          self._refresh_events()
          self._pending = len(ring.list_keep_segments(self.log_root, get_xattr=self.get_xattr))
      except Exception as e:
        _log_exception("sentry runtime maintenance failed")
        self.error = str(e)[:200]

    if self.publisher is not None:
      try:
        payload = make_state(state=decision.state, remaining=decision.seconds_remaining,
                             recording=bool(active and offroad), route=route,
                             events=len(self._events), pending_upload=self._pending,
                             error=self.error)
        self.publisher.publish(payload)
      except Exception as e:
        self.error = str(e)[:200]

    return decision

  def close(self) -> None:
    sockets = getattr(self.messages, "sock", {})
    try:
      handles = sockets.values()
    except AttributeError:
      return
    for socket in handles:
      close = getattr(socket, "close", None)
      if callable(close):
        try:
          close()
        except Exception:
          pass


def main() -> None:
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  stop = threading.Event()
  previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
  for number in previous:
    signal.signal(number, lambda _signal, _frame: stop.set())

  params = Params()
  runtime = None
  try:
    params.put_bool("SentryParked", True, block=True)
    root = state_root()
    log_root = default_log_root()
    index = EventIndex(root)
    publisher = StatusPublisher(params, root=root)
    messages = messaging.SubMaster(["accelerometer", "deviceState", "pandaStates", "peripheralState"])
    runtime = SentryRuntime(params, messages, root=root, log_root=log_root, index=index, publisher=publisher)

    while not stop.is_set():
      started = time.monotonic()
      try:
        runtime.tick()
      except Exception:
        cloudlog.exception("sentry runtime tick failed")
      stop.wait(max(0.0, TICK_SECONDS - (time.monotonic() - started)))
  finally:
    if runtime is not None:
      try:
        runtime.close()
      except Exception:
        pass
    try:
      params.remove("SentryParked")
    except Exception:
      pass
    for number, handler in previous.items():
      signal.signal(number, handler)


if __name__ == "__main__":
  main()
