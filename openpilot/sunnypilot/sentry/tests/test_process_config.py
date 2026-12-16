"""Process predicate tests for the parked sentry recorder (runs on the device: needs openpilot.cereal)."""

import os
import re
import unittest
from unittest.mock import patch

import openpilot.system.manager.process_config as process_config
from openpilot.common.params import Params
from openpilot.system.manager.process_config import (
  camerad_run, encoderd_run, loggerd_run, managed_processes, micd_run, sentry_enabled,
  sentry_recording, sensord_run,
)


class FakeParams(Params):
  def __init__(self, values: dict[str, bool] | None = None):
    self.values = dict(values or {})

  def get_bool(self, key: str) -> bool:  # ty: ignore[incompatible-method-override]  # test double
    return bool(self.values.get(key, False))


class FakeCP:
  def __init__(self, not_car: bool = False):
    self.notCar = not_car


class TestSentryPredicates(unittest.TestCase):
  def setUp(self):
    self._original_pc = process_config.PC
    process_config.PC = False

  def tearDown(self):
    process_config.PC = self._original_pc

  def test_sentry_recording_only_offroad_and_enabled(self):
    self.assertTrue(sentry_recording(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(sentry_recording(True, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(sentry_recording(False, FakeParams({"SentryEnabled": False}), FakeCP()))

  def test_sentry_enabled_only_offroad_and_enabled(self):
    self.assertTrue(sentry_enabled(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(sentry_enabled(True, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(sentry_enabled(False, FakeParams({"SentryEnabled": False}), FakeCP()))

  def test_loggerd_without_marker_uses_normal_logging(self):
    self.assertFalse(loggerd_run(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertTrue(loggerd_run(True, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertTrue(loggerd_run(True, FakeParams({"SentryEnabled": True}), FakeCP(not_car=True)))
    self.assertFalse(loggerd_run(True, FakeParams({"SentryEnabled": True, "DisableLogging": True}), FakeCP(not_car=True)))

  def test_loggerd_with_parked_marker_runs_only_while_offroad_and_enabled(self):
    params = FakeParams({"SentryParked": True, "SentryEnabled": True})
    with patch("openpilot.system.manager.process_config.sentryd_alive", side_effect=AssertionError):
      self.assertTrue(loggerd_run(False, params, FakeCP()))
    with patch("openpilot.system.manager.process_config.sentryd_alive", return_value=True):
      self.assertFalse(loggerd_run(True, params, FakeCP()))
    with patch("openpilot.system.manager.process_config.sentryd_alive", return_value=False):
      self.assertTrue(loggerd_run(True, params, FakeCP()))
    params.values["SentryEnabled"] = False
    self.assertFalse(loggerd_run(False, params, FakeCP()))
    params.values["SentryParked"] = False
    self.assertFalse(loggerd_run(False, params, FakeCP()))

  def test_pc_host_never_starts_sentry_processes(self):
    with patch.object(process_config, "PC", True):
      params = FakeParams({"SentryEnabled": True})
      self.assertFalse(sentry_recording(False, params, FakeCP()))
      self.assertFalse(sentry_enabled(False, params, FakeCP()))
      self.assertFalse(encoderd_run(False, params, FakeCP()))
      self.assertFalse(camerad_run(False, params, FakeCP()))
      self.assertFalse(micd_run(False, params, FakeCP()))

  def test_encoderd_runs_onroad_or_with_sentry(self):
    self.assertTrue(encoderd_run(True, FakeParams(), FakeCP()))
    self.assertTrue(encoderd_run(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(encoderd_run(False, FakeParams({"SentryEnabled": False}), FakeCP()))

  def test_camerad_runs_for_driverview_livestream_or_sentry(self):
    self.assertTrue(camerad_run(False, FakeParams({"IsDriverViewEnabled": True}), FakeCP()))
    self.assertTrue(camerad_run(False, FakeParams({"IsLiveStreaming": True}), FakeCP()))
    self.assertTrue(camerad_run(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(camerad_run(False, FakeParams(), FakeCP()))

  def test_sensord_runs_onroad_or_with_sentry(self):
    self.assertTrue(sensord_run(True, FakeParams(), FakeCP()))
    self.assertTrue(sensord_run(False, FakeParams({"SentryEnabled": True}), FakeCP()))
    self.assertFalse(sensord_run(False, FakeParams({"SentryEnabled": False}), FakeCP()))

  def test_process_entries_use_sentry_predicates(self):
    self.assertEqual(managed_processes["loggerd"].should_run, loggerd_run)
    self.assertEqual(managed_processes["encoderd"].should_run, encoderd_run)
    self.assertEqual(managed_processes["camerad"].should_run, camerad_run)
    self.assertEqual(managed_processes["sensord"].should_run, sensord_run)
    sentryd = managed_processes["sentryd"]
    self.assertIsInstance(sentryd, process_config.PythonProcess)
    assert isinstance(sentryd, process_config.PythonProcess)
    self.assertEqual(sentryd.should_run, sentry_enabled)
    self.assertEqual(sentryd.module, "openpilot.sunnypilot.sentry.runtime")
    self.assertTrue(sentryd.restart_if_crash)
    sentry_uploader = managed_processes["sentry_uploader"]
    self.assertIsInstance(sentry_uploader, process_config.PythonProcess)
    assert isinstance(sentry_uploader, process_config.PythonProcess)
    self.assertEqual(sentry_uploader.should_run, sentry_enabled)
    self.assertEqual(sentry_uploader.module, "openpilot.sunnypilot.sentry.upload")
    self.assertEqual(managed_processes["micd"].should_run, micd_run)

  def test_micd_run_onroad_and_sentry_enabled_offroad(self):
    self.assertTrue(micd_run(True, FakeParams(), FakeCP()))
    self.assertFalse(micd_run(True, FakeParams(), FakeCP(not_car=True)))
    self.assertTrue(micd_run(False, FakeParams({"SentryEnabled": True, "SentryRecordAudio": False, "RecordAudio": False}), FakeCP()))
    self.assertTrue(micd_run(False, FakeParams({"SentryEnabled": True, "SentryRecordAudio": True}), FakeCP()))
    self.assertFalse(micd_run(False, FakeParams({"SentryEnabled": False, "SentryRecordAudio": True}), FakeCP()))
    self.assertFalse(micd_run(False, FakeParams({"SentryEnabled": False, "RecordAudio": False}), FakeCP()))
    self.assertEqual(managed_processes["micd"].should_run, micd_run)

  def test_parked_marker_route_boundary_lifecycle(self):
    cp = FakeCP()
    params = FakeParams({"SentryEnabled": True, "SentryRecordAudio": True})
    # parked, sentryd not yet started and no marker: loggerd stays off
    self.assertFalse(loggerd_run(False, params, cp))
    # sentryd starts and sets the marker: loggerd starts the park route
    self.assertTrue(sentry_enabled(False, params, cp))
    params.values["SentryParked"] = True
    self.assertTrue(loggerd_run(False, params, cp))
    # ignition on while parked marker is still set: loggerd is stopped for a fresh route
    with patch("openpilot.system.manager.process_config.sentryd_alive", return_value=True):
      self.assertFalse(loggerd_run(True, params, cp))
    # sentryd stops and clears the marker: normal logging starts the drive route
    params.values["SentryParked"] = False
    self.assertTrue(loggerd_run(True, params, cp))
    self.assertFalse(loggerd_run(False, params, cp))

  def test_sentry_parked_registered_clear_on_manager_start(self):
    path = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "common", "params_keys.h"))
    with open(path, encoding="utf-8") as f:
      content = f.read()
    match = re.search(r'\{"SentryParked",\s*\{([^}]*)\}\}', content)
    self.assertIsNotNone(match)
    assert match is not None
    self.assertIn("CLEAR_ON_MANAGER_START", match.group(1))
    self.assertIn("BOOL", match.group(1))


if __name__ == "__main__":
  unittest.main()
