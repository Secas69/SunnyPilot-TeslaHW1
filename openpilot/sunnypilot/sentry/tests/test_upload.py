"""Tests for the sentry event uploader."""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from openpilot.sunnypilot.dashcam.backend import BackendProfile
from openpilot.sunnypilot.sentry import ring, upload
from openpilot.sunnypilot.sentry.storage import EventIndex

ROUTE = "0000001a--0123456789"
SEG_NAME = f"{ROUTE}--0"
FIXED_NOW = datetime(2026, 1, 2, 12, 0, 0)

PARAM_DEFAULTS = {
  "SentryUpload": False,
  "SentryUploadDailyGB": 5,
}


class FakeParams:
  def __init__(self, data=None, defaults=None):
    self.data = dict(data or {})
    self.defaults = dict(PARAM_DEFAULTS if defaults is None else defaults)
    self.puts = []

  def get(self, key, block=False, return_default=False):
    if key in self.data:
      return self.data[key]
    return self.defaults.get(key) if return_default else None

  def get_bool(self, key, block=False):
    value = self.get(key, return_default=True)
    if isinstance(value, bytes):
      return value == b"1"
    if isinstance(value, str):
      return value == "1"
    return bool(value)

  def put(self, key, value, block=False):
    self.puts.append((key, value, block))
    self.data[key] = value


class FakeResponse:
  def __init__(self, status_code=200, payload=None, text=""):
    self.status_code = status_code
    self.payload = payload
    self.text = text
    self.request = type("R", (), {"headers": {}})()

  def json(self):
    if isinstance(self.payload, Exception):
      raise self.payload
    return self.payload


class FakeSession:
  def __init__(self, responses=None):
    self.responses = list(responses or [])
    self.calls = []

  def _do(self, method, url, **kwargs):
    if method == "PUT":
      data = kwargs.get("data")
      if hasattr(data, "read"):
        kwargs = dict(kwargs)
        kwargs["data"] = data.read()
    self.calls.append((method, url, kwargs))
    if not self.responses:
      raise AssertionError(f"unexpected {method} {url}")
    item = self.responses.pop(0)
    if isinstance(item, Exception):
      raise item
    return item

  def get(self, url, **kwargs):
    return self._do("GET", url, **kwargs)

  def post(self, url, **kwargs):
    return self._do("POST", url, **kwargs)

  def put(self, url, **kwargs):
    return self._do("PUT", url, **kwargs)


class FakeClock:
  def __init__(self, t=0.0):
    self.t = t
    self.slept = 0.0

  def __call__(self):
    return self.t

  def sleep(self, seconds):
    self.t += seconds
    self.slept += seconds


class FakeXattrs:
  def __init__(self):
    self.store = {}

  def get(self, path, name):
    return self.store.get((str(path), name))

  def set(self, path, name, value):
    self.store[(str(path), name)] = bytes(value)

  def remove(self, path, name):
    self.store.pop((str(path), name), None)


def fresh_profile(host="https://api.konik.ai"):
  import time
  return BackendProfile(host=host, auth="header", batch_ok=True, whitelist=True,
                        route_files=False, expiry_max_days=30, detected_at=time.time())  # noqa: TID251


def base_params(**overrides):
  data = {
    "SentryUpload": True,
    "SentryUploadDailyGB": 5,
  }
  data.update(overrides)
  return FakeParams(data)


def make_segment(root, xattrs, name=SEG_NAME, files=None):
  if files is None:
    files = {
      "qlog.zst": b"qlog-orig",
      "fcamera.hevc": b"fcam",
      "ecamera.hevc": b"ecam",
      "qcamera.ts": b"qcam",
      "rlog.zst": b"rlog",
      "dcamera.hevc": b"dcam",
    }
  path = os.path.join(str(root), name)
  os.makedirs(path, exist_ok=True)
  for filename, content in files.items():
    with open(os.path.join(path, filename), "wb") as f:
      f.write(content)
  xattrs.set(path, ring.SENTRY_KEEP_ATTR_NAME, ring.ATTR_VALUE)
  route_id, index = name.rsplit("--", 1)
  return path, route_id, int(index)


def urls_for(paths):
  return [{"url": f"https://upload.example/{p.replace('/', '_')}"} for p in paths]


def fake_patch_factory(calls=None):
  def patch(src, dst, **kwargs):
    if calls is not None:
      calls.append({"src": src, "dst": dst, "kwargs": kwargs})
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(src, "rb") as f:
      source = f.read()
    with open(dst, "wb") as f:
      f.write(b"PATCHED:" + source)
    return True
  return patch


