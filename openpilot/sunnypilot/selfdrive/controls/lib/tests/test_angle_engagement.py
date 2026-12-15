"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from types import SimpleNamespace
from unittest.mock import patch

from opendbc.car import structs
from openpilot.common.test import OpenpilotTestCase
from openpilot.sunnypilot.selfdrive.controls.controlsd_ext import ControlsExt
from openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement import (
  ANGLE_STEER_TX_HZ,
  LateralEngagementGate,
  SteeringBlockMonitor,
)

SafetyModel = structs.CarParams.SafetyModel


def make_panda(controls_allowed=True, controls_allowed_lateral=True, blocked=0, safety_model=SafetyModel.tesla):
  return SimpleNamespace(
    controlsAllowed=controls_allowed,
    controlsAllowedLateral=controls_allowed_lateral,
    safetyTxBlocked=blocked,
    safetyModel=safety_model,
  )


class FakeSubMaster(dict):
  def __init__(self, panda_states=None, mads_available=False, panda_updated=False,
               include_panda_states=True, include_updated=True):
    data = {
      'selfdriveStateSP': SimpleNamespace(mads=SimpleNamespace(available=mads_available)),
    }
    if include_panda_states:
      data['pandaStates'] = [] if panda_states is None else panda_states
    super().__init__(data)
    self.updated = {}
    if include_updated:
      self.updated['pandaStates'] = panda_updated


def make_controls_ext(angle_steering=True, steer_tx_hz=ANGLE_STEER_TX_HZ['tesla']):
  ext = object.__new__(ControlsExt)
  ext.lateral_engage_gate = LateralEngagementGate()
  ext.steer_tx_hz = steer_tx_hz if angle_steering else None
  ext.angle_steering = angle_steering
  ext.steering_block_monitor = SteeringBlockMonitor(steer_tx_hz)
  return ext


