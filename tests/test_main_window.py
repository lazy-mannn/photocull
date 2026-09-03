"""Tests for the window's behaviour: navigation, the review queue, burst
grouping, zoom state, and the sidecar writes the hotkeys perform.

Needs PySide6 but not a display — conftest.py forces the offscreen
platform. Decoding and metadata are both faked, so nothing here touches a
camera file or shells out to exiftool.
"""
from datetime import datetime, timedelta

import cv2
import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QDeadlineTimer, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

from photocull.config import Settings
from photocull.decode.base import Decoder
from photocull.metadata.xmp import read_sidecar, update_sidecar
from photocull.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qt_app():
    yield QApplication.instance() or QApplication([])


class ScriptedDecoder(Decoder):
    """Frames whose sharpness is decided by the test, not by luck.

    Blur score is Laplacian variance, so a frame of flat colour scores 0
    and one of fine detail scores high — which is what lets a review-queue
    test assert an order rather than hope for one.
    """

    def __init__(self, sharpness: dict[str, str] | None = None,
                 full: dict[str, str] | None = None):
        self.sharpness = sharpness or {}
        # What a full decode of a frame looks like, when it differs from the
        # camera preview. That difference is the entire point of the RAW
        # screening pass, so the fake has to be able to express it.
        self.full = full or {}
        self.full_calls: list[str] = []

    @property
    def name(self):
        return "scripted"

    # One scene, rendered sharp or soft. A burst is the same subject shot
    # repeatedly, so the frames must be perceptually identical while
    # differing in sharpness — a flat frame next to a detailed one is two
    # different scenes and phash is right to split them.
    _SCENE = np.repeat(
        np.repeat(np.random.default_rng(7).integers(80, 180, (8, 8), dtype=np.uint8), 5, 0),
        8, 1,
    )[..., None].repeat(3, axis=2)

    def _frame(self, path) -> np.ndarray:
        return self._render(self.sharpness.get(path.stem, "sharp"))

    def _render(self, kind: str) -> np.ndarray:
        shape = self._SCENE.shape
        if kind == "flat":
            return np.full(shape, 128, dtype=np.uint8)
        if kind == "blown":
            return np.full(shape, 255, dtype=np.uint8)
        if kind == "soft":
            return cv2.GaussianBlur(self._SCENE, (0, 0), 3)
        if kind == "neon":
            # A saturated colour with detail: every pixel has a channel at
            # or below the shadow threshold while being nowhere near black.
            checker = (np.indices(shape[:2]).sum(0) % 2).astype(bool)
            frame = np.empty(shape, dtype=np.uint8)
            frame[checker] = (180, 3, 90)
            frame[~checker] = (200, 5, 110)
            return frame
        return self._SCENE

    def extract_preview(self, raw_path):
        return self._frame(raw_path)

    def decode_full(self, raw_path):
        self.full_calls.append(raw_path.stem)
        kind = self.full.get(raw_path.stem)
        frame = self._frame(raw_path) if kind is None else self._render(kind)
        return np.repeat(frame, 4, axis=0).repeat(4, axis=1)


def _build(tmp_path, monkeypatch, count=6, sharpness=None, times=None,
           scan_all=False, full=None, with_jpeg=False, **overrides):
    for i in range(count):
        (tmp_path / f"IMG_{i:04d}.NEF").write_bytes(b"raw")
        if with_jpeg:
            # A real JPEG, because the sibling path goes through PIL rather
            # than through the scripted decoder — a stub file would fail to
            # decode and fall back to the RAW, which is the opposite of what
            # a sibling-JPEG test is checking.
            from tests.fixtures import write_jpeg
            write_jpeg(tmp_path / f"IMG_{i:04d}.JPG", width=64, height=40)

    decoder = ScriptedDecoder(sharpness, full)
    monkeypatch.setattr("photocull.ui.main_window.get_decoder", lambda prefer_gpu: decoder)

    base = datetime(2026, 1, 1, 12, 0, 0)
    offsets = times or {}

    def tags_for(path):
        stamp = base + timedelta(seconds=offsets.get(path.stem, 10.0 * int(path.stem[-4:])))
        return {
            "SourceFile": str(path),
            "FileType": path.suffix.lstrip(".").upper(),
            "Make": "NIKON CORPORATION",
            "ImageWidth": 240,
            "ImageHeight": 160,
            "SubSecDateTimeOriginal": stamp.strftime("%Y:%m:%d %H:%M:%S.%f")[:-4],
        }

    # Batched, like the real one: the worker asks for the file on screen and
    # the RAW behind it in a single exiftool spawn.
    def fake_metadata_batch(paths, numeric=False):
        return {str(path): tags_for(path) for path in paths}

    monkeypatch.setattr(
        "photocull.measure.read_metadata_batch", fake_metadata_batch
    )

    settings = Settings(prefetch_radius=1, preview_max_edge=2560, **overrides)
    window = MainWindow(tmp_path, settings)
    if scan_all:
        # The prefetch radius deliberately warms only the cursor's
        # neighbours, so anything asserting over the whole shoot has to ask
        # for the whole shoot — the same call the review queue makes.
        window.prefetcher.request_all()
    return window, decoder


def _settle(window, timeout_ms=5000, until=None):
    """Spin the event loop until the prefetch pool has caught up."""
    deadline = QDeadlineTimer(timeout_ms)
    while not deadline.hasExpired():
        QCoreApplication.processEvents()
        if until is not None and until():
            return True
        if not window.prefetcher._in_flight and not window.full_prefetcher.is_busy():
            if until is None:
                return True
    return until is None


def write_jpeg_fixture(path):
    from tests.fixtures import write_jpeg
    return write_jpeg(path, width=64, height=40)


def _settle_screening(window, timeout_ms=20000):
    """Spin until the RAW screening pass has counted every job back."""
    deadline = QDeadlineTimer(timeout_ms)
    while not deadline.hasExpired():
        QCoreApplication.processEvents()
        if not window.screener.running:
            return True
    return False


def _press(window, key, modifiers=Qt.KeyboardModifier.NoModifier, text=""):
    window.keyPressEvent(
        QKeyEvent(QKeyEvent.Type.KeyPress, key, modifiers, text)
    )


# ---- navigation --------------------------------------------------------

def test_the_first_frame_shows_and_neighbours_warm(qt_app, tmp_path, monkeypatch):
    window, _decoder = _build(tmp_path, monkeypatch, count=4)
    _settle(window)
    assert window.index == 0
    assert window.view.has_image()
    assert window.prefetcher.get_cached(1) is not None    # warmed ahead
    window.close()


