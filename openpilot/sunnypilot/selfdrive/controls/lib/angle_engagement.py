"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Angle-steering engagement helpers:

- LateralEngagementGate defers a lateral engagement request on its rising edge
  until every relevant panda reports that lateral control is allowed. This
  avoids engaging against a safety state that has not yet caught up (important
  for MADS, where lateral-only engagement uses controlsAllowedLateral).
- SteeringBlockMonitor watches the panda safetyTxBlocked counters while angle
  steering is active. If the panda is persistently rejecting steering frames,
  it briefly drops latActive so the car controller can resynchronize at the
  measured steering angle, and it exposes block_detected for the existing
  steering saturation alert.
"""
import math

from opendbc.car import structs
from openpilot.common.swaglog import cloudlog

SafetyModel = structs.CarParams.SafetyModel
IGNORED_SAFETY_MODES = (SafetyModel.silent, SafetyModel.noOutput)

# Steering TX frequency per brand for angle controllers that implement the
# rising-edge angle anchor (apply_*_steer_angle_limits with lat_active_prev).
# Only these brands' angle controllers resynchronize at the measured steering
# angle when latActive is dropped, so only they may drive SteeringBlockMonitor
# and the block_detected saturation forcing. New angle ports must be added here
# once their controller uses apply_*_steer_angle_limits with lat_active_prev.
ANGLE_STEER_TX_HZ = {
  'tesla': 50.0,
  'byd': 50.0,
  'toyota': 50.0,
  'nissan': 100.0,
  'psa': 20.0,
}


def _relevant_pandas(panda_states):
  return [ps for ps in panda_states if getattr(ps, "safetyModel", None) not in IGNORED_SAFETY_MODES]


def _pandas_allow_lateral(relevant_pandas, mads_available: bool) -> bool:
  # Empty or ignored-only panda lists fail open (replay/simulation/not yet received).
  if not relevant_pandas:
    return True
  if mads_available:
    # controlsAllowedLateral is the union bit (controls_allowed || controls_allowed_lateral)
    # on current firmware. Old firmware may leave controlsAllowedLateral default false while
    # controlsAllowed is true, so treat global controls allowed as implying lateral allowed.
    return all((bool(ps.controlsAllowed) or bool(ps.controlsAllowedLateral)) for ps in relevant_pandas)
  return all(bool(ps.controlsAllowed) for ps in relevant_pandas)


def _blocked_counts(relevant_pandas):
  return [int(getattr(ps, "safetyTxBlocked", 0)) for ps in relevant_pandas]


class LateralEngagementGate:
  """Defers a rising-edge lateral request until all relevant pandas allow lateral."""

  def __init__(self):
    self.deferred_cycles = 0
    self.last_wait_ms = 0.0
    self.release_count = 0

    self._requested = False
    self._released = False
    self._deferral_start = None
    self._deferred_this_engage = False
    self._stuck_logged = False

  def update(self, requested_active: bool, panda_states, mads_available: bool, now: float) -> bool:
    states = list(panda_states) if panda_states is not None else []
    relevant = _relevant_pandas(states)

    if not requested_active:
      # Falling edge: reset latch and per-engagement state, keep cumulative stats.
      self._requested = False
      self._released = False
      self._deferral_start = None
      self._deferred_this_engage = False
      self._stuck_logged = False
      return False

    if not self._requested:
      self._requested = True
      self._released = False
      self._deferral_start = now
      self._deferred_this_engage = False
      self._stuck_logged = False

    if self._released:
      # Latch release while requested_active stays True (no flapping on brief panda drop).
      return True

    if _pandas_allow_lateral(relevant, mads_available):
      waited_ms = max(0.0, (now - self._deferral_start) * 1000.0) if self._deferral_start is not None else 0.0
      self._released = True
      self.release_count += 1
      if self._deferred_this_engage or waited_ms > 0.0:
        self.last_wait_ms = waited_ms
        cloudlog.event("lateral_engage_gate", deferred_cycles=self.deferred_cycles, waited_ms=self.last_wait_ms,
                       release_count=self.release_count, mads=bool(mads_available))
      return True

    self.deferred_cycles += 1
    if not self._deferred_this_engage:
      self._deferred_this_engage = True
      cloudlog.event("lateral_engage_gate", deferred_cycles=self.deferred_cycles, waited_ms=0.0,
                     release_count=self.release_count, mads=bool(mads_available))
    if not self._stuck_logged and self._deferral_start is not None and \
       (now - self._deferral_start) >= 1.0:
      # Still not released after a full second. Panda safety remains the authority;
      # selfdrived/mads will disengage on a sustained controls mismatch if applicable.
      self._stuck_logged = True
      cloudlog.event("lateral_engage_gate_stuck", error=True, deferred_cycles=self.deferred_cycles,
                     waited_ms=(now - self._deferral_start) * 1000.0, release_count=self.release_count,
                     mads=bool(mads_available))
    return False


class SteeringBlockMonitor:
  """Detects persistent panda steering TX blocks (angle steering) and requests short resyncs.

  Thresholds scale with the brand's steering TX rate (ANGLE_STEER_TX_HZ) because
  pandaStates is published at 10 Hz. Expected blocked steering frames per sample:

  - Tesla/BYD/Toyota (50 Hz): 5 frames/sample -> threshold 4, immediate 8,
    hold 3 cycles (~2 inactive steering frames).
  - Nissan (100 Hz): 10 frames/sample -> threshold 8, immediate 15, hold 2.
  - PSA (20 Hz): 2 frames/sample -> threshold 2, immediate 4, hold 6 (no
    DAS_control stream to distinguish, so a single 2-frame delta must be
    confirmed over two samples).

  A single DAS_control block stays below the immediate threshold. Persistent
  blocked steering gives a delta >= threshold for two consecutive samples, or
  >= immediate in a single sample, and is then treated as confirmed.
  """

  BLOCK_CONFIRM_SAMPLES = 2
  BLOCK_STALE_TIMEOUT = 1.0    # seconds without a fresh pandaStates sample
  RESYNC_COOLDOWN_CYCLES = 100
  MAX_RESYNCS_PER_ENGAGE = 3
  RESYNC_REARM_SECONDS = 5.0   # sustained clean window that re-arms the resync budget

  def __init__(self, steer_tx_hz: float = 50.0):
    self.steer_tx_hz = steer_tx_hz
    expected_per_sample = max(steer_tx_hz / 10.0, 1.0)  # pandaStates is 10 Hz
    self.block_delta_threshold = max(2, math.ceil(expected_per_sample * 0.75))
    self.block_delta_immediate = max(4, math.ceil(expected_per_sample * 1.5))
    self.resync_hold_cycles = math.ceil(100.0 / max(steer_tx_hz, 1.0)) + 1
    self.resync_count = 0
    self.block_detected = False
    self._reset_internal()

  def _reset_internal(self):
    self._streak = 0
    self._attempts_this_engage = 0
    self._cooldown = 0
    self._hold_remaining = 0
    self._exhausted_logged = False
    self._prev_blocked = []
    self._last_panda_update = None
    self._clean_since = None

  def reset(self) -> None:
    self.resync_count = 0
    self.block_detected = False
    self._reset_internal()

  def _reset_engagement(self, relevant_pandas) -> None:
    self._streak = 0
    self._attempts_this_engage = 0
    self._cooldown = 0
    self._hold_remaining = 0
    self._exhausted_logged = False
    self.block_detected = False
    self._prev_blocked = _blocked_counts(relevant_pandas)
    self._last_panda_update = None
    self._clean_since = None

  def update(self, panda_states, lat_active: bool, mads_available: bool, panda_updated: bool, now: float) -> bool:
    states = list(panda_states) if panda_states is not None else []
    relevant = _relevant_pandas(states)

    if not lat_active:
      self._reset_engagement(relevant)
      return False

    if panda_updated:
      self._last_panda_update = now

    # Drop a stale block indication when pandaStates stops updating: we can no
    # longer observe blocked counters, so stop forcing the saturation alert.
    if self.block_detected and self._last_panda_update is not None and \
       (now - self._last_panda_update) > self.BLOCK_STALE_TIMEOUT:
      self.block_detected = False
      self._streak = 0
      self._clean_since = None

    if self._cooldown > 0:
      self._cooldown -= 1

    if self._hold_remaining > 0:
      # Ignore deltas during an active resync hold, but keep the baseline current.
      self._hold_remaining -= 1
      self._prev_blocked = _blocked_counts(relevant)
      self._clean_since = None
      return True

    if not panda_updated:
      return False

    cur = _blocked_counts(relevant)
    prev = self._prev_blocked

    length_changed = len(cur) != len(prev)
    regression = (not length_changed) and any(c < p for c, p in zip(cur, prev, strict=False))
    self._prev_blocked = cur

    if length_changed or regression:
      # Panda list changed or counter wrapped/reset: treat deltas as 0 this sample.
      self._streak = 0
      self.block_detected = False
      self._clean_since = None
      return False

    if not _pandas_allow_lateral(relevant, mads_available):
      self._streak = 0
      self.block_detected = False
      self._clean_since = None
      return False

    deltas = [c - p for c, p in zip(cur, prev, strict=False)]
    max_delta = max(deltas, default=0)

    if max_delta < self.block_delta_threshold:
      self._streak = 0
      self.block_detected = False
      # Sustained clean window re-arms the resync budget (cooldown still decrements normally).
      if self._clean_since is None:
        self._clean_since = now
      elif (now - self._clean_since) >= self.RESYNC_REARM_SECONDS:
        self._attempts_this_engage = 0
        self._exhausted_logged = False
      return False

    self._clean_since = None
    self._streak += 1
    confirmed = max_delta >= self.block_delta_immediate or self._streak >= self.BLOCK_CONFIRM_SAMPLES
    if not confirmed:
      return False

    self.block_detected = True

    if self._attempts_this_engage >= self.MAX_RESYNCS_PER_ENGAGE:
      if not self._exhausted_logged:
        self._exhausted_logged = True
        cloudlog.event("steering_block_resync_exhausted", error=True, resync_count=self.resync_count,
                       attempts=self._attempts_this_engage, delta=max_delta, mads=bool(mads_available), now=now)
      return False

    if self._cooldown != 0:
      return False

    self._attempts_this_engage += 1
    self.resync_count += 1
    self._cooldown = self.RESYNC_COOLDOWN_CYCLES
    self._hold_remaining = self.resync_hold_cycles - 1
    self._streak = 0
    cloudlog.event("steering_block_resync", resync_count=self.resync_count, attempts=self._attempts_this_engage,
                   delta=max_delta, mads=bool(mads_available), now=now)
    return True