class TestLateralEngagementGate(OpenpilotTestCase):

  def test_no_panda_fails_open(self):
    gate = LateralEngagementGate()
    assert gate.update(True, [], False, 0.0) is True
    assert gate.update(False, [], False, 0.01) is False
    assert gate.update(True, None, False, 0.1) is True
    assert gate.update(False, [], False, 0.11) is False
    assert gate.update(True, (p for p in []), True, 0.2) is True
    assert gate.release_count == 3

  def test_waits_for_controls_allowed(self):
    gate = LateralEngagementGate()
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 10.0) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 10.05) is False
      assert gate.update(True, [make_panda(controls_allowed=True)], False, 10.1) is True

    assert gate.deferred_cycles == 2
    assert abs(gate.last_wait_ms - 100.0) < 1e-6
    assert gate.release_count == 1
    assert mock_log.event.called
    assert mock_log.event.call_args.args[0] == "lateral_engage_gate"

  def test_all_non_ignored_pandas_must_allow(self):
    gate = LateralEngagementGate()
    blocking = make_panda(controls_allowed=False)
    allowing = make_panda(controls_allowed=True)
    assert gate.update(True, [allowing, blocking], False, 0.0) is False
    assert gate.update(True, [allowing, allowing], False, 0.1) is True

  def test_silent_and_no_output_ignored(self):
    gate = LateralEngagementGate()
    blocked_silent = make_panda(controls_allowed=False, safety_model=SafetyModel.silent)
    blocked_no_output = make_panda(controls_allowed=False, safety_model=SafetyModel.noOutput)
    allowing = make_panda(controls_allowed=True)
    assert gate.update(True, [blocked_silent, allowing], False, 0.0) is True
    assert gate.update(False, [], False, 0.1) is False
    assert gate.update(True, [blocked_no_output, allowing], False, 0.2) is True

  def test_mads_uses_controls_allowed_lateral(self):
    gate = LateralEngagementGate()
    old_firmware = make_panda(controls_allowed=True, controls_allowed_lateral=False)
    lateral_only = make_panda(controls_allowed=False, controls_allowed_lateral=True)
    fully_blocked = make_panda(controls_allowed=False, controls_allowed_lateral=False)

    # Old firmware fallback: controlsAllowedLateral may stay False while controlsAllowed is True.
    assert gate.update(True, [old_firmware], True, 0.0) is True
    assert gate.update(False, [], True, 0.1) is False
    # MADS lateral-only: controlsAllowed False but controlsAllowedLateral True.
    assert gate.update(True, [lateral_only], True, 0.2) is True
    assert gate.update(False, [], True, 0.3) is False
    # Both flags False blocks in MADS mode.
    assert gate.update(True, [fully_blocked], True, 0.4) is False
    assert gate.update(True, [old_firmware], True, 0.5) is True
    assert gate.update(False, [], True, 0.6) is False
    # Non-MADS uses controlsAllowed only.
    assert gate.update(True, [lateral_only], False, 0.7) is False
    assert gate.update(True, [old_firmware], False, 0.8) is True

  def test_gate_logs_stuck_once_after_deferral(self):
    gate = LateralEngagementGate()
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 0.0) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 0.9) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 1.0) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 2.0) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 3.0) is False

    stuck_events = [c for c in mock_log.event.call_args_list if c.args[0] == "lateral_engage_gate_stuck"]
    assert len(stuck_events) == 1
    assert stuck_events[0].kwargs["error"] is True
    assert stuck_events[0].kwargs["waited_ms"] >= 1000.0

    # Falling edge and a new rising edge allow the stuck log to fire again.
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log2:
      assert gate.update(False, [], False, 3.1) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 3.2) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 4.3) is False
    stuck_events2 = [c for c in mock_log2.event.call_args_list if c.args[0] == "lateral_engage_gate_stuck"]
    assert len(stuck_events2) == 1

  def test_latch_no_flap_and_falling_edge_reset(self):
    gate = LateralEngagementGate()
    assert gate.update(True, [make_panda(controls_allowed=True)], False, 0.0) is True
    assert gate.release_count == 1
    assert gate.update(True, [make_panda(controls_allowed=False)], False, 0.01) is True
    assert gate.update(True, [make_panda(controls_allowed=False)], False, 0.02) is True
    assert gate.release_count == 1

    assert gate.update(False, [], False, 0.03) is False
    assert gate.update(True, [make_panda(controls_allowed=False)], False, 0.04) is False
    assert gate.update(True, [make_panda(controls_allowed=True)], False, 0.05) is True
    assert gate.release_count == 2

  def test_counters_and_wait_time(self):
    gate = LateralEngagementGate()
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 1.0) is False
      assert gate.update(True, [make_panda(controls_allowed=False)], False, 1.25) is False
      assert gate.update(True, [make_panda(controls_allowed=True)], False, 1.5) is True

    assert gate.deferred_cycles == 2
    assert abs(gate.last_wait_ms - 500.0) < 1e-6
    assert gate.release_count == 1
    assert mock_log.event.call_args.args[0] == "lateral_engage_gate"
    assert mock_log.event.call_args.kwargs["deferred_cycles"] == 2
    assert mock_log.event.call_args.kwargs["release_count"] == 1
    assert mock_log.event.call_args.kwargs["mads"] is False

  def test_generator_panda_states(self):
    gate = LateralEngagementGate()
    states = (p for p in [make_panda(controls_allowed=True)])
    assert gate.update(True, states, False, 0.0) is True


