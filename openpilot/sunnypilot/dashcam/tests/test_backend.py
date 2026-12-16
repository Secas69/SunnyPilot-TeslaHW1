"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.sunnypilot.dashcam import backend as bk


class FakeResponse:
  def __init__(self, status_code=200, payload=None, text=""):
    self.status_code = status_code
    self.payload = payload
    self.text = text
    self.request = type("R", (), {"headers": {}})()

  def json(self):
    return self.payload


class FakeSession:
  def __init__(self, responses):
    self.responses = list(responses)
    self.calls = []

  def _next(self, method, url, kwargs):
    self.calls.append((method, url, kwargs))
    if not self.responses:
      raise AssertionError(f"unexpected request {method} {url}")
    response = self.responses.pop(0)
    if isinstance(response, Exception):
      raise response
    return response

  def get(self, url, headers=None, params=None, timeout=None):
    return self._next("GET", url, {"headers": headers, "params": params, "timeout": timeout})

  def post(self, url, headers=None, json=None, timeout=None):
    return self._next("POST", url, {"headers": headers, "json": json, "timeout": timeout})

  def put(self, url, data=None, headers=None, timeout=None):
    return self._next("PUT", url, {"data": data, "headers": headers, "timeout": timeout})


class TestBackendName(unittest.TestCase):
  def test_known_hosts(self):
    self.assertEqual(bk.backend_name("https://api.commadotai.com"), "comma")
    self.assertEqual(bk.backend_name("api.commadotai.com"), "comma")
    self.assertEqual(bk.backend_name("https://edge.comma.ai"), "comma")
    self.assertEqual(bk.backend_name("https://api.konik.ai"), "konik")
    self.assertEqual(bk.backend_name("api.konik.ai"), "konik")
    self.assertEqual(bk.backend_name("https://example.com"), "unknown")

  def test_default_profiles(self):
    comma = bk.default_profile("https://api.commadotai.com")
    self.assertEqual((comma.auth, comma.batch_ok, comma.whitelist, comma.route_files),
                     ("header", True, False, True))
    konik = bk.default_profile("https://api.konik.ai")
    self.assertEqual((konik.auth, konik.batch_ok, konik.whitelist, konik.route_files),
                     ("header", True, True, False))
    unknown = bk.default_profile("https://example.com")
    self.assertEqual((unknown.auth, unknown.batch_ok, unknown.whitelist, unknown.route_files),
                     ("header", True, False, False))
    self.assertEqual(comma.detected_at, 0.0)
    self.assertEqual(comma.expiry_max_days, 30)


class TestIsInvalidUrl(unittest.TestCase):
  def test_invalid(self):
    self.assertTrue(bk.is_invalid_url("https://api.konik.ai/connectincoming/d/Invalid?sig=abc"))
    self.assertTrue(bk.is_invalid_url("https://api.konik.ai/connectincoming/d/Invalid"))

  def test_not_invalid(self):
    self.assertFalse(bk.is_invalid_url("https://api.konik.ai/connectincoming/d/route--0/rlog.zst?sig=abc"))
    self.assertFalse(bk.is_invalid_url("https://api.konik.ai/connectincoming/d/invalid"))
    self.assertFalse(bk.is_invalid_url("https://api.konik.ai/?x=Invalid"))


