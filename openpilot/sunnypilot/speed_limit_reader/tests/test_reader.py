"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import json
import unittest
import unittest.mock

import numpy as np

from openpilot.sunnypilot.speed_limit_reader import vision
from openpilot.sunnypilot.speed_limit_reader.reader import (
  CONFIRM_SECONDS, HOLD_SECONDS, MODELS, Memory, best_number, main, sign_country, sign_unit_setting,
)

KMH_TO_MS = 1 / 3.6


class FakeParams:
  def __init__(self, unit="0"):
    self.unit = unit

  def get(self, key, block=False, return_default=False):
    return self.unit if key == "SLCSignUnit" else None

  def get_bool(self, key, block=False):
    return False


class TestMemory(unittest.TestCase):
  def test_one_reading_is_not_enough(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)

    self.assertEqual(memory.limit, 0.0)
    self.assertAlmostEqual(memory.sign, 50 * KMH_TO_MS)

  def test_two_readings_confirm_the_limit(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(50.0, "km/h", 0.9, now=101.6)

    self.assertAlmostEqual(memory.limit, 50 * KMH_TO_MS)
    self.assertAlmostEqual(memory.current(now=101.6), 50 * KMH_TO_MS)
    self.assertAlmostEqual(memory.agreement, 0.9)

  def test_a_slow_confirmation_does_not_count(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(50.0, "km/h", 0.9, now=100.0 + CONFIRM_SECONDS + 0.1)

    self.assertEqual(memory.limit, 0.0)

  def test_a_different_number_restarts_the_confirmation(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(30.0, "km/h", 0.9, now=101.6)
    self.assertEqual(memory.limit, 0.0)

    memory.update(30.0, "km/h", 0.9, now=103.2)
    self.assertAlmostEqual(memory.limit, 30 * KMH_TO_MS)

  def test_a_confirmed_limit_stays(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(50.0, "km/h", 0.9, now=101.6)

    self.assertAlmostEqual(memory.current(now=100.0 + HOLD_SECONDS - 1), 50 * KMH_TO_MS)

  def test_an_old_limit_expires(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(50.0, "km/h", 0.9, now=101.6)

    self.assertEqual(memory.current(now=101.6 + HOLD_SECONDS + 1), 0.0)
    self.assertEqual(memory.limit, 0.0)

  def test_the_cancellation_clears_the_limit(self):
    memory = Memory()
    memory.update(50.0, "km/h", 0.9, now=100.0)
    memory.update(50.0, "km/h", 0.9, now=101.6)
    memory.update(0.0, "km/h", 0.9, now=103.2)
    memory.update(0.0, "km/h", 0.9, now=104.8)

    self.assertEqual(memory.limit, 0.0)

  def test_miles_an_hour_are_converted(self):
    memory = Memory()
    memory.update(50.0, "mph", 0.9, now=100.0)
    memory.update(50.0, "mph", 0.9, now=101.6)

    self.assertAlmostEqual(memory.limit, 50 * 0.44704)

  def test_an_unknown_unit_is_ignored(self):
    memory = Memory()
    memory.update(50.0, "unknown", 0.9, now=100.0)
    memory.update(50.0, "unknown", 0.9, now=101.6)

    self.assertEqual(memory.limit, 0.0)


class TestSignCountry(unittest.TestCase):
  def setUp(self):
    self.meta = json.loads((MODELS / "classes.json").read_text())

  def test_the_unit_is_not_the_display_unit(self):
    one_hot, unit = sign_country(0, self.meta)

    self.assertEqual(unit, "km/h")
    self.assertEqual(one_hot[0, self.meta["country_codes"].index("DE")], 1.0)

  def test_miles_countries_are_selected(self):
    one_hot, unit = sign_country(1, self.meta)

    self.assertEqual(unit, "mph")
    self.assertEqual(one_hot[0, self.meta["country_codes"].index("US")], 1.0)

  def test_garbage_falls_back_to_kmh(self):
    self.assertEqual(sign_unit_setting(FakeParams(unit="kaputt")), 0)
    self.assertEqual(sign_unit_setting(FakeParams(unit=None)), 0)

  def test_a_build_without_the_parameter_falls_back_to_kmh(self):
    class OldBuild:
      def get(self, key, block=False, return_default=False):
        raise RuntimeError("UnknownKeyName")

    self.assertEqual(sign_unit_setting(OldBuild()), 0)


class TestSigns(unittest.TestCase):
  def test_only_signs_with_a_number_are_taken(self):
    signs = [{"class": "other_sign:motorway_start", "confidence": 0.99, "speed": None},
             {"class": "maximum_speed:50", "confidence": 0.72, "speed": 50.0},
             {"class": "maximum_speed:30", "confidence": 0.80, "speed": 30.0}]

    best = best_number(signs)

    self.assertIsNotNone(best)
    assert best is not None  # for the type checker
    self.assertEqual(best["class"], "maximum_speed:30")

  def test_a_frame_without_a_number_has_no_reading(self):
    self.assertIsNone(best_number([{"class": "other_sign:give_way", "confidence": 0.9, "speed": None}]))


class TestFrames(unittest.TestCase):
  def test_the_planes_are_cut_out_of_a_padded_buffer(self):
    width, height, stride = 1928, 1208, 2048
    uv_offset = stride * 1216  # the camera pads the luma plane to whole rows
    frame = np.zeros(uv_offset + stride * (height // 2), np.uint8)
    frame[0:stride * height] = 17
    frame[uv_offset:uv_offset + stride * (height // 2)] = 99

    y, uv = vision.nv12_planes(frame, width, height, stride, uv_offset)

    self.assertEqual(y.shape, (height, width))
    self.assertEqual(uv.shape, (height // 2, width))
    self.assertTrue(np.all(y == 17))
    self.assertTrue(np.all(uv == 99))


class TestModels(unittest.TestCase):
  def test_the_classifier_knows_the_german_signs(self):
    meta = json.loads((MODELS / "classes.json").read_text())
    classes = meta["classes"]

    self.assertEqual(len(classes), 65)
    self.assertTrue("maximum_speed:30" in classes)
    self.assertTrue("maximum_speed:120" in classes)
    self.assertEqual(vision.class_speed("maximum_speed:30"), 30.0)
    self.assertEqual(vision.class_speed("cancellation"), 0.0)
    self.assertIsNone(vision.class_speed("other_sign:give_way"))

  def test_the_classifier_reads_a_crop(self):
    """The classifier wiring: a white crop with a dark ring, one country, 65 logits."""
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    reader = onnxruntime.InferenceSession(str(MODELS / "classifier.onnx"), options, providers=["CPUExecutionProvider"])
    meta = json.loads((MODELS / "classes.json").read_text())
    country = np.zeros((1, len(meta["country_codes"])), np.float32)
    country[0, meta["country_codes"].index("DE")] = 1.0
    inputs = [i.name for i in reader.get_inputs()]

    crop = np.full((1, 3, vision.CLASSIFIER_SIZE, vision.CLASSIFIER_SIZE), 0.5, np.float32)
    logits = np.asarray(reader.run(None, {inputs[0]: crop, inputs[1]: country})[0], dtype=np.float32)

    self.assertEqual(logits.shape, (1, len(meta["classes"])))
    self.assertTrue(np.all(np.isfinite(logits)))

  def test_a_blank_frame_runs_through_the_networks(self):
    """The whole path (NV12 planes, SignNet, crops, classifier) on a frame without a sign."""
    import onnxruntime

    width, height = 1928, 1208
    frame = np.full(width * height * 3 // 2, 128, np.uint8)
    y, uv = vision.nv12_planes(frame, width, height, width, width * height)
    sign_input = vision.SignNetInput(width, height)

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    finder = onnxruntime.InferenceSession(str(MODELS / "signnet.onnx"), options, providers=["CPUExecutionProvider"])
    reader = onnxruntime.InferenceSession(str(MODELS / "classifier.onnx"), options, providers=["CPUExecutionProvider"])
    meta = json.loads((MODELS / "classes.json").read_text())
    country = np.zeros((1, len(meta["country_codes"])), np.float32)
    country[0, meta["country_codes"].index("DE")] = 1.0
    finder_input = finder.get_inputs()[0].name
    reader_inputs = [i.name for i in reader.get_inputs()]

    signs = vision.read_signs(y, uv, sign_input,
                              lambda band: finder.run(None, {finder_input: band})[0],
                              lambda crop: reader.run(None, {reader_inputs[0]: crop, reader_inputs[1]: country})[0],
                              meta["classes"])

    self.assertIsInstance(signs, list)
    self.assertEqual(signs, [])


class TestProcess(unittest.TestCase):
  def test_the_reader_is_a_runnable_process(self):
    self.assertTrue(callable(main))

  def test_it_stops_without_the_models(self):
    with unittest.mock.patch("openpilot.sunnypilot.speed_limit_reader.reader.MODELS") as models, \
         unittest.mock.patch("openpilot.sunnypilot.speed_limit_reader.reader.set_core_affinity"), \
         unittest.mock.patch("openpilot.sunnypilot.speed_limit_reader.reader.time.sleep", side_effect=RuntimeError):
      models.__truediv__.return_value.is_file.return_value = False
      with self.assertRaises(RuntimeError):
        main()


if __name__ == "__main__":
  unittest.main()
