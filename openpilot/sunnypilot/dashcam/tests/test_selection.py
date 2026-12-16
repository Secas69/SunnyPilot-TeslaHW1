"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import os
import tempfile
import unittest

from openpilot.sunnypilot.dashcam import selection as sel


def _segment(name, route_id, index, path, preserved=False):
  return sel.Segment(name=name, route_id=route_id, index=index, path=path, preserved=preserved)


def _segment_sort_key(name: str) -> tuple[int, int, int]:
  key = sel.segment_sort_key(name)
  assert key is not None
  return key


def _route_sort_key(name: str) -> tuple[int, int]:
  key = sel.route_sort_key(name)
  assert key is not None
  return key


class TestSortKeys(unittest.TestCase):
  def test_segment_sort_key_numeric_segment(self):
    self.assertLess(_segment_sort_key("00000001--abcdef0123--9"),
                    _segment_sort_key("00000001--abcdef0123--10"))

  def test_segment_sort_key_zero(self):
    self.assertLess(_segment_sort_key("00000001--abcdef0123--0"),
                    _segment_sort_key("00000001--abcdef0123--9"))

  def test_segment_sort_key_route_counter(self):
    self.assertLess(_segment_sort_key("00000009--0000000000--0"),
                    _segment_sort_key("0000000a--0000000000--0"))

  def test_segment_sort_key_rejects_non_segments(self):
    for name in ("boot", "crash", "0000000d--41757d063e--x", "notaseg", "0000000d--41757d06"):
      self.assertIsNone(sel.segment_sort_key(name), msg=name)

  def test_route_sort_key(self):
    self.assertLess(_route_sort_key("00000009--0000000000--5"),
                    _route_sort_key("0000000a--0000000000--0"))
    self.assertIsNone(sel.route_sort_key("boot"))


class TestListSegments(unittest.TestCase):
  def _make(self, base, name):
    path = os.path.join(base, name)
    os.makedirs(path)
    return path

  def test_order_and_filters(self):
    with tempfile.TemporaryDirectory() as base:
      self._make(base, "0000000a--1111111111--1")
      self._make(base, "0000000a--1111111111--2")
      self._make(base, "0000000a--1111111111--10")
      locked = self._make(base, "0000000b--2222222222--1")
      with open(os.path.join(locked, "anything.lock"), "w") as handle:
        handle.write("")
      self._make(base, "0000000b--2222222222--2")
      self._make(base, "boot")
      self._make(base, "crash")
      self._make(base, "0000000c--3333333333--x")
      # a plain file with a segment-looking name must be skipped too
      with open(os.path.join(base, "0000000d--4444444444--1"), "w") as handle:
        handle.write("")

      names = [segment.name for segment in sel.list_segments(base)]
      self.assertEqual(names, [
        "0000000b--2222222222--2",
        "0000000a--1111111111--10",
        "0000000a--1111111111--2",
        "0000000a--1111111111--1",
      ])

  def test_backslash_preserved_false_without_xattr_support(self):
    with tempfile.TemporaryDirectory() as base:
      self._make(base, "0000000a--1111111111--1")
      segments = sel.list_segments(base)
      self.assertEqual(len(segments), 1)
      self.assertFalse(segments[0].preserved)

  def test_age_filter(self):
    with tempfile.TemporaryDirectory() as base:
      old = self._make(base, "0000000a--1111111111--1")
      new = self._make(base, "0000000a--1111111111--2")
      now = 10 * 86400.0
      ctimes = {old: 4 * 86400.0, new: 6 * 86400.0}
      names = [segment.name for segment in sel.list_segments(
        base, now=now, max_age_days=5.0, getctime=lambda path: ctimes[path])]
      self.assertEqual(names, ["0000000a--1111111111--2"])

  def test_age_filter_disabled_without_now(self):
    with tempfile.TemporaryDirectory() as base:
      old = self._make(base, "0000000a--1111111111--1")
      names = [segment.name for segment in sel.list_segments(
        base, now=None, max_age_days=1.0, getctime=lambda path: 0.0)]
      self.assertEqual(names, [old.rsplit(os.sep, 1)[-1]])

  def test_unreadable_directory_is_skipped(self):
    with tempfile.TemporaryDirectory() as base:
      self._make(base, "0000000a--1111111111--1")
      bad = self._make(base, "0000000a--1111111111--2")

      def listdir(path):
        if path == bad:
          raise OSError("denied")
        return os.listdir(path)

      names = [segment.name for segment in sel.list_segments(base, listdir=listdir)]
      self.assertEqual(names, ["0000000a--1111111111--1"])

  def test_missing_root_returns_empty(self):
    with tempfile.TemporaryDirectory() as base:
      self.assertEqual(sel.list_segments(os.path.join(base, "nope")), [])

  def test_sentry_park_segments_are_skipped(self):
    with tempfile.TemporaryDirectory() as base:
      drive = self._make(base, "0000000a--1111111111--1")
      park = self._make(base, "0000000b--2222222222--0")
      xattrs = {(park, sel.SENTRY_ATTR_NAME): b"1"}
      segments = sel.list_segments(base, getxattr=lambda path, name: xattrs.get((path, name), b""))
      names = [segment.name for segment in segments]
      self.assertEqual(names, [os.path.basename(drive)])