class TestParseUploadUrls(unittest.TestCase):
  def test_dict_elements(self):
    payload = [{"url": "https://example.com/a"}, {"url": "https://example.com/b"}]
    self.assertEqual(bk.parse_upload_urls(payload), ["https://example.com/a", "https://example.com/b"])

  def test_string_elements(self):
    payload = ["https://example.com/a", "https://example.com/b"]
    self.assertEqual(bk.parse_upload_urls(payload), ["https://example.com/a", "https://example.com/b"])

  def test_mixed_and_garbage_elements(self):
    payload = [{"url": "https://example.com/a"}, "https://example.com/b", {"bad": 1}, 5, None]
    self.assertEqual(bk.parse_upload_urls(payload),
                     ["https://example.com/a", "https://example.com/b", None, None, None])

  def test_invalid_url_becomes_none(self):
    payload = [{"url": "https://api.konik.ai/connectincoming/d/Invalid?sig=x"}]
    self.assertEqual(bk.parse_upload_urls(payload), [None])

  def test_non_http_scheme_becomes_none(self):
    payload = ["ftp://example.com/a", "not a url", ""]
    self.assertEqual(bk.parse_upload_urls(payload), [None, None, None])

  def test_response_shorter_than_request(self):
    payload = {"urls": ["https://example.com/a"]}
    self.assertEqual(bk.parse_upload_urls(payload), ["https://example.com/a"])

  def test_presigned_urls_key(self):
    payload = {"presigned_urls": [{"url": "https://example.com/a"}]}
    self.assertEqual(bk.parse_upload_urls(payload), ["https://example.com/a"])

  def test_wholly_unusable_payloads(self):
    # anything that is not a list or a single object yields no slots at all
    for payload in (None, 42, "string", []):
      self.assertEqual(bk.parse_upload_urls(payload), [])

    # a single object without a usable url is one unusable slot, so the caller retries the file
    # instead of treating the answer as "nothing to do"
    for payload in ({"foo": 1}, {"urls": "nope"}):
      self.assertEqual(bk.parse_upload_urls(payload), [None])


class TestDetectBackend(unittest.TestCase):
  def test_konik_like(self):
    responses = [
      FakeResponse(200, [{"url": "https://api.konik.ai/connectincoming/d/r--0/rlog.zst?sig=x"}]),
      FakeResponse(200, [{"url": "https://api.konik.ai/connectincoming/d/Invalid?sig=x"}]),
      FakeResponse(401, {"error": "unauthorized"}, text="unauthorized"),
      FakeResponse(401, text="unauthorized"),
      FakeResponse(200, {"url": "https://api.konik.ai/connectincoming/d/r--0/rlog.zst?sig=y"}),
    ]
    session = FakeSession(responses)
    profile = bk.detect_backend(session, "https://api.konik.ai", "dongle", "token",
                                "0000000d--41757d063e--0/rlog.zst", now=1000.0)
    self.assertEqual(profile.auth, "query")
    self.assertTrue(profile.whitelist)
    self.assertFalse(profile.route_files)
    self.assertTrue(profile.batch_ok)
    self.assertEqual(profile.detected_at, 1000.0)
    # 4 detection steps plus one auth retry with the query token
    self.assertEqual(len(session.calls), 5)
    self.assertTrue(all(call[2]["timeout"] == bk.NETWORK_TIMEOUT for call in session.calls))
    self.assertTrue(all(method != "PUT" for method, _, _ in session.calls))

  def test_comma_like(self):
    responses = [
      FakeResponse(200, [{"url": "https://api.commadotai.com/connectincoming/d/r--0/rlog.zst?sig=x"}]),
      FakeResponse(200, [{"url": "https://api.commadotai.com/connectincoming/d/r--0/probe.jpg?sig=x"}]),
      FakeResponse(200, [{"url": "https://api.commadotai.com/some/file"}]),
      FakeResponse(200, {"url": "https://api.commadotai.com/upload"}),
    ]
    session = FakeSession(responses)
    profile = bk.detect_backend(session, "https://api.commadotai.com", "dongle", "token",
                                "0000000d--41757d063e--0/rlog.zst", now=2000.0)
    self.assertFalse(profile.whitelist)
    self.assertTrue(profile.route_files)
    self.assertEqual(profile.auth, "header")
    self.assertTrue(profile.batch_ok)
    self.assertEqual(len(session.calls), 4)

  def test_every_request_raises_keeps_defaults(self):
    session = FakeSession([RuntimeError("boom"), RuntimeError("boom"), RuntimeError("boom"),
                           RuntimeError("boom")])
    profile = bk.detect_backend(session, "https://api.konik.ai", "dongle", "token",
                                "0000000d--41757d063e--0/rlog.zst", now=42.0)
    defaults = bk.default_profile("https://api.konik.ai")
    self.assertEqual(profile.auth, defaults.auth)
    self.assertEqual(profile.batch_ok, defaults.batch_ok)
    self.assertEqual(profile.whitelist, defaults.whitelist)
    self.assertEqual(profile.route_files, defaults.route_files)
    self.assertEqual(profile.detected_at, 42.0)


