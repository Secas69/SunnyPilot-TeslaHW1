"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Backend detection and profile persistence for the dashcam uploader.

This module must stay importable with nothing but the standard library: it is
unit tested in isolation, so it must not pull in requests, params or swaglog at
import time. The network session is always injected by the caller.
"""
import json
from dataclasses import asdict, dataclass
from typing import TypeGuard
from urllib.parse import urlsplit

API_KONIK_HOST = "api.konik.ai"
API_COMMA_HOST = "api.commadotai.com"

DETECT_TTL = 24 * 60 * 60          # s a cached profile stays valid
PROBE_ROUTE_MAX_AGE = 3600         # unused if a probe path is passed explicitly
WHITELIST_PROBE_FILE = "probe.jpg"
ROUTE_FILES_MAX_AGE = 10 * 60      # s a route_<routeId>.json cache file stays valid

BACKEND_PARAM = "DashcamUploadBackend"
NETWORK_TIMEOUT = 10


@dataclass(frozen=True)
class BackendProfile:
  host: str
  auth: str = "header"             # auth for the legacy single endpoint: "header" | "query"
  batch_ok: bool = True            # POST /v1/<dongle>/upload_urls/ works with the header JWT
  whitelist: bool = True           # backend answers /Invalid for unknown file names
  route_files: bool = False        # GET /v1/route/<dongle>|<routeId>/files works with the device JWT
  expiry_max_days: int = 30
  detected_at: float = 0.0         # epoch seconds, 0.0 = never probed (host default profile)


def _hostname(host: str) -> str:
  if not isinstance(host, str):
    return ""
  parts = urlsplit(host)
  hostname = parts.hostname
  if hostname is None:
    hostname = urlsplit("//" + host).hostname
  return (hostname or "").lower()


def backend_name(host: str) -> str:
  hostname = _hostname(host)
  if hostname == API_COMMA_HOST or hostname.endswith(".comma.ai"):
    return "comma"
  if hostname.endswith("konik.ai"):
    return "konik"
  return "unknown"


def default_profile(host: str) -> BackendProfile:
  name = backend_name(host)
  if name == "comma":
    return BackendProfile(host, "header", True, False, True, 30, 0.0)
  if name == "konik":
    return BackendProfile(host, "header", True, True, False, 30, 0.0)
  return BackendProfile(host, "header", True, False, False, 30, 0.0)


def is_fresh(profile: BackendProfile, now: float, ttl: float = DETECT_TTL) -> bool:
  if profile.detected_at <= 0:
    return False
  age = now - profile.detected_at
  return 0 <= age < ttl


def profile_to_json(profile: BackendProfile) -> str:
  return json.dumps(asdict(profile))


def profile_from_json(raw) -> BackendProfile | None:
  if raw is None:
    return None
  try:
    if isinstance(raw, (bytes, bytearray, str)):
      data = json.loads(raw)
    else:
      # Params hands a JSON key back as a dict already
      data = raw
    if not isinstance(data, dict):
      return None
    host = data.get("host")
    if not isinstance(host, str):
      return None
    base = BackendProfile(host=host)
    return BackendProfile(
      host=host,
      auth=data.get("auth", base.auth),
      batch_ok=data.get("batch_ok", base.batch_ok),
      whitelist=data.get("whitelist", base.whitelist),
      route_files=data.get("route_files", base.route_files),
      expiry_max_days=int(data.get("expiry_max_days", base.expiry_max_days)),
      detected_at=float(data.get("detected_at", base.detected_at)),
    )
  except (ValueError, TypeError, AttributeError, KeyError, UnicodeDecodeError):
    return None


def is_invalid_url(url: str) -> bool:
  try:
    path = urlsplit(url).path
  except (ValueError, TypeError, AttributeError):
    return False
  return path.rstrip("/").rsplit("/", 1)[-1] == "Invalid"


def _usable_url(value: object) -> TypeGuard[str]:
  if not isinstance(value, str):
    return False
  try:
    parts = urlsplit(value)
  except (ValueError, TypeError):
    return False
  return parts.scheme in ("http", "https") and bool(parts.netloc)


def parse_upload_entries(payload) -> list[tuple[str | None, dict[str, str]]]:
  """Decode an upload URL response into (url, headers) pairs, one per requested path.

  The batch endpoint of both backends answers with a plain list of `{"url": ...}` objects (comma's
  legacy endpoint answers one object with `url` and `headers`), and a refused file comes back as a
  URL whose path ends with "/Invalid". Refused or unusable slots become (None, {}).
  """
  try:
    if isinstance(payload, dict):
      items = None
      for key in ("urls", "presigned_urls"):
        if isinstance(payload.get(key), list):
          items = payload[key]
          break
      if items is None:
        items = [payload]
    elif isinstance(payload, list):
      items = payload
    else:
      return []

    result: list[tuple[str | None, dict[str, str]]] = []
    for item in items:
      url = None
      headers: dict[str, str] = {}
      if isinstance(item, dict):
        candidate = item.get("url")
        if isinstance(candidate, str):
          url = candidate
        raw_headers = item.get("headers")
        if isinstance(raw_headers, dict):
          headers = {str(k): str(v) for k, v in raw_headers.items() if v is not None}
      elif isinstance(item, str):
        url = item
      if _usable_url(url) and not is_invalid_url(url):
        result.append((url, headers))
      else:
        result.append((None, {}))
    return result
  except Exception:
    return []


def parse_upload_urls(payload) -> list[str | None]:
  return [url for url, _headers in parse_upload_entries(payload)]


def _auth_headers(token: str) -> dict[str, str]:
  return {"Authorization": f"JWT {token}"}


def route_files_url(host: str, dongle_id: str, route_id: str) -> str:
  return f"{host.rstrip('/')}/v1/route/{dongle_id}|{route_id}/files"


def upload_urls_url(host: str, dongle_id: str) -> str:
  return f"{host.rstrip('/')}/v1/{dongle_id}/upload_urls/"


def legacy_upload_url(host: str, dongle_id: str) -> str:
  return f"{host.rstrip('/')}/v1.4/{dongle_id}/upload_url/"


def detect_backend(session, host: str, dongle_id: str, token: str, probe_path: str,
                   now: float) -> BackendProfile:
  defaults = default_profile(host)
  auth = defaults.auth
  batch_ok = defaults.batch_ok
  whitelist = defaults.whitelist
  route_files = defaults.route_files

  headers = _auth_headers(token)
  route_folder = probe_path.rsplit("/", 1)[0]
  # the route files endpoint takes the route id ("<8 hex>--<10 hex>"), not the segment name
  route_id = route_folder.rsplit("--", 1)[0] if route_folder.count("--") >= 2 else route_folder

  # 1. batch upload_urls endpoint
  try:
    response = session.post(upload_urls_url(host, dongle_id), headers=headers,
                            json={"paths": [probe_path], "expiry_days": 1}, timeout=NETWORK_TIMEOUT)
    batch_ok = response.status_code == 200
  except Exception:
    pass

  # 2. whitelist probe (a name the backend should refuse)
  try:
    response = session.post(upload_urls_url(host, dongle_id), headers=headers,
                            json={"paths": [f"{route_folder}/{WHITELIST_PROBE_FILE}"], "expiry_days": 1},
                            timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
      urls = parse_upload_urls(response.json())
      whitelist = all(url is None for url in urls)
  except Exception:
    pass

  # 3. server side route file listing (optional, device token often gets 401)
  try:
    response = session.get(route_files_url(host, dongle_id, route_id), headers=headers,
                           timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
      route_files = True
    elif response.status_code in (401, 403, 404):
      route_files = False
  except Exception:
    pass

  # 4. legacy single upload_url endpoint, header first then query token
  try:
    response = session.get(legacy_upload_url(host, dongle_id), headers=headers,
                           params={"path": probe_path}, timeout=NETWORK_TIMEOUT)
    if response.status_code == 200:
      auth = "header"
    elif response.status_code == 401:
      response = session.get(legacy_upload_url(host, dongle_id),
                             params={"path": probe_path, "access_token": token},
                             timeout=NETWORK_TIMEOUT)
      if response.status_code == 200:
        auth = "query"
  except Exception:
    pass

  return BackendProfile(
    host=host,
    auth=auth,
    batch_ok=batch_ok,
    whitelist=whitelist,
    route_files=route_files,
    expiry_max_days=defaults.expiry_max_days,
    detected_at=now,
  )


def api_host() -> str:
  import os
  return os.getenv("API_HOST", "https://api.commadotai.com")


def load_profile(params, now: float, ttl: float = DETECT_TTL) -> BackendProfile:
  try:
    raw = params.get(BACKEND_PARAM)
  except Exception:
    raw = None
  profile = profile_from_json(raw)
  if profile is None:
    return default_profile(api_host())
  return profile


def save_profile(params, profile: BackendProfile) -> None:
  try:
    # JSON params have to be written as dicts: Params.put only accepts dict/list for a JSON key
    params.put(BACKEND_PARAM, asdict(profile))
  except Exception:
    pass
