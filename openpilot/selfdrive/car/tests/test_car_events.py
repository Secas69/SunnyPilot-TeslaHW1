from unittest.mock import patch

from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from opendbc.car.structs import car
from opendbc.car import DT_CTRL
from opendbc.car.car_helpers import interfaces

from openpilot.selfdrive.car.car_events import CarEvents

EventName = log.OnroadEvent.EventName


def _make_cp(candidate: str):
  return interfaces[candidate].get_non_essential_params(candidate)


def _logged_events(mock_cloudlog, name: str):
  return [call.kwargs for call in mock_cloudlog.event.call_args_list if call.args and call.args[0] == name]


class TestCarEvents(OpenpilotTestCase):
  def setup_method(self):
    self.tesla_cp = _make_cp('TESLA_MODEL_S_HW3')
    self.toyota_cp = _make_cp('TOYOTA_RAV4')
    self.CC = car.CarControl()

  def test_existing_temporary_fault_events_unchanged(self):
    car_events = CarEvents(self.tesla_cp)
    CS = car.CarState(steerFaultTemporary=True, standstill=True)
    events = car_events.update(CS, car.CarState(), self.CC)
    self.assertTrue(events.has(EventName.steerTempUnavailableSilent))
    self.assertFalse(events.has(EventName.steerTempUnavailable))

    car_events = CarEvents(self.tesla_cp)
    CS_prev = car.CarState(steerFaultTemporary=True)
    CS = car.CarState(steerFaultTemporary=True, steeringPressed=True)
    events = car_events.update(CS, CS_prev, self.CC)
    self.assertTrue(events.has(EventName.steerTempUnavailableSilent))
    self.assertFalse(events.has(EventName.steerTempUnavailable))

    car_events = CarEvents(self.tesla_cp)
    CS_clear = car.CarState()
    for _ in range(int(1.5 / DT_CTRL) + 1):
      car_events.update(CS_clear, CS_clear, self.CC)
    CS = car.CarState(steerFaultTemporary=True, standstill=False, steeringPressed=False)
    events = car_events.update(CS, CS_clear, self.CC)
    self.assertTrue(events.has(EventName.steerTempUnavailable))
    self.assertFalse(events.has(EventName.steerTempUnavailableSilent))

    car_events = CarEvents(self.tesla_cp)
    CS = car.CarState(steerFaultPermanent=True)
    events = car_events.update(CS, car.CarState(), self.CC)
    self.assertTrue(events.has(EventName.steerUnavailable))

  def test_tesla_temporary_fault_short(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultTemporary=True, vEgo=10.0)
      CS_off = car.CarState(vEgo=8.0)
      for _ in range(49):
        car_events.update(CS_on, CS_on, self.CC)

      onset = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')
      self.assertEqual(len(onset), 1)
      self.assertEqual(onset[0]['vEgo'], 10.0)
      self.assertFalse(onset[0]['steerFaultPermanent'])
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent'), [])
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear'), [])

      car_events.update(CS_off, CS_on, self.CC)
      clear = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear')
      self.assertEqual(len(clear), 1)
      self.assertAlmostEqual(clear[0]['duration_s'], 49 * DT_CTRL, places=6)
      self.assertEqual(clear[0]['vEgo'], 8.0)

  def test_tesla_temporary_fault_persistent(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultTemporary=True, vEgo=10.0)
      CS_off = car.CarState(vEgo=8.0)
      for _ in range(500):
        car_events.update(CS_on, CS_on, self.CC)

      onset = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')
      persistent = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent')
      self.assertEqual(len(onset), 1)
      self.assertEqual(len(persistent), 1)
      self.assertTrue(persistent[0]['error'])
      self.assertGreaterEqual(persistent[0]['duration_s'], 5.0)
      self.assertEqual(persistent[0]['vEgo'], 10.0)
      self.assertFalse(persistent[0]['steerFaultPermanent'])

      car_events.update(CS_off, CS_on, self.CC)
      clear = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear')
      self.assertEqual(len(clear), 1)
      self.assertAlmostEqual(clear[0]['duration_s'], 500 * DT_CTRL, places=6)

      car_events.update(CS_on, CS_off, self.CC)
      onset = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')
      self.assertEqual(len(onset), 2)

  def test_tesla_temporary_fault_499_cycles_not_persistent(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultTemporary=True, vEgo=10.0)
      CS_off = car.CarState(vEgo=8.0)
      for _ in range(499):
        car_events.update(CS_on, CS_on, self.CC)

      self.assertEqual(len(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')), 1)
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent'), [])
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear'), [])

      car_events.update(CS_off, CS_on, self.CC)
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent'), [])
      clear = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear')
      self.assertEqual(len(clear), 1)
      self.assertAlmostEqual(clear[0]['duration_s'], 499 * DT_CTRL, places=6)
      self.assertEqual(clear[0]['vEgo'], 8.0)

  def test_tesla_temporary_fault_550_cycles_persistent_once(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultTemporary=True, vEgo=10.0)
      CS_off = car.CarState(vEgo=8.0)
      for _ in range(550):
        car_events.update(CS_on, CS_on, self.CC)

      self.assertEqual(len(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')), 1)
      persistent = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent')
      self.assertEqual(len(persistent), 1)
      self.assertTrue(persistent[0]['error'])
      self.assertGreaterEqual(persistent[0]['duration_s'], 5.0)
      self.assertAlmostEqual(persistent[0]['duration_s'], 500 * DT_CTRL, places=6)
      self.assertEqual(persistent[0]['vEgo'], 10.0)

      car_events.update(CS_off, CS_on, self.CC)
      clear = _logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear')
      self.assertEqual(len(clear), 1)
      self.assertAlmostEqual(clear[0]['duration_s'], 550 * DT_CTRL, places=6)
      self.assertEqual(clear[0]['vEgo'], 8.0)
      self.assertEqual(len(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent')), 1)

  def test_tesla_temporary_fault_transient_never_persistent(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultTemporary=True, vEgo=10.0)
      CS_off = car.CarState()
      for _ in range(50):
        car_events.update(CS_on, CS_on, self.CC)
      car_events.update(CS_off, CS_on, self.CC)

      self.assertEqual(len(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_onset')), 1)
      self.assertEqual(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_persistent'), [])
      self.assertEqual(len(_logged_events(mock_cloudlog, 'tesla_steer_fault_temporary_clear')), 1)

  def test_non_tesla_emits_no_tesla_diagnostics(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.toyota_cp)
      CS_on = car.CarState(steerFaultTemporary=True, steerFaultPermanent=True, vEgo=10.0)
      CS_off = car.CarState()
      for _ in range(500):
        car_events.update(CS_on, CS_on, self.CC)
      car_events.update(CS_off, CS_on, self.CC)

      tesla_calls = [call for call in mock_cloudlog.event.call_args_list
                     if call.args and str(call.args[0]).startswith('tesla_')]
      self.assertEqual(tesla_calls, [])

    car_events = CarEvents(self.toyota_cp)
    CS = car.CarState(steerFaultTemporary=True, standstill=True)
    events = car_events.update(CS, car.CarState(), self.CC)
    self.assertTrue(events.has(EventName.steerTempUnavailableSilent))

    car_events = CarEvents(self.toyota_cp)
    CS = car.CarState(steerFaultPermanent=True)
    events = car_events.update(CS, car.CarState(), self.CC)
    self.assertTrue(events.has(EventName.steerUnavailable))

  def test_tesla_permanent_fault_onset(self):
    with patch('openpilot.selfdrive.car.car_events.cloudlog') as mock_cloudlog:
      car_events = CarEvents(self.tesla_cp)
      CS_on = car.CarState(steerFaultPermanent=True, vEgo=10.0)
      CS_off = car.CarState()
      for _ in range(10):
        events = car_events.update(CS_on, CS_on, self.CC)
        self.assertTrue(events.has(EventName.steerUnavailable))

      onset = _logged_events(mock_cloudlog, 'tesla_steer_fault_permanent_onset')
      self.assertEqual(len(onset), 1)
      self.assertTrue(onset[0]['error'])
      self.assertEqual(onset[0]['vEgo'], 10.0)

      car_events.update(CS_off, CS_on, self.CC)
      car_events.update(CS_on, CS_off, self.CC)
      onset = _logged_events(mock_cloudlog, 'tesla_steer_fault_permanent_onset')
      self.assertEqual(len(onset), 2)