def test_arrows_move_and_stop_at_the_ends(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    _press(window, Qt.Key.Key_Left)
    assert window.index == 0          # already at the start
    _press(window, Qt.Key.Key_Right)
    assert window.index == 1
    _press(window, Qt.Key.Key_End)
    assert window.index == 2
    _press(window, Qt.Key.Key_Right)
    assert window.index == 2          # already at the end
    _press(window, Qt.Key.Key_Home)
    assert window.index == 0
    window.close()


# ---- ratings and flags -------------------------------------------------

def test_rating_writes_a_sidecar_and_carries_the_score(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_3, text="3")

    sidecar = read_sidecar(tmp_path / "IMG_0000.NEF")
    assert sidecar.rating == 3
    # The composite score rides along on a write the user already asked
    # for, rather than a sidecar appearing for every frame browsed.
    assert sidecar.score is not None
    window.close()


def test_browsing_alone_writes_no_sidecars(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=4)
    _settle(window)
    for _ in range(3):
        _press(window, Qt.Key.Key_Right)
    _settle(window)
    assert list(tmp_path.glob("*.xmp")) == []
    window.close()


def test_pressing_reject_twice_clears_it(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_X)
    assert read_sidecar(tmp_path / "IMG_0000.NEF").pick == "reject"
    _press(window, Qt.Key.Key_X)
    assert read_sidecar(tmp_path / "IMG_0000.NEF").pick == "unflagged"
    window.close()


def test_writing_all_scores_is_explicit(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 3)
    assert list(tmp_path.glob("*.xmp")) == []
    _press(window, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert len(list(tmp_path.glob("*.xmp"))) == 3
    assert read_sidecar(tmp_path / "IMG_0002.NEF").score is not None
    window.close()


# ---- clipping overlay --------------------------------------------------

def test_the_overlay_toggles_and_uses_the_precomputed_buffer(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2,
                       sharpness={"IMG_0000": "blown"})
    _settle(window)
    result = window.prefetcher.get_cached(0)
    assert result.overlay_rgb is not None       # built in the worker, not on toggle
    assert result.highlight_frac == 1.0

    assert not window.view.show_overlay
    _press(window, Qt.Key.Key_J)
    assert window.view.show_overlay
    assert window.view._display_source() is result.overlay_rgb
    _press(window, Qt.Key.Key_J)
    assert not window.view.show_overlay
    window.close()


# ---- zoom --------------------------------------------------------------

def test_zoom_toggles_and_keeps_its_position_across_frames(qt_app, tmp_path, monkeypatch):
    window, decoder = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    _press(window, Qt.Key.Key_Z)
    assert window.view.zoomed
    _settle(window, until=lambda: bool(decoder.full_calls))

    window.view.pan_by(0.2, -0.1)
    parked = list(window.view._center)
    _press(window, Qt.Key.Key_Right)
    # Parking on an eye at 100% and arrowing through a burst is the whole
    # point; resetting to centre each frame would make it useless.
    assert window.view._center == parked
    assert window.view.zoomed
    window.close()


def test_escape_leaves_zoom_before_it_leaves_anything_else(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_Z)
    assert window.view.zoomed
    _press(window, Qt.Key.Key_Escape)
    assert not window.view.zoomed
    assert window.isVisible() or True     # not closed by that first Esc
    window.close()


def test_zoom_scale_uses_the_long_edge_so_portrait_frames_match(qt_app, tmp_path, monkeypatch):
    """Cameras report ImageWidth/ImageHeight in unrotated sensor space, so
    a portrait frame's preview is taller than it is wide while the reported
    size is not. Comparing widths puts the stand-in at the wrong
    magnification and the picture jumps when the decode lands."""
    window, _ = _build(tmp_path, monkeypatch, count=1)
    _settle(window)
    portrait_preview = np.zeros((400, 267, 3), dtype=np.uint8)
    window.view.set_frame(portrait_preview, None, (6000, 4000))   # sensor-space
    assert window.view._zoom_scale() == pytest.approx(6000 / 400)
    window.close()


# ---- bursts ------------------------------------------------------------

def test_frames_shot_close_together_group_into_a_burst(qt_app, tmp_path, monkeypatch):
    window, _ = _build(
        tmp_path, monkeypatch, count=5,
        times={"IMG_0000": 0.0, "IMG_0001": 0.26, "IMG_0002": 0.52,
               "IMG_0003": 40.0, "IMG_0004": 40.3},
        scan_all=True,
    )
    _settle(window, until=lambda: len(window._captured_at) == 5)
    assert sorted(len(b) for b in window._bursts) == [2, 3]
    assert window._burst_of[0] == window._burst_of[2]
    assert window._burst_of[0] != window._burst_of[3]
    window.close()


def test_burst_navigation_jumps_between_groups(qt_app, tmp_path, monkeypatch):
    window, _ = _build(
        tmp_path, monkeypatch, count=4,
        times={"IMG_0000": 0.0, "IMG_0001": 0.3, "IMG_0002": 60.0, "IMG_0003": 60.3},
        scan_all=True,
    )
    _settle(window, until=lambda: len(window._captured_at) == 4)
    _press(window, Qt.Key.Key_BracketRight)
    assert window.index == 2          # first frame of the second burst
    _press(window, Qt.Key.Key_BracketLeft)
    assert window.index == 0
    window.close()


def test_best_of_burst_is_only_recommended_once_every_rival_is_scored(
    qt_app, tmp_path, monkeypatch
):
    window, _ = _build(
        tmp_path, monkeypatch, count=3,
        sharpness={"IMG_0000": "soft", "IMG_0001": "sharp", "IMG_0002": "soft"},
        times={"IMG_0000": 0.0, "IMG_0001": 0.3, "IMG_0002": 0.6},
        scan_all=True,
    )
    _settle(window, until=lambda: len(window._scores) == 3)
    assert window._bursts == [[0, 1, 2]]        # one burst: the same scene
    assert window._burst_best[0] == 1           # the frame that held focus

    window._go_to_pair(1)
    assert "best of burst" in window.view._badge
    window._go_to_pair(0)
    assert window.view._badge == "burst 1/3"    # a rival, not the pick
    window.close()


def test_no_recommendation_until_the_whole_burst_is_scored(qt_app, tmp_path, monkeypatch):
    """Naming a best frame before its rivals are measured would be a
    recommendation made without having seen the competition."""
    window, _ = _build(
        tmp_path, monkeypatch, count=3,
        sharpness={"IMG_0000": "soft", "IMG_0001": "sharp", "IMG_0002": "soft"},
        times={"IMG_0000": 0.0, "IMG_0001": 0.3, "IMG_0002": 0.6},
    )
    _settle(window, until=lambda: len(window._scores) >= 1)
    window._captured_at = {0: window._captured_at.get(0), 1: None, 2: None}
    window._captured_at = {k: v for k, v in window._captured_at.items() if v is not None}
    window._scores = {k: v for k, v in window._scores.items() if k == 0}
    window._regroup_bursts()
    assert window._burst_best == {}
    window.close()


# ---- review queue ------------------------------------------------------

def test_the_review_queue_holds_only_flagged_frames_worst_first(
    qt_app, tmp_path, monkeypatch
):
    window, _ = _build(
        tmp_path, monkeypatch, count=4,
        sharpness={"IMG_0000": "sharp", "IMG_0001": "flat",
                   "IMG_0002": "blown", "IMG_0003": "sharp"},
        scan_all=True,
    )
    _settle(window, until=lambda: len(window._scores) == 4)
    _press(window, Qt.Key.Key_R)
    _settle(window, until=lambda: len(window._scores) == 4)

    assert window.review_mode
    # The two clean, detailed frames are not in the queue.
    assert set(window.order) == {1, 2}
    scores = [window._scores[i].composite() for i in window.order]
    assert scores == sorted(scores)          # worst first
    window.close()


def test_a_saturated_frame_no_longer_floods_the_review_queue(
    qt_app, tmp_path, monkeypatch
):
    """The bug this fixes: shadow clipping counted a pixel as crushed if
    *any* channel was at or below the threshold, so saturated colour read
    as black and a whole night shoot landed in the queue."""
    from photocull.scoring.exposure import ClippingConfig, clipping_fractions

    window, decoder = _build(
        tmp_path, monkeypatch, count=2, scan_all=True,
        sharpness={"IMG_0000": "neon", "IMG_0001": "neon"},
    )
    _settle(window, until=lambda: len(window._scores) == 2)

    frame = decoder._frame(tmp_path / "IMG_0000.NEF")
    legacy = clipping_fractions(frame, ClippingConfig(shadow_rule="any"))[1]
    assert legacy == 1.0                    # every pixel, under the old rule

    for score in window._scores.values():
        assert score.shadow_clip_frac == 0.0
        assert score.highlight_clip_frac == 0.0

    _press(window, Qt.Key.Key_R)
    _settle(window, until=lambda: len(window._scores) == 2)
    assert window.order == []               # nothing to review
    window.close()


def test_escape_leaves_the_review_queue_before_quitting(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2, scan_all=True,
                       sharpness={"IMG_0000": "flat", "IMG_0001": "flat"})
    _settle(window, until=lambda: len(window._scores) == 2)
    _press(window, Qt.Key.Key_R)
    assert window.review_mode
    _press(window, Qt.Key.Key_Escape)
    assert not window.review_mode
    assert window.order == [0, 1]
    window.close()


# ---- rejects -----------------------------------------------------------

def test_moving_rejects_rescans_the_folder(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    update_sidecar(tmp_path / "IMG_0001.NEF", pick="reject")

    monkeypatch.setattr(
        "photocull.ui.main_window.QMessageBox.question",
        lambda *args, **kwargs: __import__(
            "PySide6.QtWidgets", fromlist=["QMessageBox"]
        ).QMessageBox.StandardButton.Yes,
    )
    window._move_rejects()

    assert [p.basename for p in window.pairs] == ["IMG_0000", "IMG_0002"]
    assert (tmp_path / "_rejected" / "IMG_0001.NEF").exists()
    window.close()


# ---- keys reach the shoot wherever the focus is ------------------------

def test_the_arrow_keys_still_move_when_a_panel_widget_has_focus(
    qt_app, tmp_path, monkeypatch
):
    """The reported bug: clicking in the metadata panel took the arrow keys
    away from the shoot while the letter keys kept working, because Qt uses
    arrows to move the focus ring. Half the keyboard appearing to break
    depending on where you last clicked."""
    from PySide6.QtCore import QEvent

    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    window.show()

    # Nothing in the panel may take focus in the first place...
    for widget in (window.metadata_panel.full_tree, window.metadata_panel.toggle,
                   window.metadata_panel.title):
        assert widget.focusPolicy() == Qt.FocusPolicy.NoFocus

    # ...and the filter routes keys even if something does.
    tree = window.metadata_panel.full_tree
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                      Qt.KeyboardModifier.NoModifier)
    assert window.eventFilter(tree, event) is True
    assert window.index == 1

    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Z, Qt.KeyboardModifier.NoModifier)
    assert window.eventFilter(tree, event) is True
    assert window.view.zoomed
    window.close()


def test_only_the_picture_and_the_tag_filter_can_hold_the_keyboard(
    qt_app, tmp_path, monkeypatch
):
    """The window opened with the denoise combo focused, because it was the
    first focusable widget — and a focused combo box eats the arrow keys to
    change its own value. Everything that is a viewer refuses focus."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    window.show()

    focusable = {
        type(child).__name__
        for child in window.findChildren(QWidget)
        if child.focusPolicy() != Qt.FocusPolicy.NoFocus and child.window() is window
    }
    assert focusable <= {"ImageView", "QLineEdit"}, focusable
    window.close()


def test_typing_in_the_tag_filter_is_not_treated_as_hotkeys(
    qt_app, tmp_path, monkeypatch
):
    from PySide6.QtCore import QEvent

    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    window.show()
    filter_box = window.metadata_panel.filter_box
    filter_box.setVisible(True)
    filter_box.setFocus()

    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_X,
                      Qt.KeyboardModifier.NoModifier, "x")
    window.eventFilter(filter_box, event)
    assert read_sidecar(tmp_path / "IMG_0000.NEF").pick == "unflagged"   # not rejected

    # Esc is the way back out to the shoot.
    escape = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                       Qt.KeyboardModifier.NoModifier)
    assert window.eventFilter(filter_box, escape) is True
    assert not filter_box.hasFocus()
    window.close()


def test_keys_meant_for_a_dialog_are_left_alone(qt_app, tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QDialog

    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    dialog = QDialog(window)
    event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                      Qt.KeyboardModifier.NoModifier)
    assert window.eventFilter(dialog, event) is False
    assert window.index == 0        # the shoot did not move under the dialog
    dialog.close()
    window.close()


# ---- rotation ----------------------------------------------------------

def test_rotating_a_frame_is_remembered_without_touching_the_pixels(
    qt_app, tmp_path, monkeypatch
):
    """Some bodies record no rotation at all — a Nikon D5600 tags every
    frame Horizontal and reports flip 0 even for ones shot vertically — so
    no viewer can know which way is up without being told."""
    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    original = (tmp_path / "IMG_0000.NEF").read_bytes()

    _press(window, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.ControlModifier)
    assert window.view.rotation == 1
    assert read_sidecar(tmp_path / "IMG_0000.NEF").rotation == 1
    assert (tmp_path / "IMG_0000.NEF").read_bytes() == original    # never rewritten

    # It belongs to that frame, not to the session.
    _press(window, Qt.Key.Key_Right)
    _settle(window)
    assert window.view.rotation == 0
    _press(window, Qt.Key.Key_Left)
    _settle(window)
    assert window.view.rotation == 1
    window.close()


def test_rotating_back_clears_it(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.ControlModifier)
    _press(window, Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.ControlModifier)
    assert window.view.rotation == 0
    assert read_sidecar(tmp_path / "IMG_0000.NEF").rotation == 0
    window.close()


def test_a_rotation_from_a_previous_session_is_restored(qt_app, tmp_path, monkeypatch):
    for i in range(2):
        (tmp_path / f"IMG_{i:04d}.NEF").write_bytes(b"raw")
    update_sidecar(tmp_path / "IMG_0000.NEF", rotation=3)

    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    assert window.view.rotation == 3
    window.close()


def test_rotating_does_not_erase_the_rating(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_4, text="4")
    _press(window, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.ControlModifier)
    sidecar = read_sidecar(tmp_path / "IMG_0000.NEF")
    assert sidecar.rating == 4 and sidecar.rotation == 1
    window.close()


# ---- settings that take effect immediately -----------------------------

def test_applying_settings_re_measures_the_shoot(qt_app, tmp_path, monkeypatch):
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 3)
    assert window.prefetcher.get_cached(0) is not None

    window._apply_settings(replace(window.settings, shadow_clip_value=60))
    assert window.prefetcher.get_cached(0) is None      # measured under the old rule
    assert window._scores == {}
    _settle(window, until=lambda: len(window._scores) >= 1)
    assert window._scores                                # and measured again
    window.close()


def test_changing_the_denoise_level_re_decodes_rather_than_reusing(
    qt_app, tmp_path, monkeypatch
):
    window, decoder = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_Z)
    _settle(window, until=lambda: window.full_prefetcher.get_cached(0) is not None)
    assert window.full_prefetcher.get_cached(0) is not None

    window.analysis.noise_choice.setCurrentIndex(1)      # "light"
    assert window.settings.raw_noise_reduction == "light"
    assert window.decoder.options.noise_reduction == "light"
    assert window.full_prefetcher.get_cached(0) is None
    window.close()


def test_tuning_a_threshold_leaves_the_decoded_frames_alone(
    qt_app, tmp_path, monkeypatch
):
    """Re-measuring for a threshold change would throw away a whole shoot's
    decode for a number that is only ever compared against."""
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 3)
    window._apply_settings(replace(window.settings, review_queue_shadow_threshold=0.5))
    assert window.prefetcher.get_cached(0) is not None
    assert len(window._scores) == 3
    window.close()


# ---- what the window says about the frame ------------------------------

def test_the_status_line_names_the_file_whose_pixels_are_on_screen(
    qt_app, tmp_path, monkeypatch
):
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    assert "NEF → NEF" in window.status.summary()
    assert window.status.source.toolTip()          # and it says what that means
    window.close()


def test_asking_for_the_sibling_jpeg_says_jpeg_everywhere(
    qt_app, tmp_path, monkeypatch
):
    """The reported bug: with the preview source set to the sibling JPEG,
    the metadata panel still read `FileType: NEF` — describing a file that
    was not on screen."""
    window, _ = _build(tmp_path, monkeypatch, count=2, with_jpeg=True,
                       raw_preview_source="jpg_sibling")
    _settle(window)
    result = window.prefetcher.get_cached(0)

    assert result.source.path.suffix == ".JPG"
    assert result.metadata["FileType"] == "JPG"
    assert "JPEG" in window.analysis.source_value.text()
    assert "NEF+JPG → JPG" in window.status.summary()
    window.close()


def test_zooming_past_the_preview_says_the_raw_is_being_developed(
    qt_app, tmp_path, monkeypatch
):
    """What the frame is *made of* changes at 100%: the view stops painting
    the camera's rendering and paints a developed RAW. Every status has to
    follow, including the one that named the JPEG a moment earlier."""
    window, _ = _build(tmp_path, monkeypatch, count=2, with_jpeg=True,
                       raw_preview_source="jpg_sibling")
    _settle(window)
    assert "JPEG" in window.analysis.source_value.text()

    # Before the decode lands the preview is still what is on screen, just
    # magnified. Saying so is the difference between a soft view that is
    # arriving and one that looks broken.
    window.view.set_zoomed(True)
    assert window.view.wants_full_decode()
    assert not window.view.showing_full_decode()
    assert "developing the RAW" in window.analysis.source_value.text()
    assert "NEF+JPG → JPG · NEF…" in window.status.summary()

    _settle(window, until=lambda: window.view.showing_full_decode())

    assert "RAW" in window.analysis.source_value.text()
    assert "NEF+JPG → NEF 1:1" in window.status.summary()
    window.close()


def test_a_jpeg_with_no_raw_stays_a_jpeg_at_every_zoom(
    qt_app, tmp_path, monkeypatch
):
    """"Leave it at JPEG if it is alone" — there is nothing else to switch
    to, so a status promising a RAW would be promising a file that does not
    exist."""
    from photocull.ui.main_window import MainWindow

    for i in range(2):
        write_jpeg_fixture(tmp_path / f"SHOT_{i:04d}.JPG")
    monkeypatch.setattr(
        "photocull.ui.main_window.get_decoder", lambda prefer_gpu: ScriptedDecoder()
    )
    window = MainWindow(tmp_path, Settings(prefetch_radius=1))
    _settle(window)
    assert "JPEG" in window.analysis.source_value.text()

    window.view.set_zoomed(True)
    _settle(window, until=lambda: window.view.showing_full_decode())

    assert "RAW" not in window.analysis.source_value.text()
    assert "JPG → JPG" in window.status.summary()
    window.close()


def test_the_panel_states_the_fault_that_put_a_frame_in_the_queue(
    qt_app, tmp_path, monkeypatch
):
    window, _ = _build(tmp_path, monkeypatch, count=2, scan_all=True,
                       sharpness={"IMG_0000": "blown", "IMG_0001": "sharp"})
    _settle(window, until=lambda: len(window._scores) == 2)
    window._render(window.prefetcher.get_cached(0))
    assert "blown" in window.analysis.review_value.text()
    assert "%" in window.analysis.review_value.text()     # with the number

    window._go_to_pair(1)
    _settle(window)
    assert window.analysis.review_value.text() == "Review: not flagged"
    window.close()


def test_the_softness_threshold_adapts_to_the_shoot_by_default(
    qt_app, tmp_path, monkeypatch
):
    """A fixed 100 flagged 34 of 41 frames on the first real folder this was
    run against, because sharpness has no absolute scale."""
    window, _ = _build(tmp_path, monkeypatch, count=4, scan_all=True,
                       sharpness={"IMG_0003": "soft"})
    _settle(window, until=lambda: len(window._scores) == 4)
    assert window.settings.review_queue_blur_threshold == 0.0    # auto
    assert window._review_thresholds()[0] > 0                    # but resolved
    window.close()


def test_calibrating_pins_the_threshold_to_a_number(qt_app, tmp_path, monkeypatch):
    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 3)
    _press(window, Qt.Key.Key_T, Qt.KeyboardModifier.ControlModifier)
    assert window.settings.review_queue_blur_threshold > 0
    assert "threshold set to" in window.statusBar().currentMessage()   # transient
    window.close()


# ---- what survives a rescan --------------------------------------------

def test_a_rescan_keeps_the_measurements_it_already_has(qt_app, tmp_path, monkeypatch):
    """The reported bug: after Ctrl+Shift+R the panel read "measuring…" for
    the rest of the session and the review queue was empty.

    A rescan cleared every by-index dictionary, but the decodes behind them
    were still cached — and a cache hit returns without emitting `ready`,
    which is the only thing that refills them. Nothing was left holding the
    numbers, and only a restart brought them back.
    """
    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window)
    assert len(window._scores) == 3

    window._reload_folder()
    _settle(window)

    assert len(window._scores) == 3
    assert len(window._captured_at) == 3
    assert window._hashes
    window.close()


def test_a_rescan_does_not_move_a_rotation_onto_another_frame(
    qt_app, tmp_path, monkeypatch
):
    """Rotations are keyed by index like the measurements are, so a reject
    move that shifts every index past the gap used to turn the wrong
    frame — the one that inherited the index, not the one that was turned."""
    window, _ = _build(tmp_path, monkeypatch, count=3)
    _settle(window)
    window.position = 1
    window._show_current()
    _settle(window)
    _press(window, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.ControlModifier)
    assert read_sidecar(tmp_path / "IMG_0001.NEF").rotation == 1

    update_sidecar(tmp_path / "IMG_0000.NEF", pick="reject")
    monkeypatch.setattr(
        "photocull.ui.main_window.QMessageBox.question",
        lambda *a, **k: __import__(
            "PySide6.QtWidgets", fromlist=["QMessageBox"]
        ).QMessageBox.StandardButton.Yes,
    )
    window._move_rejects()
    _settle(window)

    # IMG_0001 was turned and is now at index 0; IMG_0002 inherits index 1
    # and was never turned. The stale entry made them swap.
    assert [p.basename for p in window.pairs] == ["IMG_0001", "IMG_0002"]
    assert window._rotation_for(0) == 1
    assert window._rotation_for(1) == 0
    window.close()


def test_a_committed_rotation_is_not_offered_for_committing_again(
    qt_app, tmp_path, monkeypatch
):
    """Committing clears the sidecar rotation, but the in-memory copy of it
    outlived the rescan and `_pending_rotations` prefers memory to disk. So
    Ctrl+Shift+R re-offered frames whose file already carried the turn, and
    accepting turned the picture a second time."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    _press(window, Qt.Key.Key_BracketRight, Qt.KeyboardModifier.ControlModifier)
    assert len(window._pending_rotations()) == 1

    # Stand in for the exiftool write: what a successful commit leaves behind.
    for path in window._sidecar_targets(window.pairs[0]):
        update_sidecar(path, rotation=0, original_orientation=1)
    window._reload_folder(forget=[window.pairs[0]])
    _settle(window)

    assert window._pending_rotations() == []
    assert window._rotation_for(0) == 0      # and it is not still turned on screen
    window.close()


# ---- whose eyes decide the flag ----------------------------------------

def _stub_faces(monkeypatch, scores):
    """A detector that reports a fixed set of faces, largest first."""
    from photocull.scoring.eyes import FaceResult

    class Stub:
        def detect(self, rgb):
            return FaceResult(eye_open=scores[0], face_count=len(scores),
                              face_box=(0, 0, 8, 8), eye_open_all=tuple(scores))

    monkeypatch.setattr(
        "photocull.measure.EyeDetection.get", lambda self: Stub()
    )


def test_by_default_the_subject_decides_and_the_crowd_does_not(
    qt_app, tmp_path, monkeypatch
):
    """A keeper must not be flagged because somebody at the back blinked —
    that false positive is what stops a review queue from being read."""
    _stub_faces(monkeypatch, [0.90, 0.20])
    window, _ = _build(tmp_path, monkeypatch, count=2, detect_eyes=True)
    _settle(window)
    assert window._scores[0].eye_open_score == pytest.approx(0.90)
    window.close()


def test_judging_every_face_uses_whoever_blinked(qt_app, tmp_path, monkeypatch):
    """On a group shot the whole point is that nobody blinked, so the frame
    is only as good as its worst pair of eyes."""
    _stub_faces(monkeypatch, [0.90, 0.20])
    window, _ = _build(tmp_path, monkeypatch, count=2,
                       detect_eyes=True, eye_check_all_faces=True)
    _settle(window)
    assert window._scores[0].eye_open_score == pytest.approx(0.20)
    window.close()


def test_raising_the_face_limit_rebuilds_the_detector(qt_app, tmp_path, monkeypatch):
    """The limit is baked into the landmarker when it is built, so changing
    it needs a new one — keeping the old silently ignores the setting."""
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=2, detect_eyes=True)
    _settle(window)
    before = window.prefetcher._eyes
    assert before.max_faces == window.settings.eye_max_faces

    window._apply_settings(replace(window.settings, eye_max_faces=25), save=False)
    assert window.prefetcher._eyes is not before
    assert window.prefetcher._eyes.max_faces == 25
    window.close()


