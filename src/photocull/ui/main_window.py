"""Main culling window: single full-screen image view, hotkey-driven.

The rule this window is built around: **the UI thread never decodes.**
Every preview comes out of PreviewPrefetcher's cache, and a cache miss
shows a placeholder rather than blocking, so holding an arrow key stays
responsive even when libraw hasn't caught up.

Navigation goes through a view order rather than straight indices into
`pairs`, which is what lets the review queue reorder the shoot worst-first
without any of the actions below knowing about it.

Keys are routed from an application-wide event filter rather than from
`keyPressEvent` alone. Qt gives arrow keys to whichever widget has focus —
and moves the focus ring with them — so clicking anything in the side
panel used to take the arrow keys away from the shoot while the letter
keys still worked, which reads as half the keyboard breaking at random.
Every widget in the panel now refuses focus, and the filter is the belt to
that pair of braces.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
    QToolButton,
    QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QSplitter,
    QTextEdit, QVBoxLayout, QWidget,
)

from photocull.config import (
    FULL_DECODE_AFFECTING_FIELDS, PREVIEW_AFFECTING_FIELDS,
    SCREENING_AFFECTING_FIELDS, Settings, changed_fields, settings_path,
)
from photocull.decode.base import PREVIEW_FULL_DECODE, get_decoder
from photocull.decode.preview import RAW_FULL
from photocull.file_pairing import ImagePair, describe_folder, pair_files
from photocull.metadata.orientation import (
    apply_rotations, image_files as orientation_files, restore,
)
from photocull.metadata.xmp import read_sidecar, update_sidecar
from photocull.reject import move_rejected, plan_rejects, restore_rejected
from photocull.scoring.burst import BurstMember, group_bursts
from photocull.scoring.eyes import search_depth_label
from photocull.scoring.composite import (
    ImageScore, flag_reasons, pick_best_in_cluster, suggest_blur_threshold,
)
from photocull.ui.analysis_panel import AnalysisPanel, FrameFacts
from photocull.ui.help_dialog import HelpDialog
from photocull.ui.histogram import HistogramWidget
from photocull.ui.image_view import ImageView
from photocull.ui.metadata_panel import MetadataPanel
from photocull.ui.panel_widgets import ElidedLabel
from photocull.ui.prefetch import FullImagePrefetcher, PreviewPrefetcher, PreviewResult
from photocull.ui.screening import RawScreener, ScreenedFrame, ScreeningReport
from photocull.ui.settings_dialog import SettingsDialog
from photocull.ui.status_bar import CullStatusBar
from photocull.ui.theme import PANEL, TEXT_DIM, tip

# Widgets that legitimately want the keyboard. Anything else on this window
# is a viewer, and a viewer holding the arrow keys is the bug this list
# exists to prevent.
TEXT_ENTRY_WIDGETS = (QLineEdit, QAbstractSpinBox, QComboBox, QTextEdit, QPlainTextEdit)


@dataclass(frozen=True)
class Binding:
    """One key combination and what it does.

    `shift=None` means the modifier is not consulted, and it is not a
    shortcut for "either". Qt has already folded Shift into the key code
    for characters that need it — `+` arrives as Key_Plus with Shift held,
    `?` as Key_Question, `_` as Key_Underscore — so a binding for those
    that insisted Shift be *absent* could never match at all.
    """
    keys: tuple[Qt.Key, ...]
    action: Callable[[MainWindow], None]
    control: bool = False
    shift: bool | None = False


# The keymap, as a table.
#
# It was a chain of thirty `elif`s, which worked, but only because the
# branches happened to be in the right order: `Ctrl+Shift+Z` restores
# rejects and plain `Z` zooms, and the chain got that right by testing the
# modified one first. Nothing said so, and a branch added in the wrong
# place would have silently shadowed another. Matching an exact
# (Ctrl, Shift, key) triple cannot go wrong that way, and it also fixed the
# looser half of the old behaviour: `Ctrl+S` was tested as "Control held
# and S", so `Ctrl+Shift+S` wrote every score too.
KEY_BINDINGS: tuple[Binding, ...] = (
    # Acting on the cull. All of these touch files, so all of them are
    # deliberately awkward to hit by accident.
    Binding((Qt.Key.Key_S,), lambda w: w._write_all_scores(), control=True),
    Binding((Qt.Key.Key_X,), lambda w: w._move_rejects(), control=True, shift=True),
    Binding((Qt.Key.Key_Z,), lambda w: w._restore_rejects(), control=True, shift=True),
    Binding((Qt.Key.Key_R,), lambda w: w._commit_rotations(), control=True, shift=True),
    Binding((Qt.Key.Key_U,), lambda w: w._undo_committed_rotations(),
            control=True, shift=True),
    Binding((Qt.Key.Key_A,), lambda w: w._toggle_screening(), control=True, shift=True),

    # Fixing and tuning.
    Binding((Qt.Key.Key_T,), lambda w: w._calibrate_blur_threshold(), control=True),
    Binding((Qt.Key.Key_BracketLeft,), lambda w: w._rotate(-1), control=True),
    Binding((Qt.Key.Key_BracketRight,), lambda w: w._rotate(1), control=True),
    Binding((Qt.Key.Key_Comma,), lambda w: w._open_settings()),

    # Rating and flags. Digits are not here: they are read from the event's
    # text so that 0-9 stay one rule rather than ten entries.
    Binding((Qt.Key.Key_P,), lambda w: w._flag("pick")),
    Binding((Qt.Key.Key_X,), lambda w: w._flag("reject")),

    # Moving around.
    Binding((Qt.Key.Key_Right,), lambda w: w._advance(1)),
    Binding((Qt.Key.Key_Left,), lambda w: w._advance(-1)),
    Binding((Qt.Key.Key_Home,), lambda w: w._advance(-len(w.order))),
    Binding((Qt.Key.Key_End,), lambda w: w._advance(len(w.order))),
    Binding((Qt.Key.Key_BracketLeft,), lambda w: w._jump_burst(-1)),
    Binding((Qt.Key.Key_BracketRight,), lambda w: w._jump_burst(1)),
    Binding((Qt.Key.Key_B,), lambda w: w._jump_to_best_of_burst()),
    Binding((Qt.Key.Key_R,), lambda w: w._toggle_review_mode()),

    # Looking closely.
    Binding((Qt.Key.Key_Z,), lambda w: w._toggle_zoom()),
    Binding((Qt.Key.Key_J,), lambda w: w._toggle_overlay()),
    Binding((Qt.Key.Key_C,), lambda w: w.view.recenter()),
    Binding((Qt.Key.Key_Plus, Qt.Key.Key_Equal), lambda w: w._zoom_by(1), shift=None),
    Binding((Qt.Key.Key_Minus, Qt.Key.Key_Underscore),
            lambda w: w._zoom_by(-1), shift=None),
    Binding((Qt.Key.Key_Left,), lambda w: w.view.pan_by(-PAN_STEP_FRACTION, 0),
            shift=True),
    Binding((Qt.Key.Key_Right,), lambda w: w.view.pan_by(PAN_STEP_FRACTION, 0),
            shift=True),
    Binding((Qt.Key.Key_Up,), lambda w: w.view.pan_by(0, -PAN_STEP_FRACTION),
            shift=True),
    Binding((Qt.Key.Key_Down,), lambda w: w.view.pan_by(0, PAN_STEP_FRACTION),
            shift=True),

    # Window.
    Binding((Qt.Key.Key_O,), lambda w: w.open_folder_requested.emit(), control=True),
    Binding((Qt.Key.Key_F11,), lambda w: w._toggle_fullscreen()),
    Binding((Qt.Key.Key_F1, Qt.Key.Key_Question), lambda w: HelpDialog(w).exec(),
            shift=None),
    Binding((Qt.Key.Key_Escape,), lambda w: w._handle_escape()),
)


def _build_keymap() -> dict[tuple[bool, bool | None, Qt.Key], Binding]:
    """Index the table, refusing to let two bindings claim one combination.

    The duplicate check is the point. The table is the sort of thing a new
    key gets appended to, and a silent overwrite here is a key that stops
    working with nothing to show for it — which is exactly the failure the
    `elif` chain could have had.
    """
    keymap: dict[tuple[bool, bool | None, Qt.Key], Binding] = {}
    for binding in KEY_BINDINGS:
        for key in binding.keys:
            combination = (binding.control, binding.shift, key)
            if combination in keymap:
                raise AssertionError(f"two bindings claim {combination}")
            keymap[combination] = binding
    return keymap


KEYMAP = _build_keymap()

# Full decodes are ~700ms and ~72MB on a 24MP body. Kicking one off the instant you land
# on a frame would queue one per keypress while arrowing; waiting for the
# cursor to settle first means only frames actually being looked at get
# decoded, and zoom is usually ready by the time it's pressed.
FULL_DECODE_IDLE_MS = 350

# Split of the RAM budget between the two caches. Full-res arrays are
# roughly 5x the size of a preview, so they get the larger share while
# previews keep enough for a comfortable prefetch window either side.
PREVIEW_CACHE_SHARE = 0.4

PAN_STEP_FRACTION = 0.08   # of the image, per keyboard pan press

# The side panel is a fixed column you set once, not something the content
# negotiates. The floor is what the widest row label plus a usable value
# column needs; below it the panel stops being readable rather than
# gracefully degrading.
SIDE_PANEL_MIN_WIDTH = 300


class MainWindow(QMainWindow):
    # Ctrl+O. The window does not choose the folder itself: the start
    # screen owns that, so there is one place a shoot is picked rather than
    # two that have to agree.
    open_folder_requested = Signal()

    def __init__(self, folder: Path, settings: Settings):
        super().__init__()
        self.setWindowTitle(f"photocull — {folder.name}")

        self.folder = folder
        self.settings = settings
        self.decoder = get_decoder(prefer_gpu=settings.prefer_gpu_decode)
        self.decoder.set_options(settings.full_decode_options())
        self.pairs: list[ImagePair] = pair_files(folder)

        # Navigation state. `order` is which frames are in play and in what
        # sequence; `position` is where the cursor sits inside it.
        self.order: list[int] = list(range(len(self.pairs)))
        self.position = 0
        self.review_mode = False

        # Everything learned from decoded frames, keyed by pair index.
        self._scores: dict[int, ImageScore] = {}
        self._captured_at: dict[int, object] = {}
        self._hashes: dict[int, object] = {}
        self._bursts: list[list[int]] = []
        self._burst_of: dict[int, int] = {}
        self._burst_best: dict[int, int] = {}
        # Manual rotation overrides, by pair index, for frames whose camera
        # tagged them wrongly. Read from the sidecar on first sight so a
        # correction survives a restart.
        self._rotations: dict[int, int] = {}
        # What the RAW screening pass found, keyed by path rather than by
        # index. Everything else here is keyed by position in `pairs`, and a
        # reject move renumbers all of them — a pass that can take minutes
        # must not be thrown away by a rescan.
        self._screened: dict[str, ScreenedFrame] = {}
        self._index_by_key: dict[str, int] = {}
        self._settings_dialog: SettingsDialog | None = None
        # Softness threshold derived from the shoot, used while the
        # configured one is 0 ("auto").
        self._auto_blur_threshold = 0.0

        self.view = ImageView()
        self.view.set_clipping_config(settings.clipping_config())
        self.view.set_face_boxes_visible(settings.show_face_boxes)
        self.view.zoom_changed.connect(self._on_zoom_changed)
        self.histogram = HistogramWidget()
        self.analysis = AnalysisPanel()
        self.analysis.set_noise_reduction(settings.raw_noise_reduction)
        self.analysis.noise_reduction_changed.connect(self._on_noise_reduction_changed)
        self.metadata_panel = MetadataPanel()

        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(0)
        side_layout.addWidget(self._shoot_bar())
        side_layout.addWidget(self._heading(
            "EXPOSURE",
            "The tone distribution of the frame on screen, measured on the "
            "same pixels you are looking at. The clipping figures under it "
            "come from the same measurement as the J overlay, so the number "
            "and the overlay can never disagree.",
        ))
        side_layout.addWidget(self.histogram)
        side_layout.addWidget(self._heading(
            "WHAT PHOTOCULL MEASURED",
            "Everything the app worked out about this frame, and every "
            "judgement it made from it. Hover any row for what the number "
            "means.",
        ))
        side_layout.addWidget(self.analysis)
        side_layout.addWidget(self._heading(
            "FROM THE CAMERA",
            "What the file itself records, read from the file whose pixels "
            "are on screen — so on a RAW+JPEG pair these tags follow the "
            "preview source rather than always describing the RAW. The "
            "heading above the rows names that file. The headline rows are "
            "the ones worth checking mid-cull; the full tag list is behind "
            "the toggle, with a filter, and every row explains itself on "
            "hover.",
        ))
        side_layout.addWidget(self.metadata_panel, 1)
        side.setStyleSheet(f"background: {PANEL};")
        side.setMinimumWidth(SIDE_PANEL_MIN_WIDTH)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.view)
        self.splitter.addWidget(side)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        # Neither half may be dragged out of existence, and the panel keeps
        # the width you last gave it rather than one derived from whatever
        # the current frame happens to say.
        self.splitter.setChildrenCollapsible(False)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self._panel_width_applied = False

        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.splitter)
        self.setCentralWidget(container)

        self.status = CullStatusBar()
        self.setStatusBar(self.status)

        budget = settings.effective_cache_bytes()
        preview_budget = max(1, int(budget * PREVIEW_CACHE_SHARE))
        self.prefetcher = PreviewPrefetcher(
            self.pairs, self.decoder, settings, preview_budget, parent=self
        )
        self.prefetcher.ready.connect(self._on_preview_ready)
        self.full_prefetcher = FullImagePrefetcher(
            self.pairs, self.decoder, settings, budget - preview_budget, parent=self
        )
        self.full_prefetcher.ready.connect(self._on_full_ready)
        # Shares the prefetcher's face detector so the model is loaded once,
        # not twice; the detector keeps a landmarker per thread, so two
        # pools using it at once is safe.
        self.screener = RawScreener(
            self.decoder, settings, self.prefetcher.eyes, parent=self
        )
        self.screener.scored.connect(self._on_screened)
        self.screener.progress.connect(self._on_screening_progress)
        self.screener.completed.connect(self._on_screening_done)

        self._full_timer = QTimer(self)
        self._full_timer.setSingleShot(True)
        self._full_timer.setInterval(FULL_DECODE_IDLE_MS)
        self._full_timer.timeout.connect(self._request_full_for_current)

        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)

        self._rebuild_key_index()
        self.view.setFocus()
        self._show_current()

    def _shoot_bar(self) -> QWidget:
        """Which shoot is open, and the way out of it.

        The app can be left in one folder and reopened in another, which
        makes "which folder am I in" a question the window has to answer —
        with two shoots off the same card, the frames alone will not tell
        you. Ctrl+O did this from the first version and nothing on screen
        said so; a keystroke nobody knows about is not a feature.

        Both children are NoFocus. A focusable widget here would take the
        arrow keys away from the shoot the moment it was clicked, which is
        what `test_only_the_picture_and_the_tag_filter_can_hold_the_keyboard`
        exists to prevent.
        """
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 7, 6, 5)
        layout.setSpacing(6)

        self.shoot_name = ElidedLabel(self.folder.name or str(self.folder))
        self.shoot_name.setProperty("role", "heading")
        self.shoot_name.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.shoot_name.setToolTip(tip(
            f"The folder you are culling: {self.folder}\n\n"
            "Elided rather than wrapped, because a long path that widened "
            "this panel would move the photograph sideways under the cursor."
        ))
        layout.addWidget(self.shoot_name, 1)

        self.open_shoot = QToolButton()
        self.open_shoot.setText("Open…")
        self.open_shoot.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.open_shoot.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_shoot.setToolTip(tip(
            "Leave this shoot and pick another, without closing the app "
            "(Ctrl+O).\n\n"
            "Nothing is lost: every rating, pick and reject is written to "
            "its XMP sidecar as you make it, so there is no unsaved state "
            "to abandon. The chooser opens over this window, and cancelling "
            "it leaves you exactly where you were."
        ))
        self.open_shoot.clicked.connect(self.open_folder_requested.emit)
        layout.addWidget(self.open_shoot, 0)

        # Same rule the section headings carry, so the bar reads as part of
        # the panel rather than as something floating above it.
        block = QWidget()
        stack = QVBoxLayout(block)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        stack.addWidget(bar)
        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)
        stack.addWidget(rule)
        return block

    @staticmethod
    def _heading(text: str, tooltip: str) -> QWidget:
        """A section label with a rule under it, so the panel reads as
        three answers to three questions rather than one wall of rows."""
        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(10, 6, 10, 2)
        layout.setSpacing(3)

        label = QLabel(text)
        label.setProperty("role", "heading")
        label.setToolTip(tip(tooltip))
        label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(label)

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        return block

    # ---- where we are --------------------------------------------------

    @property
    def index(self) -> int:
        """Index into `pairs` of the frame on screen, or -1 if there is none."""
        if not self.order or not (0 <= self.position < len(self.order)):
            return -1
        return self.order[self.position]

    def _current_pair(self) -> ImagePair | None:
        index = self.index
        return self.pairs[index] if index >= 0 else None

    # ---- what has been measured, and by which pass ---------------------

    def _rebuild_key_index(self) -> None:
        """Path -> index, so a screening result can find its frame again."""
        self._index_by_key = {
            RawScreener.key_for(pair): index
            for index, pair in enumerate(self.pairs)
        }

    def _screened_for(self, index: int) -> ScreenedFrame | None:
        if not (0 <= index < len(self.pairs)):
            return None
        return self._screened.get(RawScreener.key_for(self.pairs[index]))

    def _score_for(self, index: int) -> ImageScore | None:
        """This frame's score, from the deeper pass where one has run.

        The screening pass wins over browsing because it measured the same
        things on the real sensor data rather than on the camera's
        rendering of it. Both are taken at the same size, by the same code,
        so one can stand in for the other — see ui/screening.py for why
        that is not a coincidence.
        """
        screened = self._screened_for(index)
        if screened is not None and screened.score is not None:
            return screened.score
        return self._scores.get(index)

    def _all_scores(self) -> dict[int, ImageScore]:
        """Every frame's score, screening results overriding browsing ones.

        Rebuilt per call rather than kept as a third dictionary: two
        dictionaries that have to agree about which frames are measured is
        exactly the bookkeeping that left the panel reading "measuring…"
        forever after a rescan.
        """
        if not self._screened:
            return self._scores
        merged = dict(self._scores)
        for key, screened in self._screened.items():
            index = self._index_by_key.get(key)
            if index is not None and screened.score is not None:
                merged[index] = screened.score
        return merged

    # ---- frame display -------------------------------------------------

    def _show_current(self) -> None:
        pair = self._current_pair()
        if pair is None:
            self.view.set_message(
                "no frames in the review queue" if self.review_mode
                else describe_folder(self.folder) + "   ·   Ctrl+O for another"
            )
            self.histogram.clear()
            self.analysis.clear()
            self._update_status()
            return

        self.view.set_rotation(self._rotation_for(self.index))
        result = self.prefetcher.request(self.index)
        if result is None:
            # Miss: say so and let the ready signal fill it in. Crucially
            # this returns immediately, so the next keypress is handled.
            self.view.set_message(f"decoding {pair.basename}…")
        else:
            self._render(result)

        self._prefetch_neighbours()
        self.full_prefetcher.cancel_pending()
        if self.view.zoomed:
            self._request_full_for_current()
        else:
            self._full_timer.start()
        self._update_status()

    def _prefetch_neighbours(self) -> None:
        """Warm the frames either side of the cursor *in view order*.

        In the review queue the next frame is not index+1, so warming
        by pair index would prefetch the wrong ones entirely.
        """
        radius = self.settings.prefetch_radius
        for offset in range(1, radius + 1):
            for slot in (self.position + offset, self.position - offset):
                if 0 <= slot < len(self.order):
                    self.prefetcher.request(self.order[slot])

    def _render(self, result: PreviewResult) -> None:
        pair = self._current_pair()
        if result.error is not None:
            self.view.set_message(result.error)
            self.histogram.clear()
            self.analysis.clear()
            if pair is not None:
                self.metadata_panel.set_metadata(pair.basename, {})
            return

        self.view.set_rotation(self._rotation_for(self.index))
        self.view.set_frame(result.rgb, result.overlay_rgb, result.full_size)
        self.view.set_faces(self._face_outlines(result))
        cached_full = self.full_prefetcher.get_cached(self.index)
        if cached_full is not None:
            self.view.set_full_image(cached_full)
        self.histogram.set_data(result.histogram, result.highlight_frac, result.shadow_frac)
        if pair is not None:
            # Named by the file the tags came from, not by the frame. The
            # panel now reads whichever half is on screen, so "IMG_0031"
            # over a JPEG's tags next to a Showing row saying RAW was the
            # ambiguity worth removing.
            described = result.source.path.name if result.source else pair.basename
            self.metadata_panel.set_metadata(described, result.metadata)
        self._update_badge()
        self._update_analysis(result)

    # ---- what the app concluded about this frame -----------------------

    def _review_thresholds(self) -> tuple[float, float, float, float]:
        """The thresholds in force, with the softness one resolved.

        A configured 0 means "work it out from this shoot", which is the
        default. It has to be: sharpness has no absolute scale — it moves
        with the lens, the subject and how far the preview was downscaled —
        and a fixed 100 flagged 34 of 41 frames on the first real folder
        this was run against.
        """
        return (
            self.settings.review_queue_blur_threshold or self._auto_blur_threshold,
            self.settings.review_queue_highlight_threshold,
            self.settings.review_queue_shadow_threshold,
            self.settings.review_queue_eye_open_threshold,
        )

    def _refresh_auto_threshold(self) -> None:
        if self.settings.review_queue_blur_threshold:
            return      # the user has pinned a number; leave it alone
        self._auto_blur_threshold = (
            suggest_blur_threshold(list(self._all_scores().values())) or 0.0
        )

    def _on_screen(self, result: PreviewResult) -> tuple[Path | None, str]:
        """The file whose pixels are being painted, and what it is doing.

        Zoom changes the answer, and every status in the window has to
        follow it. Below the resolution the preview holds you are looking
        at whatever `load_preview` chose; past it the view paints the full
        decode, which is the RAW whenever the frame has one. A Showing row
        that kept naming the camera's JPEG at 100% would be naming a file
        that left the screen when you zoomed.

        The second value is "", "1:1" or "waiting" — the decode is not
        instant, and while it is in flight the preview is still what is on
        screen, magnified. Saying so is the difference between a soft view
        that is arriving and one that is broken.
        """
        pair = self._current_pair()
        shown = result.source.path if result.source is not None else None
        if pair is None or not self.view.wants_full_decode():
            return shown, ""
        if self.view.showing_full_decode():
            return (pair.raw_path or pair.jpeg_path), "1:1"
        return shown, "waiting"

    def _source_labels(self, result: PreviewResult) -> tuple[str, str, bool]:
        """(what is on screen, what is on disk, whether it is a fallback)."""
        pair = self._current_pair()
        on_disk = " + ".join(
            path.suffix.lstrip(".").upper()
            for path in (pair.raw_path, pair.jpeg_path) if path is not None
        ) if pair is not None else ""
        if result.source is None:
            return "—", on_disk, False

        label = result.source.label
        shown, state = self._on_screen(result)
        has_raw = pair is not None and pair.raw_path is not None
        if state == "1:1":
            label = "RAW, developed 1:1" if has_raw else "JPEG, full size"
        elif state == "waiting":
            # "developing the RAW" only when the RAW is not already what you
            # are looking at. From the RAW's own embedded preview the file
            # does not change, only the resolution does.
            if not has_raw:
                label += " — loading full size…"
            elif shown is not None and shown == pair.raw_path:
                label += " — developing 1:1…"
            else:
                label += " — developing the RAW…"
        return label, on_disk, result.source.fell_back

    def _refresh_showing(self) -> None:
        """Re-state what is on screen, without re-stating anything else.

        Zoom moves this row and no other, and it moves on every wheel
        notch, so it gets its own path rather than a full panel rebuild.
        """
        index = self.index
        result = self.prefetcher.get_cached(index) if index >= 0 else None
        if result is None or result.error is not None:
            return
        self.analysis.set_showing(*self._source_labels(result))
        # Cheap — string formatting and dictionary lookups, no image maths —
        # and it has to run here because zoom and J both change which pixels
        # the numbers and the paint describe.
        self._update_analysis(result)

    def _measurement_basis(self, index: int, result: PreviewResult) -> str:
        """Which pixels the panel's numbers were taken on."""
        screened = self._screened_for(index)
        if screened is not None and screened.score is not None and screened.developed:
            return "raw"
        if result.source is not None and result.source.kind == RAW_FULL:
            return "raw"
        return "camera"

    def _overlay_basis(self, result: PreviewResult) -> str:
        """Which pixels the J overlay is painting from.

        At 1:1 it is measured on the crop of the developed RAW; below that
        it is the buffer the worker painted onto whatever is being browsed.
        """
        if self.view.showing_full_decode():
            return "raw"
        if result.source is not None and result.source.kind == RAW_FULL:
            return "raw"
        return "camera"

    def _update_analysis(self, result: PreviewResult) -> None:
        index = self.index
        screened = self._screened_for(index)
        score = self._score_for(index)
        label, on_disk, fell_back = self._source_labels(result)

        burst = self._current_burst()
        burst_number = self._burst_of.get(index)
        best = self._burst_best.get(burst_number) if burst_number is not None else None

        self.analysis.set_facts(FrameFacts(
            source_label=label,
            source_detail=on_disk,
            fell_back=fell_back,
            score=score,
            reasons=flag_reasons(score, *self._review_thresholds()) if score else [],
            scored=score is not None,
            burst_position=(burst.index(index) + 1) if index in burst else 0,
            burst_size=len(burst),
            burst_is_best=best == index,
            burst_best_known=best is not None,
            burst_window_seconds=self.settings.burst_time_window_seconds,
            burst_hash_distance=self.settings.burst_hash_distance,
            eye_detection_on=self.settings.detect_eyes,
            eye_open=score.eye_open_score if score else None,
            face_count=result.face.face_count if result.face else 0,
            face_found_at_turns=result.face.found_at_turns if result.face else 0,
            eye_open_all=result.face.eye_open_all if result.face else (),
            eye_check_all_faces=self.settings.eye_check_all_faces,
            eye_search_label=search_depth_label(self.settings.eye_search_depth),
            eye_open_threshold=self.settings.review_queue_eye_open_threshold,
            screened_on_raw=bool(
                screened is not None and screened.score is not None
                and screened.developed
            ),
            overlay_on=self.view.show_overlay,
            overlay_basis=self._overlay_basis(result),
            score_basis=self._measurement_basis(index, result),
        ))

    # ---- rotation ------------------------------------------------------

    def _rotation_for(self, index: int) -> int:
        """The manual rotation override for a frame, from memory or sidecar."""
        if index < 0:
            return 0
        if index not in self._rotations:
            self._rotations[index] = read_sidecar(self.pairs[index].display_path).rotation
        return self._rotations[index]

    def _rotate(self, quarter_turns: int) -> None:
        """Turn the frame on screen, and remember it.

        Display only — no pixels are rewritten. It is recorded in the
        sidecar next to the rating so a frame the camera tagged wrongly
        stays fixed across restarts, and reversible by rotating back.
        """
        pair = self._current_pair()
        if pair is None:
            return
        rotation = (self._rotation_for(self.index) + quarter_turns) % 4
        self._rotations[self.index] = rotation
        self.view.set_rotation(rotation)
        self._write_sidecar(pair, rotation=rotation)
        self.statusBar().showMessage(
            f"rotated {rotation * 90}° — saved to the sidecar, no pixels changed"
            if rotation else "rotation cleared", 2500
        )
        self._update_status()

    def _face_outlines(
        self, result: PreviewResult
    ) -> tuple[tuple[tuple[int, int, int, int], str, bool], ...]:
        """Each detected face as (box, label, flagged), for the view to draw.

        The flag is worked out here rather than in the view, because it is
        the same comparison the review queue makes and it must not be able
        to disagree with it — a face outlined amber and a queue that did not
        flag the frame would be two answers to one question.
        """
        face = result.face
        if face is None or not face.face_boxes:
            return ()
        threshold = self.settings.review_queue_eye_open_threshold
        return tuple(
            (box, f"{score:.2f}", score < threshold)
            for box, score in zip(face.face_boxes, face.eye_open_all)
        )

    def _on_preview_ready(self, index: int, result: PreviewResult) -> None:
        if result.score is not None:
            self._scores[index] = result.score
        if result.captured_at is not None:
            self._captured_at[index] = result.captured_at
        if result.phash is not None:
            self._hashes[index] = result.phash
        self._refresh_auto_threshold()
        self._regroup_bursts()

        if self.review_mode:
            # Scores keep arriving after the queue opens, so the order is
            # refreshed as they do. The cursor is pinned to the frame being
            # looked at, so the list reshuffles around it rather than under
            # it.
            self._rebuild_order(keep_pair=self.index)

        # Prefetched neighbours land here too; only the frame actually on
        # screen should repaint, and only if the user hasn't moved on.
        if index == self.index:
            self._render(result)
        self._update_status()

    def _on_full_ready(self, index: int, rgb) -> None:
        if index == self.index:
            self.view.set_full_image(rgb)
            self._refresh_showing()
            self._update_status()

    def _request_full_for_current(self) -> None:
        index = self.index
        if index < 0:
            return
        ready = self.full_prefetcher.request(index)
        if ready is not None:
            self.view.set_full_image(ready)
        if self.view.zoomed:
            self.full_prefetcher.prefetch_around(index)

    # ---- bursts --------------------------------------------------------

    def _regroup_bursts(self) -> None:
        """Recompute burst groups from whatever timestamps have arrived.

        Cheap enough to redo on every result (a sort over a few thousand
        entries) and it means groups appear as the shoot warms rather than
        only after a separate scanning pass.
        """
        if not self._captured_at:
            return
        scores = self._all_scores()
        members = [
            BurstMember(str(index), captured_at, self._hashes.get(index))
            for index, captured_at in self._captured_at.items()
        ]
        clusters = group_bursts(
            members,
            time_window=timedelta(seconds=self.settings.burst_time_window_seconds),
            hash_distance_threshold=self.settings.burst_hash_distance,
        )

        self._bursts = [[int(m.file_id) for m in cluster] for cluster in clusters]
        self._burst_of = {
            index: burst_number
            for burst_number, indices in enumerate(self._bursts)
            for index in indices
        }
        self._burst_best = {}
        for burst_number, indices in enumerate(self._bursts):
            # A recommendation from half a burst is worse than none — it
            # would name a frame as best without having seen its rivals.
            if len(indices) < 2 or not all(i in scores for i in indices):
                continue
            # Relabelled with the frame's position so the winning file_id
            # maps straight back to a frame.
            scored = [replace(scores[i], file_id=str(i)) for i in indices]
            self._burst_best[burst_number] = int(pick_best_in_cluster(scored))

    def _current_burst(self) -> list[int]:
        burst_number = self._burst_of.get(self.index)
        if burst_number is None:
            return []
        return self._bursts[burst_number]

    def _update_badge(self) -> None:
        burst = self._current_burst()
        if len(burst) < 2:
            self.view.set_badge("")
            return
        burst_number = self._burst_of[self.index]
        best = self._burst_best.get(burst_number)
        place = burst.index(self.index) + 1
        if best == self.index:
            self.view.set_badge(f"★ best of burst  ({place}/{len(burst)})")
        else:
            self.view.set_badge(f"burst {place}/{len(burst)}")

    def _jump_burst(self, delta: int) -> None:
        """Move to the first frame of the previous/next burst group."""
        burst_number = self._burst_of.get(self.index)
        if burst_number is None or not self._bursts:
            self._advance(delta)
            return
        target = max(0, min(len(self._bursts) - 1, burst_number + delta))
        if target == burst_number:
            return
        self._go_to_pair(self._bursts[target][0])

    def _jump_to_best_of_burst(self) -> None:
        burst_number = self._burst_of.get(self.index)
        best = self._burst_best.get(burst_number) if burst_number is not None else None
        if best is None:
            self.statusBar().showMessage(
                "no recommendation yet — the rest of this burst is still decoding", 2500
            )
            return
        self._go_to_pair(best)

    # ---- review queue --------------------------------------------------

    def _toggle_review_mode(self) -> None:
        self.review_mode = not self.review_mode
        if self.review_mode:
            # The queue is only meaningful once the whole shoot is measured.
            self.prefetcher.request_all()
        self._rebuild_order(keep_pair=self.index)
        self._show_current()

    def _review_indices(self) -> list[int]:
        thresholds = self._review_thresholds()
        scores = self._all_scores()
        flagged = [
            index for index, score in scores.items()
            if flag_reasons(score, *thresholds)
        ]
        return sorted(flagged, key=lambda i: scores[i].composite())

    def _review_summary(self) -> str:
        """What the queue is holding, counted by fault.

        A bare count is what made the queue unreadable — "34 flagged" gives
        you no way to tell an over-eager threshold from a bad shoot.
        """
        thresholds = self._review_thresholds()
        counts: dict[str, int] = {}
        for score in self._all_scores().values():
            for reason in flag_reasons(score, *thresholds):
                counts[reason.summary] = counts.get(reason.summary, 0) + 1
        if not counts:
            return "nothing flagged"
        return ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))

    def _calibrate_blur_threshold(self) -> None:
        """Set the softness threshold from this shoot's own sharpness.

        A fixed number cannot work across lenses and subjects, and a
        threshold that flags everything is worse than no queue at all.
        """
        scores = self._all_scores()
        suggestion = suggest_blur_threshold(list(scores.values()))
        if suggestion is None:
            self.statusBar().showMessage("nothing scored yet to calibrate against", 3000)
            return
        # Pins it as a number, so it stops moving as the rest of the shoot
        # is scored. That is the difference between Ctrl+T and the default.
        self._apply_settings(
            replace(self.settings, review_queue_blur_threshold=suggestion), save=False
        )
        flagged = len(self._review_indices())
        self.statusBar().showMessage(
            f"softness threshold set to {suggestion:,.0f} from {len(scores)} "
            f"scored frames — {flagged} now flagged ({self._review_summary()})", 8000
        )

    def _rebuild_order(self, keep_pair: int = -1) -> None:
        self.order = self._review_indices() if self.review_mode else list(range(len(self.pairs)))
        if keep_pair in self.order:
            self.position = self.order.index(keep_pair)
        else:
            self.position = min(self.position, max(0, len(self.order) - 1))

    # ---- screening the RAWs --------------------------------------------

    def _screened_count(self) -> int:
        """Screened frames that are still in this folder.

        Results outlive a rescan, so after moving rejects `_screened` holds
        entries for frames that have gone to `_rejected/`. Counting those
        would report more frames screened than the folder contains.
        """
        return sum(1 for key in self._screened if key in self._index_by_key)

    def browsing_matches_screening(self) -> bool:
        """Whether the picture and a RAW verdict are the same pixels."""
        return self.settings.raw_preview_source == PREVIEW_FULL_DECODE

    def browse_from_the_raw(self) -> None:
        """Switch browsing to the developed RAW, from the screening page.

        The one action that makes a screened queue self-consistent, offered
        where the inconsistency is noticed rather than two pages away.
        """
        self._apply_settings(
            replace(self.settings, raw_preview_source=PREVIEW_FULL_DECODE),
            save=False,
        )
        if self._settings_dialog is not None:
            self._settings_dialog.load_from(self.settings)
        self.statusBar().showMessage(
            "browsing the developed RAW — frames the screening pass already "
            "did are instant; the rest take about 0.7s each", 8000,
        )

    def _screening_summary(self) -> str:
        """One line for the settings panel, about this folder."""
        if self.screener.running:
            return (
                f"{self.screener.measured} of {self.screener.queued} frames "
                "screened. Keep culling if you like — this runs in the "
                "background."
            )
        screened = self._screened_count()
        if not screened:
            return "Nothing in this folder has been screened against its RAW yet."
        return (
            f"{screened} of {len(self.pairs)} frame(s) here have been screened "
            "against the RAW. Running it again picks up only what is left."
        )

    def _toggle_screening(self) -> None:
        """Ctrl+Shift+A: start the pass, or stop the one that is running.

        One key for both because there is only ever one pass, and a second
        key to stop something you started with the first is a key nobody
        remembers at the moment they want it.
        """
        if self.screener.running:
            self.screener.stop()
            self.statusBar().showMessage(
                "stopping after the frames already decoding finish — "
                "everything measured so far is kept", 5000,
            )
            self._update_status()
            return
        self._start_screening()

    def _start_screening(self) -> None:
        """Measure every unscreened frame against its developed RAW."""
        self._adopt_raw_measurements()
        todo = [
            pair for pair in self.pairs
            if RawScreener.key_for(pair) not in self._screened
        ]
        self.screener.start(todo)
        if todo:
            self.statusBar().showMessage(
                f"screening {len(todo)} frame(s) against the RAW — this runs "
                "in the background and writes nothing; Ctrl+Shift+A again to "
                "stop", 8000,
            )
        self._update_status()

    def _adopt_raw_measurements(self) -> None:
        """Take what browsing has already measured from the RAW.

        With the preview source set to develop the RAW, browsing has been
        doing this pass one frame at a time all along. Re-decoding those is
        minutes of work to arrive at numbers already in hand.
        """
        for index, pair in enumerate(self.pairs):
            key = RawScreener.key_for(pair)
            if key in self._screened:
                continue
            result = self.prefetcher.get_cached(index)
            if result is None or result.score is None or result.source is None:
                continue
            if result.source.kind != RAW_FULL:
                continue
            self._screened[key] = ScreenedFrame(
                key=key, score=result.score, captured_at=result.captured_at,
                phash=result.phash, face=result.face, developed=True,
            )

    def _on_screened(self, screened: ScreenedFrame, pair, result) -> None:
        self._screened[screened.key] = screened
        # The pixels cost 700ms to make and are exactly what "Develop the
        # RAW" browsing wants. The cache is keyed by source, so leaving
        # them there cannot change what the current mode shows — it only
        # means switching to that mode afterwards is already done.
        if pair is not None and result is not None and result.error is None:
            self.prefetcher.adopt(pair, PREVIEW_FULL_DECODE, result)
        index = self._index_by_key.get(screened.key)
        if index is not None:
            # The pass reads each frame's metadata too, so a shoot screened
            # end to end also arrives fully burst-grouped.
            if screened.captured_at is not None:
                self._captured_at[index] = screened.captured_at
            if screened.phash is not None:
                self._hashes[index] = screened.phash
        self._refresh_auto_threshold()
        self._regroup_bursts()
        if self.review_mode:
            # Results keep arriving while the queue is open, so it refills
            # around the frame being looked at rather than under it.
            self._rebuild_order(keep_pair=self.index)
        if index is not None and index == self.index:
            cached = self.prefetcher.get_cached(index)
            if cached is not None:
                # The panel, not the picture: the pass changes what is known
                # about the frame, not which pixels are on screen.
                self._update_analysis(cached)
                self._update_badge()

    def _on_screening_progress(self, done: int, total: int) -> None:
        self._update_status()
        if self._settings_dialog is not None:
            self._settings_dialog.set_screening_state(
                True, done, total,
                f"{done} of {total} frames screened. Keep culling if you "
                "like — this runs in the background.",
                browsing_matches=self.browsing_matches_screening(),
            )

    def _on_screening_done(self, report: ScreeningReport) -> None:
        self._refresh_auto_threshold()
        self._regroup_bursts()
        if self.review_mode:
            self._rebuild_order(keep_pair=self.index)
        message = report.summary()
        if report.total:
            message += (
                f" — {len(self._review_indices())} flagged "
                f"({self._review_summary()}); press R for the queue"
            )
        if self._screened and self.settings.raw_preview_source != PREVIEW_FULL_DECODE:
            # The queue now quotes the RAW while browsing still shows the
            # camera's rendering of it, so the picture and the verdict
            # describe different pixels. Switching is instant for whatever
            # of the pass is still cached.
            message += (
                " · these verdicts are from the RAW while you are browsing "
                "the camera's preview — settings ▸ Image ▸ Preview source "
                "to see what was measured"
            )
        self.statusBar().showMessage(message, 20000)
        self._update_status()
        if self._settings_dialog is not None:
            self._settings_dialog.set_screening_state(
                False, report.done, report.total, message,
                browsing_matches=self.browsing_matches_screening(),
            )

    # ---- actions -------------------------------------------------------

    def _sidecar_targets(self, pair: ImagePair) -> list[Path]:
        """Rating a pair rates both halves of it.

        A RAW+JPEG pair is one editable unit, so writing the sidecar next
        to only the JPEG would leave darktable seeing an unrated NEF.
        """
        return [p for p in (pair.raw_path, pair.jpeg_path) if p is not None]

    def _write_sidecar(self, pair: ImagePair, **changes) -> None:
        """Persist a user action, carrying the composite score with it.

        The score rides along on writes the user already asked for rather
        than being written on browse, so merely looking through a shoot
        doesn't litter it with sidecars for frames nobody touched.
        """
        score = self._score_for(self.index)
        if score is not None:
            changes.setdefault("score", round(score.composite(), 4))
        for path in self._sidecar_targets(pair):
            update_sidecar(path, **changes)

    def _rate(self, stars: int) -> None:
        pair = self._current_pair()
        if pair is None:
            return
        self._write_sidecar(pair, rating=stars)
        self._update_status()

    def _flag(self, pick: str) -> None:
        pair = self._current_pair()
        if pair is None:
            return
        current = read_sidecar(pair.display_path).pick
        # Pressing the same flag again clears it — otherwise a mis-keyed
        # reject can only be undone by remembering "unflagged" exists.
        self._write_sidecar(pair, pick="unflagged" if current == pick else pick)
        self._update_status()

    def _write_all_scores(self) -> None:
        """Flush every measured score to its sidecar, on request.

        Explicit because it creates a sidecar for every frame decoded so
        far, which is a change to the user's folder they should be the one
        to ask for.
        """
        scores = self._all_scores()
        if not scores:
            self.statusBar().showMessage("nothing scored yet", 2500)
            return
        written = 0
        for index, score in scores.items():
            for path in self._sidecar_targets(self.pairs[index]):
                update_sidecar(path, score=round(score.composite(), 4))
                written += 1
        self.statusBar().showMessage(
            f"wrote composite scores to {written} sidecar(s)", 4000
        )

    def _move_rejects(self) -> None:
        moves = plan_rejects(self.pairs)
        if not moves:
            QMessageBox.information(self, "Move rejects", "No frames are flagged reject.")
            return

        names = ", ".join(m.basename for m in moves[:8])
        if len(moves) > 8:
            names += f", … (+{len(moves) - 8} more)"
        file_count = sum(len(m.sources) for m in moves)
        answer = QMessageBox.question(
            self,
            "Move rejects",
            f"Move {len(moves)} rejected frame(s) — {file_count} files including "
            f"sidecars — into {self.settings.rejected_subfolder}/ ?\n\n{names}\n\n"
            "Nothing is deleted. Ctrl+Shift+Z moves them back.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        report = move_rejected(moves, self.folder, self.settings.rejected_subfolder)
        self._reload_folder()
        self.statusBar().showMessage(report.summary(), 6000)
        if report.skipped:
            QMessageBox.warning(
                self, "Some files were not moved",
                "\n".join(f"{path.name}: {why}" for path, why in report.skipped[:20]),
            )

    def _pending_rotations(self) -> list[tuple[ImagePair, int]]:
        """Frames the user has turned by hand, from the sidecars.

        Read from disk rather than from `self._rotations`, which only holds
        the frames visited this session — the whole point of storing the
        correction is that it survives a restart, so committing it has to
        see the ones stored before the app was last closed too.
        """
        pending: list[tuple[ImagePair, int]] = []
        for index, pair in enumerate(self.pairs):
            turns = self._rotations.get(index)
            if turns is None:
                turns = read_sidecar(pair.display_path).rotation
            if turns % 4:
                pending.append((pair, turns % 4))
        return pending

    def _commit_rotations(self) -> None:
        """Write manual rotations into the files' EXIF, after confirmation.

        The second operation in the app that touches an original, and it
        asks first for the same reason `_move_rejects` does.
        """
        pending = self._pending_rotations()
        if not pending:
            QMessageBox.information(
                self, "Write rotation to files",
                "No frames have been rotated by hand.\n\n"
                "Ctrl+[ and Ctrl+] turn the frame on screen; this writes "
                "those corrections into the files themselves.",
            )
            return

        names = ", ".join(pair.basename for pair, _ in pending[:8])
        if len(pending) > 8:
            names += f", … (+{len(pending) - 8} more)"
        file_count = sum(len(orientation_files(pair)) for pair, _ in pending)
        answer = QMessageBox.question(
            self,
            "Write rotation to files",
            f"Write the EXIF Orientation tag into {len(pending)} frame(s) — "
            f"{file_count} files, RAW and JPEG both — so every other program "
            f"shows them the right way up?\n\n{names}\n\n"
            "This modifies the originals. Only the orientation tag changes: "
            "no pixels are touched and the file's date is preserved. The "
            "previous value is kept in each sidecar, and Ctrl+Shift+U puts "
            "it back.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        report = apply_rotations(pending)
        touched = {w.basename for w in report.written}
        self._reload_folder(
            forget=[pair for pair, _ in pending if pair.basename in touched]
        )
        self.statusBar().showMessage(report.summary(), 8000)
        # Two different outcomes with two different remedies, so they get
        # two different dialogs. Reporting a skipped frame under "written
        # but not confirmed" describes the opposite of what happened to it.
        if report.unverified:
            QMessageBox.warning(
                self, "Some rotations could not be confirmed",
                "These files were written but the decoder did not read the "
                "new orientation back, so their sidecar rotation has been "
                "kept and they stay upright here regardless:\n\n"
                + "\n".join(w.describe() for w in report.unverified[:20]),
            )
        if report.skipped:
            QMessageBox.warning(
                self, "Some rotations were not written",
                "Nothing was changed in these files, and their rotation is "
                "still held in the sidecar:\n\n"
                + "\n".join(f"{name}: {why}" for name, why in report.skipped[:20]),
            )

    def _undo_committed_rotations(self) -> None:
        report = restore(self.pairs)
        if not report.written:
            QMessageBox.information(
                self, "Undo written rotation",
                "No file in this folder has an orientation written by "
                "photocull to put back.\n\n"
                "Either none was committed with Ctrl+Shift+R, or it has "
                "already been undone — restoring clears the record it keeps, "
                "so a second Ctrl+Shift+U has nothing left to do.",
            )
            return
        touched = {w.basename for w in report.written}
        self._reload_folder(
            forget=[pair for pair in self.pairs if pair.basename in touched]
        )
        # Named, not counted. This is an operation on originals and the
        # only other sign it ran is the picture turning back, which is
        # easy to miss on a frame that was already the right way up.
        names = ", ".join(sorted(touched)[:8])
        if len(touched) > 8:
            names += f", … (+{len(touched) - 8} more)"
        self.statusBar().showMessage(
            f"restored the original orientation of {len(report.written)} "
            f"frame(s): {names}", 10000
        )

    def _restore_rejects(self) -> None:
        destination = self.folder / self.settings.rejected_subfolder
        if not destination.is_dir():
            QMessageBox.information(self, "Restore rejects", "There is no reject folder.")
            return
        answer = QMessageBox.question(
            self, "Restore rejects",
            f"Move everything in {self.settings.rejected_subfolder}/ back into the shoot?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        report = restore_rejected(self.folder, self.settings.rejected_subfolder)
        self._reload_folder()
        self.statusBar().showMessage(
            f"restored {len(report.moved)} file(s)", 6000
        )

    def _reload_folder(self, forget: list[ImagePair] | None = None) -> None:
        """Rescan after files moved or were rewritten on disk.

        A rescan invalidates the *mapping*, not the measurements: everything
        derived is keyed by position in `pairs`, and after a reject move
        every index past the gap points at a different frame. So the
        by-index dictionaries are emptied and then rebuilt from the decode
        cache against the new indices.

        Rebuilding them matters more than it looks. Simply clearing them
        left the analysis panel reading "measuring…" forever and the review
        queue empty until the app was restarted, because `request()` returns
        a warm cache entry *without* emitting `ready` — and `ready` is the
        only thing that refills them. The frames were measured; nothing was
        left holding the numbers.

        `forget` names frames whose files have actually changed, so their
        stale decode is dropped first and re-run. Committing a rotation
        preserves the file's modification time on purpose, so nothing else
        can tell that the cached preview is of the old geometry.
        """
        remembered = self._current_pair()
        if forget:
            self.prefetcher.forget(forget)
            self.full_prefetcher.forget(forget)
        self.pairs = pair_files(self.folder)
        self.prefetcher.pairs = self.pairs
        self.full_prefetcher.pairs = self.pairs
        # `_screened` is keyed by path and survives deliberately: a reject
        # move renumbers every index but changes nothing about what the
        # sensor data said, and restoring the rejects brings those frames
        # back to a screening that is still valid.
        self._rebuild_key_index()
        self._scores.clear()
        self._captured_at.clear()
        self._hashes.clear()
        # Keyed by index like the rest, and re-read from the sidecars on
        # demand. Keeping it across a rescan applied the rotation of the
        # frame that used to be at this index to the one that now is, and
        # after a commit it re-offered frames whose turn the file already
        # carries — committing twice, which turns the picture twice.
        self._rotations.clear()
        self._bursts, self._burst_of, self._burst_best = [], {}, {}
        self.review_mode = False
        self.order = list(range(len(self.pairs)))
        self.position = 0
        self._recover_measurements()
        if remembered is not None:
            for slot, pair in enumerate(self.pairs):
                if pair.basename == remembered.basename:
                    self.position = slot
                    break
        self._show_current()

    def _recover_measurements(self) -> None:
        """Re-key what is already decoded onto the rescanned frame list."""
        for index in range(len(self.pairs)):
            result = self.prefetcher.get_cached(index)
            if result is None:
                continue
            if result.score is not None:
                self._scores[index] = result.score
            if result.captured_at is not None:
                self._captured_at[index] = result.captured_at
            if result.phash is not None:
                self._hashes[index] = result.phash
        self._refresh_auto_threshold()
        self._regroup_bursts()

    def _open_settings(self) -> None:
        """Open the settings panel, which applies as you change it.

        Non-modal and live on purpose: every threshold in there is tuned by
        looking at the picture while you move it. A modal dialog that only
        takes effect on OK means changing a number and seeing nothing, which
        is indistinguishable from the setting not working.
        """
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(
                self.settings, self, calibrate=self._suggest_threshold_for_dialog
            )
            self._settings_dialog.applied.connect(
                lambda updated: self._apply_settings(updated, save=False)
            )
            self._settings_dialog.saved.connect(self._save_settings)
            self._settings_dialog.screen_requested.connect(self._start_screening)
            self._settings_dialog.screen_stop_requested.connect(
                self.screener.stop
            )
            self._settings_dialog.browse_raw_requested.connect(self.browse_from_the_raw)
        self._settings_dialog.load_from(self.settings)
        self._settings_dialog.set_screening_state(
            self.screener.running, self.screener.measured, self.screener.queued,
            self._screening_summary(),
            browsing_matches=self.browsing_matches_screening(),
        )
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _suggest_threshold_for_dialog(self) -> tuple[float | None, int]:
        scores = self._all_scores()
        return suggest_blur_threshold(list(scores.values())), len(scores)

    def _save_settings(self) -> None:
        try:
            self.settings.save(settings_path())
            self.statusBar().showMessage(f"saved to {settings_path()}", 5000)
        except OSError as e:
            self.statusBar().showMessage(f"could not save settings: {e}", 8000)

    def _apply_settings(self, updated: Settings, save: bool = False) -> None:
        """Adopt new settings and throw away whatever they invalidate.

        The invalidation is the whole point. Cached previews carry the
        measurements they were made with, so without clearing them a changed
        clipping threshold shows no effect at all until the cache happens to
        evict — which reads as the setting being broken.
        """
        changed = changed_fields(self.settings, updated)
        if not changed:
            return
        self.settings = updated

        if "prefer_gpu_decode" in changed:
            self.decoder = get_decoder(prefer_gpu=updated.prefer_gpu_decode)
            self.prefetcher.decoder = self.decoder
            self.full_prefetcher.decoder = self.decoder
            self.screener.decoder = self.decoder
        self.decoder.set_options(updated.full_decode_options())

        self.prefetcher.apply_settings(updated, bool(changed & PREVIEW_AFFECTING_FIELDS))
        self.full_prefetcher.apply_settings(
            updated, bool(changed & FULL_DECODE_AFFECTING_FIELDS)
        )
        if changed & PREVIEW_AFFECTING_FIELDS:
            # Every measurement was taken under the old settings.
            self._scores.clear()
            self._hashes.clear()
            self._captured_at.clear()
            self._auto_blur_threshold = 0.0
            self._bursts, self._burst_of, self._burst_best = [], {}, {}
        if "raw_preview_source" in changed:
            # Nothing cached became wrong — the cache is keyed by source —
            # but the by-index measurements were taken under the old one,
            # and the new one's are already sitting in the cache under a
            # different key. Re-key rather than re-measure.
            self._scores.clear()
            self._hashes.clear()
            self._captured_at.clear()
            self._auto_blur_threshold = 0.0
            self._bursts, self._burst_of, self._burst_best = [], {}, {}
            self._recover_measurements()
        if changed & FULL_DECODE_AFFECTING_FIELDS:
            self.view.set_full_image(None)
        self.screener.apply_settings(updated)
        self.screener.eyes = self.prefetcher.eyes
        if changed & SCREENING_AFFECTING_FIELDS and (
            self._screened or self.screener.running
        ):
            # Narrower than the browsing invalidation on purpose: a pass
            # can be minutes of work, and the review thresholds are applied
            # when a frame is flagged rather than when it is measured, so
            # tuning the queue after a screening keeps the screening.
            self.screener.stop()
            self._screened.clear()
            self.statusBar().showMessage(
                "that setting changes what a screening measures, so the "
                "RAW screening has been dropped — Ctrl+Shift+A to run it "
                "again", 8000,
            )

        self.view.set_clipping_config(updated.clipping_config())
        self.view.set_face_boxes_visible(updated.show_face_boxes)
        self.analysis.set_noise_reduction(updated.raw_noise_reduction)
        if self.review_mode:
            self.prefetcher.request_all()
            self._rebuild_order(keep_pair=self.index)
        self._show_current()
        if save:
            self._save_settings()

    def _on_noise_reduction_changed(self, level: str) -> None:
        """The denoise control in the side panel, next to the picture it
        changes. Re-decodes the frame you are on rather than waiting for
        you to move."""
        self._apply_settings(replace(self.settings, raw_noise_reduction=level))
        if self.view.zoomed:
            self._request_full_for_current()

    # ---- navigation ----------------------------------------------------

    def _advance(self, delta: int) -> None:
        if not self.order:
            return
        new_position = max(0, min(len(self.order) - 1, self.position + delta))
        if new_position == self.position:
            return
        self.position = new_position
        self._show_current()

    def _go_to_pair(self, pair_index: int) -> None:
        if pair_index in self.order:
            self.position = self.order.index(pair_index)
            self._show_current()

    def _toggle_zoom(self) -> None:
        self.view.set_zoomed(not self.view.zoomed)

    def _zoom_by(self, steps: float) -> None:
        self.view.zoom_by(steps)

    def _on_zoom_changed(self) -> None:
        """Any change of magnification — key, wheel or double click — needs
        the full decode the moment it goes past what the preview holds."""
        if self.view.zoomed:
            self._full_timer.stop()
            self._request_full_for_current()
        self._refresh_showing()
        self._update_status()

    def _toggle_overlay(self) -> None:
        self.view.set_overlay_enabled(not self.view.show_overlay)
        self._refresh_showing()
        self._update_status()

    # ---- status --------------------------------------------------------

    def _update_status(self) -> None:
        if not self.pairs:
            self.status.set_frame("0 frames", "", 0)
            return
        pair = self._current_pair()
        if pair is None:
            self.status.set_frame(
                "queue empty",
                f"{len(self._all_scores())}/{len(self.pairs)} scored", 0
            )
            return

        sidecar = read_sidecar(pair.display_path)
        self.status.set_frame(
            f"{self.position + 1}/{len(self.order)}", pair.basename, sidecar.rating
        )
        self.status.set_flag(sidecar.pick)

        cached = self.prefetcher.get_cached(self.index)
        on_disk = "+".join(
            path.suffix.lstrip(".").upper()
            for path in (pair.raw_path, pair.jpeg_path) if path is not None
        )
        # The extension of the file actually on screen, rather than a guess
        # from the preview mode. It used to read "RAW if the kind is the
        # embedded preview, otherwise JPG", which called a fully developed
        # RAW a JPG — the one mode where the distinction matters most.
        showing = ""
        if cached is not None:
            path, state = self._on_screen(cached)
            if path is not None:
                showing = " → " + path.suffix.lstrip(".").upper()
                if state == "1:1":
                    showing += " 1:1"
                elif state == "waiting":
                    # Name the file being decoded only when it is a different
                    # one; "NEF · NEF…" says nothing twice.
                    target = pair.raw_path or pair.jpeg_path
                    showing += ("…" if target == path
                                else f" · {target.suffix.lstrip('.').upper()}…")
        self.status.source.show_text(f"{on_disk}{showing}")

        if self.review_mode:
            soft = self._review_thresholds()[0]
            auto = "" if self.settings.review_queue_blur_threshold else " auto"
            self.status.review.show_text(
                f"REVIEW {len(self.order)} of {len(self._all_scores())} scored — "
                f"{self._review_summary()}; soft below {soft:,.0f}{auto}"
            )
        else:
            self.status.review.show_text("")

        if self.view.zoomed:
            # Below the preview's own resolution the preview is what is being
            # shown and is sharp enough; above it, say whether the real pixels
            # have arrived, because a soft 1:1 view otherwise looks like a bad
            # decode rather than one still in flight.
            level = self.view.zoom_label()
            if self.view.wants_full_decode() and not self.view.showing_full_decode():
                level += " (preview — decoding)"
            self.status.zoom.show_text(level)
        else:
            self.status.zoom.show_text("")

        if self.screener.running:
            self.status.screening.show_text(
                f"{'STOPPING' if self.screener.stopping else 'SCREENING'} "
                f"{self.screener.measured}/{self.screener.queued}"
            )
        elif self._screened_count():
            self.status.screening.show_text(
                f"RAW {self._screened_count()}/{len(self.pairs)}", TEXT_DIM
            )
        else:
            self.status.screening.show_text("")

        # Which pixels the painted clipping was measured on. At 1:1 on a
        # developed RAW it is a different answer from the camera preview's,
        # and after a RAW screening it is the answer the review queue used.
        if self.view.show_overlay and cached is not None:
            self.status.overlay.show_text(
                "CLIP RAW" if self._overlay_basis(cached) == "raw" else "CLIP camera"
            )
        elif self.view.show_overlay:
            self.status.overlay.show_text("CLIP")
        else:
            self.status.overlay.show_text("")
        self.status.rotation.show_text(
            f"ROT {self.view.rotation * 90}°" if self.view.rotation else ""
        )

        preview_mb = self.prefetcher.cache.current_bytes / (1024 * 1024)
        full_mb = self.full_prefetcher.cache.current_bytes / (1024 * 1024)
        self.status.cache.setText(f"cache {preview_mb:.0f}+{full_mb:.0f} MB")
        self.status.decoder.setText(self.decoder.name)

    # ---- Qt plumbing ---------------------------------------------------

    def set_fullscreen(self, fullscreen: bool) -> None:
        """Full screen for culling, windowed for everything else.

        Full screen is the right default — a bright chrome next to a
        photograph changes how the photograph reads, which is the one thing
        a culling window must not do — but it also takes away the title bar,
        and with it the minimise and close buttons every other application
        has. F11 hands them back.
        """
        self.settings = replace(self.settings, start_fullscreen=fullscreen)
        if fullscreen:
            self.showFullScreen()
        else:
            self.showNormal()
        self.statusBar().showMessage(
            "full screen — F11 for a window" if fullscreen
            else "windowed — F11 for full screen", 3000,
        )

    def _toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self.isFullScreen())

    def showEvent(self, event) -> None:
        """Apply the remembered panel width once the window has a width.

        `setSizes` before that scales whatever it is given to the splitter's
        provisional size, so a remembered 460 arrived as 316. Done here, and
        only once, so it restores the column without fighting a later drag.
        """
        super().showEvent(event)
        if not self._panel_width_applied:
            self._panel_width_applied = True
            self._apply_panel_width()

    def _apply_panel_width(self) -> None:
        total = self.splitter.width()
        if total <= 0:
            return
        panel = max(
            SIDE_PANEL_MIN_WIDTH,
            min(self.settings.side_panel_width, max(SIDE_PANEL_MIN_WIDTH, total - 320)),
        )
        self.splitter.setSizes([total - panel, panel])

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) == 2 and sizes[1] > 0:
            self.settings = replace(self.settings, side_panel_width=sizes[1])

    def _persist_panel_width(self) -> None:
        """Write just the panel width, on the way out.

        Deliberately not `self.settings.save()`. Settings applied live from
        the panel are not saved unless you press Save, and writing the whole
        object here would quietly persist every threshold you were only
        trying out.
        """
        path = settings_path()
        try:
            stored = Settings.load(path)
            if stored.side_panel_width == self.settings.side_panel_width:
                return
            replace(stored, side_panel_width=self.settings.side_panel_width).save(path)
        except OSError:
            pass    # read-only home; the width is not worth an error dialog

    def closeEvent(self, event) -> None:
        self._persist_panel_width()
        self._full_timer.stop()
        application = QApplication.instance()
        if application is not None:
            application.removeEventFilter(self)
        if self._settings_dialog is not None:
            self._settings_dialog.close()
        self.screener.shutdown()
        self.full_prefetcher.shutdown()
        self.prefetcher.shutdown()
        super().closeEvent(event)

    def _handle_escape(self) -> None:
        """Peel back one layer at a time, so Esc never quits by surprise
        out of a zoomed-in review queue."""
        if self.view.zoomed:
            self.view.set_zoomed(False)
            self._update_status()
        elif self.review_mode:
            self._toggle_review_mode()
        else:
            self.close()

    # ---- keys ----------------------------------------------------------

    def eventFilter(self, watched, event) -> bool:
        """Route the culling keys no matter which widget has focus.

        Qt hands arrow keys to the focused widget and uses them to move the
        focus ring, so clicking anything in the side panel took the arrow
        keys away from the shoot while letters still worked — half the
        keyboard appearing to break depending on where you last clicked.
        Panel widgets now refuse focus; this filter guarantees the rest.
        """
        if event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(watched, event)
        if not isinstance(watched, QWidget) or watched.window() is not self:
            return super().eventFilter(watched, event)

        # `watched` is where Qt is delivering the key, which is the focus
        # widget — but ask the application too, since a key can be routed to
        # a container while the caret sits in a child of it.
        focused = watched if isinstance(watched, TEXT_ENTRY_WIDGETS) else None
        focused = focused or QApplication.focusWidget()
        if isinstance(focused, TEXT_ENTRY_WIDGETS):
            # Someone is typing. Esc is the way back out to the shoot.
            if event.key() == Qt.Key.Key_Escape:
                focused.clearFocus()
                self.view.setFocus()
                return True
            return super().eventFilter(watched, event)

        if self._handle_key(event):
            return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._handle_key(event):
            super().keyPressEvent(event)

    def _handle_key(self, event: QKeyEvent) -> bool:
        """Act on one key. Returns whether it was ours."""
        key = event.key()
        modifiers = event.modifiers()
        control = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)

        # Ten ratings from one rule. Guarded on Control because a digit
        # pressed with it is somebody reaching for a shortcut this window
        # does not have, not a rating.
        text = event.text()
        if not control and text.isdigit():
            self._rate(int(text))
            return True

        binding = KEYMAP.get((control, shift, key)) or KEYMAP.get((control, None, key))
        if binding is None:
            return False
        binding.action(self)
        return True
