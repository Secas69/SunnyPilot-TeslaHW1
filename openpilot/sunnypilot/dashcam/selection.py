"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Pure selection helpers for the dashcam uploader.

Everything here takes plain values and stdlib callables, so the module can be
unit tested without the openpilot C extensions, a Params instance or a network
session. The real filesystem functions are only used as injectable defaults.
"""
import json
import os
import re
from dataclasses import dataclass
from collections.abc import Callable
from typing import cast

# loggerd builds the route name as "%08x--%s" with a 5 byte hex id (openpilot/system/loggerd/logger.cc),
# so the second part is 10 hex characters: 0000000d--41757d063e--9
SEGMENT_RE = re.compile(r"^(?P<route>[0-9a-f]{8}--[0-9a-f]{10})--(?P<seg>\d+)$")
PRESERVE_ATTR_NAME = "user.preserve"
SENTRY_ATTR_NAME = "user.sentry"
UPLOAD_ATTR_NAME = "user.upload"
UPLOAD_ATTR_VALUE = b"1"

# upload order inside one segment, cheapest/most valuable first
FILE_ORDER = ("rlog.zst", "rlog.bz2", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts")

DEFAULT_INCLUDE = {"logs": True, "fcamera": True, "ecamera": True, "dcamera": True, "qcamera": False}

_FILE_INCLUDE_KEY = {
  "rlog.zst": "logs",
  "rlog.bz2": "logs",
  "fcamera.hevc": "fcamera",
  "ecamera.hevc": "ecamera",
  "dcamera.hevc": "dcamera",
  "qcamera.ts": "qcamera",
}

try:
  _getxattr: Callable[[str, str], bytes] = os.getxattr
except AttributeError:  # pragma: no cover - Windows has no extended attributes
  def _getxattr(path: str, name: str) -> bytes:
    raise OSError("extended attributes are not supported on this platform")


@dataclass(frozen=True)
class Segment:
  name: str          # "0000000d--41757d063e--9"
  route_id: str      # "0000000d--41757d063e"
  index: int         # 9
  path: str          # absolute directory
  preserved: bool


def route_sort_key(name: str) -> tuple[int, int] | None:
  match = SEGMENT_RE.match(name)
  if match is None:
    return None
  first, second = match.group("route").split("--", 1)
  return int(first, 16), int(second, 16)


def segment_sort_key(name: str) -> tuple[int, int, int] | None:
  route_key = route_sort_key(name)
  if route_key is None:
    return None
  match = SEGMENT_RE.match(name)
  assert match is not None
  return route_key[0], route_key[1], int(match.group("seg"))


def list_segments(root: str, now: float | None = None, max_age_days: float | None = None,
                  isdir: Callable[[str], bool] = os.path.isdir,
                  listdir: Callable[[str], list[str]] = os.listdir,
                  getctime: Callable[[str], float] = os.path.getctime,
                  getxattr: Callable[[str, str], bytes] | None = None) -> list[Segment]:
  try:
    names = listdir(root)
  except OSError:
    return []

  xattr_fn = getxattr if getxattr is not None else getattr(os, "getxattr", None)
  segments: list[Segment] = []
  for name in names:
    match = SEGMENT_RE.match(name)
    if match is None:
      continue

    path = os.path.join(root, name)
    try:
      if not isdir(path):
        continue
      entries = listdir(path)
    except OSError:
      continue

    if any(entry.endswith(".lock") for entry in entries):
      continue

    if now is not None and max_age_days is not None:
      try:
        if getctime(path) < now - max_age_days * 86400:
          continue
      except OSError:
        continue

    preserved = False
    if xattr_fn is not None:
      try:
        preserved = xattr_fn(path, PRESERVE_ATTR_NAME) == UPLOAD_ATTR_VALUE
      except (OSError, AttributeError):
        preserved = False
      # park routes belong to the sentry uploader, never to the dashcam uploader; also check the
      # route's first segment as fallback when the marker on this segment is not set yet
      sentry_marked = False
      for candidate in (path, os.path.join(root, f"{match.group('route')}--0")):
        try:
          if xattr_fn(candidate, SENTRY_ATTR_NAME) == UPLOAD_ATTR_VALUE:
            sentry_marked = True
            break
        except (OSError, AttributeError):
          pass
      if sentry_marked:
        continue

    segments.append(Segment(
      name=name,
      route_id=match.group("route"),
      index=int(match.group("seg")),
      path=path,
      preserved=preserved,
    ))

  segments.sort(key=lambda segment: cast(tuple[int, int, int], segment_sort_key(segment.name)), reverse=True)
  return segments


def group_by_route(segments: list[Segment]) -> list[tuple[str, list[Segment]]]:
  groups: list[tuple[str, list[Segment]]] = []
  index: dict[str, int] = {}
  for segment in segments:
    if segment.route_id in index:
      groups[index[segment.route_id]][1].append(segment)
    else:
      index[segment.route_id] = len(groups)
      groups.append((segment.route_id, [segment]))
  return groups


def filter_sentry_current_route(segments: list[Segment], sentry_enabled: bool, offroad: bool,
                                current_route: str) -> list[Segment]:
  route = (current_route or "").strip()
  if not (sentry_enabled and offroad and route):
    return list(segments)
  return [segment for segment in segments if segment.route_id != route]


def is_sentry_segment(segment: Segment, getxattr: Callable[[str, str], bytes] | None = None) -> bool:
  xattr_fn = getxattr if getxattr is not None else getattr(os, "getxattr", None)
  if xattr_fn is None:
    return False
  sibling = os.path.join(os.path.dirname(segment.path), f"{segment.route_id}--0")
  for candidate in (segment.path, sibling):
    try:
      if xattr_fn(candidate, SENTRY_ATTR_NAME) == UPLOAD_ATTR_VALUE:
        return True
    except (OSError, AttributeError):
      pass
  return False


def select_segments(segments: list[Segment], scope: int) -> list[Segment]:
  if not segments:
    return []
  if scope == 0:
    newest_route = segments[0].route_id
    return [segment for segment in segments if segment.route_id == newest_route]
  if scope == 2:
    return [segment for segment in segments if segment.preserved]
  return list(segments)


# a typed value that means "no limit"
LIMIT_OFF_WORDS = frozenset({"", "0", "off", "aus", "none", "no", "unlimited", "unbegrenzt"})
# unit suffixes a user may type after the number
LIMIT_SUFFIXES = ("gb", "gib", "mb/s", "mbps", "mb", "mbit/s", "d", "days", "tage", "t")  # codespell:ignore tage


def parse_limit_value(text, maximum: int) -> int | None:
  """Parse what the user typed into a limit parameter.

  `0` (and an empty field, "off", "aus", "none", ...) means "no limit". Anything else has to be a
  whole number and is clamped to `0..maximum`, so a typo cannot store something absurd. Text that is
  no usable number returns None and the caller keeps the current value: a negative value or something
  like "0.5" must never silently turn the limit off.
  """
  if text is None:
    # an empty field confirmed by the user means "no limit"
    return 0

  try:
    if isinstance(text, (bytes, bytearray)):
      text = bytes(text).decode("utf-8", "replace")
    value = str(text).strip().lower()
  except (TypeError, ValueError):
    return None

  if value in LIMIT_OFF_WORDS:
    return 0

  for suffix in LIMIT_SUFFIXES:
    if value.endswith(suffix):
      value = value[:-len(suffix)].strip()
      break

  if "." in value or "," in value:
    # These fields are whole numbers. "1.000" / "1,000" / "8,5" are ambiguous (thousands or decimal
    # separator depending on the user's locale), and a wrong guess would either store 1 instead of
    # 1000 or turn a 0.5 GB limit into 500 GB. Refusing keeps the current value instead.
    return None

  try:
    number = int(value)
  except (TypeError, ValueError):
    return None
  if number < 0:
    return None
  return min(int(maximum), number)


def include_from_param(raw) -> dict[str, bool]:
  result = dict(DEFAULT_INCLUDE)
  if raw is None:
    return result
  if isinstance(raw, (bytes, bytearray, str)):
    try:
      data = json.loads(raw)
    except (ValueError, TypeError, AttributeError, UnicodeDecodeError):
      return result
  else:
    # Params hands a JSON key back as a dict already
    data = raw
  if not isinstance(data, dict):
    return result

  for key, default in DEFAULT_INCLUDE.items():
    if key in data:
      value = data[key]
      result[key] = value if isinstance(value, bool) else default
  return result


def effective_include(include: dict[str, bool], record_front: bool) -> dict[str, bool]:
  result = dict(include)
  if not record_front:
    result["dcamera"] = False
  return result


def wanted_filenames(include: dict[str, bool]) -> tuple[str, ...]:
  names = []
  for filename in FILE_ORDER:
    if include.get(_FILE_INCLUDE_KEY[filename], False):
      names.append(filename)
  return tuple(names)


def segment_file_candidates(segment: Segment, include: dict[str, bool],
                            listdir: Callable[[str], list[str]] = os.listdir,
                            getxattr: Callable[[str, str], bytes] = _getxattr) -> list[str]:
  try:
    entries = set(listdir(segment.path))
  except OSError:
    return []

  candidates: list[str] = []
  for filename in wanted_filenames(include):
    if filename not in entries:
      continue
    path = os.path.join(segment.path, filename)
    try:
      if getxattr(path, UPLOAD_ATTR_NAME) == UPLOAD_ATTR_VALUE:
        continue
    except OSError:
      pass
    candidates.append(path)
  return candidates


def count_pending(segments: list[Segment], include: dict[str, bool], **io) -> int:
  return sum(len(segment_file_candidates(segment, include, **io)) for segment in segments)