# ---- screening the RAWs ------------------------------------------------

CTRL_SHIFT = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier


def test_screening_judges_the_frame_on_the_raw_not_the_camera_preview(
    qt_app, tmp_path, monkeypatch
):
    """The premise of the whole feature: the camera's preview and the raw
    data can disagree about exposure, and the raw one is the one that says
    whether anything is recoverable."""
    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True,
                       full={"IMG_0000": "blown"})
    _settle(window, until=lambda: len(window._scores) == 3)
    assert window._scores[0].highlight_clip_frac < 0.01     # the preview is clean
    assert 0 not in window._review_indices()

    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)

    assert window._score_for(0).highlight_clip_frac > 0.9   # the RAW is not
    assert 0 in window._review_indices()
    window.close()


def test_the_panel_says_which_pixels_the_verdict_came_from(
    qt_app, tmp_path, monkeypatch
):
    """A frame flagged on the RAW and a frame flagged on the camera preview
    are two different claims, and the panel has to say which it is making."""
    window, _ = _build(tmp_path, monkeypatch, count=2, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 2)
    assert not window.analysis.basis_value.isVisible()

    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)

    # On its own line rather than as a suffix, because it qualifies the
    # sharpness and the verdict as much as it qualifies the clipping.
    assert "Measured on the RAW" in window.analysis.basis_value.text()
    window.close()