class TestSteeringBlockMonitor(OpenpilotTestCase):

  def test_angle_steer_tx_hz_brand_matrix_and_thresholds(self):
    expected_hz = {
      'tesla': 50.0,
      'byd': 50.0,
      'toyota': 50.0,
      'nissan': 100.0,
      'psa': 20.0,
    }
    assert ANGLE_STEER_TX_HZ == expected_hz
    assert 'ford' not in ANGLE_STEER_TX_HZ

    expected_thresholds = {
      'tesla': (4, 8, 3),
      'byd': (4, 8, 3),
      'toyota': (4, 8, 3),
      'nissan': (8, 15, 2),
      'psa': (2, 4, 6),
    }
    for brand, hz in expected_hz.items():
      monitor = SteeringBlockMonitor(hz)
      threshold, immediate, hold = expected_thresholds[brand]
      assert monitor.block_delta_threshold == threshold
      assert monitor.block_delta_immediate == immediate
      assert monitor.resync_hold_cycles == hold

  @staticmethod
  def init_monitor(monitor, pandas=None, mads_available=False, lat_active=True):
    if pandas is None:
      pandas = [make_panda(blocked=0)]
    return monitor.update(pandas, lat_active, mads_available, True, 0.0)

  def test_ignores_single_das_control_sized_delta(self):
    monitor = SteeringBlockMonitor()
    assert self.init_monitor(monitor) is False
    assert monitor.update([make_panda(blocked=3)], True, False, True, 0.1) is False
    assert monitor.resync_count == 0
    assert monitor.block_detected is False

  def test_confirms_after_two_samples_at_threshold(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=4)], True, False, True, 0.1) is False
      assert monitor.block_detected is False
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.2) is True
    assert monitor.block_detected is True
    assert monitor.resync_count == 1

  def test_50hz_realistic_delta_confirms_after_two_samples(self):
    # 5 steering frames per 100 ms pandaStates sample is the realistic blocked rate.
    monitor = SteeringBlockMonitor(50.0)
    assert monitor.block_delta_threshold == 4
    assert monitor.block_delta_immediate == 8
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      # First delta of 5 reaches the threshold (streak 1) but is not confirmed.
      assert monitor.update([make_panda(blocked=5)], True, False, True, 0.1) is False
      assert monitor.block_detected is False
      # Second delta of 5 confirms (streak 2) and starts the resync. The immediate
      # threshold of 8 is a coalesced-sample safeguard, not the normal path.
      assert monitor.update([make_panda(blocked=10)], True, False, True, 0.2) is True
    assert monitor.block_detected is True
    assert monitor.resync_count == 1

  def test_50hz_das_control_delta_stays_below_threshold(self):
    # A single DAS_control-sized delta (3) repeated stays below threshold -> no resync.
    monitor = SteeringBlockMonitor(50.0)
    self.init_monitor(monitor)
    blocked = 0
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      for i in range(200):
        blocked += 3
        assert monitor.update([make_panda(blocked=blocked)], True, False, True, 0.1 + i * 0.01) is False
    assert monitor.resync_count == 0
    assert monitor.block_detected is False
    assert not [c for c in mock_log.event.call_args_list if c.args[0] == "steering_block_resync"]

  def test_immediate_threshold_single_sample(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
    assert monitor.resync_count == 1

  def test_resync_hold_length_exactly(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      results = [monitor.update([make_panda(blocked=8)], True, False, True, 0.1)]
      results += [monitor.update([make_panda(blocked=8)], True, False, True, 0.1 + i * 0.01)
                  for i in range(1, monitor.resync_hold_cycles + 2)]
    assert results[:monitor.resync_hold_cycles] == [True] * monitor.resync_hold_cycles
    assert results[monitor.resync_hold_cycles:] == [False, False]
    assert monitor.resync_count == 1

  def test_hold_ignores_deltas_and_updates_baseline(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
      for i in range(1, monitor.resync_hold_cycles):
        assert monitor.update([make_panda(blocked=8 + i * 10)], True, False, True, 0.1 + i * 0.01) is True
    # Baseline is synced to the last held value; next sample with the same value is clean.
    last = 8 + (monitor.resync_hold_cycles - 1) * 10
    assert monitor.update([make_panda(blocked=last)], True, False, True, 0.2) is False
    assert monitor.block_detected is False

  def test_cooldown_blocks_second_resync(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
      for i in range(1, monitor.resync_hold_cycles):
        monitor.update([make_panda(blocked=8)], True, False, True, 0.1 + i * 0.01)
      assert monitor.update([make_panda(blocked=16)], True, False, True, 0.2) is False
    assert monitor.resync_count == 1
    assert monitor.block_detected is True

  def test_max_resyncs_and_exhausted_log_once(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    blocked = 0
    true_results = 0
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      for i in range(600):
        blocked += 5
        if monitor.update([make_panda(blocked=blocked)], True, False, True, 0.1 + i * 0.01):
          true_results += 1

    assert monitor.resync_count == SteeringBlockMonitor.MAX_RESYNCS_PER_ENGAGE
    assert true_results == monitor.resync_hold_cycles * SteeringBlockMonitor.MAX_RESYNCS_PER_ENGAGE
    resync_events = [c for c in mock_log.event.call_args_list if c.args[0] == "steering_block_resync"]
    exhausted_events = [c for c in mock_log.event.call_args_list if c.args[0] == "steering_block_resync_exhausted"]
    assert len(resync_events) == SteeringBlockMonitor.MAX_RESYNCS_PER_ENGAGE
    assert len(exhausted_events) == 1
    assert exhausted_events[0].kwargs["error"] is True

  def test_resync_budget_rearms_after_clean_window(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    blocked = 0
    t = 0.0
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog") as mock_log:
      # Burn the initial budget and reach the exhausted log.
      for _ in range(600):
        blocked += 5
        monitor.update([make_panda(blocked=blocked)], True, False, True, t)
        t += 0.01
      assert monitor.resync_count == SteeringBlockMonitor.MAX_RESYNCS_PER_ENGAGE
      assert monitor._exhausted_logged is True

      # A sustained clean window (> RESYNC_REARM_SECONDS) re-arms the budget.
      # controlsd calls update() at 100 Hz while pandaStates updates at 10 Hz.
      for i in range(600):
        monitor.update([make_panda(blocked=blocked)], True, False, i % 10 == 0, t)
        t += 0.01
      assert monitor._attempts_this_engage == 0
      assert monitor._exhausted_logged is False

      # A new blocked delta resyncs again with the re-armed budget.
      blocked += 5
      assert monitor.update([make_panda(blocked=blocked)], True, False, True, t) is False
      t += 0.01
      blocked += 5
      assert monitor.update([make_panda(blocked=blocked)], True, False, True, t) is True
      t += 0.01
      assert monitor.resync_count == SteeringBlockMonitor.MAX_RESYNCS_PER_ENGAGE + 1

      # Exhausting the re-armed budget logs again.
      for _ in range(600):
        blocked += 5
        monitor.update([make_panda(blocked=blocked)], True, False, True, t)
        t += 0.01

    exhausted_events = [c for c in mock_log.event.call_args_list if c.args[0] == "steering_block_resync_exhausted"]
    assert len(exhausted_events) == 2

  def test_counter_regression_resets_baseline(self):
    monitor = SteeringBlockMonitor()
    assert monitor.update([make_panda(blocked=10)], True, False, True, 0.0) is False
    assert monitor.update([make_panda(blocked=5)], True, False, True, 0.1) is False
    assert monitor.block_detected is False
    assert monitor.resync_count == 0
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=13)], True, False, True, 0.2) is True
    assert monitor.resync_count == 1

  def test_list_length_change_resets_deltas(self):
    monitor = SteeringBlockMonitor()
    assert monitor.update([make_panda(blocked=5)], True, False, True, 0.0) is False
    assert monitor.update([make_panda(blocked=20), make_panda(blocked=20)], True, False, True, 0.1) is False
    assert monitor.resync_count == 0
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=20), make_panda(blocked=28)], True, False, True, 0.2) is True
    assert monitor.resync_count == 1

  def test_panda_updated_false_ignored(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    assert monitor.update([make_panda(blocked=100)], True, False, False, 0.1) is False
    assert monitor.resync_count == 0
    assert monitor.block_detected is False
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=100)], True, False, True, 0.2) is True
    assert monitor.resync_count == 1

  def test_not_allowed_pandas_do_not_resync(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    assert monitor.update([make_panda(controls_allowed=False, blocked=8)], True, False, True, 0.1) is False
    assert monitor.resync_count == 0
    assert monitor.block_detected is False
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(controls_allowed=True, blocked=16)], True, False, True, 0.2) is True
    assert monitor.resync_count == 1

  def test_mads_uses_controls_allowed_lateral(self):
    # Old firmware fallback: controlsAllowed True implies lateral allowed even if
    # controlsAllowedLateral is still False.
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor, mads_available=True)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(controls_allowed=True, controls_allowed_lateral=False, blocked=8)],
                            True, True, True, 0.1) is True
    assert monitor.resync_count == 1

    # MADS lateral-only: controlsAllowed False but controlsAllowedLateral True.
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor, mads_available=True)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(controls_allowed=False, controls_allowed_lateral=True, blocked=8)],
                            True, True, True, 0.1) is True
    assert monitor.resync_count == 1

    # Both flags False must block resyncs.
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor, mads_available=True)
    assert monitor.update([make_panda(controls_allowed=False, controls_allowed_lateral=False, blocked=8)],
                          True, True, True, 0.1) is False
    assert monitor.resync_count == 0
    assert monitor.block_detected is False

  def test_psa_20hz_thresholds_and_hold(self):
    monitor = SteeringBlockMonitor(20.0)
    assert monitor.block_delta_threshold == 2
    assert monitor.block_delta_immediate == 4
    assert monitor.resync_hold_cycles == 6
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      # A single delta of 1 is below threshold and ignored.
      assert monitor.update([make_panda(blocked=1)], True, False, True, 0.1) is False
      assert monitor.block_detected is False
      # First delta of 2 reaches the threshold but is not yet confirmed.
      assert monitor.update([make_panda(blocked=3)], True, False, True, 0.2) is False
      assert monitor.block_detected is False
      # Second consecutive delta of 2 confirms and starts a resync.
      assert monitor.update([make_panda(blocked=5)], True, False, True, 0.3) is True
      assert monitor.block_detected is True
      assert monitor.resync_count == 1
      hold = monitor.resync_hold_cycles
      results = [True]
      results += [monitor.update([make_panda(blocked=5)], True, False, True, 0.3 + i * 0.01)
                  for i in range(1, hold + 1)]
    assert results[:hold] == [True] * hold
    assert results[hold:] == [False]
    assert monitor.resync_count == 1

  def test_psa_20hz_immediate_delta(self):
    monitor = SteeringBlockMonitor(20.0)
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=4)], True, False, True, 0.1) is True
    assert monitor.resync_count == 1
    assert monitor.block_detected is True

  def test_nissan_100hz_thresholds_and_hold(self):
    monitor = SteeringBlockMonitor(100.0)
    assert monitor.block_delta_threshold == 8
    assert monitor.block_delta_immediate == 15
    assert monitor.resync_hold_cycles == 2
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      # Delta 7 stays below threshold.
      assert monitor.update([make_panda(blocked=7)], True, False, True, 0.1) is False
      assert monitor.resync_count == 0
      # Delta 15 triggers immediately.
      assert monitor.update([make_panda(blocked=22)], True, False, True, 0.2) is True
      # Hold length is exactly 2 True calls (trigger + one more).
      assert monitor.update([make_panda(blocked=22)], True, False, True, 0.21) is True
      assert monitor.update([make_panda(blocked=22)], True, False, True, 0.22) is False
    assert monitor.resync_count == 1
    assert monitor.block_detected is False

  def test_stale_panda_states_clears_block_detected(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
      # Exhaust the resync hold without fresh pandaStates samples.
      assert monitor.update([make_panda(blocked=8)], True, False, False, 0.2) is True
      assert monitor.update([make_panda(blocked=8)], True, False, False, 0.3) is True
    assert monitor.block_detected is True
    assert monitor.resync_count == 1
    # pandaStates is now stale (>1 s): clear the block indication, no new resync.
    assert monitor.update([make_panda(blocked=8)], True, False, False, 1.5) is False
    assert monitor.block_detected is False
    assert monitor.resync_count == 1
    # Subsequent fresh, clean samples behave normally.
    assert monitor.update([make_panda(blocked=8)], True, False, True, 1.6) is False
    assert monitor.block_detected is False

  def test_block_detected_lifecycle(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=4)], True, False, True, 0.1) is False
      assert monitor.block_detected is False
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.2) is True
      assert monitor.block_detected is True
      for i in range(1, monitor.resync_hold_cycles):
        assert monitor.update([make_panda(blocked=8)], True, False, True, 0.2 + i * 0.01) is True
        assert monitor.block_detected is True
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.3) is False
      assert monitor.block_detected is False

  def test_block_detected_cleared_when_pandas_not_allowing(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
      for i in range(1, monitor.resync_hold_cycles):
        monitor.update([make_panda(blocked=8)], True, False, True, 0.1 + i * 0.01)
    assert monitor.block_detected is True
    assert monitor.update([make_panda(controls_allowed=False, blocked=100)], True, False, True, 0.2) is False
    assert monitor.block_detected is False

  def test_lat_active_false_resets_engagement_and_baseline(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
    assert monitor.resync_count == 1
    assert monitor.block_detected is True

    assert monitor.update([make_panda(blocked=50)], False, False, True, 0.2) is False
    assert monitor.block_detected is False
    assert monitor.resync_count == 1

    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=58)], True, False, True, 0.3) is True
    assert monitor.resync_count == 2

  def test_reset_clears_counters(self):
    monitor = SteeringBlockMonitor()
    self.init_monitor(monitor)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      assert monitor.update([make_panda(blocked=8)], True, False, True, 0.1) is True
    monitor.reset()
    assert monitor.resync_count == 0
    assert monitor.block_detected is False


