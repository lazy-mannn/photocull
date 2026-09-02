"""The status line, as labelled parts rather than one long string.

It was one formatted string, which meant the most information-dense thing
in the window was also the only thing with nothing to hover. Every segment
here says what it is and what to do about it, and transient messages get
their own space on the left instead of replacing the lot.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLayout, QStatusBar, QWidget

from photocull.ui.theme import ACCENT, BAD, BORDER, RAISED_ALT, TEXT, TEXT_DIM, tip

CHIP_STYLE = (
    f"color: {{color}}; background: {RAISED_ALT}; border: 1px solid {BORDER};"
    " border-radius: 3px; padding: 1px 6px;"
)


def _restyle(widget: QLabel, style: str) -> None:
    """Set a stylesheet only when it changes.

    Qt re-polishes the widget on every setStyleSheet call whether or not
    anything differs, and these run on every keypress.
    """
    if widget.property("applied_style") != style:
        widget.setStyleSheet(style)
        widget.setProperty("applied_style", style)


class _Chip(QLabel):
    def __init__(self, tooltip: str, color: str = TEXT_DIM):
        super().__init__("")
        self.setToolTip(tip(tooltip))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._color = color
        self._applied = color
        self.setStyleSheet(CHIP_STYLE.format(color=color))
        self.setVisible(False)

    def show_text(self, text: str, color: str | None = None) -> None:
        if not text:
            self.setVisible(False)
            return
        self.setText(text)
        # Only when it actually changes: setStyleSheet re-polishes the
        # widget tree, and this runs on every keypress.
        color = color or self._color
        if color != self._applied:
            self.setStyleSheet(CHIP_STYLE.format(color=color))
            self._applied = color
        self.setVisible(True)


class CullStatusBar(QStatusBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeGripEnabled(False)

        self.position = self._plain(
            "Where you are in the current view order. In the review queue "
            "that is a position in the queue, not in the folder."
        )
        self.filename = self._plain(
            "The frame on screen. A RAW+JPEG pair is one frame here, named "
            "once — rating, flagging and rejecting apply to both halves."
        )
        self.filename.setStyleSheet(f"color: {TEXT}; font-weight: 600;")
        self.source = _Chip(
            "What is on disk for this frame, then the file whose pixels are "
            "actually on screen.\n\n"
            "NEF+JPG → NEF is the RAW's embedded preview: the camera's own "
            "rendering, with its picture control and noise reduction baked "
            "in. → JPG is the sibling JPEG, the same rendering at full "
            "size.\n\n"
            "Zooming past what that preview holds switches to a developed "
            "RAW, and this follows it. \"1:1\" means those pixels are on "
            "screen now; a trailing \"…\" means the decode is still in "
            "flight and you are looking at the preview magnified, naming "
            "the file being decoded when it is a different one. A frame "
            "with no RAW stays on its JPEG at every zoom level, because "
            "there is nothing else to switch to.",
        )
        self.rating = self._plain(
            "Stars written to the XMP sidecar, which darktable, RawTherapee "
            "and digiKam all read. 1-5 to set, 0 to clear."
        )
        self.flag = _Chip(
            "Pick or reject, in the sidecar. Rejecting never touches the "
            "original — Ctrl+Shift+X moves flagged frames into the reject "
            "folder later, and Ctrl+Shift+Z brings them back.",
            color=ACCENT,
        )
        self.review = _Chip(
            "The review queue is open. It holds only flagged frames, worst "
            "first, and counts them by fault. If it holds too much, the "
            "threshold is wrong for this lens and subject — Ctrl+T sets it "
            "from this shoot.",
            color=ACCENT,
        )
        self.zoom = _Chip(
            "Current magnification. Scroll to change it, Z for 100%, Esc for "
            "fit. Past the resolution of the camera's preview this becomes a "
            "real decode of the raw data, which takes a moment to arrive.",
        )
        self.overlay = _Chip(
            "Clipping overlay is on (J). Red is blown, blue is crushed, both "
            "measured with the rules in settings.\n\n"
            "\"preview\" means it was measured on the camera's own rendering "
            "— the same pixels you are browsing. \"1:1\" means you have "
            "zoomed far enough that the overlay is being measured on the "
            "developed RAW instead, which is the stricter test: a highlight "
            "the camera's JPEG threw away may still be in the raw data.\n\n"
            "The two disagree, and that is the point. A RAW screening "
            "(Ctrl+Shift+A) quotes the second one.",
        )
        self.rotation = _Chip(
            "A manual rotation is applied to this frame, because its camera "
            "did not record one. Display only, saved in the sidecar, "
            "Ctrl+[ and Ctrl+] to change.",
        )
        self.screening = _Chip(
            "The RAW screening pass (Ctrl+Shift+A). While it runs this "
            "counts frames measured against the sensor data rather than "
            "against the camera's preview; afterwards it says how much of "
            "the folder has been screened, because that is what the review "
            "queue is now judging.\n\n"
            "It writes nothing. Ctrl+Shift+A again stops it, and again "
            "after that carries on from where it stopped.",
            color=ACCENT,
        )
        self.cache = self._plain(
            "RAM held by decoded previews and full-resolution decodes. Budget "
            "is about a third of system RAM; the oldest frames are dropped "
            "first."
        )
        self.decoder = self._plain("Which decode backend is in use.")
        self.help = self._plain("F1 lists every key, and explains the queue and bursts.")
        self.help.setText("F1 keys")
        self.help.setStyleSheet(f"color: {ACCENT};")

        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 2, 10, 2)
        layout.setSpacing(9)
        # Without this the bar squeezes the segments to give the transient
        # message area room it is not using, and the cache figure loses its
        # last character.
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        for widget in (self.position, self.filename, self.source, self.rating,
                       self.flag, self.review, self.zoom, self.overlay,
                       self.rotation, self.screening):
            layout.addWidget(widget)
        layout.addSpacing(12)
        for widget in (self.cache, self.decoder, self.help):
            layout.addWidget(widget)
        self.addPermanentWidget(row)

    @staticmethod
    def _plain(tooltip: str) -> QLabel:
        label = QLabel("")
        label.setToolTip(tip(tooltip))
        label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        label.setStyleSheet(f"color: {TEXT_DIM};")
        label.setProperty("applied_style", f"color: {TEXT_DIM};")
        return label

    def set_frame(self, position: str, name: str, stars: int) -> None:
        self.position.setText(position)
        self.filename.setText(name)
        self.rating.setText("★" * stars + "·" * (5 - stars))
        _restyle(self.rating, f"color: {ACCENT if stars else TEXT_DIM};")

    def set_flag(self, pick: str) -> None:
        self.flag.show_text(
            {"pick": "PICK", "reject": "REJECT"}.get(pick, ""),
            color=BAD if pick == "reject" else ACCENT,
        )

    def summary(self) -> str:
        """Everything the bar is showing, for tests and for the record."""
        parts = [self.position.text(), self.filename.text(), self.source.text(),
                 self.rating.text(), self.flag.text(), self.review.text(),
                 self.zoom.text(), self.overlay.text(), self.rotation.text(),
                 self.screening.text()]
        return "   ".join(part for part in parts if part)