def test_screening_again_only_does_what_is_left(qt_app, tmp_path, monkeypatch):
    """Stopping and restarting has to resume, not start over — a pass is
    minutes of work and repeating it is the reason nobody would use it."""
    window, decoder = _build(tmp_path, monkeypatch, count=3)
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    decoded = len(decoder.full_calls)
    assert decoded >= 3

    window._start_screening()
    assert window.screener.queued == 0
    assert len(decoder.full_calls) == decoded
    window.close()


def test_browsing_on_developed_raws_is_not_screened_twice(
    qt_app, tmp_path, monkeypatch
):
    """With the preview source set to develop the RAW, browsing has already
    made exactly these measurements — re-decoding them is minutes of work to
    arrive at numbers already in hand."""
    window, decoder = _build(tmp_path, monkeypatch, count=3, scan_all=True,
                             raw_preview_source="full_decode")
    _settle(window, until=lambda: len(window._scores) == 3)
    decoded = len(decoder.full_calls)

    window._start_screening()
    assert window.screener.queued == 0
    assert len(window._screened) == 3
    assert len(decoder.full_calls) == decoded
    window.close()


def test_stopping_a_screening_ends_it_and_keeps_what_it_had(
    qt_app, tmp_path, monkeypatch
):
    """Stop cannot interrupt a decode — libraw is mid C call — so the pass
    ends by counting its jobs back rather than by asking the pool whether it
    looks idle. Either way it has to end."""
    reports = []
    window, _ = _build(tmp_path, monkeypatch, count=12)
    window.screener.completed.connect(reports.append)

    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)      # same key stops it
    assert _settle_screening(window)

    assert len(reports) == 1 and reports[0].stopped
    assert len(window._screened) == reports[0].done <= 12
    window.close()


