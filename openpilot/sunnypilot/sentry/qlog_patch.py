"""Patch sentry upload qlogs with synthetic events at segment start."""

import json
import logging
import math
import os
import time

import capnp
import zstandard as zstd

from openpilot.cereal import log as capnp_log

logger = logging.getLogger(__name__)


def _valid_coordinates(latitude: object, longitude: object) -> bool:
  if isinstance(latitude, bool) or isinstance(longitude, bool):
    return False
  if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
    return False
  try:
    lat = float(latitude)
    lon = float(longitude)
  except (TypeError, ValueError, OverflowError):
    return False
  if not (math.isfinite(lat) and math.isfinite(lon)):
    return False
  return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def _parse_position_json(raw: object) -> tuple[float, float] | None:
  if isinstance(raw, (bytes, bytearray)):
    raw = bytes(raw).decode("utf-8")
  if not isinstance(raw, str):
    return None
  obj = json.loads(raw)
  if not isinstance(obj, dict):
    return None
  latitude = obj.get("latitude")
  longitude = obj.get("longitude")
  if not _valid_coordinates(latitude, longitude):
    return None
  return float(latitude), float(longitude)


def read_position(params) -> tuple[float, float] | None:
  try:
    fused = params.get("LastGPSPositionFused")
    if fused is not None:
      position = _parse_position_json(fused)
      if position is not None:
        return position
  except Exception:
    pass

  try:
    raw = params.get("LastGPSPosition")
    if raw is not None:
      if isinstance(raw, (bytes, bytearray)):
        raw_bytes = bytes(raw)
        if raw_bytes.lstrip().startswith(b"{"):
          return _parse_position_json(raw_bytes)
      elif isinstance(raw, str):
        if raw.lstrip().startswith("{"):
          return _parse_position_json(raw)
        raw_bytes = raw.encode("utf-8")
      else:
        return None

      from openpilot.cereal import log as capnp_log_local
      with capnp_log_local.Event.from_bytes(raw_bytes) as evt:
        if evt.which() == "gpsLocationExternal":
          gps = evt.gpsLocationExternal
          if gps.hasFix and _valid_coordinates(gps.latitude, gps.longitude):
            return float(gps.latitude), float(gps.longitude)
  except Exception:
    pass

  return None


def read_car_fingerprint(params) -> str | None:
  try:
    for key in ("CarParamsPersistent", "CarParams"):
      raw = params.get(key)
      if not raw:
        continue
      try:
        from openpilot.cereal import messaging
        from opendbc.car.structs import car
        car_params = messaging.log_from_bytes(raw, car.CarParams)
        fingerprint = str(car_params.carFingerprint or "")
        if fingerprint:
          return fingerprint
      except Exception:
        continue

    try:
      bundle_raw = params.get("CarPlatformBundle")
      if bundle_raw:
        if isinstance(bundle_raw, (bytes, bytearray)):
          bundle_raw = bytes(bundle_raw).decode("utf-8")
        bundle = json.loads(bundle_raw) if isinstance(bundle_raw, str) else bundle_raw
        if isinstance(bundle, dict):
          fingerprint = bundle.get("platform") or bundle.get("carFingerprint")
          if isinstance(fingerprint, str) and fingerprint:
            return fingerprint
    except Exception:
      pass
  except Exception:
    pass

  return None


def _decompress_qlog(data: bytes) -> bytes:
  out = bytearray()
  remaining = data
  while remaining:
    obj = zstd.ZstdDecompressor().decompressobj()
    try:
      chunk = obj.decompress(remaining)
    except Exception as e:
      logger.warning("sentry qlog zstd decompression failed: %s", e)
      if out:
        return bytes(out)
      raise
    out.extend(chunk)
    if not obj.eof:
      logger.warning("sentry qlog zstd frame incomplete (%d bytes decompressed)", len(out))
      break
    if obj.unused_data:
      remaining = obj.unused_data
      continue
    break
  return bytes(out)


def _is_start_of_segment(evt) -> bool:
  try:
    sentinel_type = evt.sentinel.type
  except Exception:
    return False
  return (sentinel_type in ("startOfSegment", "startOfRoute")
          or str(sentinel_type) in ("startOfSegment", "startOfRoute")
          or sentinel_type in (2, 3))


def _new_event(log_mono_time: int):
  event = capnp_log.Event.new_message()
  event.logMonoTime = int(log_mono_time)
  return event


def _make_gps_event(log_mono_time: int, latitude: float, longitude: float, unix_timestamp_millis: int) -> bytes:
  event = _new_event(log_mono_time)
  gps = event.init("gpsLocationExternal")
  gps.flags = 1
  gps.latitude = float(latitude)
  gps.longitude = float(longitude)
  gps.altitude = 0.0
  gps.speed = 0.0
  gps.bearingDeg = 0.0
  gps.horizontalAccuracy = 0.0
  gps.unixTimestampMillis = int(unix_timestamp_millis)
  gps.source = "ublox"
  gps.hasFix = True
  return event.to_bytes()


