import numpy as np

from openpilot.cereal import log
from openpilot.common.test import OpenpilotTestCase
from openpilot.selfdrive.modeld.modeld import get_action_from_model


class TestModeldBlendful(OpenpilotTestCase):
  def _action(self, action_curvature=0.0, blendful=None):
    model_output = {'action': np.array([[action_curvature, 0.0]], dtype=np.float32)}
    prev_action = log.ModelDataV2.Action()
    return get_action_from_model(model_output, prev_action, 0.1, 0.1, 10.0, blendful)

  def test_without_blendful_curvature_unchanged(self):
    action = self._action()
    self.assertEqual(action.desiredCurvature, 0.0)

  def test_blendful_shifts_curvature(self):
    action = self._action(blendful=lambda _: 0.01)
    self.assertAlmostEqual(action.desiredCurvature, 0.01, places=6)

  def test_blendful_receives_unmodified_curvature(self):
    seen = []
    def blendful(curvature):
      seen.append(curvature)
      return 0.0

    action = self._action(action_curvature=1.0, blendful=blendful)
    self.assertEqual(len(seen), 1)
    self.assertAlmostEqual(float(seen[0]), 0.01, places=6)
    self.assertAlmostEqual(action.desiredCurvature, 0.01, places=6)