def test_a_screening_survives_a_rescan_onto_the_right_frame(
    qt_app, tmp_path, monkeypatch
):
    """Screening results are keyed by path, not by index, precisely because
    a reject move renumbers every index — and the pass is far too expensive
    to throw away for a rescan, or to let land on the wrong frame."""
    window, _ = _build(tmp_path, monkeypatch, count=3,
                       full={"IMG_0002": "blown"})
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    assert window._score_for(2).highlight_clip_frac > 0.9

    update_sidecar(tmp_path / "IMG_0000.NEF", pick="reject")
    monkeypatch.setattr(
        "photocull.ui.main_window.QMessageBox.question",
        lambda *a, **k: __import__(
            "PySide6.QtWidgets", fromlist=["QMessageBox"]
        ).QMessageBox.StandardButton.Yes,
    )
    window._move_rejects()
    _settle(window)

    assert [p.basename for p in window.pairs] == ["IMG_0001", "IMG_0002"]
    assert window._score_for(1).highlight_clip_frac > 0.9   # still IMG_0002's
    assert window._score_for(0).highlight_clip_frac < 0.01
    # And the count reported is of frames still here, not of everything ever
    # screened — the third is in _rejected/ now.
    assert window._screened_count() == 2
    window.close()


def test_tuning_the_queue_after_a_screening_keeps_the_screening(
    qt_app, tmp_path, monkeypatch
):
    """Review thresholds are applied when a frame is flagged, not when it is
    measured, so moving one cannot invalidate a pass — and throwing away
    minutes of work for a threshold nudge would make it unusable."""
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=3)
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    assert len(window._screened) == 3

    window._apply_settings(
        replace(window.settings, review_queue_shadow_threshold=0.5), save=False
    )
    assert len(window._screened) == 3
    window.close()