def _make_device_state_event(log_mono_time: int, segment_start_mono_ns: int) -> bytes:
  event = _new_event(log_mono_time)
  device_state = event.init("deviceState")
  device_state.started = True
  device_state.startedMonoTime = int(segment_start_mono_ns)
  return event.to_bytes()


def _make_selfdrive_state_event(log_mono_time: int, event_kind: str | None) -> bytes:
  event = _new_event(log_mono_time)
  state = event.init("selfdriveState")
  state.enabled = False
  state.active = False
  state.state = "disabled"
  if event_kind == "alarm":
    state.alertStatus = "critical"
    state.alertSize = "full"
    state.alertText1 = "Sentry alarm"
    state.alertText2 = "Motion detected while parked"
  elif event_kind == "warning":
    state.alertStatus = "userPrompt"
    state.alertSize = "mid"
    state.alertText1 = "Sentry warning"
    state.alertText2 = "Motion detected while parked"
  else:
    state.alertStatus = "normal"
    state.alertSize = "none"
    state.alertText1 = "Sentry mode"
    state.alertText2 = "Recording while parked"
  return event.to_bytes()


def _make_car_params_event(log_mono_time: int, car_fingerprint: str) -> bytes:
  event = _new_event(log_mono_time)
  car_params = event.init("carParams")
  car_params.carFingerprint = car_fingerprint
  return event.to_bytes()


def patch_qlog_bytes(data: bytes, *, latitude: float | None = None, longitude: float | None = None,
                     event_kind: str | None = None, car_fingerprint: str | None = None) -> bytes:
  raw = _decompress_qlog(data)

  messages: list[tuple[int, bytes]] = []
  segment_start_sentinel_mono: int | None = None
  min_non_init_mono: int | None = None
  init_wall_ns = 0
  init_mono: int | None = None
  has_car_params = False

  try:
    for evt in capnp_log.Event.read_multiple_bytes(raw):
      try:
        which = evt.which()
        log_mono_time = int(evt.logMonoTime)
        serialized = evt.as_builder().to_bytes()

        if which == "initData" and init_mono is None:
          init_wall_ns = int(evt.initData.wallTimeNanos)
          init_mono = log_mono_time
        elif which != "initData":
          if min_non_init_mono is None or log_mono_time < min_non_init_mono:
            min_non_init_mono = log_mono_time

        if which == "sentinel" and segment_start_sentinel_mono is None and _is_start_of_segment(evt):
          segment_start_sentinel_mono = log_mono_time

        if which == "carParams":
          has_car_params = True
      except capnp.KjException:
        logger.warning("sentry qlog event stream truncated after %d events", len(messages))
        break
      except Exception:
        logger.warning("sentry qlog event stream truncated after %d events", len(messages))
        break
      messages.append((log_mono_time, serialized))
  except capnp.KjException:
    logger.warning("sentry qlog event stream truncated after %d events", len(messages))

  if not messages:
    raise ValueError("qlog contains no parseable events")

  if segment_start_sentinel_mono is not None:
    segment_start_mono_ns = segment_start_sentinel_mono
  elif min_non_init_mono is not None:
    segment_start_mono_ns = min_non_init_mono
  elif init_mono is not None:
    segment_start_mono_ns = init_mono
  else:
    segment_start_mono_ns = messages[0][0]

  if init_wall_ns > 0 and init_mono is not None and init_mono > 0:
    segment_start_unix_ms = (init_wall_ns + (segment_start_mono_ns - init_mono)) // 1_000_000
  else:
    segment_start_unix_ms = int(time.time() * 1000)  # noqa: TID251

  if latitude is not None and longitude is not None:
    messages.append((
      segment_start_mono_ns,
      _make_gps_event(segment_start_mono_ns, latitude, longitude, segment_start_unix_ms),
    ))

  messages.append((
    segment_start_mono_ns + 1,
    _make_device_state_event(segment_start_mono_ns + 1, segment_start_mono_ns),
  ))

  messages.append((
    segment_start_mono_ns + 2,
    _make_selfdrive_state_event(segment_start_mono_ns + 2, event_kind),
  ))

  if not has_car_params and isinstance(car_fingerprint, str) and car_fingerprint:
    messages.append((
      segment_start_mono_ns + 3,
      _make_car_params_event(segment_start_mono_ns + 3, car_fingerprint),
    ))

  messages.sort(key=lambda item: item[0])
  joined = b"".join(serialized for _, serialized in messages)
  return zstd.ZstdCompressor(level=10).compress(joined)


def patch_qlog_file(src: str, dst: str, *, latitude: float | None = None, longitude: float | None = None,
                    event_kind: str | None = None, car_fingerprint: str | None = None) -> bool:
  with open(src, "rb") as f:
    data = f.read()

  patched = patch_qlog_bytes(
    data,
    latitude=latitude,
    longitude=longitude,
    event_kind=event_kind,
    car_fingerprint=car_fingerprint,
  )

  parent = os.path.dirname(os.path.abspath(dst))
  os.makedirs(parent, exist_ok=True)
  tmp_path = f"{dst}.tmp"
  with open(tmp_path, "wb") as f:
    f.write(patched)
  os.replace(tmp_path, dst)
  return True
