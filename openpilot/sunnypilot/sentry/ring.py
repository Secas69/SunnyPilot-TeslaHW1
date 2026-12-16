"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import shutil
import time
from typing import cast

from openpilot.sunnypilot.dashcam.selection import SEGMENT_RE, segment_sort_key

SENTRY_ATTR_NAME = "user.sentry"
SENTRY_KEEP_ATTR_NAME = "user.sentry.keep"
UPLOAD_ATTR_NAME = "user.upload"
ATTR_VALUE = b"1"

BYTES_PER_MINUTE = 158_000_000
BYTES_PER_MINUTE_CABIN = 231_000_000
DEFAULT_KEEP_MINUTES = 10
MIN_KEEP_MINUTES = 5
MAX_KEEP_MINUTES = 60

try:
  _os_getxattr = os.getxattr

  def _getxattr_raw(path: str, name: str) -> bytes:
    return _os_getxattr(path, name)
except AttributeError:
  def _getxattr_raw(path: str, name: str) -> bytes:
    raise OSError("xattr unsupported")

try:
  _os_setxattr = os.setxattr

  def _setxattr_raw(path: str, name: str, value: bytes) -> None:
    _os_setxattr(path, name, value)
except AttributeError:
  def _setxattr_raw(path: str, name: str, value: bytes) -> None:
    raise OSError("xattr unsupported")

try:
  _os_removexattr = os.removexattr

  def _removexattr_raw(path: str, name: str) -> None:
    _os_removexattr(path, name)
except AttributeError:
  def _removexattr_raw(path: str, name: str) -> None:
    raise OSError("xattr unsupported")


def clamp_keep_minutes(value, default: int = DEFAULT_KEEP_MINUTES) -> int:
  if value is None:
    return default
  try:
    minutes = int(value)
  except (TypeError, ValueError, OverflowError):
    return default
  return max(MIN_KEEP_MINUTES, min(MAX_KEEP_MINUTES, minutes))


def estimate_bytes(keep_minutes: int, record_cabin: bool = False) -> int:
  rate = BYTES_PER_MINUTE_CABIN if record_cabin else BYTES_PER_MINUTE
  return max(0, int(keep_minutes)) * rate


def estimate_gb(keep_minutes: int, record_cabin: bool = False) -> float:
  return estimate_bytes(keep_minutes, record_cabin) / 1e9


def _getxattr(path: str, name: str, get_xattr=None) -> bytes | None:
  fn = get_xattr if get_xattr is not None else _getxattr_raw
  try:
    return fn(path, name)
  except (OSError, AttributeError):
    return None


def _setxattr(path: str, name: str, value: bytes, set_xattr=None) -> None:
  fn = set_xattr if set_xattr is not None else _setxattr_raw
  fn(path, name, value)


def _removexattr(path: str, name: str, remove_xattr=None) -> None:
  fn = remove_xattr if remove_xattr is not None else _removexattr_raw
  try:
    fn(path, name)
  except (OSError, AttributeError):
    pass


def iter_segments(root: str, *, listdir=os.listdir, isdir=os.path.isdir) -> list[tuple[str, str, int, str]]:
  try:
    names = listdir(root)
  except OSError:
    return []

  segments: list[tuple[str, str, int, str]] = []
  for name in names:
    match = SEGMENT_RE.match(name)
    if match is None:
      continue
    path = os.path.join(root, name)
    try:
      if not isdir(path):
        continue
    except OSError:
      continue
    segments.append((name, match.group("route"), int(match.group("seg")), path))

  segments.sort(key=lambda segment: cast(tuple[int, int, int], segment_sort_key(segment[0])), reverse=True)
  return segments


def newest_route_id(root: str) -> str | None:
  segments = iter_segments(root)
  return segments[0][1] if segments else None


def current_segment(root: str, route_id: str | None = None) -> int | None:
  segments = iter_segments(root)
  if route_id is None:
    if not segments:
      return None
    route_id = segments[0][1]
  indices = [index for _, route, index, _ in segments if route == route_id]
  return max(indices) if indices else None


def mark_park_route(root: str, route_id: str | None = None, *, set_xattr=None, get_xattr=None,
                    listdir=os.listdir, isdir=os.path.isdir) -> list[str]:
  segments = iter_segments(root, listdir=listdir, isdir=isdir)
  if route_id is None:
    route_id = segments[0][1] if segments else None
  if route_id is None:
    return []

  marked: list[str] = []
  for _, route, _, path in segments:
    if route != route_id:
      continue
    _setxattr(path, SENTRY_ATTR_NAME, ATTR_VALUE, set_xattr)
    marked.append(path)
  return marked