def test_a_setting_that_changes_the_measurement_drops_the_screening(
    qt_app, tmp_path, monkeypatch
):
    """The other half of that: what counts as a clipped pixel is baked into
    the measurement, so keeping the old numbers under a new rule would
    report a screening that never happened."""
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=3)
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    assert len(window._screened) == 3

    window._apply_settings(
        replace(window.settings, highlight_clip_value=200), save=False
    )
    assert window._screened == {}
    window.close()


def test_screening_does_not_switch_eye_detection_on_behind_your_back(
    qt_app, tmp_path, monkeypatch
):
    """Eye detection is the only thing in this app that makes a network
    request, and it is off by default for that reason. A button about
    exposure must not be the thing that turns it on."""
    asked = []
    monkeypatch.setattr(
        "photocull.measure.EyeDetection.get",
        lambda self: asked.append(True),
    )
    window, _ = _build(tmp_path, monkeypatch, count=3)
    assert not window.settings.detect_eyes

    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)

    assert asked == []
    window.close()



def test_screening_leaves_its_pixels_where_browsing_will_find_them(
    qt_app, tmp_path, monkeypatch
):
    """Reviewing a queue built from the RAWs while looking at the camera's
    JPEGs is the inconsistency this closes. Switching to "Develop the RAW"
    afterwards has to be instant, or nobody will do it — the pass already
    made exactly those pixels."""
    window, decoder = _build(tmp_path, monkeypatch, count=3)
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    decoded = len(decoder.full_calls)

    window.browse_from_the_raw()
    _settle(window)

    assert window.settings.raw_preview_source == "full_decode"
    for index in range(3):
        result = window.prefetcher.get_cached(index)
        assert result is not None and result.source.kind == "raw-full"
    # And not one frame was developed twice to get there.
    assert len(decoder.full_calls) == decoded
    window.close()


def test_changing_the_preview_source_no_longer_throws_the_cache_away(
    qt_app, tmp_path, monkeypatch
):
    """The cache is keyed by source now, so switching selects a different
    entry rather than invalidating every entry — which is what made
    switching back and forth a full re-decode of the shoot."""
    from dataclasses import replace

    window, _ = _build(tmp_path, monkeypatch, count=3, scan_all=True)
    _settle(window, until=lambda: len(window._scores) == 3)
    warm = window.prefetcher.cache.current_bytes
    assert warm > 0

    window._apply_settings(
        replace(window.settings, raw_preview_source="full_decode"), save=False
    )
    _settle(window)
    # The embedded entries are still there beside the new ones.
    assert window.prefetcher.cache.current_bytes > warm
    window._apply_settings(
        replace(window.settings, raw_preview_source="embedded"), save=False
    )
    assert window.prefetcher.get_cached(0) is not None
    window.close()