def make_uploader(tmp_path, params, session, xattrs, *, clock=None, now=None,
                  profile=None, patch_fn=None, token_provider=None, position_fn=None,
                  fingerprint_fn=None, link_check=None):
  clock = clock if clock is not None else FakeClock()
  now_fn = now if now is not None else (lambda: FIXED_NOW)
  if token_provider is None:
    def token_provider():
      return "tok"
  if position_fn is None:
    def position_fn(p):
      return (37.5, -122.2)
  if fingerprint_fn is None:
    def fingerprint_fn(p):
      return "TESLA"
  return upload.SentryUploader(
    params,
    "dongle123",
    root=str(tmp_path / "realdata"),
    session=session,
    now=now_fn,
    monotonic=clock,
    sleep=clock.sleep,
    state_root_override=str(tmp_path / "state"),
    patch_fn=patch_fn if patch_fn is not None else fake_patch_factory(),
    position_fn=position_fn,
    fingerprint_fn=fingerprint_fn,
    token_provider=token_provider,
    get_xattr=xattrs.get,
    set_xattr=xattrs.set,
    remove_xattr=xattrs.remove,
    profile=profile if profile is not None else fresh_profile(),
    link_check=link_check,
  )


class TestUpload(unittest.TestCase):
  def setUp(self):
    self._tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self._tmp.cleanup)
    self.tmp_path = Path(self._tmp.name)

  def test_is_already_queued_and_event_kind(self):
    assert upload.is_already_queued(403, "Queued Worker")
    assert upload.is_already_queued(403, "queued worker")
    assert not upload.is_already_queued(403, "forbidden")
    assert not upload.is_already_queued(404, "Queued Worker")

    events = [
      {"kind": "warning", "route": ROUTE, "segments": [0, 1]},
      {"kind": "alarm", "route": ROUTE, "segments": [1]},
      {"kind": "battery", "route": ROUTE, "segments": [0, 1]},
    ]
    assert upload.segment_event_kind(events, ROUTE, 0) == "warning"
    assert upload.segment_event_kind(events, ROUTE, 1) == "alarm"
    assert upload.segment_event_kind(events, ROUTE, 2) is None
    assert upload.segment_event_kind(events, "other", 0) is None

  def test_upload_order_patched_qlog_and_only_existing_files(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs)
    params = base_params()
    paths = [f"{SEG_NAME}/{name}" for name in upload.FILE_ORDER]
    responses = [FakeResponse(200, payload=urls_for(paths))]
    responses += [FakeResponse(200), FakeResponse(201), FakeResponse(200),
                  FakeResponse(200), FakeResponse(200), FakeResponse(201)]
    session = FakeSession(responses)
    patch_calls = []
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock,
                       patch_fn=fake_patch_factory(patch_calls))

    up.tick(1, False)

    assert [call[0] for call in session.calls] == ["POST"] + ["PUT"] * 6
    assert session.calls[0][1] == upload.upload_urls_url(fresh_profile().host, "dongle123")
    assert session.calls[0][2]["json"] == {"paths": paths, "expiry_days": 7}
    assert session.calls[0][2]["headers"]["Authorization"] == "JWT tok"
    assert session.calls[0][2]["timeout"] == upload.API_TIMEOUT

    put_calls = session.calls[1:]
    put_urls = [call[1] for call in put_calls]
    assert put_urls == [f"https://upload.example/{p.replace('/', '_')}" for p in paths]
    assert put_calls[0][2]["data"] == b"PATCHED:qlog-orig"
    assert put_calls[0][2]["headers"]["Content-Length"] == str(len(b"PATCHED:qlog-orig"))
    assert put_calls[0][2]["timeout"] == upload.UPLOAD_TIMEOUT

    # original qlog content is untouched, patched temp copy is removed
    with open(os.path.join(seg_path, "qlog.zst"), "rb") as f:
      assert f.read() == b"qlog-orig"
    patched = tmp_path / "state" / "patched" / SEG_NAME / "qlog.zst"
    assert not patched.exists()
    assert patch_calls[0]["dst"] == str(patched)
    assert patch_calls[0]["kwargs"] == {
      "latitude": 37.5, "longitude": -122.2, "event_kind": None, "car_fingerprint": "TESLA",
    }

    for filename in upload.FILE_ORDER:
      assert xattrs.get(os.path.join(seg_path, filename), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None

    total = len(b"PATCHED:qlog-orig") + len(b"fcam") + len(b"ecam") + len(b"qcam") + len(b"rlog") + len(b"dcam")
    assert params.data[upload.CURSOR_PARAM] == {"version": 1, "date": "2026-01-02", "bytes": total}

  def test_missing_files_are_not_uploaded(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"ecamera.hevc": b"E", "rlog.zst": b"R"})
    params = base_params()
    paths = [f"{SEG_NAME}/ecamera.hevc", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)),
                           FakeResponse(200), FakeResponse(200)])
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert [call[0] for call in session.calls] == ["POST", "PUT", "PUT"]
    assert session.calls[0][2]["json"]["paths"] == paths
    assert session.calls[1][2]["data"] == b"E"
    assert session.calls[2][2]["data"] == b"R"
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None

  def test_disabled_does_nothing(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs)
    before = dict(xattrs.store)
    params = base_params(SentryUpload=False)
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert session.calls == []
    assert xattrs.store == before
    assert params.puts == []
    assert not (tmp_path / "state").exists()

  def test_metered_and_cellular_are_skipped(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs)
    before = dict(xattrs.store)
    params = base_params()
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(4, False)   # cellular
    up.tick(1, True)    # metered wifi
    up.tick(0, False)   # offline

    assert session.calls == []
    assert xattrs.store == before
    assert upload.CURSOR_PARAM not in params.data

  def test_queued_worker_403_counts_as_success(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"0123456789"})
    params = base_params()
    session = FakeSession([
      FakeResponse(200, payload=urls_for([f"{SEG_NAME}/rlog.zst"])),
      FakeResponse(403, text="Queued Worker"),
    ])
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None
    assert up.last_error == ""
    assert params.data[upload.CURSOR_PARAM]["bytes"] == 10

  def test_put_failure_retry_backoff_30_then_120(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"x" * 10})
    params = base_params()
    paths = [f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([
      FakeResponse(200, payload=urls_for(paths)), FakeResponse(500, text="boom"),
      FakeResponse(200, payload=urls_for(paths)), FakeResponse(500, text="boom"),
      FakeResponse(200, payload=urls_for(paths)), FakeResponse(200),
    ])
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock)

    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST", "PUT"]
    assert up.last_error
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) is None
    assert upload.CURSOR_PARAM not in params.data

    clock.t = 29.9
    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST", "PUT"]

    clock.t = 30.1
    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST", "PUT", "POST", "PUT"]
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) == ring.ATTR_VALUE

    clock.t = 100.0
    up.tick(1, False)
    assert len(session.calls) == 4

    clock.t = 150.2
    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST", "PUT", "POST", "PUT", "POST", "PUT"]
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert params.data[upload.CURSOR_PARAM]["bytes"] == 10

  def test_cursor_only_written_after_success_and_accumulates(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs, files={"fcamera.hevc": b"F" * 20, "rlog.zst": b"R" * 10})
    params = base_params()
    paths = [f"{SEG_NAME}/fcamera.hevc", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([
      FakeResponse(200, payload=urls_for(paths)), FakeResponse(500),
      FakeResponse(200, payload=urls_for(paths)),
      FakeResponse(200), FakeResponse(201),
    ])
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock)

    up.tick(1, False)
    assert not [p for p in params.puts if p[0] == upload.CURSOR_PARAM]

    clock.t = 31.0
    up.tick(1, False)
    cursor_puts = [p for p in params.puts if p[0] == upload.CURSOR_PARAM]
    assert [p[1]["bytes"] for p in cursor_puts] == [20, 30]
    assert all(p[2] is False for p in cursor_puts)
    assert [p[1]["date"] for p in cursor_puts] == ["2026-01-02", "2026-01-02"]
    assert params.data[upload.CURSOR_PARAM] == {"version": 1, "date": "2026-01-02", "bytes": 30}

  def test_directory_marker_and_event_index_updated(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"qlog.zst": b"q", "rlog.zst": b"r"})
    index = EventIndex(str(tmp_path / "state"))
    event = index.record("alarm", ROUTE, [0], event_id="a" * 32)
    assert event["uploaded"] is False
    params = base_params()
    paths = [f"{SEG_NAME}/qlog.zst", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)),
                           FakeResponse(200), FakeResponse(200)])
    patch_calls = []
    up = make_uploader(tmp_path, params, session, xattrs,
                       patch_fn=fake_patch_factory(patch_calls))

    up.tick(1, False)

    assert patch_calls[0]["kwargs"]["event_kind"] == "alarm"
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None
    events = index.load()["events"]
    assert events[0]["uploaded"] is True

  def test_upload_urls_401_refreshes_token_and_retries_once(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"abc"})
    params = base_params()
    tokens = iter(["tok1", "tok2"])
    token_calls = []

    def token_provider():
      token = next(tokens)
      token_calls.append(token)
      return token

    session = FakeSession([
      FakeResponse(401, text="unauthorized"),
      FakeResponse(200, payload=urls_for([f"{SEG_NAME}/rlog.zst"])),
      FakeResponse(200),
    ])
    up = make_uploader(tmp_path, params, session, xattrs, token_provider=token_provider)

    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["POST", "POST", "PUT"]
    assert session.calls[0][2]["headers"]["Authorization"] == "JWT tok1"
    assert session.calls[1][2]["headers"]["Authorization"] == "JWT tok2"
    assert token_calls == ["tok1", "tok2"]
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE

  def test_daily_budget_stops_uploads(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs)
    before = dict(xattrs.store)
    params = base_params(SentryUploadDailyGB=1)
    params.data[upload.CURSOR_PARAM] = {"version": 1, "date": "2026-01-02", "bytes": 1_000_000_000}
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert session.calls == []
    assert xattrs.store == before
    assert not [p for p in params.puts if p[0] == upload.CURSOR_PARAM]
    assert not (tmp_path / "state" / "patched").exists()

  def test_cursor_date_rollover_resets_usage(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"abcd"})
    params = base_params(SentryUploadDailyGB=1)
    params.data[upload.CURSOR_PARAM] = {"version": 1, "date": "2026-01-01", "bytes": 1_000_000_000}
    now_state = {"dt": FIXED_NOW}
    paths = [f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)), FakeResponse(200)])
    up = make_uploader(tmp_path, params, session, xattrs, now=lambda: now_state["dt"])

    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["POST", "PUT"]
    assert params.data[upload.CURSOR_PARAM] == {"version": 1, "date": "2026-01-02", "bytes": 4}
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None

  def test_patch_failure_marks_nothing_and_backs_off(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"qlog.zst": b"q"})
    params = base_params()
    session = FakeSession()
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock,
                       patch_fn=lambda src, dst, **kwargs: False)

    up.tick(1, False)
    up.tick(1, False)

    assert session.calls == []
    assert xattrs.get(os.path.join(seg_path, "qlog.zst"), ring.UPLOAD_ATTR_NAME) is None
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) == ring.ATTR_VALUE
    assert upload.CURSOR_PARAM not in params.data

  def test_zero_daily_budget_means_no_limit(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs, files={"rlog.zst": b"abcde"})
    params = base_params(SentryUploadDailyGB=0)
    paths = [f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)), FakeResponse(200)])
    up = make_uploader(tmp_path, params, session, xattrs)
    up._cursor_bytes = 10 ** 12

    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["POST", "PUT"]
    assert params.data[upload.CURSOR_PARAM]["bytes"] == 10 ** 12 + 5

  def test_pending_count(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs, name=f"{ROUTE}--0")
    make_segment(root, xattrs, name=f"{ROUTE}--1")
    params = base_params()
    up = make_uploader(tmp_path, params, FakeSession(), xattrs)
    assert up.pending_count() == 2

  def test_locked_segment_is_skipped_until_lock_removed(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"abc"})
    lock_path = os.path.join(seg_path, "rlog.lock")
    with open(lock_path, "w") as handle:
      handle.write("")
    params = base_params()
    paths = [f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)), FakeResponse(200)])
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert session.calls == []
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) is None

    os.remove(lock_path)
    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["POST", "PUT"]
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None

  def test_restart_finalization_marks_segment_and_event_without_http(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"qlog.zst": b"q", "rlog.zst": b"r"})
    for filename in ("qlog.zst", "rlog.zst"):
      xattrs.set(os.path.join(seg_path, filename), ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
    index = EventIndex(str(tmp_path / "state"))
    index.record("alarm", ROUTE, [0], event_id="b" * 32)
    params = base_params()
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert session.calls == []
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None
    events = index.load()["events"]
    assert events[0]["uploaded"] is True

  def test_zero_byte_file_is_marked_uploaded_without_put(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"fcamera.hevc": b"", "rlog.zst": b"abc"})
    params = base_params()
    paths = [f"{SEG_NAME}/fcamera.hevc", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths)), FakeResponse(200)])
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["POST", "PUT"]
    assert session.calls[0][2]["json"]["paths"] == paths
    assert session.calls[1][1] == f"https://upload.example/{paths[1].replace('/', '_')}"
    assert xattrs.get(os.path.join(seg_path, "fcamera.hevc"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert params.data[upload.CURSOR_PARAM]["bytes"] == 3

  def test_partial_daily_budget_does_not_put_and_schedules_retry(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"rlog.zst": b"x" * 10})
    params = base_params(SentryUploadDailyGB=1)
    params.data[upload.CURSOR_PARAM] = {"version": 1, "date": "2026-01-02", "bytes": 999_999_995}
    paths = [f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([FakeResponse(200, payload=urls_for(paths))])
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock)

    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST"]
    assert up.last_error == "daily budget reached"
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) is None
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) == ring.ATTR_VALUE
    assert params.data[upload.CURSOR_PARAM]["bytes"] == 999_999_995

    up.tick(1, False)
    assert [c[0] for c in session.calls] == ["POST"]

  def test_legacy_profile_requests_upload_url_per_path_and_uploads(self):
    import time

    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"fcamera.hevc": b"F", "rlog.zst": b"R"})
    params = base_params()
    profile = BackendProfile(host="https://legacy.example", auth="header", batch_ok=False,
                             whitelist=False, route_files=False, expiry_max_days=30,
                             detected_at=time.time())  # noqa: TID251
    paths = [f"{SEG_NAME}/fcamera.hevc", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([
      FakeResponse(200, payload={"url": "https://upload.example/fcam"}),
      FakeResponse(200, payload={"url": "https://upload.example/rlog"}),
      FakeResponse(200), FakeResponse(201),
    ])
    up = make_uploader(tmp_path, params, session, xattrs, profile=profile)

    up.tick(1, False)

    assert [c[0] for c in session.calls] == ["GET", "GET", "PUT", "PUT"]
    legacy_url = upload.legacy_upload_url(profile.host, "dongle123")
    assert session.calls[0][1] == legacy_url
    assert session.calls[0][2]["params"] == {"path": paths[0]}
    assert session.calls[0][2]["headers"] == {"Authorization": "JWT tok"}
    assert session.calls[0][2]["timeout"] == upload.API_TIMEOUT
    assert session.calls[1][1] == legacy_url
    assert session.calls[1][2]["params"] == {"path": paths[1]}
    assert session.calls[2][1] == "https://upload.example/fcam"
    assert session.calls[3][1] == "https://upload.example/rlog"
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(seg_path, ring.SENTRY_KEEP_ATTR_NAME) is None

  def test_profile_probe_backoff_calls_detect_at_most_once(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    make_segment(root, xattrs, files={"qlog.zst": b"q"})
    params = base_params()
    profile = BackendProfile(host="https://api.konik.ai", auth="header", batch_ok=True,
                             whitelist=False, route_files=False, expiry_max_days=30,
                             detected_at=0.0)
    detect_calls = []

    def fake_detect(session, host, dongle_id, token, probe_path, now):
      detect_calls.append((host, dongle_id, probe_path))
      return None

    session = FakeSession([FakeResponse(500)])
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, profile=profile, clock=clock)

    with patch.object(upload, "detect_backend", fake_detect):
      up.tick(1, False)
      up.tick(1, False)

    assert len(detect_calls) == 1

  def test_upload_url_file_mismatch_is_rejected(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"qlog.zst": b"q"})
    params = base_params()
    session = FakeSession([
      FakeResponse(200, payload=[{"url": "https://up.example/seg/fcamera.hevc"}]),
    ])
    clock = FakeClock()
    up = make_uploader(tmp_path, params, session, xattrs, clock=clock)

    up.tick(1, False)

    assert [call[0] for call in session.calls] == ["POST"]
    assert up.last_error == "upload url does not match qlog.zst"
    assert xattrs.get(os.path.join(seg_path, "qlog.zst"), ring.UPLOAD_ATTR_NAME) is None
    assert xattrs.get(seg_path, ring.UPLOAD_ATTR_NAME) is None
    assert seg_path in up._next_retry

    up.tick(1, False)
    assert [call[0] for call in session.calls] == ["POST"]

  def test_mid_segment_link_check_stops_before_second_file(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs, files={"fcamera.hevc": b"F", "rlog.zst": b"R"})
    params = base_params()
    paths = [f"{SEG_NAME}/fcamera.hevc", f"{SEG_NAME}/rlog.zst"]
    session = FakeSession([
      FakeResponse(200, payload=urls_for(paths)),
      FakeResponse(200),
    ])
    checks = iter([True, False])

    up = make_uploader(tmp_path, params, session, xattrs, link_check=lambda: next(checks))

    up.tick(1, False)

    assert [call[0] for call in session.calls] == ["POST", "PUT"]
    assert xattrs.get(os.path.join(seg_path, "fcamera.hevc"), ring.UPLOAD_ATTR_NAME) == ring.ATTR_VALUE
    assert xattrs.get(os.path.join(seg_path, "rlog.zst"), ring.UPLOAD_ATTR_NAME) is None
    assert up.last_error == "link no longer allowed"
    assert seg_path not in up._next_retry

  def test_route_is_active_detects_locks(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path, _, _ = make_segment(root, xattrs)
    params = base_params()
    up = make_uploader(tmp_path, params, FakeSession(), xattrs)
    assert up.route_is_active(ROUTE) is False

    lock_path = os.path.join(seg_path, "rlog.lock")
    with open(lock_path, "w") as handle:
      handle.write("")
    assert up.route_is_active(ROUTE) is True

    os.remove(lock_path)
    assert up.route_is_active(ROUTE) is False

  def test_finalize_missing_neighbor_when_route_inactive(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path = os.path.join(str(root), f"{ROUTE}--0")
    os.makedirs(seg_path)
    xattrs.set(seg_path, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
    index = EventIndex(str(tmp_path / "state"))
    index.record("warning", ROUTE, [0, 1], event_id="c" * 32)
    params = base_params()
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)

    assert session.calls == []
    events = index.load()["events"]
    assert events[0]["uploaded"] is True

  def test_finalize_missing_neighbor_waits_for_active_route_lock(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path = os.path.join(str(root), f"{ROUTE}--0")
    os.makedirs(seg_path)
    xattrs.set(seg_path, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
    lock_path = os.path.join(seg_path, "rlog.lock")
    with open(lock_path, "w") as handle:
      handle.write("")
    index = EventIndex(str(tmp_path / "state"))
    index.record("warning", ROUTE, [0, 1], event_id="d" * 32)
    params = base_params()
    session = FakeSession()
    up = make_uploader(tmp_path, params, session, xattrs)

    up.tick(1, False)
    assert session.calls == []
    assert index.load()["events"][0]["uploaded"] is False

    os.remove(lock_path)
    up.tick(1, False)
    assert session.calls == []
    assert index.load()["events"][0]["uploaded"] is True

  def test_finalize_uploaded_segments_deleted_by_cleanup_on_active_route(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    # active route is at segment 6; the event segments 1..3 were already uploaded and cleaned up
    for seg in (5, 6):
      os.makedirs(os.path.join(str(root), f"{ROUTE}--{seg}"))
    lock_path = os.path.join(str(root), f"{ROUTE}--6", "rlog.lock")
    with open(lock_path, "w") as handle:
      handle.write("")
    index = EventIndex(str(tmp_path / "state"))
    index.record("alarm", ROUTE, [1, 2, 3], event_id="e" * 32)
    up = make_uploader(tmp_path, base_params(), FakeSession(), xattrs)

    up.tick(1, False)

    assert index.load()["events"][0]["uploaded"] is True

  def test_finalize_waits_for_missing_future_segment_on_active_route(self):
    tmp_path = self.tmp_path
    root = tmp_path / "realdata"
    xattrs = FakeXattrs()
    seg_path = os.path.join(str(root), f"{ROUTE}--5")
    os.makedirs(seg_path)
    xattrs.set(seg_path, ring.UPLOAD_ATTR_NAME, ring.ATTR_VALUE)
    lock_path = os.path.join(seg_path, "rlog.lock")
    with open(lock_path, "w") as handle:
      handle.write("")
    index = EventIndex(str(tmp_path / "state"))
    index.record("alarm", ROUTE, [4, 5, 6], event_id="f" * 32)
    up = make_uploader(tmp_path, base_params(), FakeSession(), xattrs)

    up.tick(1, False)
    assert index.load()["events"][0]["uploaded"] is False

    os.remove(lock_path)
    up.tick(1, False)
    assert index.load()["events"][0]["uploaded"] is True


if __name__ == "__main__":
  unittest.main()
