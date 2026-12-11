"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import unittest

from openpilot.selfdrive.ui import UI_BORDER_SIZE
from openpilot.selfdrive.ui.onroad.driver_state import BTN_SIZE
from openpilot.selfdrive.ui.sunnypilot.onroad.hud_layout import (
  SLC_SIGN_GAP, driver_monitor_center, slc_sign_center,
)

SCREEN_W = 2160
SCREEN_H = 1080
SIGN_RADIUS = 109.0  # (set_speed_width_metric + 18) / 2


class TestHudLayout(unittest.TestCase):
  def test_driver_monitor_icon_sits_in_the_drivers_corner(self):
    x, y = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, rhd=False, dev_ui_offset=0)
    self.assertEqual(x, UI_BORDER_SIZE + BTN_SIZE // 2)
    self.assertEqual(y, SCREEN_H - UI_BORDER_SIZE - BTN_SIZE // 2)

    x, y = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, rhd=True, dev_ui_offset=0)
    self.assertEqual(x, SCREEN_W - UI_BORDER_SIZE - BTN_SIZE // 2)
    self.assertEqual(y, SCREEN_H - UI_BORDER_SIZE - BTN_SIZE // 2)

  def test_dev_ui_offset_pushes_the_icon_and_the_sign_up(self):
    plain = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, False, 0)
    raised = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, False, 120)
    self.assertEqual(raised[1], plain[1] - 120)

    plain_sign = slc_sign_center(0, 0, SCREEN_W, SCREEN_H, SIGN_RADIUS, False, 0)
    raised_sign = slc_sign_center(0, 0, SCREEN_W, SCREEN_H, SIGN_RADIUS, False, 120)
    self.assertEqual(raised_sign[1], plain_sign[1] - 120)

  def test_sign_sits_right_of_the_icon_on_lhd_cars(self):
    dm_x, dm_y = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, False, 0)
    x, y = slc_sign_center(0, 0, SCREEN_W, SCREEN_H, SIGN_RADIUS, False, 0)

    self.assertEqual(y, dm_y, "the sign stays at the height of the icon")
    self.assertGreater(x, dm_x)
    # the two circles must not touch
    self.assertGreaterEqual(x - SIGN_RADIUS, dm_x + BTN_SIZE / 2)
    self.assertEqual(x - SIGN_RADIUS - (dm_x + BTN_SIZE / 2), SLC_SIGN_GAP)

  def test_sign_mirrors_to_the_left_on_rhd_cars(self):
    dm_x, dm_y = driver_monitor_center(0, 0, SCREEN_W, SCREEN_H, True, 0)
    x, y = slc_sign_center(0, 0, SCREEN_W, SCREEN_H, SIGN_RADIUS, True, 0)

    self.assertEqual(y, dm_y)
    self.assertLess(x, dm_x)
    self.assertGreaterEqual(dm_x - BTN_SIZE / 2, x + SIGN_RADIUS)
    self.assertEqual(dm_x - BTN_SIZE / 2 - (x + SIGN_RADIUS), SLC_SIGN_GAP)

  def test_both_variants_stay_inside_the_road_view(self):
    for rhd in (False, True):
      x, y = slc_sign_center(0, 0, SCREEN_W, SCREEN_H, SIGN_RADIUS, rhd, 0)
      self.assertGreaterEqual(x - SIGN_RADIUS, 0.0, f"rhd={rhd}")
      self.assertLessEqual(x + SIGN_RADIUS, SCREEN_W, f"rhd={rhd}")
      self.assertGreaterEqual(y - SIGN_RADIUS, 0.0, f"rhd={rhd}")
      self.assertLessEqual(y + SIGN_RADIUS, SCREEN_H, f"rhd={rhd}")

  def test_a_narrow_view_leaves_no_room(self):
    # 600 px is still wide enough (the icon plus one radius plus the sign), 400 px is not
    x, _ = slc_sign_center(0, 0, 600, SCREEN_H, SIGN_RADIUS, False, 0)
    self.assertLessEqual(x + SIGN_RADIUS, 600)

    x, _ = slc_sign_center(0, 0, 400, SCREEN_H, SIGN_RADIUS, False, 0)
    self.assertGreater(x + SIGN_RADIUS, 400, "the renderer must skip the sign when there is no room")