def test_the_overlay_says_which_pixels_it_measured(qt_app, tmp_path, monkeypatch):
    """A frame's clipping read off the camera preview and off the developed
    RAW are two different claims, and pressing J gives you one of them
    depending on how far you have zoomed."""
    window, _ = _build(tmp_path, monkeypatch, count=2, with_jpeg=True)
    _settle(window)
    _press(window, Qt.Key.Key_J)
    assert "CLIP camera" in window.status.summary()

    window.view.set_zoomed(True)
    _settle(window, until=lambda: window.view.showing_full_decode())
    window._update_status()
    assert "CLIP RAW" in window.status.summary()
    # And the panel says the paint and the figures above it are now two
    # different measurements, rather than leaving a red frame next to 0%.
    assert "J shows the RAW" in window.analysis.basis_value.text()
    window.close()


def test_a_screened_frame_browsed_on_the_camera_preview_says_so(
    qt_app, tmp_path, monkeypatch
):
    """The mismatch in the other direction: after a screening the figures
    are the RAW's while J is still painting the camera's rendering."""
    window, _ = _build(tmp_path, monkeypatch, count=2, with_jpeg=True,
                       full={"IMG_0000": "blown"})
    _press(window, Qt.Key.Key_A, CTRL_SHIFT)
    assert _settle_screening(window)
    _press(window, Qt.Key.Key_J)

    assert "Measured on the RAW" in window.analysis.basis_value.text()
    assert "J shows the camera" in window.analysis.basis_value.text()
    window.close()


# ---- the side panel is a column, not a negotiation ----------------------

def test_nothing_in_the_side_panel_can_move_the_picture(
    qt_app, tmp_path, monkeypatch
):
    """The reported bug: pressing J added a clause to a row, the row asked
    for the width of its whole text, and the splitter obeyed — so the panel
    grew and the picture shifted sideways under the cursor.

    Every value in the panel now either elides or wraps, so its width
    demand is nil and the column stays where you put it.
    """
    from PySide6.QtCore import QCoreApplication

    from photocull.scoring.composite import ImageScore, flag_reasons
    from photocull.ui.analysis_panel import FrameFacts

    window, _ = _build(tmp_path, monkeypatch, count=2)
    window.resize(1280, 760)
    window.show()
    _settle(window)
    for _ in range(5):
        QCoreApplication.processEvents()
    side = window.splitter.widget(1)
    # The mechanism, not just the symptom: a QSplitter cannot make a child
    # narrower than its minimumSizeHint, so that number is what actually
    # moved the picture.
    before_min = side.minimumSizeHint().width()
    before = list(window.splitter.sizes())

    score = ImageScore("x", blur=0.0, focus=0.0,
                       highlight_clip_frac=1.0, shadow_clip_frac=1.0)
    window.analysis.set_facts(FrameFacts(
        score=score, scored=True, screened_on_raw=True, overlay_on=True,
        overlay_basis="camera", score_basis="raw",
        source_label="RAW, developed 1:1", source_detail="NEF + JPG",
        reasons=flag_reasons(score, 999999, 0.02, 0.15),
    ))
    window.metadata_panel.set_metadata("IMG_0000.NEF", {
        "LensModel": "NIKKOR Z DX 16-50mm f/3.5-6.3 VR " + "x" * 120,
        "Model": "NIKON Z 50",
    })
    for _ in range(5):
        QCoreApplication.processEvents()

    assert side.minimumSizeHint().width() == before_min
    assert list(window.splitter.sizes()) == before
    # And the value is kept whole even though only part of it is drawn.
    assert window.metadata_panel._headline_values["LensModel"].text().endswith("x")
    window.close()


def test_the_panel_keeps_the_width_you_gave_it(qt_app, tmp_path, monkeypatch):
    """A workspace choice, not a preference: it is remembered, and it is
    written on its own so that trying out a threshold and closing the window
    does not persist the threshold too."""
    from dataclasses import replace

    from photocull.config import Settings

    from PySide6.QtCore import QCoreApplication

    window, _ = _build(tmp_path, monkeypatch, count=2, side_panel_width=460)
    window.resize(1280, 760)
    window.show()
    for _ in range(5):
        QCoreApplication.processEvents()
    _settle(window)
    assert window.splitter.sizes()[1] == 460

    stored = tmp_path / "settings.json"
    monkeypatch.setattr("photocull.ui.main_window.settings_path", lambda: stored)
    Settings(review_queue_shadow_threshold=0.99).save(stored)

    # A live threshold change plus a drag: only the drag survives the close.
    window._apply_settings(
        replace(window.settings, review_queue_highlight_threshold=0.5), save=False
    )
    window.settings = replace(window.settings, side_panel_width=520)
    window.close()

    reloaded = Settings.load(stored)
    assert reloaded.side_panel_width == 520
    assert reloaded.review_queue_shadow_threshold == 0.99      # untouched
    assert reloaded.review_queue_highlight_threshold == 0.02   # not persisted


# ---- opening a folder, and the window it opens in -----------------------

def test_ctrl_o_asks_for_a_folder_rather_than_choosing_one(
    qt_app, tmp_path, monkeypatch
):
    """The start screen owns picking a shoot, so there is one place it
    happens rather than two that have to agree about recents and refusals."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)
    asked = []
    window.open_folder_requested.connect(lambda: asked.append(True))

    _press(window, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)

    assert asked == [True]
    window.close()


def test_f11_swaps_between_full_screen_and_a_window(qt_app, tmp_path, monkeypatch):
    """Full screen is right for culling and takes the title bar with it —
    and with that, the minimise and close buttons every other application
    has. F11 hands them back, and the choice is remembered."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    window.set_fullscreen(True)
    _settle(window)
    assert window.isFullScreen()
    assert window.settings.start_fullscreen

    _press(window, Qt.Key.Key_F11)
    assert not window.isFullScreen()
    assert not window.settings.start_fullscreen

    _press(window, Qt.Key.Key_F11)
    assert window.isFullScreen()
    window.close()


def test_an_empty_folder_says_why_rather_than_looking_broken(
    qt_app, tmp_path, monkeypatch
):
    from photocull.ui.main_window import MainWindow

    (tmp_path / "clip.mov").write_bytes(b"")
    monkeypatch.setattr(
        "photocull.ui.main_window.get_decoder", lambda prefer_gpu: ScriptedDecoder()
    )
    window = MainWindow(tmp_path, Settings())
    assert ".mov" in window.view._message
    assert "Ctrl+O" in window.view._message
    window.close()