class TestSentryCurrentRouteFilter(unittest.TestCase):
  def _segments(self):
    return [_segment("0000000a--1111111111--0", "0000000a--1111111111", 0, "/a"),
            _segment("0000000b--2222222222--0", "0000000b--2222222222", 0, "/b")]

  def test_filters_current_route_only_when_parked_sentry_enabled(self):
    segments = self._segments()
    filtered = sel.filter_sentry_current_route(segments, True, True, "0000000b--2222222222")
    self.assertEqual([s.route_id for s in filtered], ["0000000a--1111111111"])
    self.assertEqual(len(sel.filter_sentry_current_route(segments, False, True, "0000000b--2222222222")), 2)
    self.assertEqual(len(sel.filter_sentry_current_route(segments, True, False, "0000000b--2222222222")), 2)
    self.assertEqual(len(sel.filter_sentry_current_route(segments, True, True, "")), 2)

  def test_is_sentry_segment_checks_route_zero_fallback(self):
    with tempfile.TemporaryDirectory() as base:
      seg0 = os.path.join(base, "0000000b--2222222222--0")
      seg1 = os.path.join(base, "0000000b--2222222222--1")
      os.makedirs(seg0)
      os.makedirs(seg1)
      xattrs = {(seg0, sel.SENTRY_ATTR_NAME): b"1"}

      def getxattr(path, name):
        return xattrs.get((path, name), b"")

      segments = sel.list_segments(base, getxattr=getxattr)
      self.assertEqual(segments, [])
      seg1_obj = _segment(os.path.basename(seg1), "0000000b--2222222222", 1, seg1)
      self.assertTrue(sel.is_sentry_segment(seg1_obj, getxattr=getxattr))


class TestSelectSegments(unittest.TestCase):
  def setUp(self):
    self.segments = [
      _segment("r2--1", "r2", 1, "/p/r2--1"),
      _segment("r2--0", "r2", 0, "/p/r2--0"),
      _segment("r1--5", "r1", 5, "/p/r1--5", preserved=True),
    ]

  def test_scope_last_route(self):
    result = sel.select_segments(self.segments, 0)
    self.assertEqual([s.name for s in result], ["r2--1", "r2--0"])

  def test_scope_all(self):
    self.assertEqual(sel.select_segments(self.segments, 1), self.segments)

  def test_scope_preserved(self):
    result = sel.select_segments(self.segments, 2)
    self.assertEqual([s.name for s in result], ["r1--5"])

  def test_unknown_scope_is_all(self):
    self.assertEqual(sel.select_segments(self.segments, 99), self.segments)

  def test_empty(self):
    self.assertEqual(sel.select_segments([], 0), [])


class TestGroupByRoute(unittest.TestCase):
  def test_groups_preserve_order(self):
    segments = [
      _segment("r2--1", "r2", 1, "/p/r2--1"),
      _segment("r2--0", "r2", 0, "/p/r2--0"),
      _segment("r1--5", "r1", 5, "/p/r1--5"),
    ]
    groups = sel.group_by_route(segments)
    self.assertEqual([route for route, _ in groups], ["r2", "r1"])
    self.assertEqual([s.name for s in groups[0][1]], ["r2--1", "r2--0"])


