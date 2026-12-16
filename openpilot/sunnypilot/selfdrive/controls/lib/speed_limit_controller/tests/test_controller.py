"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest
import unittest.mock
from types import SimpleNamespace

import openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.controller as controller_module
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.common import SpeedLimitSource
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit_controller.controller import SpeedLimitController

KMH_TO_MS = 1 / 3.6
SERVICES = ("carStateSP", "carState", "liveMapDataSP", "speedLimitReading", "navInstruction", "gpsLocation")


class FakeParams:
  def __init__(self, values):
    self.values = dict(values)

  def get(self, key, block=False, return_default=False):
    return self.values.get(key)

  def get_bool(self, key, block=False):
    return bool(self.values.get(key, False))

  def put(self, key, value, block=False):
    self.values[key] = value

  def put_bool(self, key, value, block=False):
    self.values[key] = value


class FakeSubMaster:
  def __init__(self):
    self.alive = dict.fromkeys(SERVICES, False)
    self.recv_time = dict.fromkeys(SERVICES, 0.0)
    self.messages = {}

  def __getitem__(self, service):
    return self.messages[service]

  def __setitem__(self, service, message):
    self.messages[service] = message


class Clock:
  def __init__(self):
    self.now = 1000.0

  def __call__(self):
    return self.now

  def advance(self, seconds):
    self.now += seconds


def make_params(**overrides):
  values = {
    "SLCEnabled": True,
    "SLCTestInfo": False,
    "IsMetric": True,
    "SLCPriorityMode": 0,
    "SLCPriority1": 2,  # camera
    "SLCPriority2": 1,  # map
    "SLCPriority3": 0,  # car
    "SLCPriority4": 3,  # navigation
    "SLCOffset1": 5,
    "SLCOffset2": 5,
    "SLCOffset3": 5,
    "SLCOffset4": 5,
    "SLCOffset5": 5,
    "SLCOffset6": 10,
    "SLCOffset7": 10,
    "SLCConfirmLower": False,
    "SLCConfirmHigher": False,
    "SLCFallback": 1,  # set speed, i.e. no fallback influence
    "SLCLookaheadHigher": 8,
    "SLCLookaheadLower": 5,
    "SLCMatchOnEngage": False,
    "SLCOverride": 0,
    "SLCPreviousLimit": 0.0,
  }
  values.update(overrides)
  return FakeParams(values)


def make_sm(clock, *, car=0.0, map_limit=0.0, map_valid=False, ahead=0.0, ahead_valid=False, ahead_distance=0.0,
             camera=0.0, camera_age=0.0, camera_alive=True, nav=0.0, nav_alive=False, gas=False, brake=False):
  sm = FakeSubMaster()
  sm["carStateSP"] = SimpleNamespace(speedLimit=car)
  sm["carState"] = SimpleNamespace(gasPressed=gas, brakePressed=brake)
  sm["liveMapDataSP"] = SimpleNamespace(speedLimitValid=map_valid, speedLimit=map_limit,
                                        speedLimitAheadValid=ahead_valid, speedLimitAhead=ahead,
                                        speedLimitAheadDistance=ahead_distance)
  sm["speedLimitReading"] = SimpleNamespace(speedLimit=camera)
  sm["navInstruction"] = SimpleNamespace(speedLimit=nav)
  sm["gpsLocation"] = SimpleNamespace(hasFix=True, latitude=52.5, longitude=13.4)
  sm.alive["speedLimitReading"] = camera_alive
  sm.recv_time["speedLimitReading"] = clock.now - camera_age
  sm.alive["navInstruction"] = nav_alive
  sm.recv_time["navInstruction"] = clock.now
  sm.alive["carStateSP"] = True
  sm.recv_time["carStateSP"] = clock.now
  sm.alive["liveMapDataSP"] = True
  sm.recv_time["liveMapDataSP"] = clock.now
  return sm


