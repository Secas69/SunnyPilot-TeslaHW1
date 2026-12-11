"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.

Camera speed limit sign reader.

Ported from FrogPilot (https://github.com/FrogAi/FrogPilot, MIT licensed). The network is a small
stateful model: it is handed the raw road camera frame plus a context of vehicle and map state, and
it decides itself which frame to look at next (nextFrameId) and in which mode it runs (nextMode).
It only publishes a reading - deciding what to do with it is the speed limit controller's job.
"""
import functools
import json
import os
import time
from pathlib import Path

import MNN
import numpy as np

from openpilot.cereal import custom, messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.realtime import set_core_affinity
from openpilot.common.swaglog import cloudlog
from msgq.visionipc import VisionIpcClient

MODEL_PATH = Path(__file__).resolve().parent / "assets" / "speed_limit_reader.mnn"
MODEL_INPUTS = ("frame", "text", "context")
MODEL_MODES = ("0", "1")

# The model asks for FrogPilot's field names; map them onto the services and parameters this fork has.
# FrogPilot reads a dedicated frogpilotCarState service and a mapdOut message, this fork has carState
# and keeps the map data in memory parameters instead.
SERVICE_ALIASES = {
  "livePose": "deviceMotion",
  "frogpilotCarState": "carState",
}
PARAM_SERVICES = ("mapdOut",)
MAP_SERVICE = "liveMapDataSP"

# a sign is small and far away, so prefer the narrow road camera and fall back to the wide one
PREFERRED_STREAMS = (VisionStreamType.VISION_STREAM_NARROW_ROAD, VisionStreamType.VISION_STREAM_WIDE_ROAD)

LOG_READING_INTERVAL = 10.  # s, rate limit for the "reading changed" log line
LOG_DIAGNOSTIC_INTERVAL = 30.  # s, keep saying what the model sees so a silent reader can be debugged


def services_for(fields: list[str]) -> list[str]:
  services = set()
  for field in fields:
    service = field.split(".", 1)[0]
    if service in PARAM_SERVICES:
      # map context comes from the published map data, not from the model's field name
      services.add(MAP_SERVICE)
    else:
      services.add(SERVICE_ALIASES.get(service, service))
  return sorted(services)


class FieldReader:
  """Resolves the model's dotted field names against this fork's cereal services and map parameters."""

  def __init__(self, sm: messaging.SubMaster):
    self.sm = sm

  def read(self, field: str) -> float | str | bool:
    service, path = field.split(".", 1)

    if service in PARAM_SERVICES:
      return self._read_map(path)

    service = SERVICE_ALIASES.get(service, service)
    if path == "age":
      return time.monotonic() - self.sm.recv_time[service]
    if path == "alive":
      return self.sm.alive[service]
    return functools.reduce(getattr, path.split("."), self.sm[service])

  def _read_map(self, path: str) -> float | str | bool:
    map_data = self.sm[MAP_SERVICE]
    if path == "alive":
      return self.sm.alive[MAP_SERVICE]
    if path == "tileLoaded":
      # a road name is only known once mapd matched the position to a way
      return bool(map_data.roadName)
    if path == "roadName":
      return map_data.roadName
    if path == "wayId":
      # this fork's mapd does not expose way ids; 0 means "unknown", which is what a missing match is
      return 0
    if path == "wayRef":
      return ""
    raise AttributeError(path)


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
  set_core_affinity([6])
  os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))

  if not MODEL_PATH.is_file():
    cloudlog.error(f"speed limit reader model missing at {MODEL_PATH}")
    while True:
      time.sleep(3600)

  runtime = MNN.nn.create_runtime_manager(({"backend": "CPU", "numThread": 1},))
  modes = [MNN.nn.load_module_from_file(str(MODEL_PATH), list(MODEL_INPUTS), [mode], runtime_manager=runtime)
           for mode in MODEL_MODES]
  model_info = json.loads(modes[0].get_info()["bizCode"])
  outputs = {name: idx for idx, name in enumerate(model_info["outputs"])}
  reading_fields = [(name, idx) for name, idx in outputs.items() if name in custom.SpeedLimitReading.schema.fieldnames]
  cloudlog.info(f"speed limit reader model loaded, reads {reading_fields}")

  fields = model_info["numbers"] + model_info["text"]
  sm = messaging.SubMaster(services_for(fields))
  reader = FieldReader(sm)

  # fail loudly once if the model wants something this fork cannot provide, instead of publishing nonsense
  try:
    for field in fields:
      reader.read(field)
  except (AttributeError, KeyError):
    cloudlog.exception("speed limit reader model requests fields this fork does not have")
    while True:
      time.sleep(3600)

  pm = messaging.PubMaster(["speedLimitReading"])
  client = connect_road_stream()

  state = np.zeros(len(outputs), np.float32)
  last_logged_limit = -1.0
  last_logged_time = 0.0
  last_diagnostic_time = 0.0

  while True:
    buf = client.recv(1000)
    sm.update(0)

    if buf is None or client.frame_id < state[outputs["nextFrameId"]]:
      if time.monotonic() - last_diagnostic_time > LOG_DIAGNOSTIC_INTERVAL:
        last_diagnostic_time = time.monotonic()
        cloudlog.info("speed limit reader: waiting for frame " + f"{int(state[outputs['nextFrameId']])}, " +
                      f"camera at {client.frame_id}")
      continue

    text = np.frombuffer("\0".join(str(reader.read(field)) for field in model_info["text"]).encode(), np.uint8)
    numbers = [reader.read(field) for field in model_info["numbers"]]
    context = np.array([client.frame_id, buf.width, buf.height, buf.stride, buf.uv_offset, *numbers, *state], np.float32)

    try:
      frame = np.frombuffer(buf.data, dtype=np.uint8)
      frame_input = MNN.expr.const(frame, [frame.size], MNN.expr.NCHW, MNN.expr.uint8)
      text_input = MNN.expr.const(text, [text.size], MNN.expr.NCHW, MNN.expr.uint8)
      context_input = MNN.expr.const(context, [context.size], MNN.expr.NCHW, MNN.expr.float)
      state = modes[int(state[outputs["nextMode"]])].forward([frame_input, text_input, context_input])[0].read().copy()
    except Exception:
      cloudlog.exception("speed limit reader inference failed")
      state = np.zeros(len(outputs), np.float32)
      time.sleep(0.5)
      continue

    message = messaging.new_message("speedLimitReading")
    message.valid = True
    for name, idx in reading_fields:
      setattr(message.speedLimitReading, name, float(state[idx]))
    pm.send("speedLimitReading", message)

    if time.monotonic() - last_diagnostic_time > LOG_DIAGNOSTIC_INTERVAL:
      last_diagnostic_time = time.monotonic()
      try:
        mode = int(state[outputs["mode"]]) if "mode" in outputs else -1
        cloudlog.info("speed limit reader: " + f"frame {buf.width}x{buf.height} stride {buf.stride} uv {buf.uv_offset}, " +
                      f"mode {mode}, next frame {int(state[outputs['nextFrameId']])}, " +
                      f"state {[round(float(v), 2) for v in state]}")
      except (IndexError, KeyError, ValueError, TypeError):
        cloudlog.warning(f"speed limit reader: unexpected model output {state.tolist()}")

    speed_limit = float(state[outputs["speedLimit"]])
    if speed_limit != last_logged_limit and time.monotonic() - last_logged_time > LOG_READING_INTERVAL:
      sign = float(state[outputs["signSpeedLimit"]])
      agreement = float(state[outputs["signAgreement"]])
      cloudlog.info(f"speed limit reading: {speed_limit:.2f} m/s (sign {sign:.2f}, agreement {agreement:.2f})")
      last_logged_limit = speed_limit
      last_logged_time = time.monotonic()


if __name__ == "__main__":
  main()