class TestInclude(unittest.TestCase):
  def test_defaults_on_none(self):
    self.assertEqual(sel.include_from_param(None), sel.DEFAULT_INCLUDE)
    self.assertIsNot(sel.include_from_param(None), sel.DEFAULT_INCLUDE)

  def test_partial(self):
    result = sel.include_from_param('{"logs": false}')
    self.assertFalse(result["logs"])
    self.assertTrue(result["fcamera"])
    self.assertEqual(result, {**sel.DEFAULT_INCLUDE, "logs": False})

  def test_bytes(self):
    result = sel.include_from_param(json.dumps({"qcamera": True}).encode("utf-8"))
    self.assertTrue(result["qcamera"])

  def test_non_bool_values_fall_back(self):
    result = sel.include_from_param('{"logs": 1, "qcamera": "yes"}')
    self.assertTrue(result["logs"])
    self.assertFalse(result["qcamera"])

  def test_unknown_keys_dropped(self):
    result = sel.include_from_param('{"logs": false, "unknown": true}')
    self.assertNotIn("unknown", result)
    self.assertEqual(set(result), set(sel.DEFAULT_INCLUDE))

  def test_garbage(self):
    for raw in ("nope", b"\xff", "[]", "42", "null"):
      self.assertEqual(sel.include_from_param(raw), sel.DEFAULT_INCLUDE, msg=repr(raw))

  def test_effective_include_drops_dcamera(self):
    include = dict(sel.DEFAULT_INCLUDE)
    result = sel.effective_include(include, record_front=False)
    self.assertFalse(result["dcamera"])
    self.assertTrue(result["fcamera"])
    self.assertTrue(include["dcamera"])

  def test_effective_include_keeps_dcamera(self):
    result = sel.effective_include(dict(sel.DEFAULT_INCLUDE), record_front=True)
    self.assertTrue(result["dcamera"])


class TestWantedFilenames(unittest.TestCase):
  def test_default_has_no_qlog(self):
    names = sel.wanted_filenames(dict(sel.DEFAULT_INCLUDE))
    self.assertFalse(any(name.startswith("qlog") for name in names))
    self.assertNotIn("qcamera.ts", names)
    self.assertEqual(names, ("rlog.zst", "rlog.bz2", "fcamera.hevc", "ecamera.hevc", "dcamera.hevc"))

  def test_qcamera_only_when_enabled(self):
    include = {**sel.DEFAULT_INCLUDE, "qcamera": True}
    names = sel.wanted_filenames(include)
    self.assertEqual(names[-1], "qcamera.ts")
    self.assertFalse(any(name.startswith("qlog") for name in names))

  def test_logs_toggle(self):
    include = {**sel.DEFAULT_INCLUDE, "logs": False}
    names = sel.wanted_filenames(include)
    self.assertNotIn("rlog.zst", names)
    self.assertNotIn("rlog.bz2", names)


class TestSegmentFileCandidates(unittest.TestCase):
  def _touch(self, base, *names):
    for name in names:
      with open(os.path.join(base, name), "w") as handle:
        handle.write("")

  def test_existing_not_uploaded_and_order(self):
    with tempfile.TemporaryDirectory() as base:
      self._touch(base, "rlog.zst", "rlog.bz2", "fcamera.hevc", "ecamera.hevc", "qcamera.ts")
      segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, base)

      def getxattr(path, name):
        if path.endswith("fcamera.hevc"):
          return b"1"
        if path.endswith("ecamera.hevc"):
          raise OSError("no attr")
        return b"0"

      candidates = sel.segment_file_candidates(segment, dict(sel.DEFAULT_INCLUDE), getxattr=getxattr)
      names = [os.path.basename(path) for path in candidates]
      self.assertEqual(names, ["rlog.zst", "rlog.bz2", "ecamera.hevc"])

  def test_qcamera_included_when_enabled(self):
    with tempfile.TemporaryDirectory() as base:
      self._touch(base, "qcamera.ts")
      segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, base)
      include = {**sel.DEFAULT_INCLUDE, "qcamera": True}
      candidates = sel.segment_file_candidates(segment, include, getxattr=lambda path, name: b"0")
      self.assertEqual([os.path.basename(path) for path in candidates], ["qcamera.ts"])

  def test_uploaded_file_skipped(self):
    with tempfile.TemporaryDirectory() as base:
      self._touch(base, "rlog.zst")
      segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, base)
      candidates = sel.segment_file_candidates(segment, dict(sel.DEFAULT_INCLUDE),
                                               getxattr=lambda path, name: b"1")
      self.assertEqual(candidates, [])

  def test_missing_file_not_included(self):
    with tempfile.TemporaryDirectory() as base:
      self._touch(base, "rlog.zst")
      segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, base)
      candidates = sel.segment_file_candidates(segment, dict(sel.DEFAULT_INCLUDE),
                                               getxattr=lambda path, name: b"0")
      self.assertEqual([os.path.basename(path) for path in candidates], ["rlog.zst"])

  def test_listdir_error_returns_empty(self):
    segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, "/does/not/exist")

    def listdir(path):
      raise OSError("gone")

    candidates = sel.segment_file_candidates(segment, dict(sel.DEFAULT_INCLUDE),
                                             listdir=listdir, getxattr=lambda path, name: b"0")
    self.assertEqual(candidates, [])

  def test_count_pending(self):
    with tempfile.TemporaryDirectory() as base:
      self._touch(base, "rlog.zst", "fcamera.hevc")
      segment = _segment("0000000a--1111111111--1", "0000000a--11111111", 1, base)
      count = sel.count_pending([segment], dict(sel.DEFAULT_INCLUDE),
                                getxattr=lambda path, name: b"0")
      self.assertEqual(count, 2)



