"""Settings for the knobs worth changing mid-cull, applied as you change them.

Not every field in `Settings` is here. The ones that are, are the ones
whose right value depends on the shoot in front of you — review thresholds
especially, since "too dark" means something different at a wedding
reception and on a beach. Everything else is edited in the JSON file, whose
path the panel shows for exactly that reason.

**Non-modal, and live.** Every threshold in here is tuned by watching the
picture while you move it, so a modal dialog that only takes effect on OK
means changing a number, seeing nothing, and concluding the setting does
not work. Changes are debounced and applied to the running window; Save
writes them to disk.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

from photocull.config import Settings, settings_path
from photocull.decode.base import (
    NOISE_REDUCTION_LEVELS, PREVIEW_EMBEDDED, PREVIEW_FULL_DECODE,
    PREVIEW_JPG_SIBLING,
)
from photocull.scoring.exposure import ALL_CHANNELS, ANY_CHANNEL
from photocull.scoring.eyes import (
    DEFAULT_SEARCH_DEPTH, EYE_SEARCH_DEPTH_LABELS,
)
from photocull.ui.theme import tip

# Typing in a spin box emits a change per keystroke, and a changed preview
# size costs a re-decode of everything warm. Long enough to finish typing a
# number, short enough to feel immediate.
APPLY_DEBOUNCE_MS = 400

NOISE_REDUCTION_LABELS = {
    "off": "Off — show the file as it is",
    "light": "Light — FBDD before demosaic",
    "strong": "Strong — FBDD + median pass",
}


def _page_form() -> QFormLayout:
    """One category's rows.

    Wrapping rather than eliding long labels: a combo box explaining that a
    mode is six times slower is the reason someone opens this panel, and an
    explanation cut off at the panel edge is no explanation.
    """
    form = QFormLayout()
    form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
    form.setFormAlignment(Qt.AlignmentFlag.AlignTop)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(10)
    form.setContentsMargins(0, 0, 0, 0)
    return form


def _rule() -> QFrame:
    rule = QFrame()
    rule.setProperty("role", "rule")
    rule.setFrameShape(QFrame.Shape.HLine)
    rule.setFixedHeight(1)
    return rule


def callout(text: str, tone: str = "warn") -> QFrame:
    """A boxed note, for a cost too large to leave in a tooltip.

    A tooltip only reaches someone already suspicious enough to hover.
    Browsing getting six times slower, or a pass that will run for minutes,
    is worth stating where the choice is made.
    """
    box = QFrame()
    box.setProperty("role", "callout")
    box.setProperty("tone", tone)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(11, 9, 11, 9)
    label = QLabel(text)
    label.setProperty("role", "callout-text")
    label.setWordWrap(True)
    layout.addWidget(label)
    box.label = label
    return box


def _page(title: str, blurb: str, *groups) -> QWidget:
    """A titled panel holding named groups of rows.

    Each group is `(heading | None, layout-or-widget)`. The headings are
    the point: the Image page is three separate decisions — which pixels
    you browse, how a RAW is developed, what counts as clipped — and three
    unlabelled blocks of rows separated by a line reads as one long list
    where two of the rows happen to be about something else.
    """
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(6)

    heading = QLabel(title)
    heading.setProperty("role", "page-title")
    layout.addWidget(heading)

    caption = QLabel(blurb)
    caption.setProperty("role", "page-blurb")
    caption.setWordWrap(True)
    layout.addWidget(caption)

    for index, (group_title, content) in enumerate(groups):
        if index:
            layout.addSpacing(10)
            layout.addWidget(_rule())
        layout.addSpacing(12 if group_title else 8)
        if group_title:
            label = QLabel(group_title.upper())
            label.setProperty("role", "group-title")
            layout.addWidget(label)
            layout.addSpacing(4)
        if isinstance(content, QWidget):
            layout.addWidget(content)
        else:
            layout.addLayout(content)

    layout.addStretch(1)
    return page


class SettingsDialog(QDialog):
    applied = Signal(object)          # Settings — apply now, don't write to disk
    saved = Signal()                  # write the applied settings out
    screen_requested = Signal()       # start the RAW screening pass
    screen_stop_requested = Signal()  # stop it
    browse_raw_requested = Signal()   # browse the developed RAW, so the
                                      # picture matches what was screened

    def __init__(
        self,
        settings: Settings,
        parent=None,
        calibrate: Callable[[], tuple[float | None, int]] | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("photocull settings")
        self.setMinimumSize(700, 460)
        self.resize(760, 560)
        self._settings = settings
        self._calibrate = calibrate
        self._loading = False

        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.setInterval(APPLY_DEBOUNCE_MS)
        self._apply_timer.timeout.connect(self._emit_applied)

        review, clipping, eyes, image, develop, speed, bursts = (
            _page_form() for _ in range(7)
        )

        self.blur_threshold = QDoubleSpinBox(decimals=0, minimum=0.0, maximum=1_000_000.0,
                                             singleStep=50.0)
        # 0 is not "flag nothing", it is "work it out from this shoot", and
        # that is the default — so it needs to read as a choice rather than
        # as a threshold someone forgot to set.
        self.blur_threshold.setSpecialValueText("auto — from this shoot")
        self.blur_threshold.setToolTip(tip(
            "A frame is called soft when its *sharpest region* scores below "
            "this. The sharpest region, not the whole frame: a portrait shot "
            "wide open is mostly blurred background by area, so a whole-frame "
            "measure condemns it however well the eye landed.\n\n"
            "Sharpness has no absolute scale — it moves with the lens, the "
            "subject and how far the preview was downscaled. Left at 0 the "
            "threshold is derived from this shoot as frames are scored, which "
            "is the default. Calibrate pins it to a number instead, so it "
            "stops moving."
        ))
        self.calibrate_button = QPushButton("Calibrate from this shoot")
        self.calibrate_button.setToolTip(tip(
            "Set the threshold from the sharpness of the frames scored so "
            "far — a fraction of this shoot's own median, i.e. 'much softer "
            "than the rest of this shoot'. Also on Ctrl+T."
        ))
        self.calibrate_button.clicked.connect(self._on_calibrate)
        threshold_row = QWidget()
        threshold_layout = QHBoxLayout(threshold_row)
        threshold_layout.setContentsMargins(0, 0, 0, 0)
        threshold_layout.addWidget(self.blur_threshold, 1)
        threshold_layout.addWidget(self.calibrate_button)
        review.addRow("Soft below", threshold_row)

        self.highlight_threshold = QDoubleSpinBox(decimals=1, minimum=0.0, maximum=100.0,
                                                  singleStep=0.5, suffix=" %")
        self.highlight_threshold.setToolTip(tip(
            "Flag a frame once this share of its pixels is blown. A blown "
            "highlight is lost data at any exposure, so this budget is tight."
        ))
        review.addRow("Blown above", self.highlight_threshold)

        self.shadow_threshold = QDoubleSpinBox(decimals=1, minimum=0.0, maximum=100.0,
                                               singleStep=1.0, suffix=" %")
        self.shadow_threshold.setToolTip(tip(
            "Kept much looser than the highlight budget: crushed shadows "
            "are what a night shoot is supposed to look like."
        ))
        review.addRow("Crushed above", self.shadow_threshold)

        self.eye_open_threshold = QDoubleSpinBox(decimals=2, minimum=0.0, maximum=1.0,
                                                 singleStep=0.02)
        self.eye_open_threshold.setToolTip(tip(
            "Flag a frame whose subject scored below this for eyes open. "
            "Only ever applies when eye detection is on and a face was "
            "actually found.\n\n"
            "Closed eyes land around 0.55 to 0.62 and open eyes around "
            "0.73 to 0.99, so 0.68 sits in the gap between them. The gap is "
            "narrow: if this shoot flags faces you can see are open, lower "
            "it a little."
        ))
        eyes.addRow("Flag eyes below", self.eye_open_threshold)

        self.highlight_value = QSpinBox(minimum=1, maximum=255)
        self.highlight_value.setToolTip(tip(
            "Pixel level counted as blown. Any one channel at or above this "
            "is enough — one blown channel is already lost data."
        ))
        clipping.addRow("Highlight at", self.highlight_value)

        self.shadow_value = QSpinBox(minimum=0, maximum=254)
        self.shadow_value.setToolTip(tip("Pixel level counted as crushed."))
        clipping.addRow("Shadow at", self.shadow_value)

        self.highlight_rule = QComboBox()
        self.highlight_rule.addItem("all channels (recommended)", ALL_CHANNELS)
        self.highlight_rule.addItem("any channel", ANY_CHANNEL)
        self.highlight_rule.setToolTip(tip(
            "All-channels asks whether the pixel is actually white. "
            "Any-channel counts a saturated colour — a blue sky at "
            "(184, 212, 249) — as blown, which flagged 29% of a daylight "
            "frame where the real figure was 5%. Switch to any-channel if "
            "you want per-channel saturation warnings rather than a cull."
        ))
        clipping.addRow("Highlight rule", self.highlight_rule)

        self.shadow_rule = QComboBox()
        self.shadow_rule.addItem("all channels (recommended)", ALL_CHANNELS)
        self.shadow_rule.addItem("any channel", ANY_CHANNEL)
        self.shadow_rule.setToolTip(tip(
            "Any-channel counts a saturated colour like (180, 3, 90) as "
            "crushed black, which flags most of a night shoot."
        ))
        clipping.addRow("Shadow rule", self.shadow_rule)

        self.noise_reduction = QComboBox()
        for level in NOISE_REDUCTION_LEVELS:
            self.noise_reduction.addItem(NOISE_REDUCTION_LABELS[level], level)
        self.noise_reduction.setToolTip(tip(
            "How much noise reduction to apply when developing a RAW.\n\n"
            "Off shows the sensor noise the camera's own JPEG engine hides, "
            "which is the point: at 100% you are looking to decide whether a "
            "frame is usable, and smoothed noise hides the answer. Light and "
            "Strong are there for when the noise is all you can see.\n\n"
            "Also on the panel beside the picture, where you can watch it "
            "change."
        ))
        develop.addRow("Denoise", self.noise_reduction)

        self.auto_brightness = QCheckBox("brighten each frame to fill the range")
        self.auto_brightness.setToolTip(tip(
            "Whether a developed RAW is brightened to use the full tonal "
            "range, or left at the exposure the sensor actually recorded.\n\n"
            "This is the setting behind \"why does it go darker when I zoom "
            "in\". Off, a developed RAW looks darker and flatter than "
            "the camera's own JPEG, because the camera applies its picture "
            "control and this does not. Turn it on and the two look much "
            "closer.\n\n"
            "It is off by default because the amount of brightening is worked "
            "out per frame — each one is stretched until its brightest 1% "
            "clips. Two frames of the same scene can therefore end up at "
            "different brightnesses, which makes them hard to compare, and "
            "comparing is what culling is. Off, every frame is developed the "
            "same way, so a difference you see is a difference in the "
            "photograph."
        ))
        develop.addRow("Auto brightness", self.auto_brightness)

        self.detect_eyes = QCheckBox("detect faces and score eyes open")
        self.detect_eyes.setToolTip(tip(
            "Scores whether the subject blinked, and narrows the sharpness "
            "measure onto the detected face.\n\n"
            "Both models ship with the app, so nothing is downloaded and "
            "this works offline. Off by default because it costs real time "
            "in the background worker — see Search depth below for the "
            "measured numbers."
        ))
        eyes.addRow("Detection", self.detect_eyes)

        self.eye_check_all_faces = QCheckBox("judge every face, not just the subject")
        self.eye_check_all_faces.setToolTip(tip(
            "Which face decides whether the frame is flagged for closed eyes.\n\n"
            "Off, the score is the largest face's — the person the frame is "
            "of. On, it is whoever in the frame has their eyes most closed, "
            "which is what you want on a group shot where the whole point is "
            "that nobody blinked.\n\n"
            "Off by default because the cost of turning it on is false "
            "positives: a keeper gets flagged because somebody thirty metres "
            "behind the subject happened to blink, and a review queue that "
            "flags keepers stops being read. The panel lists every face's "
            "score when this is on, so you can see who caused a flag."
        ))
        eyes.addRow("Whose eyes", self.eye_check_all_faces)

        self.eye_max_faces = QSpinBox(minimum=1, maximum=50)
        self.eye_max_faces.setToolTip(tip(
            "How many faces the detector is asked to find in one frame. "
            "Anyone beyond this many is not looked at, so on a group larger "
            "than the limit the people missed are silently not checked.\n\n"
            "Raising it is close to free: the model's cost is per face "
            "actually present, not per slot, so a portrait pays the same at "
            "50 as at 4. It is only a frame genuinely holding a crowd that "
            "costs more, and that is the frame you raised it for."
        ))
        eyes.addRow("Faces per frame", self.eye_max_faces)

        self.eye_search_depth = QComboBox()
        for level, label in EYE_SEARCH_DEPTH_LABELS.items():
            self.eye_search_depth.addItem(label, level)
        self.eye_search_depth.setToolTip(tip(
            "How much of the frame the face finder is shown, and therefore "
            "how small a face it can find.\n\n"
            "Faces are found by YuNet, which covers close-up and across-"
            "the-room in one pass — but it finds smaller faces when given "
            "more detail, and costs roughly in proportion. Measured over 20 "
            "frames of a real party shoot, in the background worker: close "
            "up ~5ms and faces in 15 of 20 frames, a group ~33ms and 20 of "
            "20, a room ~104ms and 20 of 20 with more faces per frame.\n\n"
            "Raise it if the panel says no face when you can plainly see "
            "people; lower it if browsing has gone sticky. Faces smaller "
            "than roughly a twentieth of the frame are out of reach at any "
            "setting — a face too small to see is too small to judge a "
            "blink on."
        ))
        eyes.addRow("Search depth", self.eye_search_depth)

        self.eye_detect_confidence = QDoubleSpinBox(
            minimum=0.50, maximum=0.95, singleStep=0.05, decimals=2
        )
        self.eye_detect_confidence.setToolTip(tip(
            "How sure the face finder has to be before it calls something a "
            "face. The one number that decides whether this works on your "
            "shoot, and it trades a missed face against a false one.\n\n"
            "Measured on a real party folder: genuine faces score all the "
            "way down to 0.81, and a large, sharp, close-up face — the "
            "easiest possible case — measured exactly 0.90. So 0.90 was too "
            "strict and dropped it. Downward, a box on a patch of "
            "trousers scored 0.78, and that false box then survived eye "
            "scoring at 0.55 — below the closed-eyes threshold, so it would "
            "have flagged a keeper.\n\n"
            "0.80 sits between those two measurements. Lower it to catch "
            "more, including faces that are out of focus; raise it if you "
            "see a box on something that is not a face. Turn on Show faces "
            "to judge for yourself — that is what it is there for."
        ))
        eyes.addRow("Face confidence", self.eye_detect_confidence)

        self.show_face_boxes = QCheckBox("draw a box round each face found")
        self.show_face_boxes.setToolTip(tip(
            "Outlines every face the detector found, over the photograph, "
            "labelled with its eye-open score. Amber means the score is "
            "below the closed-eyes threshold — the same comparison the "
            "review queue makes, so an amber box is exactly what flags a "
            "frame.\n\n"
            "This is how you tell \"nobody was found\" apart from \"the "
            "wrong thing was found\", and on a group shot it is the only "
            "way to see which face caused a flag. Worth leaving on for a "
            "few frames when you change the search depth, and off the rest "
            "of the time — culling means looking at the photograph, not at "
            "boxes drawn over it.\n\n"
            "Costs nothing: the boxes are already measured, and drawing "
            "them is a dozen rectangles."
        ))
        eyes.addRow("Show faces", self.show_face_boxes)

        self.prefetch_radius = QSpinBox(minimum=0, maximum=32)
        self.prefetch_radius.setToolTip(tip(
            "How many frames either side of the cursor are decoded ahead, so "
            "holding an arrow key runs into frames that are already warm."
        ))
        speed.addRow("Prefetch radius", self.prefetch_radius)

        self.preview_max_edge = QSpinBox(minimum=640, maximum=8000, singleStep=256)
        self.preview_max_edge.setToolTip(tip(
            "Previews are shrunk to this long edge before display. Larger is "
            "sharper when zoomed before the full decode lands, and slower and "
            "heavier to cache."
        ))
        self.preview_source = QComboBox()
        self.preview_source.addItem(
            "Camera preview inside the RAW — fast", PREVIEW_EMBEDDED)
        self.preview_source.addItem(
            "Sibling JPEG — fast", PREVIEW_JPG_SIBLING)
        self.preview_source.addItem(
            "Develop the RAW — slow, shows the real image", PREVIEW_FULL_DECODE)
        self.preview_source.setToolTip(tip(
            "Which pixels you browse.\n\n"
            "The first two are both the camera's own JPEG rendering — its "
            "picture control, tone curve and noise reduction already baked "
            "in. They are what makes arrow-keying through a shoot feel "
            "instant, and they are what every other culling tool shows you.\n\n"
            "\"Develop the RAW\" builds every frame from the sensor data "
            "instead, the same way zooming does. You see the real exposure, "
            "the real noise and the real detail while browsing, rather than "
            "the camera's flattering version — and the 1:1 view stops "
            "changing brightness when you zoom, because both halves are now "
            "the same picture.\n\n"
            "It costs about six times as much per frame: measured on a 20MP "
            "NEF, 122ms for the camera preview against 723ms for a full "
            "decode. Decoding still happens in the background, so nothing "
            "freezes — frames simply take longer to appear, and holding an "
            "arrow key will outrun them.\n\n"
            "The 1:1 denoise and auto-brightness settings apply to browsing "
            "too in this mode, since browsing is now a real decode.\n\n"
            "The panel beside the picture always names the file you are "
            "actually looking at."
        ))
        image.addRow("Preview source", self.preview_source)

        self.preview_source_note = callout(
            "Every frame is developed from the sensor data — about 6x slower "
            "than the camera preview (roughly 0.7s a frame rather than "
            "0.12s). Nothing freezes; frames just take longer to appear. "
            "Exposure will look darker and flatter than the camera's "
            "version, because that is what the sensor recorded."
        )
        self.preview_source_note.setVisible(False)
        # Spanning the row rather than sitting in the value column: it is a
        # consequence of the choice above, not another field.
        image.addRow(self.preview_source_note)
        self.preview_source.currentIndexChanged.connect(self._update_source_note)

        # After the source, because which pixels you get is the bigger
        # decision and how large they are only qualifies it.
        image.addRow("Preview long edge", self.preview_max_edge)

        self.burst_window = QDoubleSpinBox(decimals=2, minimum=0.05, maximum=30.0,
                                           singleStep=0.25, suffix=" s")
        self.burst_window.setToolTip(tip(
            "Frames shot closer together than this can group into one burst — "
            "they also have to look alike, so a gap in the shooting or a "
            "change of subject starts a new group."
        ))
        bursts.addRow("Burst gap", self.burst_window)

        self.burst_hash_distance = QSpinBox(minimum=0, maximum=32)
        self.burst_hash_distance.setToolTip(tip(
            "How alike two frames must look to join the same burst, as a "
            "perceptual-hash distance out of 64. Lower is stricter; 0 would "
            "demand identical frames."
        ))
        bursts.addRow("Burst similarity", self.burst_hash_distance)

        self.screening_threads = QSpinBox(minimum=0, maximum=16)
        self.screening_threads.setSpecialValueText("auto — leave a core free")
        self.screening_threads.setToolTip(tip(
            "How many frames the screening pass develops at once.\n\n"
            "Auto leaves one core for browsing, so the window stays usable "
            "while the pass runs, and caps the rest for memory rather than "
            "for speed: a full decode is about 72MB on a 24MP body before "
            "the copy it is measured on, so several at once is where a "
            "screening pass starts being the reason the machine swaps.\n\n"
            "Raise it if you are walking away from the machine anyway."
        ))
        speed.addRow("Screening threads", self.screening_threads)

        # ---- the screening pass itself, which is an action, not a setting.
        self.screen_button = QPushButton("Screen this folder against the RAWs")
        self.screen_button.setProperty("role", "primary")
        self.screen_button.setToolTip(tip(
            "Measure every frame in the folder from its raw sensor data, in "
            "the background, and put what fails into the review queue.\n\n"
            "Also on Ctrl+Shift+A. Press it again after stopping to carry on "
            "from where it left off — frames already screened are skipped."
        ))
        self.screen_button.clicked.connect(self.screen_requested)

        self.screen_stop = QPushButton("Stop")
        self.screen_stop.setEnabled(False)
        self.screen_stop.setToolTip(tip(
            "Stop after the frames already being decoded finish, which is a "
            "second or two. Everything measured so far is kept."
        ))
        self.screen_stop.clicked.connect(self.screen_stop_requested)

        self.browse_raw_button = QPushButton("Browse from the RAW too")
        self.browse_raw_button.setToolTip(tip(
            "Set the preview source to \"Develop the RAW\", so the picture "
            "you judge is the one these verdicts were measured on.\n\n"
            "Without it the queue quotes the raw sensor data while browsing "
            "shows the camera's rendering of it, and the clipping overlay "
            "(J) disagrees with the review row. Frames this pass has already "
            "developed are instant in that mode; the rest cost about 0.7s "
            "each.\n\n"
            "The same control is on the Image page."
        ))
        self.browse_raw_button.clicked.connect(self.browse_raw_requested)

        self.screen_progress = QProgressBar()
        self.screen_progress.setTextVisible(False)
        # A bar, not a widget: the count is in the line under it, and the
        # default height turns a progress indicator into the largest thing
        # on the page.
        self.screen_progress.setFixedHeight(6)
        self.screen_progress.setVisible(False)

        self.screen_status = QLabel("")
        self.screen_status.setProperty("role", "settings-note")
        self.screen_status.setWordWrap(True)

        screening = QWidget()
        screening_layout = QVBoxLayout(screening)
        screening_layout.setContentsMargins(0, 0, 0, 0)
        screening_layout.setSpacing(10)
        screening_layout.addWidget(callout(
            "This is slow on purpose. Every frame is developed from its "
            "sensor data instead of read from the camera's preview — about "
            "six times the work per frame, so a few hundred frames is "
            "minutes rather than seconds. It runs in the background and you "
            "can keep culling while it does, or start it and walk away.\n\n"
            "Nothing is written to disk and no original is touched. The "
            "results live in this session and feed the review queue; Ctrl+S "
            "is still the only thing that puts a score in a sidecar."
        ))
        buttons_row = QWidget()
        buttons_layout = QHBoxLayout(buttons_row)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.addWidget(self.screen_button)
        buttons_layout.addWidget(self.screen_stop)
        buttons_layout.addStretch(1)
        screening_layout.addWidget(buttons_row)
        screening_layout.addWidget(self.screen_progress)
        screening_layout.addWidget(self.screen_status)

        self.mismatch_note = callout(
            "You are browsing the camera's preview, so the picture and these "
            "verdicts are different pixels. The clipping overlay (J) will "
            "disagree with the Review row — zoom to 1:1 and it switches to "
            "the developed RAW and agrees again.",
            tone="warn",
        )
        self.mismatch_note.setVisible(False)
        screening_layout.addWidget(self.mismatch_note)
        screening_layout.addWidget(self.browse_raw_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.pages = QStackedWidget()
        self.nav = QListWidget()
        self.nav.setProperty("role", "settings-nav")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The panel is non-modal and the arrow keys belong to the shoot, so
        # the list is clicked rather than tabbed into.
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        for title, blurb, groups in (
            ("Review queue",
             "What puts a frame in the queue R opens. Every number here is "
             "meant to be moved while looking at the picture.",
             ((None, review),)),
            ("Eyes",
             "Face detection, and whether a blink is enough to flag a frame.",
             ((None, eyes),)),
            ("Image",
             "Which pixels you browse, how big they are, and how a RAW is "
             "developed when one is.",
             (("Browsing", image),
              ("RAW development", develop),
              ("What counts as clipped", clipping))),
            ("RAW screening",
             "Judge the whole folder on its raw sensor data rather than on "
             "the camera's preview. An action, not a setting: press it and "
             "leave it running.",
             ((None, screening),)),
            ("Bursts",
             "How frames shot in quick succession are grouped, so [ and ] "
             "step between groups rather than frames.",
             ((None, bursts),)),
            ("Performance",
             "How much work runs ahead of you. Costs memory, buys smoothness.",
             ((None, speed),)),
        ):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(_page(title, blurb, *groups))
            self.pages.addWidget(scroll)
            QListWidgetItem(title, self.nav)

        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)

        nav_column = QWidget()
        nav_column.setProperty("role", "nav-column")
        nav_column.setFixedWidth(178)
        nav_layout = QVBoxLayout(nav_column)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(0)
        nav_heading = QLabel("SETTINGS")
        nav_heading.setProperty("role", "nav-heading")
        nav_layout.addWidget(nav_heading)
        nav_layout.addWidget(self.nav, 1)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(nav_column)
        divider = QFrame()
        divider.setProperty("role", "rule")
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedWidth(1)
        body.addWidget(divider)
        body.addWidget(self.pages, 1)

        note = QLabel(
            f"Changes apply as you make them. Save writes them to "
            f"{settings_path()}."
        )
        note.setProperty("role", "settings-note")
        note.setWordWrap(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setProperty("role", "primary")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.close)

        footer = QWidget()
        footer.setProperty("role", "settings-footer")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(20, 10, 14, 10)
        footer_layout.addWidget(note, 1)
        footer_layout.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(body, 1)
        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        layout.addWidget(footer)

        self.load_from(settings)
        for widget in (self.blur_threshold, self.highlight_threshold,
                       self.shadow_threshold, self.eye_open_threshold,
                       self.highlight_value,
                       self.shadow_value, self.prefetch_radius,
                       self.preview_max_edge, self.screening_threads,
                       self.burst_window, self.burst_hash_distance):
            widget.valueChanged.connect(self._schedule_apply)
        for combo in (self.highlight_rule, self.shadow_rule,
                      self.preview_source, self.noise_reduction):
            combo.currentIndexChanged.connect(self._schedule_apply)
        self.auto_brightness.toggled.connect(self._schedule_apply)
        self.detect_eyes.toggled.connect(self._schedule_apply)
        self.eye_check_all_faces.toggled.connect(self._schedule_apply)
        self.eye_max_faces.valueChanged.connect(self._schedule_apply)
        self.eye_search_depth.currentIndexChanged.connect(self._schedule_apply)
        self.show_face_boxes.toggled.connect(self._schedule_apply)
        self.eye_detect_confidence.valueChanged.connect(self._schedule_apply)

    # ---- values --------------------------------------------------------

    def load_from(self, settings: Settings) -> None:
        """Show the window's current settings without applying them back."""
        self._loading = True
        self._settings = settings
        self.blur_threshold.setValue(settings.review_queue_blur_threshold)
        self.highlight_threshold.setValue(settings.review_queue_highlight_threshold * 100)
        self.shadow_threshold.setValue(settings.review_queue_shadow_threshold * 100)
        self.eye_open_threshold.setValue(settings.review_queue_eye_open_threshold)
        self.highlight_value.setValue(settings.highlight_clip_value)
        self.shadow_value.setValue(settings.shadow_clip_value)
        self.highlight_rule.setCurrentIndex(
            0 if settings.highlight_clip_rule == ALL_CHANNELS else 1
        )
        self.shadow_rule.setCurrentIndex(
            0 if settings.shadow_clip_rule == ALL_CHANNELS else 1
        )
        self.noise_reduction.setCurrentIndex(
            max(0, self.noise_reduction.findData(settings.raw_noise_reduction))
        )
        self.auto_brightness.setChecked(settings.raw_auto_brightness)
        self.detect_eyes.setChecked(settings.detect_eyes)
        self.eye_check_all_faces.setChecked(settings.eye_check_all_faces)
        self.eye_max_faces.setValue(settings.eye_max_faces)
        self.show_face_boxes.setChecked(settings.show_face_boxes)
        self.eye_detect_confidence.setValue(settings.eye_detect_confidence)
        # Falls back to the same depth the detector falls back to. Index 0
        # would be the *fastest* one, so a hand-edited typo in the settings
        # file would quietly downgrade the search and then get saved back.
        found = self.eye_search_depth.findData(settings.eye_search_depth)
        self.eye_search_depth.setCurrentIndex(
            found if found >= 0
            else self.eye_search_depth.findData(DEFAULT_SEARCH_DEPTH))
        self.prefetch_radius.setValue(settings.prefetch_radius)
        self.preview_max_edge.setValue(settings.preview_max_edge)
        self.screening_threads.setValue(settings.screening_threads)
        # findData rather than a hand-written index: a third option turned
        # the old "0 if embedded else 1" into "anything but embedded is the
        # sibling JPEG", which silently showed the wrong mode selected.
        self.preview_source.setCurrentIndex(
            max(0, self.preview_source.findData(settings.raw_preview_source))
        )
        self._update_source_note()
        self.burst_window.setValue(settings.burst_time_window_seconds)
        self.burst_hash_distance.setValue(settings.burst_hash_distance)
        self._loading = False

    def updated_settings(self) -> Settings:
        """A copy of the settings with the panel's values applied."""
        return replace(
            self._settings,
            review_queue_blur_threshold=self.blur_threshold.value(),
            review_queue_highlight_threshold=self.highlight_threshold.value() / 100.0,
            review_queue_shadow_threshold=self.shadow_threshold.value() / 100.0,
            review_queue_eye_open_threshold=self.eye_open_threshold.value(),
            highlight_clip_value=self.highlight_value.value(),
            shadow_clip_value=self.shadow_value.value(),
            highlight_clip_rule=self.highlight_rule.currentData(),
            shadow_clip_rule=self.shadow_rule.currentData(),
            raw_noise_reduction=self.noise_reduction.currentData(),
            raw_auto_brightness=self.auto_brightness.isChecked(),
            detect_eyes=self.detect_eyes.isChecked(),
            eye_check_all_faces=self.eye_check_all_faces.isChecked(),
            eye_max_faces=self.eye_max_faces.value(),
            eye_search_depth=self.eye_search_depth.currentData(),
            show_face_boxes=self.show_face_boxes.isChecked(),
            eye_detect_confidence=self.eye_detect_confidence.value(),
            prefetch_radius=self.prefetch_radius.value(),
            preview_max_edge=self.preview_max_edge.value(),
            screening_threads=self.screening_threads.value(),
            raw_preview_source=self.preview_source.currentData(),
            burst_time_window_seconds=self.burst_window.value(),
            burst_hash_distance=self.burst_hash_distance.value(),
        )

    def _update_source_note(self, *_args) -> None:
        """Show the cost of the slow mode only when it has been chosen."""
        self.preview_source_note.setVisible(
            self.preview_source.currentData() == PREVIEW_FULL_DECODE
        )

    # ---- the screening pass --------------------------------------------

    def set_screening_state(
        self, running: bool, done: int, total: int, message: str = "",
        browsing_matches: bool = True,
    ) -> None:
        """Reflect the pass the window is running, or has finished.

        Pushed in rather than polled, and the panel is not where the pass
        lives: closing this window does not stop it, and the status bar
        keeps counting while it is shut.
        """
        self.screen_button.setEnabled(not running)
        self.screen_stop.setEnabled(running)
        self.screen_button.setText(
            "Screening…" if running else "Screen this folder against the RAWs"
        )
        self.screen_progress.setVisible(running)
        if running:
            self.screen_progress.setRange(0, max(1, total))
            self.screen_progress.setValue(done)
        self.screen_status.setText(message)
        # Only worth saying once the pass has something to disagree with.
        mismatch = bool(done) and not browsing_matches
        self.mismatch_note.setVisible(mismatch)
        self.browse_raw_button.setVisible(mismatch)

    # ---- applying ------------------------------------------------------

    def _schedule_apply(self, *_args) -> None:
        if not self._loading:
            self._apply_timer.start()

    def _emit_applied(self) -> None:
        self._settings = self.updated_settings()
        self.applied.emit(self._settings)

    def _on_save(self) -> None:
        self._apply_timer.stop()
        self._emit_applied()
        self.saved.emit()

    def _on_calibrate(self) -> None:
        if self._calibrate is None:
            return
        suggestion, sample_size = self._calibrate()
        if suggestion is None:
            self.calibrate_button.setText("nothing scored yet")
            QTimer.singleShot(
                2000, lambda: self.calibrate_button.setText("Calibrate from this shoot")
            )
            return
        self.blur_threshold.setValue(suggestion)
        self.calibrate_button.setText(f"from {sample_size} frames")
        QTimer.singleShot(
            3000, lambda: self.calibrate_button.setText("Calibrate from this shoot")
        )
