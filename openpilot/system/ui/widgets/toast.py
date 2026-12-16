import time
import raylib_nb as rl
from openpilot.system.ui.lib.application import gui_app, FontWeight, FONT_SCALE
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from openpilot.system.ui.widgets import Widget


class Toast(Widget):
  """Transient banner drawn on top of the layout that owns it.

  Deliberately not pushed onto the widget stack: gui_app.push_widget() disables the widget
  below it, which would swallow touches for the whole duration of the toast. The owner
  renders it last so it ends up above its own content.
  """

  FONT_SIZE = 44
  MAX_WIDTH = 1200
  PADDING = 36
  MARGIN = 70
  BORDER = 4
  FADE_TIME = 0.6

  def __init__(self, duration: float = 15.0):
    super().__init__()
    self._duration = duration
    self._text = ""
    self._hide_at = 0.0
    self.set_visible(False)

  def show(self, text: str, duration: float | None = None) -> None:
    self._text = text
    self._hide_at = time.monotonic() + (self._duration if duration is None else duration)
    self.set_visible(True)

  def hide_now(self) -> None:
    self._text = ""
    self.set_visible(False)

  def _update_state(self):
    if self.is_visible and time.monotonic() >= self._hide_at:
      self.hide_now()

  def _render(self, rect: rl.Rectangle):
    if not self._text:
      return

    remaining = self._hide_at - time.monotonic()
    alpha = 1.0 if remaining >= self.FADE_TIME else max(0.0, remaining / self.FADE_TIME)
    if alpha <= 0.0:
      return

    font = gui_app.font(FontWeight.NORMAL)
    max_text_width = int(min(self.MAX_WIDTH, rect.width - 2 * (self.MARGIN + self.PADDING)))
    lines = wrap_text(font, self._text, self.FONT_SIZE, max_text_width)
    if not lines:
      return

    line_widths = [measure_text_cached(font, line, self.FONT_SIZE).x for line in lines]
    line_height = self.FONT_SIZE * FONT_SCALE
    box_width = max(line_widths) + 2 * self.PADDING
    box_height = len(lines) * line_height + 2 * self.PADDING

    box_x = max(rect.x + (rect.width - box_width) / 2, rect.x + self.MARGIN)
    box_y = rect.y + rect.height - self.MARGIN - box_height
    box = rl.Rectangle(box_x, box_y, box_width, box_height)

    content_alpha = int(255 * alpha)
    rl.draw_rectangle_rounded(box, 0.25, 10, rl.Color(120, 120, 120, content_alpha))

    inner = rl.Rectangle(box.x + self.BORDER, box.y + self.BORDER, box.width - 2 * self.BORDER, box.height - 2 * self.BORDER)
    rl.draw_rectangle_rounded(inner, 0.25, 10, rl.Color(41, 41, 41, int(240 * alpha)))

    text_top = box.y + (box.height - len(lines) * line_height) / 2
    for i, line in enumerate(lines):
      line_x = box.x + (box.width - line_widths[i]) / 2
      line_y = text_top + i * line_height
      rl.draw_text_ex(font, line, rl.Vector2(int(line_x), int(line_y)), self.FONT_SIZE, 0, rl.Color(255, 255, 255, content_alpha))