def is_park_segment(path: str, *, root: str | None = None, get_xattr=None) -> bool:
  try:
    if _getxattr(path, SENTRY_ATTR_NAME, get_xattr) == ATTR_VALUE:
      return True
    if root is not None:
      name = os.path.basename(os.path.normpath(path))
      match = SEGMENT_RE.match(name)
      if match is not None:
        route_id = match.group("route")
        route_zero = os.path.join(root, f"{route_id}--0")
        if _getxattr(route_zero, SENTRY_ATTR_NAME, get_xattr) == ATTR_VALUE:
          return True
    return False
  except Exception:
    return False


def has_keep_marker(path: str, *, get_xattr=None) -> bool:
  return _getxattr(path, SENTRY_KEEP_ATTR_NAME, get_xattr) == ATTR_VALUE


def mark_keep_segments(root: str, route_id: str, segments, *, set_xattr=None, get_xattr=None,
                       listdir=os.listdir, isdir=os.path.isdir) -> list[str]:
  marked: list[str] = []
  if not route_id:
    return marked

  for segment in segments:
    try:
      index = int(segment)
    except (TypeError, ValueError):
      continue
    path = os.path.join(root, f"{route_id}--{index}")
    try:
      if not isdir(path):
        continue
    except OSError:
      continue
    if is_segment_uploaded(path, get_xattr=get_xattr):
      continue
    if has_keep_marker(path, get_xattr=get_xattr):
      continue
    try:
      _setxattr(path, SENTRY_KEEP_ATTR_NAME, ATTR_VALUE, set_xattr)
    except (OSError, AttributeError):
      continue
    marked.append(path)
  return marked


def sync_event_marks(root: str, events, *, set_xattr=None, get_xattr=None,
                     listdir=os.listdir, isdir=os.path.isdir) -> list[str]:
  marked: list[str] = []
  if events is None:
    return marked
  try:
    iterator = iter(events)
  except TypeError:
    return marked

  for event in iterator:
    if not isinstance(event, dict):
      continue
    try:
      if event.get("uploaded") is True:
        continue
      if event.get("kind") not in ("warning", "alarm"):
        continue
      route = str(event.get("route") or "")
      if not route:
        continue
      segments = event.get("segments") or []
      if isinstance(segments, (str, bytes, dict)):
        continue
      marked.extend(mark_keep_segments(root, route, segments, set_xattr=set_xattr, get_xattr=get_xattr,
                                         listdir=listdir, isdir=isdir))
    except Exception:
      continue
  return marked


def mark_segment_uploaded(segment_path: str, *, set_xattr=None, remove_xattr=None) -> None:
  _setxattr(segment_path, UPLOAD_ATTR_NAME, ATTR_VALUE, set_xattr)
  _removexattr(segment_path, SENTRY_KEEP_ATTR_NAME, remove_xattr)


def is_segment_uploaded(segment_path: str, *, get_xattr=None) -> bool:
  return _getxattr(segment_path, UPLOAD_ATTR_NAME, get_xattr) == ATTR_VALUE


def list_keep_segments(root: str, *, get_xattr=None, listdir=os.listdir,
                       isdir=os.path.isdir) -> list[tuple[str, str, int, str]]:
  segments = [segment for segment in iter_segments(root, listdir=listdir, isdir=isdir)
              if has_keep_marker(segment[3], get_xattr=get_xattr)]
  segments.sort(key=lambda segment: cast(tuple[int, int, int], segment_sort_key(segment[0])))
  return segments


def cleanup_park_segments(root: str, keep_minutes: int, *, now: float | None = None, get_xattr=None,
                          remove_xattr=None, rm_tree=None, listdir=os.listdir, isdir=os.path.isdir,
                          getmtime=os.path.getmtime, has_lock=None) -> list[str]:
  if now is None:
    now = time.time()  # noqa: TID251
  cutoff = now - clamp_keep_minutes(keep_minutes) * 60
  rm = rm_tree if rm_tree is not None else shutil.rmtree
  deleted: list[str] = []

  for _, _, _, path in iter_segments(root, listdir=listdir, isdir=isdir):
    try:
      if _getxattr(path, SENTRY_ATTR_NAME, get_xattr) != ATTR_VALUE:
        continue
      if has_keep_marker(path, get_xattr=get_xattr):
        continue
      if has_lock is not None:
        if has_lock(path):
          continue
      else:
        try:
          entries = listdir(path)
        except OSError:
          continue
        if any(str(entry).endswith(".lock") for entry in entries):
          continue
      try:
        if getmtime(path) >= cutoff:
          continue
      except OSError:
        continue
      try:
        rm(path, ignore_errors=True)
      except Exception:
        continue
      deleted.append(path)
    except Exception:
      continue
  return deleted
