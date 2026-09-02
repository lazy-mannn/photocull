"""The two label behaviours the side panel needs, and its one column width.

The side panel is a fixed column you set once by dragging the splitter. It
is not allowed to renegotiate its own width, and that turns out to take
saying out loud, because a `QLabel` answers a size request with the width
of its whole text and a `QSplitter` obeys — so a row that grew a clause
("· from the RAW", "· J shows the camera's") physically widened the panel
and moved the picture sideways.

So nothing in here may demand horizontal room. There are two honest ways
not to, and the panel uses each where it fits:

* `ElidedLabel` for a value with no length limit — a lens name, a serial,
  a software string. It is cut to the width available and the whole value
  goes in the hover.
* `WrappingValue` for a sentence, which is the review verdict and the note
  saying which pixels the numbers came from. Those have to be read in full,
  so they flow downwards instead. They live in a `QVBoxLayout` rather than
  in the form: `QFormLayout` asks a label for its height before it knows
  the row width and a wrapped label answers for one line, which drew the
  second line underneath the row below it. `QBoxLayout` honours
  height-for-width and does not.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy

# Every row name that appears anywhere in the side panel, across both of
# its blocks. They share one column so the two forms read as one panel, and
# the width is measured from the strings rather than guessed: a hard-coded
# 66px fitted "Sharpness" and cut the front off "FocalLength", which is the
# sort of thing that only shows up on a body with longer tag names than the
# one it was eyeballed against.
SIDE_PANEL_ROW_NAMES = (
    "Showing", "Sharpness", "Clipping", "Burst", "Eyes", "Denoise",
    "Model", "Lens", "Focal length", "Aperture", "Shutter", "ISO",
    "Exp. comp", "White bal.", "Captured", "Width", "Height",
)


def name_column_width() -> int:
    """Width of the widest row name, in the font actually in use.

    Called at construction rather than at import: it needs a QApplication,
    and the answer moves with the theme's font size and the display's DPI.
    """
    metrics = QFontMetrics(QApplication.font())
    return max(metrics.horizontalAdvance(name) for name in SIDE_PANEL_ROW_NAMES) + 6


def name_label(text: str, style: str) -> QLabel:
    """A row name: one fixed column, right-aligned, never focusable."""
    label = QLabel(text)
    label.setStyleSheet(style)
    label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    label.setFixedWidth(name_column_width())
    label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return label


class ElidedLabel(QLabel):
    """A one-line value that shrinks with the panel instead of widening it.

    `text()` still returns the whole value, so everything that reads this
    label sees what the file said rather than what happened to fit.
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._full = text
        # Held rather than asked for each time. `fontMetrics()` builds a new
        # object per call, and the whole side panel re-elides on every
        # keypress — eleven of these were measurable against a handler
        # budget the rest of this app works hard to keep under a
        # millisecond.
        self._metrics = QFontMetrics(self.font())
        self._drawn = ""
        # Ignored, not Minimum: the size hint is how a QLabel demands room
        # for its text, and this label is not entitled to demand any.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._metrics = QFontMetrics(self.font())
            self._elide()

    def text(self) -> str:
        return self._full

    def setText(self, text: str) -> None:
        if text == self._full:
            return      # every row of the panel is rewritten per keypress
        self._full = text
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        width = max(0, self.width())
        drawn = (
            self._metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, width)
            if width else self._full
        )
        if drawn != self._drawn:
            self._drawn = drawn
            super().setText(drawn)


class WrappingValue(QLabel):
    """A sentence that flows downwards and never demands width."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setWordWrap(True)
        policy = QSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.MinimumExpanding
        )
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMinimumWidth(0)