class TestProfileSerialization(unittest.TestCase):
  def test_round_trip(self):
    profile = bk.BackendProfile("https://api.konik.ai", "query", False, True, True, 7, 123.5)
    restored = bk.profile_from_json(bk.profile_to_json(profile))
    self.assertEqual(restored, profile)

  def test_round_trip_bytes(self):
    profile = bk.default_profile("https://api.konik.ai")
    restored = bk.profile_from_json(bk.profile_to_json(profile).encode("utf-8"))
    self.assertEqual(restored, profile)

  def test_unknown_host_is_kept(self):
    raw = '{"host": "https://weird.example"}'
    restored = bk.profile_from_json(raw)
    self.assertIsNotNone(restored)
    assert restored is not None
    self.assertEqual(restored.host, "https://weird.example")

  def test_malformed_returns_none(self):
    for raw in (None, "not json", b"\xff\xfe", "[]", "{}", '{"no_host": 1}', "42"):
      self.assertIsNone(bk.profile_from_json(raw), msg=repr(raw))

  def test_is_fresh_boundaries(self):
    profile = bk.BackendProfile("h", detected_at=100.0)
    self.assertTrue(bk.is_fresh(profile, 100.0))
    self.assertTrue(bk.is_fresh(profile, 100.0 + bk.DETECT_TTL - 0.001))
    self.assertFalse(bk.is_fresh(profile, 100.0 + bk.DETECT_TTL))
    self.assertFalse(bk.is_fresh(profile, 99.0))
    self.assertFalse(bk.is_fresh(bk.default_profile("h"), 1000.0))


class TestLoadSaveProfile(unittest.TestCase):
  class FakeParams:
    def __init__(self, raw=None):
      self.raw = raw
      self.puts = []

    def get(self, key, block=False, return_default=False):
      return self.raw

    def put(self, key, value, block=False):
      self.puts.append((key, value))

  def test_load_missing_falls_back_to_default(self):
    params = self.FakeParams(None)
    profile = bk.load_profile(params, now=1.0)
    self.assertEqual(profile, bk.default_profile(bk.api_host()))

  def test_load_stale_still_returns_parsed(self):
    stored = bk.BackendProfile("https://api.konik.ai", detected_at=1.0)
    params = self.FakeParams(bk.profile_to_json(stored))
    self.assertEqual(bk.load_profile(params, now=10 ** 9), stored)

  def test_save_swallows_attribute_error(self):
    class BrokenParams:
      def put(self, *args, **kwargs):
        raise RuntimeError("nope")

    bk.save_profile(BrokenParams(), bk.default_profile("h"))

  def test_save_round_trip(self):
    params = self.FakeParams()
    profile = bk.BackendProfile("https://api.konik.ai", "query", True, True, False, 7, 9.0)
    bk.save_profile(params, profile)
    self.assertEqual(len(params.puts), 1)
    key, value = params.puts[0]
    self.assertEqual(key, bk.BACKEND_PARAM)
    self.assertEqual(bk.profile_from_json(value), profile)


class TestUrlBuilders(unittest.TestCase):
  def test_urls(self):
    self.assertEqual(bk.route_files_url("https://api.konik.ai", "dongle", "route"),
                     "https://api.konik.ai/v1/route/dongle|route/files")
    self.assertEqual(bk.upload_urls_url("https://api.konik.ai/", "dongle"),
                     "https://api.konik.ai/v1/dongle/upload_urls/")
    self.assertEqual(bk.legacy_upload_url("https://api.konik.ai", "dongle"),
                     "https://api.konik.ai/v1.4/dongle/upload_url/")



