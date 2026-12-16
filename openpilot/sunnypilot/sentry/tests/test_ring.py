"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import os
import tempfile
import unittest
from pathlib import Path

from openpilot.sunnypilot.sentry import ring

ROUTE_A = "0000001a--0123456789"
ROUTE_B = "00000019--abcdef0123"


class FakeXattrs:
  def __init__(self, initial=None):
    self.store = dict(initial or {})

  def get(self, path, name):
    return self.store.get((str(path), name))

  def set(self, path, name, value):
    self.store[(str(path), name)] = bytes(value)

  def remove(self, path, name):
    self.store.pop((str(path), name), None)


def make_segment(root, name):
  path = os.path.join(str(root), name)
  os.makedirs(path, exist_ok=True)
  return path


class TestRing(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  def test_iter_segments_includes_locked_and_sorted_newest_first(self):
    make_segment(self.tmp_path, f"{ROUTE_B}--0")
    make_segment(self.tmp_path, f"{ROUTE_B}--1")
    make_segment(self.tmp_path, f"{ROUTE_B}--2")
    locked = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    with open(os.path.join(locked, "anything.lock"), "w") as handle:
      handle.write("")
    make_segment(self.tmp_path, f"{ROUTE_A}--0")
    make_segment(self.tmp_path, "boot")
    with open(os.path.join(str(self.tmp_path), f"{ROUTE_A}--9"), "w") as handle:
      handle.write("")

    segments = ring.iter_segments(str(self.tmp_path))
    assert [name for name, _, _, _ in segments] == [
      f"{ROUTE_A}--1",
      f"{ROUTE_A}--0",
      f"{ROUTE_B}--2",
      f"{ROUTE_B}--1",
      f"{ROUTE_B}--0",
    ]
    assert segments[0] == (f"{ROUTE_A}--1", ROUTE_A, 1, os.path.join(str(self.tmp_path), f"{ROUTE_A}--1"))

  def test_newest_route_id_and_current_segment(self):
    assert ring.newest_route_id(str(self.tmp_path)) is None
    assert ring.current_segment(str(self.tmp_path)) is None

    make_segment(self.tmp_path, f"{ROUTE_A}--0")
    make_segment(self.tmp_path, f"{ROUTE_A}--2")
    make_segment(self.tmp_path, f"{ROUTE_B}--1")

    assert ring.newest_route_id(str(self.tmp_path)) == ROUTE_A
    assert ring.current_segment(str(self.tmp_path)) == 2
    assert ring.current_segment(str(self.tmp_path), ROUTE_A) == 2
    assert ring.current_segment(str(self.tmp_path), ROUTE_B) == 1
    assert ring.current_segment(str(self.tmp_path), "00000001--0000000000") is None

  def test_mark_park_route_marks_all_segments_of_route(self):
    fake = FakeXattrs()
    a0 = make_segment(self.tmp_path, f"{ROUTE_A}--0")
    a1 = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    b0 = make_segment(self.tmp_path, f"{ROUTE_B}--0")

    marked = ring.mark_park_route(str(self.tmp_path), set_xattr=fake.set, get_xattr=fake.get)
    assert set(marked) == {a0, a1}
    assert fake.get(a0, ring.SENTRY_ATTR_NAME) == b"1"
    assert fake.get(a1, ring.SENTRY_ATTR_NAME) == b"1"
    assert fake.get(b0, ring.SENTRY_ATTR_NAME) is None

    fake2 = FakeXattrs()
    marked = ring.mark_park_route(str(self.tmp_path), ROUTE_B, set_xattr=fake2.set, get_xattr=fake2.get)
    assert marked == [b0]
    assert fake2.get(b0, ring.SENTRY_ATTR_NAME) == b"1"

    assert ring.mark_park_route(str(self.tmp_path), "00000001--0000000000", set_xattr=fake.set) == []

  def test_mark_keep_segments_and_sync_event_marks(self):
    fake = FakeXattrs()
    p1 = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    p2 = make_segment(self.tmp_path, f"{ROUTE_A}--2")

    marked = ring.mark_keep_segments(str(self.tmp_path), ROUTE_A, [1, 2, 3], set_xattr=fake.set, get_xattr=fake.get)
    assert set(marked) == {p1, p2}
    assert fake.get(p1, ring.SENTRY_KEEP_ATTR_NAME) == b"1"
    assert fake.get(p2, ring.SENTRY_KEEP_ATTR_NAME) == b"1"

    p3 = make_segment(self.tmp_path, f"{ROUTE_A}--3")
    events = [
      None,
      "garbage",
      {"kind": "info", "route": ROUTE_A, "segments": [3]},
      {"kind": "warning", "route": ROUTE_A, "segments": [3], "uploaded": True},
      {"kind": "alarm", "route": ROUTE_A, "segments": [1, 2, 3]},
    ]
    marked = ring.sync_event_marks(str(self.tmp_path), events, set_xattr=fake.set, get_xattr=fake.get)
    assert marked == [p3]
    assert fake.get(p3, ring.SENTRY_KEEP_ATTR_NAME) == b"1"

    assert ring.sync_event_marks(str(self.tmp_path), events, set_xattr=fake.set, get_xattr=fake.get) == []
    assert ring.sync_event_marks(str(self.tmp_path), [{"kind": "warning", "route": ROUTE_A, "segments": "bad"}],
                                 set_xattr=fake.set, get_xattr=fake.get) == []

  def test_mark_keep_segments_skips_already_uploaded_segments(self):
    fake = FakeXattrs()
    p1 = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    p2 = make_segment(self.tmp_path, f"{ROUTE_A}--2")
    fake.set(p1, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)

    marked = ring.mark_keep_segments(str(self.tmp_path), ROUTE_A, [1, 2], set_xattr=fake.set, get_xattr=fake.get)
    assert marked == [p2]
    assert fake.get(p1, ring.SENTRY_KEEP_ATTR_NAME) is None
    assert fake.get(p2, ring.SENTRY_KEEP_ATTR_NAME) == b"1"

    fake2 = FakeXattrs()
    fake2.set(p1, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
    events = [{"kind": "warning", "route": ROUTE_A, "segments": [1, 2]}]
    marked = ring.sync_event_marks(str(self.tmp_path), events, set_xattr=fake2.set, get_xattr=fake2.get)
    assert marked == [p2]
    assert fake2.get(p1, ring.SENTRY_KEEP_ATTR_NAME) is None
    assert fake2.get(p2, ring.SENTRY_KEEP_ATTR_NAME) == b"1"

  def test_is_park_segment_own_and_route_zero_fallback(self):
    fake = FakeXattrs()
    p0 = make_segment(self.tmp_path, f"{ROUTE_A}--0")
    p1 = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    p2 = make_segment(self.tmp_path, f"{ROUTE_A}--2")
    q1 = make_segment(self.tmp_path, f"{ROUTE_B}--1")

    assert not ring.is_park_segment(p1, get_xattr=fake.get)
    fake.set(p1, ring.SENTRY_ATTR_NAME, b"1")
    assert ring.is_park_segment(p1, get_xattr=fake.get)
    assert ring.is_park_segment(p1, root=str(self.tmp_path), get_xattr=fake.get)

    fake.store.clear()
    fake.set(p0, ring.SENTRY_ATTR_NAME, b"1")
    assert ring.is_park_segment(p2, root=str(self.tmp_path), get_xattr=fake.get)
    assert not ring.is_park_segment(p2, get_xattr=fake.get)
    assert not ring.is_park_segment(q1, root=str(self.tmp_path), get_xattr=fake.get)
    assert not ring.is_park_segment(os.path.join(str(self.tmp_path), "not-a-segment"), root=str(self.tmp_path), get_xattr=fake.get)

  def test_has_keep_marker_and_list_keep_segments(self):
    fake = FakeXattrs()
    make_segment(self.tmp_path, f"{ROUTE_A}--1")
    p2 = make_segment(self.tmp_path, f"{ROUTE_A}--2")
    make_segment(self.tmp_path, f"{ROUTE_B}--1")
    fake.set(p2, ring.SENTRY_KEEP_ATTR_NAME, b"1")
    assert ring.has_keep_marker(p2, get_xattr=fake.get)
    segments = ring.list_keep_segments(str(self.tmp_path), get_xattr=fake.get)
    assert [name for name, _, _, _ in segments] == [f"{ROUTE_A}--2"]

  def test_mark_segment_uploaded_and_is_segment_uploaded(self):
    fake = FakeXattrs()
    segment = make_segment(self.tmp_path, f"{ROUTE_A}--0")
    fake.set(segment, ring.SENTRY_KEEP_ATTR_NAME, b"1")

    assert not ring.is_segment_uploaded(segment, get_xattr=fake.get)
    ring.mark_segment_uploaded(segment, set_xattr=fake.set, remove_xattr=fake.remove)
    assert ring.is_segment_uploaded(segment, get_xattr=fake.get)
    assert fake.get(segment, ring.SENTRY_KEEP_ATTR_NAME) is None

  def test_cleanup_park_segments(self):
    fake = FakeXattrs()
    old_park = make_segment(self.tmp_path, f"{ROUTE_A}--0")
    old_keep = make_segment(self.tmp_path, f"{ROUTE_A}--1")
    old_drive = make_segment(self.tmp_path, f"{ROUTE_A}--2")
    old_locked = make_segment(self.tmp_path, f"{ROUTE_A}--3")
    new_park = make_segment(self.tmp_path, f"{ROUTE_A}--4")

    for path in (old_park, old_keep, old_locked, new_park):
      fake.set(path, ring.SENTRY_ATTR_NAME, b"1")
    fake.set(old_keep, ring.SENTRY_KEEP_ATTR_NAME, b"1")
    with open(os.path.join(old_locked, "active.lock"), "w") as handle:
      handle.write("")

    now = 10_000.0
    mtimes = {
      old_park: now - 601,
      old_keep: now - 601,
      old_drive: now - 10_000,
      old_locked: now - 601,
      new_park: now - 10,
    }
    removed = []

    def rm_tree(path, ignore_errors=False):
      removed.append(path)

    deleted = ring.cleanup_park_segments(str(self.tmp_path), 10, now=now, get_xattr=fake.get, rm_tree=rm_tree,
                                         getmtime=lambda path: mtimes[path])
    assert deleted == [old_park]
    assert removed == [old_park]

    mtimes[old_park] = now - 601
    deleted = ring.cleanup_park_segments(str(self.tmp_path), 10, now=now, get_xattr=fake.get, rm_tree=rm_tree,
                                         getmtime=lambda path: mtimes[path],
                                         has_lock=lambda path: path in (old_park, old_locked))
    assert deleted == []
    assert old_drive not in removed

  def test_cleanup_park_segments_clamps_keep_minutes(self):
    fake = FakeXattrs()
    park = make_segment(self.tmp_path, f"{ROUTE_A}--0")
    fake.set(park, ring.SENTRY_ATTR_NAME, b"1")
    now = 10_000.0
    removed = []

    deleted = ring.cleanup_park_segments(str(self.tmp_path), 1, now=now, get_xattr=fake.get,
                                         rm_tree=lambda path, ignore_errors=False: removed.append(path),
                                         getmtime=lambda path: now - 301)
    assert deleted == [park]

    park2 = make_segment(self.tmp_path, f"{ROUTE_B}--0")
    fake.set(park2, ring.SENTRY_ATTR_NAME, b"1")
    deleted = ring.cleanup_park_segments(str(self.tmp_path), 999, now=now, get_xattr=fake.get,
                                         rm_tree=lambda path, ignore_errors=False: removed.append(path),
                                         getmtime=lambda path: now - 301)
    assert park2 not in deleted

  def test_clamp_keep_minutes_bounds(self):
    assert ring.clamp_keep_minutes(1) == 5
    assert ring.clamp_keep_minutes(0) == 5
    assert ring.clamp_keep_minutes(-100) == 5
    assert ring.clamp_keep_minutes(5) == 5
    assert ring.clamp_keep_minutes(30) == 30
    assert ring.clamp_keep_minutes("45") == 45
    assert ring.clamp_keep_minutes(61) == 60
    assert ring.clamp_keep_minutes(9999) == 60
    assert ring.clamp_keep_minutes(None) == ring.DEFAULT_KEEP_MINUTES
    assert ring.clamp_keep_minutes(None, default=12) == 12
    assert ring.clamp_keep_minutes("bad") == ring.DEFAULT_KEEP_MINUTES
    assert ring.clamp_keep_minutes(True) == 5
    assert ring.clamp_keep_minutes(False) == 5

  def test_estimates(self):
    assert ring.estimate_bytes(10, False) == 1_580_000_000
    assert ring.estimate_bytes(10, True) == 2_310_000_000
    assert ring.estimate_bytes(-5, False) == 0
    self.assertAlmostEqual(ring.estimate_gb(10, False), 1.58)
    self.assertAlmostEqual(ring.estimate_gb(10, True), 2.31)

  def test_is_sentry_current_route(self):
    try:
      from openpilot.system.loggerd.uploader import is_sentry_current_route
    except ImportError:
      self.skipTest("loggerd uploader dependencies unavailable")

    route = "0000001a--0123456789"
    assert is_sentry_current_route(f"{route}--0", True, True, route)
    assert is_sentry_current_route(f"{route}--12", True, True, route)
    assert not is_sentry_current_route(f"{route}--0", True, False, route)
    assert not is_sentry_current_route(f"{route}--0", False, True, route)
    assert not is_sentry_current_route(f"{route}--0", True, True, "00000019--abcdef0123")
    assert not is_sentry_current_route(f"{route}--0", True, True, "")

  def test_uploader_list_upload_files_skips_park_segments(self):
    if not hasattr(os, "getxattr") or not hasattr(os, "setxattr"):
      self.skipTest("xattrs unsupported")

    try:
      from openpilot.system.loggerd.uploader import Uploader
    except ImportError:
      self.skipTest("loggerd uploader dependencies unavailable")

    park_route = "0000001a--0123456789"
    normal_route = "00000019--abcdef0123"
    park_dir = make_segment(self.tmp_path, f"{park_route}--0")
    normal_dir = make_segment(self.tmp_path, f"{normal_route}--0")
    for directory in (park_dir, normal_dir):
      with open(os.path.join(directory, "rlog.zst"), "w") as handle:
        handle.write("x")
    try:
      os.setxattr(park_dir, ring.SENTRY_ATTR_NAME, ring.ATTR_VALUE)
    except OSError as exc:
      self.skipTest(f"xattrs unsupported: {exc}")

    class FakeParams:
      def get(self, key):
        return None

    uploader = Uploader.__new__(Uploader)
    uploader.root = str(self.tmp_path)
    uploader.params = FakeParams()  # ty: ignore[invalid-assignment]  # test double
    uploader.immediate_folders = ["crash/", "boot/"]
    uploader.immediate_priority = {"qlog": 0, "qlog.zst": 0, "qcamera.ts": 1}

    entries = list(uploader.list_upload_files(False))
    keys = [key for _, key, _ in entries]
    self.assertTrue(all(not key.startswith(park_route) for key in keys))
    self.assertTrue(any(key.startswith(normal_route) for key in keys))


if __name__ == "__main__":
  unittest.main()