class IncludeDictTest(unittest.TestCase):
  def test_accepts_dict_from_params(self):
    # Params hands a JSON key back as a dict, not as a JSON string
    self.assertEqual(sel.include_from_param({"qcamera": True, "logs": False}),
                     {"logs": False, "fcamera": True, "ecamera": True, "dcamera": True, "qcamera": True})

  def test_dict_with_bad_values_falls_back(self):
    include = sel.include_from_param({"logs": "yes", "qcamera": None})
    self.assertTrue(include["logs"])
    self.assertFalse(include["qcamera"])



class ParseLimitValueTest(unittest.TestCase):
  def test_plain_numbers(self):
    self.assertEqual(sel.parse_limit_value("5", 9999), 5)
    self.assertEqual(sel.parse_limit_value(" 12 ", 9999), 12)
    self.assertEqual(sel.parse_limit_value("8", 999), 8)

  def test_off_means_no_limit(self):
    for text in ("0", "", "  ", "off", "Off", "AUS", "none", "unlimited", None, 0):
      self.assertEqual(sel.parse_limit_value(text, 9999), 0, text)

  def test_unit_suffixes(self):
    self.assertEqual(sel.parse_limit_value("12 GB", 9999), 12)
    self.assertEqual(sel.parse_limit_value("12gb", 9999), 12)
    self.assertEqual(sel.parse_limit_value("8 MB/s", 999), 8)
    self.assertEqual(sel.parse_limit_value("8mbps", 999), 8)

  def test_clamped(self):
    self.assertEqual(sel.parse_limit_value("100000", 9999), 9999)
    self.assertEqual(sel.parse_limit_value("8", 20), 8)
    self.assertEqual(sel.parse_limit_value("50", 20), 20)

  def test_garbage_is_rejected(self):
    for text in ("abc", "1.2.3", "--5", "5x5", "inf", "-inf", "nan", "1e999"):
      self.assertIsNone(sel.parse_limit_value(text, 9999), text)

  def test_negative_and_ambiguous_values_are_rejected(self):
    # these fields are whole numbers: "-5", "0.5" or "8,5" must never silently become 0 (= no limit)
    # or 85; the current value is kept instead
    for text in ("-5", "-1", "0.5", "0,5", ".5", "8,5", "8.5", "1.000", "1,000", "8,500", "0,500",
                 0.5, -3, float("inf"), float("nan")):
      self.assertIsNone(sel.parse_limit_value(text, 9999), text)

  def test_bytes_input(self):
    self.assertEqual(sel.parse_limit_value(b"8", 999), 8)
    self.assertEqual(sel.parse_limit_value(b"off", 999), 0)
    self.assertIsNone(sel.parse_limit_value(b"1.000", 999))

  def test_numeric_input(self):
    self.assertEqual(sel.parse_limit_value(7, 9999), 7)
    # a bool is not a number we accept; None keeps the current value
    self.assertIsNone(sel.parse_limit_value(True, 9999))


if __name__ == "__main__":
  unittest.main()