class ProfileDictTest(unittest.TestCase):
  def test_accepts_dict_from_params(self):
    # Params hands a JSON key back as a dict, not as a JSON string
    profile = bk.profile_from_json({"host": "https://api.konik.ai", "auth": "query", "batch_ok": True,
                                    "whitelist": True, "route_files": False, "expiry_max_days": 30,
                                    "detected_at": 12.0})
    self.assertIsNotNone(profile)
    assert profile is not None
    self.assertEqual(profile.host, "https://api.konik.ai")
    self.assertEqual(profile.auth, "query")
    self.assertEqual(profile.detected_at, 12.0)

  def test_save_profile_writes_a_dict(self):
    class FakeParams:
      def __init__(self):
        self.data = {}

      def get(self, key, block=False, return_default=False):
        return self.data.get(key)

      def put(self, key, value, block=False):
        # Params.put rejects a str for a JSON key with a TypeError
        assert isinstance(value, dict), type(value)
        self.data[key] = value

    params = FakeParams()
    profile = bk.BackendProfile(host="https://api.konik.ai", detected_at=5.0)
    bk.save_profile(params, profile)
    self.assertEqual(params.data[bk.BACKEND_PARAM]["host"], "https://api.konik.ai")
    self.assertEqual(bk.load_profile(params, 6.0).host, "https://api.konik.ai")



class UploadEntriesTest(unittest.TestCase):
  def test_keeps_signed_headers(self):
    # comma's legacy endpoint answers {"url": ..., "headers": {...}} and the PUT must repeat them
    entries = bk.parse_upload_entries({"url": "https://s3.example.com/key?sig=1",
                                       "headers": {"Authorization": "JWT t", "Content-Type": "application/octet-stream"}})
    self.assertEqual(len(entries), 1)
    url, headers = entries[0]
    self.assertEqual(url, "https://s3.example.com/key?sig=1")
    self.assertEqual(headers["Authorization"], "JWT t")

  def test_invalid_and_missing_slots(self):
    entries = bk.parse_upload_entries([{"url": "https://api.konik.ai/connectincoming/d/rlog.zst?sig=1"},
                                      {"url": "https://api.konik.ai/connectincoming/d/Invalid?sig=1"}])
    self.assertEqual(entries[0], ("https://api.konik.ai/connectincoming/d/rlog.zst?sig=1", {}))
    self.assertEqual(entries[1], (None, {}))

  def test_parse_upload_urls_still_returns_plain_urls(self):
    urls = bk.parse_upload_urls([{"url": "https://a.example.com/x"}, {"url": "https://a.example.com/Invalid"}])
    self.assertEqual(urls, ["https://a.example.com/x", None])


class RouteFilesProbeTest(unittest.TestCase):
  def test_probe_uses_the_route_id_not_the_segment_name(self):
    session = FakeSession([
      FakeResponse(200, [{"url": "https://api.konik.ai/connectincoming/d/r--0/rlog.zst?sig=x"}]),
      FakeResponse(200, [{"url": "https://api.konik.ai/connectincoming/d/Invalid?sig=x"}]),
      FakeResponse(401, {"error": "unauthorized"}),
      FakeResponse(200, {"url": "https://api.konik.ai/x", "headers": {}}),
    ])
    bk.detect_backend(session, "https://api.konik.ai", "4b2556489970e863", "tok",
                      "0000000d--41757d063e--0/rlog.zst", now=10.0)
    route_calls = [call for call in session.calls if "/v1/route/" in call[1]]
    self.assertEqual(len(route_calls), 1)
    self.assertTrue(route_calls[0][1].endswith("|0000000d--41757d063e/files"), route_calls[0][1])


if __name__ == "__main__":
  unittest.main()
