import unittest

from openpilot.common.params import Params
from openpilot.system.manager.process_config import dashcam_upload_enabled


class FakeParams(Params):
  def __init__(self, values: dict[str, bool]):
    self.values = values

  def get_bool(self, key: str) -> bool:  # ty: ignore[incompatible-method-override]  # test double
    return self.values.get(key, False)


class TestDashcamUploadEnabled(unittest.TestCase):
  def test_master_off(self):
    params = FakeParams({"DashcamUpload": False, "OnroadUploads": True})
    self.assertFalse(dashcam_upload_enabled(True, params, None))

  def test_offroad_uploads_and_started(self):
    params = FakeParams({"DashcamUpload": True, "OnroadUploads": False})
    self.assertFalse(dashcam_upload_enabled(True, params, None))

  def test_offroad_uploads_and_parked(self):
    params = FakeParams({"DashcamUpload": True, "OnroadUploads": False})
    self.assertTrue(dashcam_upload_enabled(False, params, None))

  def test_onroad_uploads_and_started(self):
    params = FakeParams({"DashcamUpload": True, "OnroadUploads": True})
    self.assertTrue(dashcam_upload_enabled(True, params, None))


if __name__ == "__main__":
  unittest.main()