class TestControlsExtLateralActiveIntegration(OpenpilotTestCase):

  def test_tesla_angle_gate_and_blocked_resync_lifecycle(self):
    ext = make_controls_ext(angle_steering=True, steer_tx_hz=ANGLE_STEER_TX_HZ['tesla'])
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      sm = FakeSubMaster([make_panda(controls_allowed=False, blocked=0)], mads_available=False, panda_updated=True)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.0), (False, False))

      sm = FakeSubMaster([make_panda(controls_allowed=True, blocked=0)], mads_available=False, panda_updated=True)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.1), (True, False))

      # 5 blocked steering frames per 100 ms pandaStates sample.
      hold = ext.steering_block_monitor.resync_hold_cycles
      blocked = 0
      results = []
      for i in range(hold + 2):
        blocked += 5
        sm = FakeSubMaster([make_panda(controls_allowed=True, blocked=blocked)],
                           mads_available=False, panda_updated=True)
        lat_control_active, resync_active = ext.update_lateral_active(sm, True, 0.2 + i * 0.1)
        self.assertTrue(lat_control_active)
        results.append(resync_active)

    self.assertEqual(hold, 3)
    self.assertEqual(results[:1], [False])
    self.assertEqual(results[1:1 + hold], [True] * hold)
    self.assertEqual(results[1 + hold:], [False] * (len(results) - 1 - hold))
    self.assertEqual(ext.steering_block_monitor.resync_count, 1)

  def test_mads_available_uses_controls_allowed_or_lateral(self):
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      ext = make_controls_ext(angle_steering=True)
      lateral_only = FakeSubMaster(
        [make_panda(controls_allowed=False, controls_allowed_lateral=True)],
        mads_available=True, panda_updated=True)
      self.assertEqual(ext.update_lateral_active(lateral_only, True, 0.0), (True, False))

      fully_blocked_ext = make_controls_ext(angle_steering=True)
      fully_blocked = FakeSubMaster(
        [make_panda(controls_allowed=False, controls_allowed_lateral=False)],
        mads_available=True, panda_updated=True)
      self.assertEqual(fully_blocked_ext.update_lateral_active(fully_blocked, True, 0.0), (False, False))

      non_mads_ext = make_controls_ext(angle_steering=True)
      non_mads = FakeSubMaster(
        [make_panda(controls_allowed=False, controls_allowed_lateral=True)],
        mads_available=False, panda_updated=True)
      self.assertEqual(non_mads_ext.update_lateral_active(non_mads, True, 0.0), (False, False))

  def test_non_angle_brand_gate_releases_but_never_resyncs(self):
    ext = make_controls_ext(angle_steering=False)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      sm = FakeSubMaster([make_panda(controls_allowed=False, blocked=0)],
                         mads_available=False, panda_updated=True)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.0), (False, False))

      sm = FakeSubMaster([make_panda(controls_allowed=True, blocked=0)],
                         mads_available=False, panda_updated=True)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.1), (True, False))

      blocked = 0
      for i in range(20):
        blocked += 5
        sm = FakeSubMaster([make_panda(controls_allowed=True, blocked=blocked)],
                           mads_available=False, panda_updated=True)
        self.assertEqual(ext.update_lateral_active(sm, True, 0.2 + i * 0.1), (True, False))

    self.assertEqual(ext.steering_block_monitor.resync_count, 0)
    self.assertFalse(ext.steering_block_monitor.block_detected)

  def test_missing_panda_states_and_updated_fail_open(self):
    ext = make_controls_ext(angle_steering=True)
    with patch("openpilot.sunnypilot.selfdrive.controls.lib.angle_engagement.cloudlog"):
      sm = FakeSubMaster(include_panda_states=False, include_updated=False, mads_available=False)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.0), (True, False))
      self.assertEqual(ext.update_lateral_active(sm, False, 0.1), (False, False))

      sm = FakeSubMaster(include_panda_states=False, include_updated=True,
                         panda_updated=True, mads_available=False)
      self.assertEqual(ext.update_lateral_active(sm, True, 0.2), (True, False))

    self.assertEqual(ext.steering_block_monitor.resync_count, 0)