def step(controller, sm, v_ego=0.0, long_enabled=True):
  controller._param_time = -1e9  # force a parameter reload every step in the tests
  controller.update(sm, v_ego, long_enabled)


class FakeMapboxResponse:
  status_code = 200

  def raise_for_status(self):
    pass

  def json(self):
    return {"matchings": [{"legs": [{"annotation": {"maxspeed": [{"speed": 70, "unit": "km/h"}]}}]}]}


class TestSpeedLimitController(unittest.TestCase):
  def setUp(self):
    self.clock = Clock()
    self._monotonic_patcher = unittest.mock.patch.object(controller_module.time, "monotonic", self.clock)
    self._monotonic_patcher.start()

  def tearDown(self):
    self._monotonic_patcher.stop()

  def test_disabled_by_default(self):
    controller = SpeedLimitController(make_params(SLCEnabled=False))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)

    step(controller, sm)

    self.assertFalse(controller.enabled)
    self.assertFalse(controller.actuating)
    self.assertEqual(controller.target, 0.0)
    self.assertEqual(controller.would_target, 0.0)
    self.assertFalse(controller.active)

  def test_priority_order_uses_first_source_with_a_limit(self):
    controller = SpeedLimitController(make_params())
    sm = make_sm(self.clock, car=50 * KMH_TO_MS, map_limit=60 * KMH_TO_MS, map_valid=True)

    step(controller, sm)

    # camera has no reading, map is second in the default order, car third
    self.assertEqual(controller.source, SpeedLimitSource.map)
    self.assertAlmostEqual(controller.limit, 60 * KMH_TO_MS, delta=abs(60 * KMH_TO_MS) * 1e-6)
    self.assertAlmostEqual(controller.target, 65 * KMH_TO_MS, delta=abs(65 * KMH_TO_MS) * 1e-6)

    sm["speedLimitReading"] = SimpleNamespace(speedLimit=40 * KMH_TO_MS)
    sm.alive["speedLimitReading"] = True
    sm.recv_time["speedLimitReading"] = self.clock.now
    step(controller, sm)

    # a lower limit in the low speed range asks first, the gas pedal accepts
    self.assertTrue(controller.pending)
    self.assertEqual(controller.source, SpeedLimitSource.map)

    sm["carState"].gasPressed = True
    step(controller, sm)

    self.assertEqual(controller.source, SpeedLimitSource.camera)
    self.assertAlmostEqual(controller.target, 45 * KMH_TO_MS, delta=abs(45 * KMH_TO_MS) * 1e-6)

  def test_highest_and_lowest_modes(self):
    sm = make_sm(self.clock, car=50 * KMH_TO_MS, map_limit=60 * KMH_TO_MS, map_valid=True)

    controller = SpeedLimitController(make_params(SLCPriorityMode=1))
    step(controller, sm)
    self.assertAlmostEqual(controller.limit, 60 * KMH_TO_MS, delta=abs(60 * KMH_TO_MS) * 1e-6)

    sm["carState"].gasPressed = False
    controller = SpeedLimitController(make_params(SLCPriorityMode=2))
    step(controller, sm)
    self.assertAlmostEqual(controller.limit, 50 * KMH_TO_MS, delta=abs(50 * KMH_TO_MS) * 1e-6)

  def test_offset_bands_metric(self):
    controller = SpeedLimitController(make_params())
    step(controller, make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True))
    self.assertAlmostEqual(controller.target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)

    controller = SpeedLimitController(make_params())
    step(controller, make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True))
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

  def test_offset_bands_imperial(self):
    controller = SpeedLimitController(make_params(IsMetric=False))
    sm = make_sm(self.clock, map_limit=55 / 2.23694, map_valid=True)  # 55 mph
    step(controller, sm)
    self.assertAlmostEqual(controller.target, 60 / 2.23694, delta=abs(60 / 2.23694) * 1e-4)

  def test_map_lookahead_adopts_the_upcoming_limit(self):
    controller = SpeedLimitController(make_params())
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True,
                 ahead=50 * KMH_TO_MS, ahead_valid=True, ahead_distance=20.0)

    step(controller, sm, v_ego=100 * KMH_TO_MS)

    self.assertAlmostEqual(controller.limit, 50 * KMH_TO_MS, delta=abs(50 * KMH_TO_MS) * 1e-6)
    self.assertAlmostEqual(controller.target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)

  def test_stale_map_data_is_ignored(self):
    controller = SpeedLimitController(make_params())
    sm = make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True)
    sm.recv_time["liveMapDataSP"] = self.clock.now - 30.0

    step(controller, sm)

    self.assertEqual(controller.limit, 0.0)
    self.assertFalse(controller.active)

  def test_pending_keeps_the_accepted_target_in_the_plan(self):
    controller = SpeedLimitController(make_params(SLCConfirmLower=True))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    self.assertTrue(controller.active)

    sm = make_sm(self.clock, map_limit=60 * KMH_TO_MS, map_valid=True)
    step(controller, sm)

    self.assertTrue(controller.pending)
    self.assertTrue(controller.active)          # the accepted target keeps applying while the driver decides
    self.assertAlmostEqual(controller.applied_target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

  def test_no_limit_drops_the_target(self):
    controller = SpeedLimitController(make_params(SLCFallback=1))
    step(controller, make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True))
    self.assertTrue(controller.active)

    step(controller, make_sm(self.clock))

    self.assertEqual(controller.target, 0.0)
    self.assertEqual(controller.applied_target, 0.0)
    self.assertFalse(controller.active)

  def test_test_info_is_read_only(self):
    params = make_params(SLCTestInfo=True, SLCPreviousLimit=0.0)
    controller = SpeedLimitController(params)

    step(controller, make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True))

    self.assertAlmostEqual(controller.would_target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)
    self.assertEqual(controller.target, 0.0)
    self.assertEqual(controller.applied_target, 0.0)
    self.assertFalse(controller.active)
    self.assertFalse(controller.pending)
    self.assertEqual(params.values["SLCPreviousLimit"], 0.0)  # nothing is persisted in test mode

  def test_test_info_does_not_change_params(self):
    params = make_params(SLCTestInfo=True, SLCFallback=2)
    controller = SpeedLimitController(params)

    step(controller, make_sm(self.clock))

    self.assertNotIn("ExperimentalMode", params.values)
    self.assertEqual(controller.applied_target, 0.0)

  def test_experimental_fallback_steps_aside_for_autospeed(self):
    # openpilot 1.0 keeps autospeed always on, so the fallback no longer toggles ExperimentalMode
    params = make_params(SLCFallback=2, SLCPreviousLimit=0.0)
    controller = SpeedLimitController(params)

    step(controller, make_sm(self.clock), long_enabled=True)

    self.assertFalse(controller.active)
    self.assertEqual(controller.applied_target, 0.0)
    self.assertNotIn("ExperimentalMode", params.values)

  def test_missing_messages_do_not_crash(self):
    """The longitudinal maneuver harness passes a plain dict without the newer services."""
    controller = SpeedLimitController(make_params())
    sm = {"carState": SimpleNamespace(gasPressed=False, brakePressed=False)}

    step(controller, sm)

    self.assertEqual(controller.limit, 0.0)
    self.assertFalse(controller.active)

  def test_stale_camera_reading_is_ignored(self):
    controller = SpeedLimitController(make_params())
    sm = make_sm(self.clock, camera=30 * KMH_TO_MS, camera_age=20.0)

    step(controller, sm)

    self.assertEqual(controller.limit, 0.0)
    self.assertFalse(controller.active)

  def test_confirmation_accepts_with_gas(self):
    controller = SpeedLimitController(make_params(SLCConfirmLower=True))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

    sm = make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    self.assertTrue(controller.pending)
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)  # still on the old target
    self.assertAlmostEqual(controller.would_target, 85 * KMH_TO_MS, delta=abs(85 * KMH_TO_MS) * 1e-6)

    sm["carState"].gasPressed = True
    step(controller, sm)
    self.assertFalse(controller.pending)
    self.assertAlmostEqual(controller.target, 85 * KMH_TO_MS, delta=abs(85 * KMH_TO_MS) * 1e-6)

  def test_confirmation_denied_with_brake_keeps_the_old_target(self):
    controller = SpeedLimitController(make_params(SLCConfirmLower=True))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)
    step(controller, sm)

    sm = make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True, brake=True)
    step(controller, sm)
    step(controller, sm)

    self.assertFalse(controller.pending)
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

    # the same limit is not asked for again
    sm = make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    self.assertFalse(controller.pending)
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

  def test_confirmation_times_out(self):
    controller = SpeedLimitController(make_params(SLCConfirmLower=True))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)
    step(controller, sm)

    sm = make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    self.assertTrue(controller.pending)

    self.clock.advance(31.0)
    # keep the map data fresh while the confirmation runs out; otherwise the source would simply go stale
    step(controller, make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True))
    self.assertFalse(controller.pending)
    self.assertAlmostEqual(controller.target, 110 * KMH_TO_MS, delta=abs(110 * KMH_TO_MS) * 1e-6)

  def test_low_speed_changes_always_ask(self):
    controller = SpeedLimitController(make_params())
    sm = make_sm(self.clock, map_limit=40 * KMH_TO_MS, map_valid=True)
    step(controller, sm)

    sm = make_sm(self.clock, map_limit=45 * KMH_TO_MS, map_valid=True)
    step(controller, sm)
    # 40 km/h is below the confirm threshold, so a higher limit still asks
    self.assertTrue(controller.pending)

  def test_test_info_computes_without_actuating(self):
    controller = SpeedLimitController(make_params(SLCTestInfo=True))
    sm = make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True)

    step(controller, sm)

    self.assertTrue(controller.enabled)
    self.assertTrue(controller.test_info)
    self.assertFalse(controller.actuating)
    self.assertFalse(controller.active)
    self.assertAlmostEqual(controller.would_target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)

  def test_mapbox_fills_the_gap_before_the_fallback(self):
    calls = []

    def http_get(url, params=None, timeout=None):
      calls.append(url)
      return FakeMapboxResponse()

    controller = SpeedLimitController(make_params(SLCUseMapbox=True, MapboxPublicKey="token",
                                                  SLCFallback=0, SLCPreviousLimit=30 * KMH_TO_MS))
    controller.mapbox._http_get = http_get

    sm = make_sm(self.clock)
    step(controller, sm, v_ego=20.0)  # primes the two point trace
    sm["gpsLocation"] = SimpleNamespace(hasFix=True, latitude=52.5 + 30.0 / 111_000.0, longitude=13.4)
    self.clock.advance(10.0)
    step(controller, sm, v_ego=20.0)  # submits the lookup
    if controller.mapbox._future is not None:
      controller.mapbox._future.result()  # the planner never waits, the test does
    self.clock.advance(0.1)
    step(controller, sm, v_ego=20.0)  # collects the answer

    self.assertTrue(calls)
    self.assertAlmostEqual(controller.limit, 70 * KMH_TO_MS, delta=abs(70 * KMH_TO_MS) * 1e-6)
    # the new target sits in the low speed band, so it asks first and the gas pedal accepts
    self.assertTrue(controller.pending)
    sm["carState"].gasPressed = True
    step(controller, sm, v_ego=20.0)
    self.assertEqual(controller.source, SpeedLimitSource.mapbox)
    self.assertAlmostEqual(controller.target, 75 * KMH_TO_MS, delta=abs(75 * KMH_TO_MS) * 1e-6)

  def test_test_info_does_not_query_mapbox(self):
    calls = []

    def http_get(url, params=None, timeout=None):
      calls.append(url)
      return FakeMapboxResponse()

    controller = SpeedLimitController(make_params(SLCTestInfo=True, SLCUseMapbox=True, MapboxPublicKey="token"))
    controller.mapbox._http_get = http_get

    sm = make_sm(self.clock)
    step(controller, sm, v_ego=20.0)
    sm["gpsLocation"] = SimpleNamespace(hasFix=True, latitude=52.5 + 30.0 / 111_000.0, longitude=13.4)
    self.clock.advance(10.0)
    step(controller, sm, v_ego=20.0)
    self.clock.advance(0.1)
    step(controller, sm, v_ego=20.0)

    self.assertFalse(calls)
    self.assertEqual(controller.would_target, 0.0)

  def test_fallback_keeps_the_last_limit(self):
    controller = SpeedLimitController(make_params(SLCFallback=0, SLCPreviousLimit=30 * KMH_TO_MS))
    sm = make_sm(self.clock)

    step(controller, sm)

    self.assertAlmostEqual(controller.limit, 30 * KMH_TO_MS, delta=abs(30 * KMH_TO_MS) * 1e-6)
    self.assertAlmostEqual(controller.target, 35 * KMH_TO_MS, delta=abs(35 * KMH_TO_MS) * 1e-6)

  def test_override_keeps_the_speed_the_driver_held(self):
    controller = SpeedLimitController(make_params(SLCOverride=0))
    sm = make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True)
    step(controller, sm, v_ego=55 * KMH_TO_MS)
    self.assertAlmostEqual(controller.applied_target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)

    sm["carState"].gasPressed = True
    step(controller, sm, v_ego=70 * KMH_TO_MS)
    self.assertAlmostEqual(controller.applied_target, 70 * KMH_TO_MS, delta=abs(70 * KMH_TO_MS) * 1e-6)

    # letting go of the gas keeps the held speed until the limit rises to meet it
    sm["carState"].gasPressed = False
    step(controller, sm, v_ego=70 * KMH_TO_MS)
    self.assertAlmostEqual(controller.applied_target, 70 * KMH_TO_MS, delta=abs(70 * KMH_TO_MS) * 1e-6)

    # a higher limit that the driver accepts ends the override
    sm = make_sm(self.clock, map_limit=70 * KMH_TO_MS, map_valid=True)
    step(controller, sm, v_ego=70 * KMH_TO_MS)
    self.assertTrue(controller.pending)  # 70 km/h is below the confirm threshold, so it asks first

    sm["carState"].gasPressed = True
    step(controller, sm, v_ego=70 * KMH_TO_MS)
    self.assertAlmostEqual(controller.target, 75 * KMH_TO_MS, delta=abs(75 * KMH_TO_MS) * 1e-6)
    self.assertAlmostEqual(controller.applied_target, controller.target, delta=abs(controller.target) * 1e-6)

  def test_reset_to_limit_override(self):
    controller = SpeedLimitController(make_params(SLCOverride=1))
    sm = make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True)
    step(controller, sm, v_ego=55 * KMH_TO_MS)

    sm = make_sm(self.clock, map_limit=50 * KMH_TO_MS, map_valid=True, gas=True)
    step(controller, sm, v_ego=70 * KMH_TO_MS)

    self.assertAlmostEqual(controller.applied_target, 55 * KMH_TO_MS, delta=abs(55 * KMH_TO_MS) * 1e-6)

  def test_match_on_engage_skips_confirmation(self):
    controller = SpeedLimitController(make_params(SLCConfirmLower=True, SLCMatchOnEngage=True))
    sm = make_sm(self.clock, map_limit=100 * KMH_TO_MS, map_valid=True)
    step(controller, sm, long_enabled=False)

    sm = make_sm(self.clock, map_limit=80 * KMH_TO_MS, map_valid=True)
    step(controller, sm, long_enabled=True)

    self.assertFalse(controller.pending)
    self.assertAlmostEqual(controller.target, 85 * KMH_TO_MS, delta=abs(85 * KMH_TO_MS) * 1e-6)
