"""What the app measured about the frame on screen, and what it concluded.

This exists because the review queue was unreadable on its first real
shoot. It showed a list of frames with no stated fault, which is
indistinguishable from a broken threshold — and the honest answer to
"why is this frame in here" was buried in a number nobody could see.
Every judgement the app makes about a frame is now shown next to the
frame, in the frame's own numbers, with the threshold it was compared
against.

The noise-reduction control lives here as well as in settings for the
same reason: it is a decision about what you are looking at, so it
belongs next to the picture rather than two menus away.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from photocull.decode.base import NOISE_REDUCTION_LEVELS, NR_OFF
from photocull.scoring.composite import EYES_CLOSED_BELOW, ImageScore, ReviewReason
from photocull.ui import theme
from photocull.ui.panel_widgets import ElidedLabel, WrappingValue, name_label
from photocull.ui.theme import tip

MUTED = f"color: {theme.TEXT_DIM};"
VALUE = f"color: {theme.TEXT_VALUE};"
GOOD = f"color: {theme.GOOD};"
WARN = f"color: {theme.WARN};"

NOISE_REDUCTION_LABELS = {
    "off": "Off — show the file",
    "light": "Light — FBDD before demosaic",
    "strong": "Strong — FBDD + median pass",
}


@dataclass
class FrameFacts:
    """Everything the panel needs about one frame, already worked out."""
    source_label: str = "—"          # "RAW preview", "JPEG"
    source_detail: str = ""          # which files exist for this frame
    fell_back: bool = False          # the preferred source failed
    score: ImageScore | None = None
    reasons: list[ReviewReason] = field(default_factory=list)
    scored: bool = False             # False = still being measured
    burst_position: int = 0          # 1-based, 0 = not in a burst
    burst_size: int = 0
    burst_is_best: bool = False
    burst_best_known: bool = True
    burst_window_seconds: float = 2.0
    burst_hash_distance: int = 8
    eye_detection_on: bool = False
    eye_open: float | None = None
    face_count: int = 0
    eye_open_threshold: float = EYES_CLOSED_BELOW
    # Quarter-turns the detector had to apply before a face appeared. The
    # detector is the only thing in the app that can tell an untagged
    # portrait from a landscape, so a non-zero value here is real evidence
    # the frame is on its side and worth saying out loud.
    face_found_at_turns: int = 0
    # Every face's score, largest first, and whether the flag is being
    # judged on all of them or only on the subject.
    eye_open_all: tuple[float, ...] = ()
    # How the current search depth reads in the panel, so "no face" can say
    # what was actually searched for rather than leaving it a mystery.
    eye_search_label: str = "a group"
    eye_check_all_faces: bool = False
    # Whether these numbers came from the RAW screening pass rather than
    # from the camera's preview. It changes what they mean — a highlight
    # the camera's JPEG threw away may still be in the raw file — so the
    # panel has to say which measurement it is showing.
    screened_on_raw: bool = False
    # What the J overlay is currently painting, and what the numbers above
    # were measured on: "camera" for the body's own rendering, "raw" for
    # developed sensor data. They can differ — a screened frame browsed on
    # the camera preview, or a 1:1 view of an unscreened one — and a red
    # picture next to "blown 0.0%" is the kind of thing that makes someone
    # distrust the whole panel.
    overlay_on: bool = False
    overlay_basis: str = "camera"
    score_basis: str = "camera"


class AnalysisPanel(QWidget):
    noise_reduction_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(3)

        self.source_value = self._value_label()
        self.sharpness_value = self._value_label()
        self.clipping_value = self._value_label()
        self.burst_value = self._value_label()
        self.eyes_value = self._value_label()

        rows = [
            ("Showing", self.source_value,
             "Which file the pixels on screen came from, and how they were "
             "made. With a RAW+JPEG pair either half can end up on screen — "
             "by preference, or because the preferred one failed to decode "
             "and the other quietly stood in.\n\n"
             "\"RAW preview\" is the camera's own JPEG rendering carried "
             "inside the RAW; \"JPEG\" is that same rendering as a separate "
             "file; \"RAW, developed\" is the sensor data developed here, "
             "with none of the camera's styling. The first two agree with "
             "each other and disagree with the third about exposure.\n\n"
             "This changes when you zoom. Past the resolution the preview "
             "holds, the view paints a developed RAW instead — \"developing "
             "the RAW…\" while that decode is in flight, then \"RAW, "
             "developed 1:1\" once it is on screen. A frame with no RAW "
             "stays on its JPEG throughout.\n\n"
             "The panel below reads the tags of this same file, so the two "
             "always describe the same thing."),
            ("Sharpness", self.sharpness_value,
             "Laplacian variance: higher is sharper. The first number is the "
             "sharpest region of the frame, which is what decides whether the "
             "frame missed focus — a portrait shot wide open is mostly blurred "
             "background by area, so the whole-frame number (in brackets) "
             "condemns it however well the eye landed."),
            ("Clipping", self.clipping_value,
             "Share of pixels with no recoverable detail. Blown counts a pixel "
             "with any channel at or above the highlight value; crushed needs "
             "all three at or below the shadow value, so a saturated colour is "
             "not mistaken for black.\n\n"
             "Measured on the pixels being browsed — so on the camera's own "
             "rendering unless you have asked to develop the RAW, or "
             "\"· from the RAW\" says a screening pass (Ctrl+Shift+A) has "
             "replaced it with the raw sensor data's answer.\n\n"
             "J paints the same measurement onto the picture. Zoom to 1:1 "
             "and the overlay switches to the developed RAW, which is why it "
             "can disagree with a number taken on the preview: a highlight "
             "the camera's JPEG threw away may still be in the raw file."),
            ("Burst", self.burst_value,
             "Frames count as one burst when they were shot inside the time "
             "window of each other AND look alike to a perceptual hash. Both "
             "conditions are required, so a gap in the shooting or a change of "
             "subject starts a new group."),
            ("Eyes", self.eyes_value,
             "Whether the subject's eyes were open, from the MediaPipe face "
             "model — 1.00 is wide open, and the score follows the more "
             "closed of the two eyes, since one shut eye is enough to spoil "
             "a portrait. A detected face also narrows the sharpness measure "
             "onto the subject. Off by default because it costs time on "
             "every frame — both models ship with the app, so there is "
             "nothing to fetch.\n\n"
             "With more than one person in frame the score is the subject's "
             "— the largest face — unless \"judge every face\" is on in "
             "settings, which uses whoever in the frame has their eyes most "
             "closed and lists all of them here.\n\n"
             "The scale is narrower than it looks: closed eyes land around "
             "0.55 to 0.62 and open eyes around 0.73 to 0.99, so the "
             "threshold sits at 0.68 in the gap between them. Move it in "
             "settings if your own frames disagree.\n\n"
             "\"found sideways\" means the face only appeared once the frame "
             "was turned — which is as good as proof that this frame is "
             "displayed on its side and its camera never said so."),
        ]
        for text, widget, tooltip in rows:
            name = name_label(text, MUTED)
            name.setToolTip(tip(tooltip))
            widget.setToolTip(tip(tooltip))
            form.addRow(name, widget)

        self.noise_choice = QComboBox()
        # Mouse-only, like everything else in the panel. A focused combo box
        # consumes the arrow keys to change its own value, and it is the
        # first focusable widget in the window — so leaving it focusable
        # meant the arrow keys stopped moving through the shoot the moment
        # the window opened.
        self.noise_choice.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for level in NOISE_REDUCTION_LEVELS:
            self.noise_choice.addItem(NOISE_REDUCTION_LABELS[level], level)
        self.noise_choice.setToolTip(tip(
            "Noise reduction applied when a RAW is developed — behind zoom "
            "always, and while browsing too if the preview source is set to "
            "develop the RAW.\n\n"
            "The speckle you see at 100% in a dark sky is real sensor noise "
            "that the camera's own JPEG engine hides, which is why the "
            "unzoomed camera preview looks clean and the 1:1 view does not. "
            "Off is the default because at 100% you are deciding whether a "
            "frame is usable, and smoothed noise hides the answer. Light "
            "removes most of the coloured speckle before demosaic at a small "
            "cost in fine detail; Strong also runs a median pass "
            "afterwards.\n\n"
            "Changing this re-decodes the frame you are on. Also in settings, "
            "under Image."
        ))
        self.noise_choice.currentIndexChanged.connect(self._on_noise_changed)

        self.noise_choice.setMinimumWidth(0)
        self.noise_choice.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        noise_row = name_label("Denoise", MUTED)
        noise_row.setToolTip(self.noise_choice.toolTip())
        form.addRow(noise_row, self.noise_choice)

        # The verdict and the caveat get the panel's whole width rather than
        # the value column. They are sentences, not values — the verdict
        # names every threshold the frame failed — and a sentence squeezed
        # into a column beside a 66px label wraps to four lines and then
        # fights the form for the height to show them.
        self.review_value = WrappingValue("—")
        self.review_value.setStyleSheet(VALUE)
        self.review_value.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.review_value.setToolTip(tip(
            "Whether this frame would be in the review queue (R), and exactly "
            "which measurement put it there. Thresholds are in settings; "
            "Ctrl+T sets the softness threshold from this shoot."
        ))

        self.basis_value = WrappingValue("")
        self.basis_value.setStyleSheet(MUTED)
        self.basis_value.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.basis_value.setVisible(False)
        self.basis_value.setToolTip(tip(
            "Which pixels the numbers above were measured on, and which the "
            "J overlay is painting, whenever those are not the same thing.\n\n"
            "A RAW screening (Ctrl+Shift+A) replaces a frame's measurements "
            "with the raw sensor data's answer, which is the stricter test "
            "for exposure: a highlight the camera's JPEG rendering threw "
            "away may still be sitting in the raw file, and one that is "
            "blown there is genuinely gone. The overlay follows the picture "
            "instead — the camera's rendering while browsing, the developed "
            "RAW once you are at 1:1.\n\n"
            "They agree again if you browse with the preview source set to "
            "\"Develop the RAW\"."
        ))

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 10, 8)
        layout.setSpacing(6)
        layout.addLayout(form)
        layout.addWidget(rule)
        layout.addWidget(self.review_value)
        layout.addWidget(self.basis_value)

        self.clear()

    @staticmethod
    def _restyle(label: QLabel, style: str) -> None:
        """setStyleSheet re-polishes the widget every time it is called,
        changed or not, and these rows are rewritten on every keypress."""
        if label.property("applied_style") != style:
            label.setStyleSheet(style)
            label.setProperty("applied_style", style)

    @staticmethod
    def _value_label() -> QLabel:
        label = ElidedLabel("—")
        label.setStyleSheet(VALUE)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # Arrow keys are navigation in this app, so no widget in the side
        # panel may take focus off the window — see MainWindow.eventFilter.
        label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return label

    # ---- content -------------------------------------------------------

    def set_noise_reduction(self, level: str) -> None:
        index = max(0, self.noise_choice.findData(level))
        if index != self.noise_choice.currentIndex():
            self.noise_choice.blockSignals(True)
            self.noise_choice.setCurrentIndex(index)
            self.noise_choice.blockSignals(False)

    def noise_reduction(self) -> str:
        return self.noise_choice.currentData() or NR_OFF

    def _on_noise_changed(self, _index: int) -> None:
        self.noise_reduction_changed.emit(self.noise_reduction())

    def clear(self) -> None:
        for label in (self.source_value, self.sharpness_value,
                      self.clipping_value, self.burst_value, self.eyes_value):
            label.setText("—")
            label.setStyleSheet(VALUE)
        self.review_value.setText("—")
        self.review_value.setStyleSheet(VALUE)
        self.basis_value.setText("")
        self.basis_value.setVisible(False)

    def set_showing(self, label: str, detail: str = "", fell_back: bool = False) -> None:
        """Just the Showing row.

        Separate from `set_facts` because zoom changes this row and nothing
        else: past the resolution the camera's preview holds, the view is
        painting a developed RAW instead, and a row still naming the JPEG
        would be naming a file that left the screen. Rebuilding every fact
        for that would be work per wheel notch.
        """
        text = label
        if detail:
            text += f"   ({detail})"
        if fell_back:
            text += "  — fallback"
        self.source_value.setText(text)
        self._restyle(self.source_value, WARN if fell_back else VALUE)

    def set_facts(self, facts: FrameFacts) -> None:
        self.set_showing(facts.source_label, facts.source_detail, facts.fell_back)

        score = facts.score
        if score is None:
            for label in (self.sharpness_value, self.clipping_value):
                label.setText("measuring…")
                self._restyle(label, MUTED)
        else:
            self.sharpness_value.setText(
                f"{score.sharpness():,.0f}   (whole frame {score.blur:,.0f})"
            )
            self._restyle(self.sharpness_value, VALUE)
            # Marked here as well as on the verdict row. This is the row
            # people compare against the J overlay, and comparing a RAW
            # measurement with an overlay painted on the camera's preview
            # is where the two quietly stop describing the same thing.
            self.clipping_value.setText(
                f"blown {score.highlight_clip_frac:.1%}   "
                f"crushed {score.shadow_clip_frac:.1%}"
            )
            self._restyle(self.clipping_value, VALUE)

        self.burst_value.setText(self._burst_text(facts))
        self._restyle(self.burst_value, VALUE if facts.burst_size >= 2 else MUTED)

        if not facts.eye_detection_on:
            self.eyes_value.setText("off — turn on in settings")
            self._restyle(self.eyes_value, MUTED)
        elif facts.eye_open is None:
            # Names the setting, not just the failure. "No face found" on a
            # frame with people plainly in it is a setting to change rather
            # than a frame with nobody in it, and the row is the only place
            # that says which setting.
            self.eyes_value.setText(
                f"no face found   · search depth: {facts.eye_search_label}"
            )
            self._restyle(self.eyes_value, MUTED)
        else:
            faces = "" if facts.face_count <= 1 else f"   ({facts.face_count} faces)"
            sideways = "   · found sideways" if facts.face_found_at_turns else ""
            closed = facts.eye_open < facts.eye_open_threshold
            # With more than one face the number shown has to say whose it
            # is, or a frame flagged on the person at the back reads as the
            # detector being wrong about the person at the front.
            whose = ""
            if facts.face_count > 1:
                whose = ("   · worst of all faces" if facts.eye_check_all_faces
                         else "   · subject only")
            others = ""
            if facts.eye_check_all_faces and len(facts.eye_open_all) > 1:
                others = "   [" + " ".join(
                    f"{value:.2f}" for value in facts.eye_open_all[:6]
                ) + ("…]" if len(facts.eye_open_all) > 6 else "]")
            self.eyes_value.setText(
                f"{'closed' if closed else 'open'} {facts.eye_open:.2f}"
                f"{faces}{whose}{others}{sideways}"
            )
            self._restyle(
                self.eyes_value,
                WARN if closed or facts.face_found_at_turns else GOOD,
            )

        if not facts.scored:
            self.review_value.setText("Review: not measured yet")
            self._restyle(self.review_value, MUTED)
        elif not facts.reasons:
            self.review_value.setText("Review: not flagged")
            self._restyle(self.review_value, GOOD)
        else:
            self.review_value.setText(
                "Review: flagged — " + "; ".join(r.detail for r in facts.reasons)
            )
            self._restyle(self.review_value, WARN)

        basis = self._basis_note(facts)
        self.basis_value.setText(basis)
        self.basis_value.setVisible(bool(basis))

    @staticmethod
    def _basis_note(facts: FrameFacts) -> str:
        """Which pixels the numbers came from, when it is worth saying.

        Silence would be the bug. At 1:1 the overlay measures the developed
        RAW while the figures above it may have been taken on the camera's
        rendering, and a fully red picture reading "blown 0.0%" looks like a
        broken measurement rather than two honest ones. On its own line
        rather than as a suffix on each row it qualifies: it applies to the
        sharpness and the verdict as much as to the clipping.
        """
        parts = []
        if facts.screened_on_raw:
            parts.append("Measured on the RAW")
        if facts.overlay_on and facts.overlay_basis != facts.score_basis:
            parts.append("J shows the RAW" if facts.overlay_basis == "raw"
                         else "J shows the camera's rendering")
        return " · ".join(parts)

    @staticmethod
    def _burst_text(facts: FrameFacts) -> str:
        if facts.burst_size < 2:
            return "not part of a burst"
        text = (f"{facts.burst_position} of {facts.burst_size}   "
                f"(within {facts.burst_window_seconds:g}s, hash ≤ "
                f"{facts.burst_hash_distance})")
        if facts.burst_is_best:
            return text + "   ★ recommended"
        if not facts.burst_best_known:
            return text + "   — still scoring the rest"
        return text