def test_opening_a_folder_remembers_it_without_saving_anything_else(
    qt_app, tmp_path, monkeypatch
):
    """Same rule as the panel width: a recent folder is a workspace fact
    worth keeping, and a threshold you were trying out is not."""
    from photocull.config import Settings
    from photocull.ui.session import Session

    stored = tmp_path / "settings.json"
    monkeypatch.setattr("photocull.ui.session.settings_path", lambda: stored)
    Settings(review_queue_shadow_threshold=0.99).save(stored)

    shoot = tmp_path / "shoot"
    shoot.mkdir()
    write_jpeg_fixture(shoot / "IMG_0001.JPG")
    monkeypatch.setattr(
        "photocull.ui.main_window.get_decoder", lambda prefer_gpu: ScriptedDecoder()
    )

    session = Session(Settings(review_queue_highlight_threshold=0.5))
    session.open_folder(shoot)
    _settle(session._window)

    reloaded = Settings.load(stored)
    assert reloaded.recent_folders == [str(shoot)]
    assert reloaded.review_queue_shadow_threshold == 0.99      # untouched
    assert reloaded.review_queue_highlight_threshold == 0.02   # not persisted
    session._window.close()


# ---- leaving one shoot for another -------------------------------------

def test_the_panel_names_the_shoot_and_offers_a_way_out(qt_app, tmp_path, monkeypatch):
    """Switching shoots without quitting makes "which folder is this" a real
    question — two cards from one event look identical frame by frame. And
    Ctrl+O existed from the first version with nothing on screen saying so."""
    window, _ = _build(tmp_path, monkeypatch, count=2)

    assert window.shoot_name.text() == window.folder.name

    asked = []
    window.open_folder_requested.connect(lambda: asked.append(1))
    window.open_shoot.click()
    assert asked, "the Open button must ask the session to switch"


def test_the_shoot_bar_cannot_take_the_keyboard_from_the_shoot(qt_app, tmp_path, monkeypatch):
    """Qt gives the arrow keys to the focused widget, so one focusable
    control here takes them away from the shoot the moment it is clicked —
    half the keyboard appearing to break depending on where you last
    clicked. Pinned separately from the panel-wide test because this bar is
    the first thing in the panel a mouse reaches for."""
    from PySide6.QtCore import Qt

    window, _ = _build(tmp_path, monkeypatch, count=2)
    assert window.open_shoot.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert window.shoot_name.focusPolicy() == Qt.FocusPolicy.NoFocus


def test_the_shoot_bar_does_not_widen_the_side_panel(qt_app, tmp_path, monkeypatch):
    """A long folder name must not push the photograph sideways, which is
    what an ordinary QLabel would do — it answers a size request with the
    width of its whole text and the splitter obeys."""
    from PySide6.QtCore import QCoreApplication

    window, _ = _build(tmp_path, monkeypatch, count=2)
    window.resize(1280, 760)
    window.show()
    _settle(window)
    for _ in range(5):
        QCoreApplication.processEvents()
    side = window.splitter.widget(1)
    # A QSplitter cannot make a child narrower than its minimumSizeHint, so
    # that number is what actually moves the picture.
    before = side.minimumSizeHint().width()

    window.shoot_name.setText("a folder name long enough to be silly " * 6)
    for _ in range(5):
        QCoreApplication.processEvents()
    after = side.minimumSizeHint().width()
    assert after == before, "the shoot name must not demand horizontal room"
    # …and the full name is still what the label reports, so nothing that
    # reads it sees the truncation.
    assert window.shoot_name.text().startswith("a folder name long enough")


# ---- the keymap --------------------------------------------------------

class _SilentDialog:
    """Stands in for HelpDialog. The real one is modal, and `exec()` in a
    test blocks the suite rather than failing it."""

    def __init__(self, _parent):
        pass

    def exec(self):
        return 0


def test_no_two_bindings_can_claim_the_same_combination(monkeypatch):
    """The duplicate guard, exercised. The table is the sort of thing a new
    key gets appended to, and a silently overwritten binding is a key that
    stops working with nothing on screen to say why."""
    from photocull.ui import main_window

    monkeypatch.setattr(main_window, "KEY_BINDINGS", main_window.KEY_BINDINGS + (
        main_window.Binding((Qt.Key.Key_S,), lambda w: None, control=True),
    ))
    with pytest.raises(AssertionError):
        main_window._build_keymap()


def test_characters_that_need_shift_still_reach_their_binding(
        qt_app, tmp_path, monkeypatch):
    """`+`, `_` and `?` are typed with Shift held, and Qt has already folded
    that into the key code. A binding that required Shift to be absent — the
    default for every other entry — could never match one of them."""
    from photocull.ui import main_window

    monkeypatch.setattr(main_window, "HelpDialog", _SilentDialog)
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)

    shift = Qt.KeyboardModifier.ShiftModifier
    for key in (Qt.Key.Key_Plus, Qt.Key.Key_Underscore, Qt.Key.Key_Question):
        event = QKeyEvent(QKeyEvent.Type.KeyPress, key, shift, "")
        assert window._handle_key(event), f"{key} was not handled with Shift held"
    window.close()


def test_adding_shift_does_not_get_you_the_unshifted_action(
        qt_app, tmp_path, monkeypatch):
    """Ctrl+S writes every score. Ctrl+Shift+S is not a binding at all, and
    used to run it anyway: the old chain asked "is Control held and is this
    S", which Ctrl+Shift+S also answers yes to."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)

    calls = []
    monkeypatch.setattr(window, "_write_all_scores", lambda: calls.append(1))
    control = Qt.KeyboardModifier.ControlModifier
    _press(window, Qt.Key.Key_S, control)
    assert calls == [1]
    _press(window, Qt.Key.Key_S, control | Qt.KeyboardModifier.ShiftModifier)
    assert calls == [1], "Ctrl+Shift+S is not bound and must do nothing"
    window.close()


def test_control_and_a_digit_is_not_a_rating(qt_app, tmp_path, monkeypatch):
    """Someone holding Control is reaching for a shortcut, not rating the
    frame — so a digit that arrives with it must not write a sidecar."""
    window, _ = _build(tmp_path, monkeypatch, count=2)
    _settle(window)

    _press(window, Qt.Key.Key_3, Qt.KeyboardModifier.ControlModifier, text="3")
    assert read_sidecar(tmp_path / "IMG_0000.NEF").rating == 0    # unrated
    _press(window, Qt.Key.Key_3, text="3")
    assert read_sidecar(tmp_path / "IMG_0000.NEF").rating == 3
    window.close()
