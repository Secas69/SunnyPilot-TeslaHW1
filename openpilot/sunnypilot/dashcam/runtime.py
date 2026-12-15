"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Dashcam upload daemon: uploads the full camera and log files of finished segments
to the user's cloud account while keeping every network call bounded by a timeout.
"""
from __future__ import annotations

import json
import os
import time
import threading
from datetime import datetime

import requests

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import PC
from openpilot.common.hardware.hw import Paths
from openpilot.system.loggerd.xattr_cache import setxattr
from openpilot.sunnypilot.dashcam.backend import (BackendProfile, load_profile, save_profile,
                                                  detect_backend, parse_upload_entries, is_invalid_url,
                                                  backend_name, default_profile, is_fresh, api_host,
                                                  upload_urls_url, route_files_url, legacy_upload_url)
from openpilot.sunnypilot.dashcam.selection import (FILE_ORDER, Segment, list_segments, select_segments,
                                                   filter_sentry_current_route, is_sentry_segment,
                                                   include_from_param, effective_include,
                                                   segment_file_candidates, UPLOAD_ATTR_NAME,
                                                   UPLOAD_ATTR_VALUE)
from urllib.parse import urlsplit

TICK = 1.0
UPLOAD_TIMEOUT = (3, 300)      # (connect, read) s; 73 MB at 0.75 MB/s is ~97 s
API_TIMEOUT = 10
BATCH_SIZE = 12
RETRY_DELAYS = (30.0, 120.0, 600.0)
ROUTE_FILES_REFRESH = 10 * 60
PENDING_REFRESH = 30.0
PLAN_REFRESH = 5.0      # s the finished-segment list is reused, so an idle tick does not list /data 1/s
IDLE_REFRESH = 10.0     # s without any candidate file before the routes are scanned again
STATE_PARAM = "DashcamUploadState"
USAGE_PARAM = "DashcamUploadDailyUsage"
BACKEND_PARAM = "DashcamUploadBackend"
CHUNK_SIZE = 256 * 1024
TOKEN_TTL = 30 * 60            # s a device JWT is reused; get_token() mints it for one hour
PAUSE_RETRY = 15 * 60          # s until a paused backend (412/401) is probed again
URLS_BACKOFF = 60.0            # s without asking for upload URLs after a failed request
GIVE_UP_TTL = 6 * 60 * 60      # s a refused or locally unmarkable file is skipped before a new attempt
KNOWN_UPLOAD_FILES = frozenset(FILE_ORDER)

# (url, headers) of one upload slot; (None, {}) when the backend did not hand one out
UploadEntry = tuple[str | None, dict[str, str]]


def url_matches_file(url: str, filename: str) -> bool:
  """Guard against a backend that returns its URLs in another order than the requested paths.

  A URL whose last path segment is a different known file name would upload the content of one file
  under the key of another, so it is rejected. Opaque URLs (last segment is no known file name) are
  accepted, they are the normal case for presigned links.
  """
  try:
    last = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
  except (ValueError, TypeError):
    return False
  return last == filename or last not in KNOWN_UPLOAD_FILES
# a repeated PUT of a file that is already queued is answered with 403 and this body
QUEUED_WORKER_MARKER = "queued worker"

# openpilot.cereal.log.DeviceState.NetworkType: none @0, wifi @1, cell2G..cell5G @2..5, ethernet @6
NETWORK_NONE = 0
UNMETERED_NETWORK_TYPES = (1, 6)


def state_root() -> str:
  env_root = os.getenv("DASHCAM_STATE_ROOT")
  if env_root:
    return env_root
  if not PC:
    return "/data/sunnypilot/dashcam"
  return os.path.join(Paths.comma_home(), "sunnypilot", "dashcam")


def state_dict(*, paused: bool, reason: str, today_bytes: int, budget_bytes: int, date: str,
               uploaded: int, pending: int, last_file: str, last_error: str, last_error_at: float,
               backend_host: str, backend_name: str) -> dict:
  # JSON params have to be written as dicts: Params.put only accepts dict/list for a JSON key
  return {
    "paused": bool(paused),
    "reason": str(reason or ""),
    "today_bytes": max(0, int(today_bytes)),
    "budget_bytes": max(0, int(budget_bytes)),
    "date": str(date or ""),
    "uploaded": max(0, int(uploaded)),
    "pending": max(0, int(pending)),
    "last_file": str(last_file or ""),
    "last_error": str(last_error or ""),
    "last_error_at": max(0.0, float(last_error_at)),
    "backend_host": str(backend_host or ""),
    "backend_name": str(backend_name or ""),
  }


def state_json(**kwargs) -> str:
  return json.dumps(state_dict(**kwargs), separators=(",", ":"))


class DailyUsage:
  def __init__(self, raw=None, now: datetime | None = None):
    now = now if now is not None else datetime.now()
    self.date = now.date().isoformat()
    self.bytes = 0
    if raw is not None:
      try:
        data = json.loads(raw) if isinstance(raw, (bytes, bytearray, str)) else raw
        stored_date = data.get("date")
        stored_bytes = data.get("bytes")
        if isinstance(stored_date, str):
          self.date = stored_date
        if isinstance(stored_bytes, (int, float)) and not isinstance(stored_bytes, bool) and stored_bytes >= 0:
          self.bytes = int(stored_bytes)
      except (ValueError, TypeError, AttributeError):
        self.date = now.date().isoformat()
        self.bytes = 0
    self._roll(now)

  def _roll(self, now: datetime) -> None:
    today = now.date().isoformat()
    if self.date != today:
      self.date = today
      self.bytes = 0

  def add(self, n: int, now: datetime) -> None:
    self._roll(now)
    self.bytes += max(0, int(n))

  def remaining(self, budget_bytes: int, now: datetime) -> int:
    self._roll(now)
    return max(0, int(budget_bytes) - self.bytes)

  def to_dict(self) -> dict:
    return {"date": self.date, "bytes": max(0, int(self.bytes))}

  def to_json(self) -> str:
    return json.dumps(self.to_dict(), separators=(",", ":"))


def throttled_chunks(path: str, rate_bytes_per_s, chunk: int = CHUNK_SIZE,
                     clock=time.monotonic, sleep=time.sleep):
  rate = float(rate_bytes_per_s) if rate_bytes_per_s is not None and rate_bytes_per_s > 0 else None
  t0 = clock()
  sent = 0
  with open(path, "rb") as f:
    while True:
      data = f.read(chunk)
      if not data:
        break
      sent += len(data)
      yield data
      if rate is None:
        continue
      target = sent / rate
      delay = target - (clock() - t0)
      while delay > 0:
        sleep(min(delay, 0.5))
        delay = target - (clock() - t0)


class ThrottledBody:
  """File body for a PUT request that requests can measure.

  requests adds `Transfer-Encoding: chunked` to a bare generator. nginx in front of the upload
  endpoint answers a request that carries both Content-Length and chunked with "400 Bad Request"
  (measured on api.konik.ai), so the body needs a length: a body with __len__ gets a plain
  Content-Length and no chunked encoding.
  """

  def __init__(self, path: str, rate_bytes_per_s, chunk: int = CHUNK_SIZE,
               clock=time.monotonic, sleep=time.sleep):
    self.path = path
    self.rate = rate_bytes_per_s
    self.chunk = chunk
    self._clock = clock
    self._sleep = sleep
    # raises OSError when the file vanished between planning and sending
    self.size = os.path.getsize(path)

  def __len__(self) -> int:
    return self.size

  def __iter__(self):
    return throttled_chunks(self.path, self.rate, self.chunk, self._clock, self._sleep)


def is_already_queued(status_code: int, text: str) -> bool:
  """Konik answers a repeated PUT of the same file with 403 and the body "Queued Worker".

  The file is already in the backend's upload queue in that case, so the upload did happen
  (or is happening) and the file must not be retried or reported as refused.
  """
  return status_code == 403 and QUEUED_WORKER_MARKER in str(text or "").lower()


class DashcamRuntime:
  def __init__(self, params, dongle_id: str, root: str | None = None, session=None,
               now=datetime.now, monotonic=time.monotonic, sleep=time.sleep,
               exit_event: threading.Event | None = None, state_root_override: str | None = None):
    self.params = params
    self.dongle_id = dongle_id
    self.root = root if root is not None else Paths.log_root()
    self.session = session if session is not None else requests.Session()
    self._now = now
    self._monotonic = monotonic
    self._sleep = sleep
    self._exit_event = exit_event if exit_event is not None else threading.Event()
    self._state_root_override = state_root_override

    self.profile = default_profile(api_host())
    self.route_files_available = self.profile.route_files
    self._route_files_disabled = False
    self._cached_token: str | None = None
    self._token_at = -1e9
    self._pause_retry_at = 0.0
    self._urls_backoff_until = -1e9
    self._last_state: dict | None = None
    self._last_network: tuple[int, bool] = (0, False)
    # replaced by main() with a callback that reads deviceState; None in tests
    self.network_state_provider = None

    self.enabled = False
    self.wifi_only = True
    self.daily_gb = 5
    self.rate_mbps = 8
    self.scope = 1
    self.expiry_days = 7
    self.include = include_from_param(None)
    self.record_front = False

    self.usage = DailyUsage(None, self._now())
    self._usage_raw = object()

    self.paused = False
    self.pause_reason = ""
    self.uploaded = 0
    self.pending = 0
    self._pending_at = -1e9
    self.last_file = ""
    self.last_error = ""
    self.last_error_at = 0.0

    # path -> monotonic time from which the file may be tried again
    self.give_up: dict[str, float] = {}
    self._attempts: dict[str, int] = {}
    self._next_retry: dict[str, float] = {}
    self._route_files_cache: dict[str, tuple[float, set[str]]] = {}
    self._plan_cache: tuple[float, list[Segment]] | None = None
    self._plan_filter_key: tuple[bool, bool, str, int] | None = None
    self._idle_until = -1e9

    self.reload_settings()

  # ----- settings -----
  @staticmethod
  def _as_int(value, default: int) -> int:
    if isinstance(value, bool):
      return int(value)
    try:
      return int(value)
    except (TypeError, ValueError):
      return default

  def _read(self, key: str):
    """Read a parameter including its registered default (params_keys.h)."""
    try:
      return self.params.get(key, return_default=True)
    except Exception:
      return None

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

  def reload_settings(self) -> None:
    self.enabled = self._read_bool("DashcamUpload", False)
    self.wifi_only = self._read_bool("DashcamUploadWifiOnly", True)
    self.daily_gb = self._read_int("DashcamUploadDailyGB", 5)
    self.rate_mbps = self._read_int("DashcamUploadRateMBps", 8)
    self.scope = self._read_int("DashcamUploadScope", 1)
    self.expiry_days = self._read_int("DashcamUploadExpiryDays", 7)
    self.include = include_from_param(self._read("DashcamUploadInclude"))
    self.record_front = self._read_bool("RecordFront", False)

    raw_usage = self._read(USAGE_PARAM)
    if raw_usage is not None and raw_usage != self._usage_raw:
      incoming = DailyUsage(raw_usage, self._now())
      if incoming.date != self.usage.date or incoming.bytes > self.usage.bytes:
        self.usage = incoming
        self._usage_raw = raw_usage
      else:
        self.usage._roll(self._now())
    else:
      self.usage._roll(self._now())

  def _budget_bytes(self) -> int:
    """Daily budget in bytes; 0 means "no daily limit" (DashcamUploadDailyGB = 0)."""
    if self.daily_gb <= 0:
      return 0
    return int(self.daily_gb * 1_000_000_000)

  def _budget_left(self) -> int | None:
    """Bytes left today, or None when the user did not set a limit."""
    budget = self._budget_bytes()
    if budget <= 0:
      return None
    return self.usage.remaining(budget, self._now())

  def _link_ok(self, network_type: int, metered: bool) -> bool:
    if network_type == NETWORK_NONE:
      return False
    if not self.wifi_only:
      return True
    return network_type in UNMETERED_NETWORK_TYPES and not metered

  def _link_allows_upload(self) -> bool:
    """Re-check the link in the middle of a batch: a 12 file batch can take many minutes and the
    user must not pay for 73 MB camera files when the link turned metered in the meantime."""
    if self.network_state_provider is not None:
      try:
        self._last_network = self.network_state_provider()
      except Exception:
        cloudlog.exception("dashcam network state read failed")
    network_type, metered = self._last_network
    return self._link_ok(network_type, metered)

  def should_run(self, network_type: int, metered: bool) -> tuple[bool, str]:
    if not self.enabled:
      return False, "disabled"
    if network_type == NETWORK_NONE:
      return False, "offline"
    if not self._link_ok(network_type, metered):
      return False, "metered"
    budget_left = self._budget_left()
    if budget_left is not None and budget_left <= 0:
      return False, "budget"
    if self.paused:
      return False, self.pause_reason
    return True, ""

  # ----- state root and cache -----
  def _state_root(self) -> str:
    root = self._state_root_override if self._state_root_override is not None else state_root()
    try:
      os.makedirs(root, exist_ok=True)
    except OSError:
      pass
    return root

  def _rel(self, path: str) -> str:
    try:
      rel = os.path.relpath(path, self.root)
    except ValueError:
      rel = os.path.basename(path)
    return rel.replace(os.sep, "/")

  # ----- selection -----
  def _current_route(self) -> str:
    raw = self._read("CurrentRoute")
    if isinstance(raw, (bytes, bytearray)):
      try:
        raw = bytes(raw).decode("utf-8", "replace")
      except Exception:
        return ""
    return raw.strip() if isinstance(raw, str) else ""

  def _sentry_parked(self) -> bool:
    return self._read_bool("SentryEnabled", False) and self._read_bool("IsOffroad", False)

  def _segment_is_sentry(self, segment: Segment) -> bool:
    if is_sentry_segment(segment):
      return True
    return bool(self._sentry_parked() and self._current_route() == segment.route_id)

  def plan(self) -> list[Segment]:
    now_m = self._monotonic()
    sentry_enabled = self._read_bool("SentryEnabled", False)
    offroad = self._read_bool("IsOffroad", False)
    current_route = self._current_route() if (sentry_enabled and offroad) else ""
    filter_key = (sentry_enabled, offroad, current_route, self.scope)
    if self._plan_cache is not None and self._plan_filter_key == filter_key and \
       now_m - self._plan_cache[0] < PLAN_REFRESH:
      return self._plan_cache[1]

    segments = list_segments(self.root)
    segments = filter_sentry_current_route(segments, sentry_enabled, offroad, current_route)
    segments = select_segments(segments, self.scope)
    self._plan_cache = (now_m, segments)
    self._plan_filter_key = filter_key
    return segments

  def _segment_candidates(self, segment: Segment, include: dict[str, bool]) -> list[str]:
    if self._segment_is_sentry(segment):
      return []
    candidates = segment_file_candidates(segment, include)
    candidates = [p for p in candidates if not self._given_up(p)]
    if not candidates:
      return []
    if self.route_files_available:
      uploaded = self._route_files_uploaded(segment.route_id)
      if uploaded:
        candidates = [p for p in candidates
                      if os.path.basename(p) not in uploaded and self._rel(p) not in uploaded]
    return candidates

  # ----- backend -----
  def _token(self) -> str:
    now_m = self._monotonic()
    if self._cached_token and now_m - self._token_at < TOKEN_TTL:
      return self._cached_token
    try:
      from openpilot.common.api import Api
      self._cached_token = Api(self.dongle_id).get_token()
    except Exception:
      cloudlog.exception("dashcam token generation failed")
      self._cached_token = None
    self._token_at = now_m
    return self._cached_token or ""

  def _invalidate_token(self) -> None:
    # a 401 means the token is expired or the backend no longer accepts it: mint a fresh one
    self._cached_token = None

  def _auth_headers(self) -> dict[str, str]:
    token = self._token()
    return {"Authorization": "JWT " + token} if token else {}

  def _apply_profile(self, profile: BackendProfile) -> None:
    self.profile = profile
    self.route_files_available = profile.route_files and not self._route_files_disabled

  def refresh_backend(self, force: bool = False) -> None:
    # wall clock on purpose: detected_at is persisted in a param and compared across process restarts
    now = time.time()  # noqa: TID251
    # the in memory profile counts too: if the param cannot be written (e.g. wrong type), a missing
    # cache must not turn into four backend probes every second
    if not force and is_fresh(self.profile, now):
      return

    base = load_profile(self.params, now)
    if not force and is_fresh(base, now):
      self._apply_profile(base)
      return

    segments = self.plan()
    if not segments:
      self._apply_profile(base)
      if force:
        self.paused = False
        self.pause_reason = ""
      return

    probe_path = f"{segments[0].name}/rlog.zst"
    try:
      profile = detect_backend(self.session, base.host, self.dongle_id, self._token(), probe_path, now)
    except Exception:
      cloudlog.exception("dashcam backend detection failed")
      profile = base

    self._apply_profile(profile)
    try:
      save_profile(self.params, profile)
    except Exception:
      cloudlog.exception("dashcam backend save failed")

    if force:
      self.paused = False
      self.pause_reason = ""

  # ----- route files server listing -----
  @staticmethod
  def _parse_route_files(payload) -> set[str]:
    names: set[str] = set()
    items = None
    if isinstance(payload, list):
      items = payload
    elif isinstance(payload, dict):
      for key in ("files", "paths"):
        if isinstance(payload.get(key), list):
          items = payload[key]
          break
    if items is None:
      return names
    for item in items:
      if isinstance(item, str):
        names.add(item)
      elif isinstance(item, dict):
        for key in ("path", "name", "file"):
          value = item.get(key)
          if isinstance(value, str):
            names.add(value)
            break
    return names

  def _route_files_uploaded(self, route_id: str) -> set[str] | None:
    now = time.time()  # noqa: TID251
    cached = self._route_files_cache.get(route_id)
    if cached is not None and now - cached[0] < ROUTE_FILES_REFRESH:
      return cached[1]

    cache_path = os.path.join(self._state_root(), f"route_{route_id}.json")
    try:
      with open(cache_path) as f:
        data = json.load(f)
      fetched_at = float(data.get("fetched_at", 0.0))
      if now - fetched_at < ROUTE_FILES_REFRESH:
        names = {n for n in data.get("files", []) if isinstance(n, str)}
        self._route_files_cache[route_id] = (fetched_at, names)
        return names
    except (OSError, ValueError, TypeError, AttributeError):
      pass

    url = route_files_url(self.profile.host, self.dongle_id, route_id)
    try:
      resp = self.session.get(url, headers=self._auth_headers(), timeout=API_TIMEOUT)
    except requests.exceptions.RequestException as e:
      self._set_error(e)
      return None

    if resp.status_code in (401, 403):
      self._route_files_disabled = True
      self.route_files_available = False
      return None
    if resp.status_code != 200:
      return None
    try:
      payload = resp.json()
    except ValueError:
      return None

    names = self._parse_route_files(payload)
    try:
      os.makedirs(self._state_root(), exist_ok=True)
      with open(cache_path, "w") as f:
        json.dump({"fetched_at": now, "files": sorted(names)}, f)
    except OSError:
      pass
    self._route_files_cache[route_id] = (now, names)
    return names

  # ----- request helpers -----
  def _backoff_urls(self, seconds: float = URLS_BACKOFF) -> None:
    # a failing backend must not be asked once per tick
    self._urls_backoff_until = self._monotonic() + seconds

  def _batch_urls(self, rel_paths: list[str]) -> list[UploadEntry] | None:
    url = upload_urls_url(self.profile.host, self.dongle_id)
    body = {"paths": list(rel_paths), "expiry_days": self.expiry_days}
    for attempt in range(2):
      try:
        resp = self.session.post(url, headers=self._auth_headers(), json=body, timeout=API_TIMEOUT)
      except requests.exceptions.RequestException as e:
        self._set_error(e)
        self._backoff_urls()
        return None

      if resp.status_code == 412:
        self._pause(resp.text)
        return None
      if resp.status_code == 401:
        if attempt == 0:
          self._invalidate_token()
          self.refresh_backend(force=True)
          if self.paused:
            return None
          continue
        self._pause(resp.text)
        return None
      if resp.status_code in (200, 201):
        try:
          payload = resp.json()
        except ValueError:
          self._backoff_urls()
          return None
        entries = list(parse_upload_entries(payload))[:len(rel_paths)]
        entries += [(None, {})] * (len(rel_paths) - len(entries))
        return entries

      self._set_error(f"upload_urls HTTP {resp.status_code}")
      if resp.status_code not in (401, 412):
        # 400/403/404/429/5xx: the endpoint is unhappy, do not ask again once per tick
        self._backoff_urls()
      return None
    return None

  @staticmethod
  def _extract_entry(payload) -> UploadEntry:
    value = None
    headers: dict[str, str] = {}
    if isinstance(payload, str):
      value = payload
    elif isinstance(payload, dict):
      candidate = payload.get("url")
      if isinstance(candidate, str):
        value = candidate
      raw_headers = payload.get("headers")
      if isinstance(raw_headers, dict):
        # comma's legacy endpoint hands out signed headers that the PUT has to repeat
        headers = {str(k): str(v) for k, v in raw_headers.items() if v is not None}
    if isinstance(value, str) and value.startswith(("http://", "https://")) and not is_invalid_url(value):
      return value, headers
    return None, {}

  def _legacy_one(self, url: str, rel_path: str, token: str) -> UploadEntry:
    use_query = self.profile.auth == "query"
    for attempt in range(2):
      headers = {} if use_query else self._auth_headers()
      params = {"path": rel_path}
      if use_query:
        params["access_token"] = token
      try:
        resp = self.session.get(url, headers=headers, params=params, timeout=API_TIMEOUT)
      except requests.exceptions.RequestException as e:
        self._set_error(e)
        self._backoff_urls()
        return None, {}

      if resp.status_code == 412:
        self._pause(resp.text)
        return None, {}
      if resp.status_code == 401:
        if attempt == 0:
          self._invalidate_token()
          self.refresh_backend(force=True)
          if self.paused:
            return None, {}
          token = self._token()
          use_query = self.profile.auth == "query"
          continue
        self._pause(resp.text)
        return None, {}
      if resp.status_code in (200, 201):
        try:
          payload = resp.json()
        except ValueError:
          return None, {}
        return self._extract_entry(payload)
      if resp.status_code >= 500:
        self._backoff_urls()
      return None, {}
    return None, {}

  def _legacy_urls(self, rel_paths: list[str]) -> list[UploadEntry]:
    url = legacy_upload_url(self.profile.host, self.dongle_id)
    entries: list[UploadEntry] = []
    for rel_path in rel_paths:
      if self._monotonic() < self._urls_backoff_until:
        break
      # re-read the token every time: a 401 on the previous file may have refreshed it
      entries.append(self._legacy_one(url, rel_path, self._token()))
      if self.paused:
        break
    entries += [(None, {})] * (len(rel_paths) - len(entries))
    return entries

  def _request_upload_urls(self, rel_paths: list[str]) -> list[UploadEntry] | None:
    if self._monotonic() < self._urls_backoff_until:
      return None
    if not self.profile.batch_ok:
      return self._legacy_urls(rel_paths)
    return self._batch_urls(rel_paths)

  # ----- errors / upload bookkeeping -----
  def _set_error(self, message) -> None:
    self.last_error = str(message)[:200]
    self.last_error_at = time.time()  # noqa: TID251

  def _pause(self, text) -> None:
    self.paused = True
    self.pause_reason = (str(text or "") or "upload paused")[:200]
    self._pause_retry_at = self._monotonic() + PAUSE_RETRY
    cloudlog.info("dashcam upload paused: %s", self.pause_reason)

  def _given_up(self, path: str) -> bool:
    until = self.give_up.get(path)
    if until is None:
      return False
    if self._monotonic() >= until:
      # the ban expired: forget the history so the file gets a fresh set of attempts
      self.give_up.pop(path, None)
      self._attempts.pop(path, None)
      self._next_retry.pop(path, None)
      return False
    return True

  def _refuse(self, path: str) -> None:
    self.give_up[path] = self._monotonic() + GIVE_UP_TTL
    self._set_error(f"backend refused {os.path.basename(path)}")
    cloudlog.info("dashcam upload refused %s", path)

  def _retry_ready(self, path: str, now_m: float) -> bool:
    ready_at = self._next_retry.get(path)
    return ready_at is None or now_m >= ready_at

  def _handle_put_failure(self, path: str, exc) -> None:
    attempts = self._attempts.get(path, 0) + 1
    self._attempts[path] = attempts
    self._set_error(exc)
    if attempts > len(RETRY_DELAYS):
      self.give_up[path] = self._monotonic() + GIVE_UP_TTL
      self._attempts.pop(path, None)
      self._next_retry.pop(path, None)
      cloudlog.info("dashcam giving up on %s", path)
    else:
      delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)]
      self._next_retry[path] = self._monotonic() + delay
      cloudlog.info("dashcam retry %s in %.0f s", path, delay)

  def _mark_uploaded(self, path: str) -> None:
    self.uploaded += 1
    self.last_file = os.path.basename(path)
    self._attempts.pop(path, None)
    self._next_retry.pop(path, None)
    try:
      setxattr(path, UPLOAD_ATTR_NAME, UPLOAD_ATTR_VALUE)
    except OSError:
      cloudlog.exception("dashcam setxattr failed")
      # the file is in the cloud but cannot be marked locally, so skip it for a while instead of
      # sending it again on every tick
      self.give_up[path] = self._monotonic() + GIVE_UP_TTL

  def _write_usage(self) -> None:
    self._usage_raw = self.usage.to_dict()
    try:
      self.params.put(USAGE_PARAM, self.usage.to_dict(), block=False)
    except Exception:
      cloudlog.exception("dashcam usage write failed")

  @staticmethod
  def _size_of(path: str) -> int | None:
    try:
      return os.path.getsize(path)
    except OSError:
      return None

  def _upload_sleep(self, seconds: float) -> None:
    if self._exit_event.is_set():
      raise InterruptedError("dashcam upload interrupted")
    self._sleep(seconds)

  def _upload_file(self, path: str, url: str, entry_headers: dict[str, str] | None = None) -> int:
    if not os.path.exists(path):
      return 0
    try:
      size = os.path.getsize(path)
    except OSError:
      return 0

    if not url_matches_file(url, os.path.basename(path)):
      self._set_error(f"upload url does not match {os.path.basename(path)}")
      self._handle_put_failure(path, Exception("upload url does not match the file name"))
      return 0

    if size == 0:
      # the stock uploader tags empty files as uploaded too; a 0 byte body would be sent chunked
      self._mark_uploaded(path)
      return 0

    rate = self.rate_mbps * 1_000_000 if self.rate_mbps and self.rate_mbps > 0 else None
    try:
      body = ThrottledBody(path, rate, clock=self._monotonic, sleep=self._upload_sleep)
      # signed headers from the backend (comma's legacy endpoint needs them) plus the length
      headers = dict(entry_headers or {})
      headers["Content-Length"] = str(body.size)
      resp = self.session.put(url, data=body, headers=headers, timeout=UPLOAD_TIMEOUT)
    except FileNotFoundError:
      return 0
    except requests.exceptions.RequestException as e:
      self._handle_put_failure(path, e)
      return 0
    except OSError as e:
      self._set_error(e)
      return 0

    status = resp.status_code
    if status in (200, 201) or is_already_queued(status, getattr(resp, "text", "")):
      self._mark_uploaded(path)
      return size
    if status == 412:
      self._pause(resp.text)
      return 0
    if status == 401:
      self._invalidate_token()
      self.refresh_backend(force=True)
      if self.paused:
        return 0
      self._handle_put_failure(path, Exception("HTTP 401"))
      return 0
    if status == 403:
      # not "Queued Worker": the backend refuses this file. Do not mark it as uploaded (the file
      # could still be missing in the cloud), but do not hammer it either.
      self._refuse(path)
      return 0
    if status == 404:
      # usually an expired signature or a vanished target: a fresh URL is worth another try
      self._handle_put_failure(path, Exception("HTTP 404"))
      return 0
    self._handle_put_failure(path, Exception(f"HTTP {status}"))
    return 0

  def upload_route_files(self, segment: Segment) -> int:
    include = effective_include(self.include, self.record_front)
    candidates = self._segment_candidates(segment, include)
    now_m = self._monotonic()
    candidates = [p for p in candidates if not self._given_up(p) and self._retry_ready(p, now_m)]
    if not candidates:
      return 0

    # an empty file needs neither an upload url nor a PUT (a zero length body would be sent chunked,
    # which the upload endpoint rejects with 400): tag it just like the stock uploader does
    for path in [p for p in candidates if self._size_of(p) == 0]:
      candidates.remove(path)
      self._mark_uploaded(path)
    if not candidates:
      return 0

    self.refresh_backend()
    total = 0
    for start in range(0, len(candidates), BATCH_SIZE):
      if self.paused:
        break
      batch = candidates[start:start + BATCH_SIZE]
      entries = self._request_upload_urls([self._rel(p) for p in batch])
      if entries is None:
        break
      for path, (url, entry_headers) in zip(batch, entries, strict=False):
        if self.paused:
          break
        if self._segment_is_sentry(segment):
          cloudlog.info("dashcam upload stopped: segment became a sentry park route")
          return total
        # the budget is a hard limit: never start another file once it is used up
        budget_left = self._budget_left()
        if budget_left is not None and budget_left <= 0:
          cloudlog.info("dashcam daily budget reached")
          return total
        if not self._link_allows_upload():
          cloudlog.info("dashcam upload stopped: the link is no longer allowed")
          return total
        if not os.path.exists(path):
          continue
        if url is None:
          # no URL handed out: transient unless the backend said so explicitly, so retry later
          self._handle_put_failure(path, Exception("no upload url"))
          continue
        uploaded = self._upload_file(path, url, entry_headers)
        if uploaded > 0:
          total += uploaded
          self.usage.add(uploaded, self._now())
          self._write_usage()
          # a batch of 12 files can take an hour: the UI must see the progress in between
          self.publish_state()
    return total

  # ----- tick -----
  def tick(self, network_type: int, metered: bool) -> None:
    self.reload_settings()
    self._last_network = (network_type, metered)

    # a 412 or 401 is not necessarily permanent (server maintenance, expired token, new Prime):
    # probe the backend again after a while instead of staying paused until the next restart.
    # the probe goes to the network, so it must obey the same link rules as an upload.
    if self.paused and self._monotonic() >= self._pause_retry_at and self._link_ok(network_type, metered):
      self.paused = False
      self.pause_reason = ""
      self._invalidate_token()
      self.refresh_backend(force=True)

    should, reason = self.should_run(network_type, metered)
    if not should:
      self.publish_state(reason=reason)
      return

    self.refresh_backend()
    if self.paused:
      self.publish_state()
      return

    include = effective_include(self.include, self.record_front)
    now_m = self._monotonic()
    if now_m < self._idle_until:
      self.publish_state()
      return

    segment = None
    for candidate in self.plan():
      candidates = self._segment_candidates(candidate, include)
      # only take a segment that has at least one file which is not waiting for its retry delay,
      # otherwise a segment in backoff would starve the older ones
      if any(self._retry_ready(p, now_m) for p in candidates):
        segment = candidate
        break
    if segment is not None:
      self.upload_route_files(segment)
      self._idle_until = -1e9
    else:
      self._idle_until = now_m + IDLE_REFRESH

    self.publish_state()

  def publish_state(self, **overrides) -> None:
    now_dt = self._now()
    self.usage._roll(now_dt)
    now_m = self._monotonic()
    if now_m - self._pending_at >= PENDING_REFRESH:
      try:
        include = effective_include(self.include, self.record_front)
        self.pending = sum(1 for segment in self.plan()
                           for path in segment_file_candidates(segment, include)
                           if not self._given_up(path))
      except Exception:
        cloudlog.exception("dashcam pending count failed")
      self._pending_at = now_m

    fields = {
      "paused": self.paused,
      "reason": self.pause_reason if self.paused else "",
      "today_bytes": self.usage.bytes,
      "budget_bytes": self._budget_bytes(),
      "date": self.usage.date,
      "uploaded": self.uploaded,
      "pending": self.pending,
      "last_file": self.last_file,
      "last_error": self.last_error,
      "last_error_at": self.last_error_at,
      "backend_host": self.profile.host,
      "backend_name": backend_name(self.profile.host),
    }
    fields.update(overrides)
    if self.paused:
      # the reason why the backend refuses uploads is the interesting one while paused
      fields["reason"] = self.pause_reason
      fields["paused"] = True
    payload = state_dict(**fields)
    if payload == self._last_state:
      # the state changes a few times per minute, not twice a second: do not wear the param storage
      return
    try:
      self.params.put(STATE_PARAM, payload, block=False)
      self._last_state = payload
    except Exception:
      cloudlog.exception("dashcam state publish failed")


def main(exit_event: threading.Event | None = None) -> None:
  import openpilot.cereal.messaging as messaging

  try:
    from openpilot.common.realtime import set_core_affinity
    set_core_affinity([0, 1, 2, 3])
  except Exception:
    cloudlog.exception("failed to set core affinity")

  if exit_event is None:
    exit_event = threading.Event()

  params = Params()
  dongle_id = params.get("DongleId")
  if dongle_id is None:
    cloudlog.info("dashcam uploader missing dongle id")
    raise Exception("dashcam uploader needs a dongle id")
  if isinstance(dongle_id, bytes):
    dongle_id = dongle_id.decode("utf-8")

  runtime = DashcamRuntime(params, dongle_id, exit_event=exit_event)
  sm = messaging.SubMaster(['deviceState'], poll='deviceState')

  def current_network() -> tuple[int, bool]:
    # drain the queue so a long upload batch notices a wifi -> cellular switch
    sm.update(0)
    return int(sm['deviceState'].networkType.raw), bool(sm['deviceState'].networkMetered)

  runtime.network_state_provider = current_network

  while not exit_event.is_set() and not params.get_bool("DoShutdown"):
    try:
      sm.update(int(TICK * 1000))
      # before the first deviceState message arrives the fields are defaults (networkType 0 = none),
      # which would look like "offline" and be published as such
      if not sm.all_alive():
        continue
      # networkType is a capnp enum, .raw is the plain int used by the tick logic
      network_type = int(sm['deviceState'].networkType.raw)
      metered = bool(sm['deviceState'].networkMetered)
      runtime.tick(network_type, metered)
    except Exception:
      cloudlog.exception("dashcam uploader tick failed")


if __name__ == "__main__":
  main()
