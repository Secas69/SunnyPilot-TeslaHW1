"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Camera speed limit sign reader.

The networks come from sunnypilot.smartspeed (MIT, https://github.com/cristianku/sunnypilot.smartspeed) and are run
here with onnxruntime on the CPU: SignNet finds the signs in the top band of the road camera frame, the classifier
reads the number of each box. The weights are CC BY-NC-SA 4.0 (see assets/models/NOTICE.md), so this part of the fork
must not be used commercially.

It only publishes a reading - deciding what to do with it is the speed limit controller's job. A number becomes the
reading when it is read in two samples, or in one when it is very sure and fits a fresh map or dashboard limit; it
stays until another one is confirmed. Without a confirmed reading for HOLD_SECONDS the reading falls back to
"unknown", so an old sign cannot keep a limit alive forever.
"""
import json
import os
import time
from pathlib import Path

import numpy as np
import onnxruntime

from openpilot.cereal import messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.speed_limit_reader import vision
from msgq.visionipc import VisionIpcClient

ASSETS = Path(__file__).resolve().parent / "assets"
MODELS = ASSETS / "models"

# Camerad is pinned to the isolated core 6 and the driving processes are real time, so the reader is kept off core 6
# and at the back of the queue. Two threads take about 0.25-0.45 s a frame here, and the interval is counted from the
# end of a frame, so a sample happens roughly every second and costs about a third of a core. sunnypilot.smartspeed
# compiles the same networks for the GPU instead, which is what a production build would need.
THREADS = 2
SAMPLE_INTERVAL = 0.8  # s between the end of one frame and the start of the next
PUBLISH_INTERVAL = 1.0  # s between two readings published without a change
CONFIRM_FRAMES = 2  # a number becomes the reading when read in this many samples
CONFIRM_SECONDS = 3.2  # ... within this window, i.e. in two consecutive samples
SINGLE_CONFIRM_CONFIDENCE = 0.95  # a reading this sure is taken at once, if it fits what the car already knows
PLAUSIBLE_JUMP = 20 / 3.6  # m/s a single reading may differ from the map or the dashboard limit
PLAUSIBLE_JUMP_HIGH = 25 / 3.6  # ... and while driving above FAST_ABOVE_KPH, where a sign stays in view longer
FAST_ABOVE_KPH = 100.0  # km/h of own speed above which the wider window applies
FAST_ABOVE_EPS = 0.5  # km/h above the threshold, so that a noisy 100 does not flip the window
REFERENCE_MAX_AGE = 3.0  # s a map or dashboard limit may be old before it stops being a yardstick
HOLD_SECONDS = 120.0  # a confirmed number is dropped when nothing confirmed it for this long
LOG_INTERVAL = 10.0  # s between two "reading changed" log lines

# the road camera is the narrow stream on this fork, the wide one is only a fall back
PREFERRED_STREAMS = (VisionStreamType.VISION_STREAM_NARROW_ROAD, VisionStreamType.VISION_STREAM_WIDE_ROAD)

# the unit written on the signs, not the unit of the display: a 50 is 50 km/h in Germany even with miles on screen.
SIGN_UNITS = {0: ("DE", "km/h"), 1: ("US", "mph")}
MIN_LIMIT = 1.0  # m/s, below this a speed is "unknown"


def sign_unit_setting(params) -> int:
  """The SLCSignUnit parameter as a number: the parameters hand out strings.

  A build whose parameter list predates the setting raises UnknownKeyName, so everything is guarded: without the
  setting the reader keeps to km/h, which is right for the metric sign set."""
  try:
    return int(params.get("SLCSignUnit") or 0)
  except Exception:
    return 0


def sign_country(unit_setting: int, meta: dict) -> tuple[np.ndarray, str]:
  """The classifier's country one hot and the unit of the numbers on the signs, for a SLCSignUnit value."""
  code, unit = SIGN_UNITS.get(unit_setting, SIGN_UNITS[0])
  one_hot = np.zeros((1, len(meta["country_codes"])), np.float32)
  one_hot[0, meta["country_codes"].index(code)] = 1.0
  return one_hot, unit


class Memory:
  """The confirmed reading: a number seen CONFIRM_FRAMES times within CONFIRM_SECONDS, kept until another is
  confirmed or until HOLD_SECONDS pass without one."""

  def __init__(self):
    self.limit = 0.0  # m/s, the confirmed number
    self.sign = 0.0  # m/s, the last number read
    self.agreement = 0.0
    self.confirmed_at = 0.0
    self._candidate = None
    self._candidate_count = 0
    self._candidate_since = 0.0

  def current(self, now: float) -> float:
    """The reading to publish: the confirmed limit, or 0 when nothing confirmed it for HOLD_SECONDS."""
    if self.limit and now - self.confirmed_at > HOLD_SECONDS:
      self.limit = 0.0
    return self.limit

  def update(self, number, unit: str, confidence: float, now: float, reference: float = 0.0,
             wide_window: bool = False) -> bool:
    """Takes one reading. Returns True when it confirmed the limit right away: a reading that sure, and that close to
    what the map or the dashboard already says, does not need a second frame - at speed a sign is often only in one.
    wide_window widens the distance a single reading may have to the reference, for use while driving fast."""
    speed = vision.sign_mps(number, unit)
    if speed is None:
      return False

    self.sign = speed
    self.agreement = confidence

    # a single reading is only taken when there is something to check it against: without a map or dashboard limit
    # the frame has to be seen twice like any other
    window = PLAUSIBLE_JUMP_HIGH if wide_window else PLAUSIBLE_JUMP
    plausible = reference >= MIN_LIMIT and abs(speed - reference) <= window
    if confidence >= SINGLE_CONFIRM_CONFIDENCE and plausible:
      self.limit = speed
      self.confirmed_at = now
      self._candidate, self._candidate_count = None, 0
      return True

    if self._candidate is None or speed != self._candidate or now - self._candidate_since > CONFIRM_SECONDS:
      self._candidate, self._candidate_count, self._candidate_since = speed, 1, now
      return False

    self._candidate_count += 1
    if self._candidate_count >= CONFIRM_FRAMES:
      self.limit = speed
      self.confirmed_at = now
      self._candidate, self._candidate_count = None, 0

    return False


def best_number(signs: list[dict]) -> dict | None:
  """The most confident sign of a frame that carries a number (a road sign has none and must not hide it)."""
  numbered = [sign for sign in signs if sign["speed"] is not None]
  return max(numbered, key=lambda sign: sign["confidence"]) if numbered else None


def _driving_fast(sm, now: float) -> bool:
  """Whether the car itself drives above FAST_ABOVE_KPH: missing or stale state counts as not fast."""
  if now - sm.recv_time["carState"] > REFERENCE_MAX_AGE:
    return False
  return float(sm["carState"].vEgo) * 3.6 > FAST_ABOVE_KPH + FAST_ABOVE_EPS


def _reference_limit(sm, now: float) -> float:
  """What the map or the dashboard already says, in m/s (0 when neither knows): the yardstick for a single reading.

  Stale values are ignored - a map limit from ten seconds ago may describe a road the car already left."""
  map_data = sm["liveMapDataSP"]
  if (float(map_data.speedLimitValid) > 0.5 and float(map_data.speedLimit) >= MIN_LIMIT and
      now - sm.recv_time["liveMapDataSP"] <= REFERENCE_MAX_AGE):
    return float(map_data.speedLimit)

  car = float(sm["carStateSP"].speedLimit)
  if car >= MIN_LIMIT and now - sm.recv_time["carStateSP"] <= REFERENCE_MAX_AGE:
    return car

  return 0.0


def connect_road_stream() -> VisionIpcClient:
  while True:
    available = VisionIpcClient.available_streams("camerad", block=False)
    if available:
      break
    time.sleep(0.1)

  stream = next((s for s in PREFERRED_STREAMS if s in available), None)
  if stream is None:
    cloudlog.error(f"speed limit reader: no usable road stream in {available}")
    while True:
      time.sleep(3600)

  client = VisionIpcClient("camerad", stream, True)
  while not client.connect(False):
    time.sleep(0.1)
  cloudlog.info(f"speed limit reader connected to road stream {stream}")
  return client


def main() -> None:
  try:
    # at the back of the queue: the reader is never more important than driving
    os.sched_setscheduler(0, os.SCHED_BATCH, os.sched_param(0))
  except OSError:
    pass

  try:
    # every core but camerad's isolated one, so the reader can never take time from the camera
    allowed = set(os.sched_getaffinity(0)) - {6}
    if allowed:
      os.sched_setaffinity(0, allowed)
  except OSError:
    pass

  for name in ("signnet.onnx", "classifier.onnx", "classes.json"):
    path = MODELS / name
    if not path.is_file() or path.stat().st_size < 1000:
      cloudlog.error(f"speed limit reader model missing or truncated at {path}")
      while True:
        time.sleep(3600)

  params = Params()
  meta = json.loads((MODELS / "classes.json").read_text())
  classes = meta["classes"]

  options = onnxruntime.SessionOptions()
  options.intra_op_num_threads = THREADS
  options.inter_op_num_threads = 1
  finder_session = onnxruntime.InferenceSession(str(MODELS / "signnet.onnx"), options,
                                                providers=["CPUExecutionProvider"])
  reader_session = onnxruntime.InferenceSession(str(MODELS / "classifier.onnx"), options,
                                                providers=["CPUExecutionProvider"])
  finder_input = finder_session.get_inputs()[0].name
  classifier_inputs = [i.name for i in reader_session.get_inputs()]
  cloudlog.info(f"speed limit reader loaded {len(classes)} sign classes")

  def finder(band: np.ndarray) -> np.ndarray:
    return np.asarray(finder_session.run(None, {finder_input: band})[0])

  def classifier(crop: np.ndarray, country: np.ndarray) -> np.ndarray:
    return np.asarray(reader_session.run(None, {classifier_inputs[0]: crop, classifier_inputs[1]: country})[0])

  def classify(crop: np.ndarray) -> np.ndarray:
    # the country one hot is swapped when the setting changes, so read it at call time
    return classifier(crop, country)

  pm = messaging.PubMaster(["speedLimitReading"])
  sm = messaging.SubMaster(["liveMapDataSP", "carStateSP", "carState"])
  client = connect_road_stream()
  inputs: dict[tuple[int, int], vision.SignNetInput] = {}
  memory = Memory()
  unit_setting = sign_unit_setting(params)
  country, unit = sign_country(unit_setting, meta)

  last_sample = 0.0
  last_publish = -1e9
  last_log = -1e9
  last_error = -1e9

  while True:
    buf = client.recv(1000)
    if buf is None:
      continue

    now = time.monotonic()
    if now - last_sample >= SAMPLE_INTERVAL:
      sm.update(0)

      current_unit_setting = sign_unit_setting(params)
      if current_unit_setting != unit_setting:
        unit_setting = current_unit_setting
        country, unit = sign_country(unit_setting, meta)

      frame = np.frombuffer(buf.data, np.uint8)
      y, uv = vision.nv12_planes(frame, buf.width, buf.height, buf.stride, buf.uv_offset)
      sign_input = inputs.get((buf.width, buf.height))
      if sign_input is None:
        sign_input = inputs[(buf.width, buf.height)] = vision.SignNetInput(buf.width, buf.height)

      try:
        signs = vision.read_signs(y, uv, sign_input, finder, classify, classes)
      except Exception:
        if now - last_error > 60.0:
          last_error = now
          cloudlog.exception("speed limit reader inference failed")
        signs = []

      last_sample = time.monotonic()
      best = best_number(signs)
      if best is not None:
        reference = _reference_limit(sm, now)
        accepted = memory.update(best["speed"], unit, best["confidence"], now, reference, _driving_fast(sm, now))
        if memory.limit and now - last_log > LOG_INTERVAL:
          last_log = now
          boxes = [(s["class"], round(s["confidence"], 2)) for s in signs]
          cloudlog.info("speed limit reader: " + f"{best['class']} ({best['confidence']:.2f}) -> " +
                        f"{memory.limit * 3.6:.0f} km/h" + (", single reading" if accepted else "") +
                        f", map/car {reference * 3.6:.0f} km/h, boxes {boxes}")

    if now - last_publish >= PUBLISH_INTERVAL:
      last_publish = now
      message = messaging.new_message("speedLimitReading")
      message.valid = True
      message.speedLimitReading.frameId = float(client.frame_id)
      message.speedLimitReading.signSpeedLimit = float(memory.sign)
      message.speedLimitReading.signAgreement = float(memory.agreement)
      message.speedLimitReading.speedLimit = float(memory.current(now))
      pm.send("speedLimitReading", message)


if __name__ == "__main__":
  main()
