"""Sentry event uploader daemon.

Uploads kept sentry segments (with patched qlogs carrying the event) to the
user's cloud account while respecting the link and daily upload budget.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

try:
  import requests
except Exception:  # pragma: no cover - requests is present on the device
  requests = None

try:
  from requests.exceptions import RequestException
except Exception:  # pragma: no cover
  class RequestException(Exception):
    pass

from openpilot.sunnypilot.dashcam.backend import (BackendProfile, api_host, default_profile,
                                                  detect_backend, is_fresh, legacy_upload_url,
                                                  load_profile, parse_upload_entries, save_profile,
                                                  upload_urls_url)
from openpilot.sunnypilot.sentry import qlog_patch, ring, storage
from openpilot.sunnypilot.sentry.storage import EventIndex

TICK = 1.0
UPLOAD_TIMEOUT = (3, 300)
API_TIMEOUT = 10
RETRY_DELAYS = (30.0, 120.0, 600.0)
CURSOR_PARAM = "SentryUploadCursor"
FILE_ORDER = ("qlog.zst", "fcamera.hevc", "ecamera.hevc", "qcamera.ts", "rlog.zst", "dcamera.hevc")
KNOWN_UPLOAD_FILES = frozenset(FILE_ORDER)
TOKEN_TTL = 30 * 60
QUEUED_WORKER_MARKER = "queued worker"
UNMETERED_NETWORK_TYPES = (1, 6)
PROBE_BACKOFF = 300.0


def is_already_queued(status_code: int, text: str) -> bool:
  return status_code == 403 and QUEUED_WORKER_MARKER in str(text or "").lower()


def url_matches_file(url: str, filename: str) -> bool:
  try:
    last = urlsplit(url).path.rstrip('/').rsplit('/', 1)[-1]
  except (ValueError, TypeError, AttributeError):
    return False
  return last == filename or last not in KNOWN_UPLOAD_FILES


def is_segment_locked(segment_path: str) -> bool:
  try:
    entries = os.listdir(segment_path)
  except OSError:
    return True
  return any(str(entry).endswith(".lock") for entry in entries)


def segment_event_kind(events: list[dict], route: str, seg: int) -> str | None:
  if not isinstance(events, list):
    return None
  warning = False
  for event in events:
    if not isinstance(event, dict):
      continue
    if event.get("route") != route:
      continue
    segments = event.get("segments")
    if not isinstance(segments, (list, tuple)) or seg not in segments:
      continue
    kind = event.get("kind")
    if kind == "alarm":
      return "alarm"
    if kind == "warning":
      warning = True
  return "warning" if warning else None


class SentryUploader:
  def __init__(self, params, dongle_id: str, root: str | None = None, session=None, *,
               now=None, monotonic=time.monotonic, sleep=time.sleep, exit_event=None,
               state_root_override: str | None = None, patch_fn=None, position_fn=None,
               fingerprint_fn=None, token_provider=None, get_xattr=None, set_xattr=None,
               remove_xattr=None, profile: BackendProfile | None = None, link_check=None):
    self.params = params
    self.dongle_id = dongle_id
    if root is not None:
      self.root = root
    else:
      try:
        from openpilot.common.hardware.hw import Paths
        self.root = Paths.log_root()
      except Exception:
        self.root = os.environ.get("SENTRY_LOG_ROOT", "/data/media/0/realdata")

    if session is not None:
      self.session = session
    elif requests is not None:
      self.session = requests.Session()
    else:
      self.session = None

    self._now = now if now is not None else datetime.now
    self._monotonic = monotonic
    self._sleep = sleep
    self._exit_event = exit_event if exit_event is not None else threading.Event()
    self._state_root_override = state_root_override

    self._patch_fn = patch_fn if patch_fn is not None else qlog_patch.patch_qlog_file
    self._position_fn = position_fn if position_fn is not None else qlog_patch.read_position
    self._fingerprint_fn = fingerprint_fn if fingerprint_fn is not None else qlog_patch.read_car_fingerprint
    self._token_provider = token_provider

    self.get_xattr = get_xattr
    self.set_xattr = set_xattr
    self.remove_xattr = remove_xattr
    self.link_check = link_check

    if profile is not None:
      self.profile = profile
    else:
      try:
        self.profile = load_profile(params, time.time())  # noqa: TID251
      except Exception:
        self.profile = None

    self._cached_token: str | None = None
    self._token_at = -1e9
    self._next_probe_at = 0.0

    self.enabled = False
    self.daily_gb = 5
    self._cursor_date = self._today()
    self._cursor_bytes = 0

    # segment path -> monotonic time from which it may be retried
    self._next_retry: dict[str, float] = {}
    self._attempts: dict[str, int] = {}
    self.last_error = ""
    self.last_file = ""

    self.reload_settings()

  # ----- settings / cursor -----
  @staticmethod
  def _as_int(value, default: int) -> int:
    if isinstance(value, bool):
      return int(value)
    try:
      return int(value)
    except (TypeError, ValueError, OverflowError):
      return default

  def _read(self, key: str):
    try:
      value = self.params.get(key, return_default=True)
    except Exception:
      try:
        value = self.params.get(key)
      except Exception:
        return None
    if value is None:
      try:
        value = self.params.get(key)
      except Exception:
        return None
    return value

  def _read_bool(self, key: str, default: bool) -> bool:
    value = self._read(key)
    if value is None:
      return default
    if isinstance(value, bool):
      return value
    if isinstance(value, (int, float)):
      return bool(value)
    if isinstance(value, (bytes, bytearray)):
      return bytes(value) == b"1"
    return str(value) in ("1", "true", "True")

  def _read_int(self, key: str, default: int) -> int:
    return self._as_int(self._read(key), default)

  def _today(self) -> str:
    try:
      return self._now().date().isoformat()
    except Exception:
      return datetime.now().date().isoformat()

  @staticmethod
  def _parse_cursor(raw) -> tuple[str | None, int | None]:
    try:
      data = json.loads(raw) if isinstance(raw, (bytes, bytearray, str)) else raw
      if not isinstance(data, dict):
        return None, None
      date = data.get("date")
      stored_date = date if isinstance(date, str) else None
      stored_bytes = data.get("bytes")
      if (isinstance(stored_bytes, (int, float)) and not isinstance(stored_bytes, bool)
          and stored_bytes >= 0):
        return stored_date, int(stored_bytes)
      return stored_date, None
    except (ValueError, TypeError, AttributeError, UnicodeDecodeError):
      return None, None

  def _reload_cursor(self) -> None:
    today = self._today()
    if self._cursor_date != today:
      self._cursor_date = today
      self._cursor_bytes = 0
    raw = self._read(CURSOR_PARAM)
    if raw is None:
      return
    stored_date, stored_bytes = self._parse_cursor(raw)
    if stored_bytes is None:
      return
    if stored_date == today and stored_bytes > self._cursor_bytes:
      self._cursor_bytes = stored_bytes

  def _write_cursor(self) -> None:
    payload = {"version": 1, "date": self._cursor_date, "bytes": int(self._cursor_bytes)}
    try:
      self.params.put(CURSOR_PARAM, payload, block=False)
    except Exception:
      pass

  def reload_settings(self) -> None:
    self.enabled = self._read_bool("SentryUpload", False)
    self.daily_gb = self._read_int("SentryUploadDailyGB", 5)
    self._reload_cursor()

  def _budget_bytes(self) -> int:
    if self.daily_gb <= 0:
      return 0
    return int(self.daily_gb * 1_000_000_000)

  def _budget_left(self) -> int | None:
    budget = self._budget_bytes()
    if budget <= 0:
      return None
    self._reload_cursor()
    return max(0, budget - self._cursor_bytes)

  # ----- state root / xattr helpers -----
  def _state_root(self) -> str:
    root = self._state_root_override if self._state_root_override is not None else storage.state_root()
    try:
      os.makedirs(root, exist_ok=True)
    except OSError:
      pass
    return root

  def _patched_dir(self, segment_name: str) -> str:
    return os.path.join(self._state_root(), "patched", segment_name)

  def _is_file_uploaded(self, path: str) -> bool:
    try:
      return ring.is_segment_uploaded(path, get_xattr=self.get_xattr)
    except Exception:
      return False

  def _mark_file_uploaded(self, path: str) -> None:
    try:
      if self.set_xattr is not None:
        self.set_xattr(path, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
      else:
        try:
          os.setxattr(path, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
        except (OSError, AttributeError):
          pass
    except OSError:
      pass

  @staticmethod
  def _remove_file(path: str) -> None:
    try:
      if os.path.exists(path):
        os.remove(path)
    except OSError:
      pass

  # ----- token / backend -----
  def _token(self) -> str:
    now_m = self._monotonic()
    if self._cached_token and now_m - self._token_at < TOKEN_TTL:
      return self._cached_token
    try:
      if self._token_provider is not None:
        token = self._token_provider()
      else:
        from openpilot.common.api import Api
        token = Api(self.dongle_id).get_token()
      self._cached_token = str(token) if token else ""
    except Exception:
      self._cached_token = ""
    self._token_at = now_m
    return self._cached_token

  def _invalidate_token(self) -> None:
    self._cached_token = None
    self._token_at = -1e9

  def _refresh_profile(self) -> None:
    now = time.time()  # noqa: TID251
    if self.profile is not None and is_fresh(self.profile, now):
      return
    existing = self.profile
    try:
      loaded = load_profile(self.params, now)
    except Exception:
      loaded = None
    if loaded is not None and is_fresh(loaded, now):
      self.profile = loaded
      return
    base = loaded if loaded is not None else existing
    if base is None:
      try:
        base = default_profile(api_host())
      except Exception:
        base = None
    if base is None:
      return
    if self.profile is None:
      self.profile = base

    probe = None
    try:
      segments = ring.list_keep_segments(self.root, get_xattr=self.get_xattr)
    except Exception:
      segments = []
    for name, _, _, segment_path in segments:
      if os.path.exists(os.path.join(segment_path, "qlog.zst")):
        probe = f"{name}/qlog.zst"
        break
    if probe is None or self.session is None:
      return
    if self._monotonic() < self._next_probe_at:
      return
    token = self._token()
    if not token:
      return
    self._next_probe_at = self._monotonic() + PROBE_BACKOFF
    try:
      detected = detect_backend(self.session, base.host, self.dongle_id, token, probe, now)
    except Exception:
      return
    if detected is None:
      return
    self.profile = detected
    try:
      save_profile(self.params, detected)
    except Exception:
      pass

  # ----- retry bookkeeping -----
  def _schedule_retry(self, segment_path: str) -> None:
    attempts = self._attempts.get(segment_path, 0) + 1
    self._attempts[segment_path] = attempts
    delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
    self._next_retry[segment_path] = self._monotonic() + delay

  def _clear_retry(self, segment_path: str) -> None:
    self._next_retry.pop(segment_path, None)
    self._attempts.pop(segment_path, None)

  def _retry_ready(self, segment_path: str, now_m: float) -> bool:
    ready_at = self._next_retry.get(segment_path)
    return ready_at is None or now_m >= ready_at

  # ----- pending files -----
  def _pending_files(self, segment_path: str) -> list[tuple[str, str]]:
    pending: list[tuple[str, str]] = []
    for filename in FILE_ORDER:
      path = os.path.join(segment_path, filename)
      if not os.path.exists(path):
        continue
      if self._is_file_uploaded(path):
        continue
      pending.append((filename, path))
    return pending

  def pending_count(self) -> int:
    return len(ring.list_keep_segments(self.root, get_xattr=self.get_xattr))

  # ----- requests -----
  def _request_legacy_upload_urls(self, paths: list[str]) -> list[tuple[str | None, dict[str, str]]]:
    assert self.profile is not None
    profile = self.profile
    url = legacy_upload_url(profile.host, self.dongle_id)
    entries: list[tuple[str | None, dict[str, str]]] = []
    for rel_path in paths:
      entry: tuple[str | None, dict[str, str]] = (None, {})
      for attempt in range(2):
        token = self._token()
        params: dict[str, str] = {"path": rel_path}
        headers: dict[str, str] = {}
        if profile.auth == "query":
          params["access_token"] = token
        else:
          headers["Authorization"] = "JWT " + token
        try:
          resp = self.session.get(url, params=params, headers=headers, timeout=API_TIMEOUT)
        except Exception as e:
          self.last_error = str(e)[:200]
          break
        if resp.status_code == 401 and attempt == 0:
          self._invalidate_token()
          continue
        if resp.status_code == 401:
          self.last_error = "upload_url HTTP 401"
          break
        if resp.status_code in (200, 201):
          try:
            payload = resp.json()
          except Exception as e:
            self.last_error = str(e)[:200]
            break
          parsed = list(parse_upload_entries(payload))
          if parsed:
            entry = parsed[0]
        else:
          self.last_error = f"upload_url HTTP {resp.status_code}"
        break
      entries.append(entry)
    return entries

  def _request_upload_urls(self, paths: list[str]) -> list[tuple[str | None, dict[str, str]]] | None:
    if self.profile is None:
      self.last_error = "no backend profile"
      return None
    if not self.profile.batch_ok:
      return self._request_legacy_upload_urls(paths)
    url = upload_urls_url(self.profile.host, self.dongle_id)
    body = {"paths": list(paths), "expiry_days": 7}
    for attempt in range(2):
      token = self._token()
      headers = {"Authorization": "JWT " + token}
      try:
        resp = self.session.post(url, headers=headers, json=body, timeout=API_TIMEOUT)
      except Exception as e:
        self.last_error = str(e)[:200]
        return None
      if resp.status_code == 401:
        if attempt == 0:
          self._invalidate_token()
          continue
        self.last_error = "upload_urls HTTP 401"
        return None
      if resp.status_code in (200, 201):
        try:
          payload = resp.json()
        except Exception as e:
          self.last_error = str(e)[:200]
          return None
        entries = list(parse_upload_entries(payload))[:len(paths)]
        entries += [(None, {})] * (len(paths) - len(entries))
        return entries
      self.last_error = f"upload_urls HTTP {resp.status_code}"
      return None
    return None

  # ----- event index -----
  def route_is_active(self, route_id: str) -> bool:
    try:
      for _, route, _, segment_path in ring.iter_segments(self.root):
        if route != route_id:
          continue
        try:
          entries = os.listdir(segment_path)
        except OSError:
          continue
        if any(str(entry).endswith(".lock") for entry in entries):
          return True
    except Exception:
      pass
    return False

  def finalize_pending_events(self) -> list[str]:
    try:
      index = EventIndex(self._state_root())
      data = index.load()
      ids: list[str] = []
      for event in data.get("events", []):
        if event.get("uploaded"):
          continue
        if event.get("kind") not in ("warning", "alarm"):
          continue
        route = str(event.get("route") or "")
        if not route:
          continue
        if self.route_is_active(route):
          continue
        segments = event.get("segments") or []
        all_done = True
        for s in segments:
          segment_dir = os.path.join(self.root, f"{route}--{s}")
          if not os.path.isdir(segment_dir):
            continue
          if ring.is_segment_uploaded(segment_dir, get_xattr=self.get_xattr):
            continue
          all_done = False
          break
        if all_done:
          ids.append(event["eventId"])
      if ids:
        index.mark_uploaded_many(ids)
      return ids
    except Exception:
      return []

  def _update_event_index(self, route_id: str, seg_index: int, *, route_active=None) -> None:
    try:
      index = EventIndex(self._state_root())
      data = index.load()
      active = self.route_is_active(route_id) if route_active is None else route_active
      ids: list[str] = []
      for event in data.get("events", []):
        if event.get("uploaded"):
          continue
        if event.get("route") != route_id:
          continue
        segments = event.get("segments") or []
        if seg_index not in segments:
          continue
        all_done = True
        for s in segments:
          if s == seg_index:
            continue
          segment_dir = os.path.join(self.root, f"{route_id}--{s}")
          if not os.path.isdir(segment_dir):
            if active:
              all_done = False
              break
            continue
          if ring.is_segment_uploaded(segment_dir, get_xattr=self.get_xattr):
            continue
          all_done = False
          break
        if all_done:
          ids.append(event["eventId"])
      if ids:
        index.mark_uploaded_many(ids)
    except Exception:
      pass

  # ----- segment upload -----
  def _upload_segment(self, name: str, route_id: str, seg_index: int,
                      segment_path: str, pending: list[tuple[str, str]]) -> None:
    patched_path: str | None = None

    qlog_pending = any(filename == "qlog.zst" for filename, _ in pending)
    if qlog_pending:
      original_qlog = os.path.join(segment_path, "qlog.zst")
      patched_path = os.path.join(self._patched_dir(name), "qlog.zst")
      try:
        os.makedirs(os.path.dirname(patched_path), exist_ok=True)
        events = EventIndex(self._state_root()).load().get("events", [])
      except Exception:
        events = []
      try:
        kind = segment_event_kind(events, route_id, seg_index)
      except Exception:
        kind = None
      try:
        position = self._position_fn(self.params)
      except Exception:
        position = None
      if isinstance(position, (tuple, list)) and len(position) >= 2:
        latitude, longitude = position[0], position[1]
      else:
        latitude, longitude = None, None
      try:
        fingerprint = self._fingerprint_fn(self.params)
      except Exception:
        fingerprint = None
      try:
        ok = self._patch_fn(original_qlog, patched_path, latitude=latitude, longitude=longitude,
                            event_kind=kind, car_fingerprint=fingerprint)
      except Exception as e:
        ok = False
        self.last_error = str(e)[:200]
      if not ok:
        if not self.last_error:
          self.last_error = "qlog patch failed"
        self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

    rel_paths = [f"{name}/{filename}" for filename, _ in pending]
    entries = self._request_upload_urls(rel_paths)
    if entries is None:
      if patched_path:
        self._remove_file(patched_path)
      self._schedule_retry(segment_path)
      return

    for (filename, path), (url, entry_headers) in zip(pending, entries, strict=False):
      if self.link_check is not None:
        try:
          ok = bool(self.link_check())
        except Exception:
          ok = False
        if not ok:
          self.last_error = "link no longer allowed"
          if patched_path:
            self._remove_file(patched_path)
          return

      budget_left = self._budget_left()
      if budget_left is not None and budget_left <= 0:
        if patched_path:
          self._remove_file(patched_path)
        return

      if url is None:
        self.last_error = f"no upload url for {filename}"
        if patched_path:
          self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

      if not url_matches_file(url, filename):
        self.last_error = f"upload url does not match {filename}"
        if patched_path:
          self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

      source_path = patched_path if filename == "qlog.zst" else path
      if source_path is None:
        self.last_error = f"missing patched qlog for {filename}"
        self._schedule_retry(segment_path)
        return
      try:
        size = os.path.getsize(source_path)
      except OSError as e:
        self.last_error = str(e)[:200]
        self._schedule_retry(segment_path)
        return

      if size == 0:
        self._mark_file_uploaded(path)
        if filename == "qlog.zst" and patched_path:
          self._remove_file(patched_path)
          patched_path = None
        continue

      if budget_left is not None and size > budget_left:
        self.last_error = "daily budget reached"
        if patched_path:
          self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

      resp = None
      try:
        with open(source_path, "rb") as f:
          headers = dict(entry_headers or {})
          headers["Content-Length"] = str(size)
          resp = self.session.put(url, data=f, headers=headers, timeout=UPLOAD_TIMEOUT)
      except Exception as e:
        self.last_error = str(e)[:200]
        if patched_path:
          self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

      status = resp.status_code
      if status in (200, 201) or is_already_queued(status, getattr(resp, "text", "")):
        self.last_error = ""
        self.last_file = filename
        self._mark_file_uploaded(path)
        if size > 0:
          self._cursor_bytes += size
          self._write_cursor()
        if filename == "qlog.zst" and patched_path:
          self._remove_file(patched_path)
          patched_path = None
        self._attempts.pop(segment_path, None)
        self._next_retry.pop(segment_path, None)
      else:
        self.last_error = f"PUT {filename} HTTP {status}"
        if patched_path:
          self._remove_file(patched_path)
        self._schedule_retry(segment_path)
        return

    try:
      ring.mark_segment_uploaded(segment_path, set_xattr=self.set_xattr,
                                 remove_xattr=self.remove_xattr)
    except (OSError, AttributeError):
      pass
    self._clear_retry(segment_path)
    self._update_event_index(route_id, seg_index)

  # ----- tick -----
  def tick(self, network_type: int, metered: bool) -> None:
    self.reload_settings()
    if not self.enabled:
      return
    self.finalize_pending_events()
    if network_type not in UNMETERED_NETWORK_TYPES or metered:
      return
    budget_left = self._budget_left()
    if budget_left is not None and budget_left <= 0:
      return
    self._refresh_profile()
    if self.profile is None:
      return

    try:
      segments = ring.list_keep_segments(self.root, get_xattr=self.get_xattr)
    except Exception:
      return
    now_m = self._monotonic()
    for name, route_id, seg_index, segment_path in segments:
      if is_segment_locked(segment_path):
        continue
      if not self._retry_ready(segment_path, now_m):
        continue
      pending = self._pending_files(segment_path)
      if not pending:
        if not ring.is_segment_uploaded(segment_path, get_xattr=self.get_xattr):
          try:
            ring.mark_segment_uploaded(segment_path, set_xattr=self.set_xattr,
                                       remove_xattr=self.remove_xattr)
            self._update_event_index(route_id, seg_index)
          except (OSError, AttributeError):
            pass
        continue
      self._upload_segment(name, route_id, seg_index, segment_path, pending)
      return


def main(exit_event=None) -> None:
  import openpilot.cereal.messaging as messaging
  from openpilot.common.params import Params
  from openpilot.common.swaglog import cloudlog

  if exit_event is None:
    exit_event = threading.Event()

  params = Params()
  dongle_id = params.get("DongleId")
  if dongle_id is None:
    cloudlog.info("sentry uploader missing dongle id")
    raise Exception("sentry uploader needs a dongle id")
  if isinstance(dongle_id, bytes):
    dongle_id = dongle_id.decode("utf-8")

  uploader = SentryUploader(params, dongle_id, exit_event=exit_event)
  sm = messaging.SubMaster(['deviceState'], poll='deviceState')

  def current_link_ok():
    sm.update(0)
    if not sm.all_alive():
      return False
    return (int(sm['deviceState'].networkType.raw) in UNMETERED_NETWORK_TYPES
            and not bool(sm['deviceState'].networkMetered))

  uploader.link_check = current_link_ok

  while not exit_event.is_set() and not params.get_bool("DoShutdown"):
    try:
      sm.update(int(TICK * 1000))
      if sm.all_alive():
        network_type = int(sm['deviceState'].networkType.raw)
        metered = bool(sm['deviceState'].networkMetered)
        uploader.tick(network_type, metered)
    except Exception:
      cloudlog.exception("sentry uploader tick failed")


if __name__ == "__main__":
  main()
