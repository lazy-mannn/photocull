"""Tests for the UI slice: prefetch behaviour, histogram maths, and the
sidecar writes the hotkeys perform.

These need PySide6 but not a display — conftest.py forces the offscreen
platform. Decoding is faked so nothing here depends on camera files.
"""
import numpy as np
import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from photocull.config import Settings
from photocull.decode.base import Decoder, DecodeError
from photocull.file_pairing import ImagePair
from photocull.metadata.xmp import SidecarData, read_sidecar, update_sidecar, write_sidecar
from photocull.ui.histogram import BINS, HistogramWidget, channel_histograms, normalize_for_display
from photocull.measure import downscale_to_max_edge
from photocull.ui.prefetch import PreviewPrefetcher
from tests.fixtures import write_jpeg


@pytest.fixture(scope="module")
def qt_app():
    yield QApplication.instance() or QApplication([])


class FakeDecoder(Decoder):
    """Stands in for libraw: records what it was asked to decode."""

    def __init__(self, fail_on=()):
        self.calls = []
        self.fail_on = set(fail_on)

    @property
    def name(self):
        return "fake"

    def extract_preview(self, raw_path):
        self.calls.append(raw_path)
        if raw_path.name in self.fail_on:
            raise DecodeError(f"boom: {raw_path.name}")
        return np.full((40, 60, 3), 128, dtype=np.uint8)

    def decode_full(self, raw_path):
        return self.extract_preview(raw_path)


# ---- downscaling -------------------------------------------------------

def test_downscale_caps_the_long_edge_and_keeps_aspect():
    landscape = np.zeros((3712, 5568, 3), dtype=np.uint8)
    out = downscale_to_max_edge(landscape, 2560)
    assert max(out.shape[:2]) == 2560
    assert out.shape[1] / out.shape[0] == pytest.approx(5568 / 3712, rel=1e-3)


def test_downscale_rotates_nothing_and_leaves_small_images_alone():
    portrait = np.zeros((5568, 3712, 3), dtype=np.uint8)
    assert downscale_to_max_edge(portrait, 2560).shape[0] == 2560   # long edge is height
    small = np.zeros((100, 80, 3), dtype=np.uint8)
    assert downscale_to_max_edge(small, 2560) is small


# ---- histogram ---------------------------------------------------------

def test_channel_histograms_count_every_pixel_per_channel():
    image = np.zeros((10, 10, 3), dtype=np.uint8)
    image[..., 0] = 255
    hist = channel_histograms(image)
    assert hist.shape == (3, BINS)
    assert hist[0, 255] == 100 and hist[0, 0] == 0
    assert hist[1, 0] == 100 and hist[2, 0] == 100


def test_normalize_ignores_the_end_spikes_when_scaling():
    """A blown sky or a black backdrop otherwise flattens the midtones
    into the baseline and the histogram stops saying anything."""
    hist = np.zeros((3, BINS), dtype=np.int64)
    hist[:, 0] = 10_000_000     # huge black spike
    hist[:, 128] = 100          # the midtone detail we actually want to see
    normalized = normalize_for_display(hist)
    assert normalized[0, 128] == pytest.approx(1.0)
    assert normalized[0, 0] == pytest.approx(1.0)   # spike clipped, not scaled to


def test_normalize_survives_a_uniform_image():
    assert not np.isnan(normalize_for_display(np.zeros((3, BINS), dtype=np.int64))).any()


def test_histogram_widget_accepts_precomputed_and_measured_input(qt_app):
    widget = HistogramWidget()
    widget.set_image(np.random.randint(0, 255, (40, 60, 3), dtype=np.uint8))
    assert widget._has_image
    widget.clear()
    assert not widget._has_image
    widget.set_data(np.zeros((3, BINS)), 0.1, 0.2)
    assert widget._has_image and widget._highlight_frac == 0.1
    widget.set_data(np.zeros((3, 7)), 0.0, 0.0)   # wrong shape must not crash
    assert not widget._has_image


# ---- prefetch ----------------------------------------------------------

def _pairs(tmp_path, count):
    pairs = []
    for i in range(count):
        raw = tmp_path / f"IMG_{i:04d}.NEF"
        raw.write_bytes(b"raw")
        pairs.append(ImagePair(raw_path=raw, jpeg_path=None))
    return pairs


def _drain(app, prefetcher, expected, timeout_ms=5000):
    """Spin the event loop until the pool has delivered `expected` results."""
    from PySide6.QtCore import QDeadlineTimer, QCoreApplication
    seen = []
    prefetcher.ready.connect(lambda index, result: seen.append(index))
    deadline = QDeadlineTimer(timeout_ms)
    while len(seen) < expected and not deadline.hasExpired():
        QCoreApplication.processEvents()
    return seen


def test_request_misses_first_then_serves_from_cache(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 3)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    assert prefetcher.request(0) is None          # miss: must not block
    _drain(qt_app, prefetcher, 1)
    result = prefetcher.request(0)
    assert result is not None and result.error is None
    assert result.rgb.shape == (40, 60, 3)
    prefetcher.shutdown()


def test_result_carries_histogram_so_the_ui_thread_does_no_maths(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 1)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher.request(0)
    _drain(qt_app, prefetcher, 1)
    result = prefetcher.request(0)
    assert result.histogram is not None and result.histogram.shape == (3, BINS)
    assert result.highlight_frac == 0.0 and result.shadow_frac == 0.0
    prefetcher.shutdown()


def test_a_frame_is_only_decoded_once(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 1)
    decoder = FakeDecoder()
    prefetcher = PreviewPrefetcher(pairs, decoder, Settings(prefetch_radius=0))
    for _ in range(5):
        prefetcher.request(0)      # in-flight de-duplication
    _drain(qt_app, prefetcher, 1)
    prefetcher.request(0)
    prefetcher.shutdown()
    assert len(decoder.calls) == 1


def test_prefetch_warms_the_neighbours_of_the_cursor(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 10)
    decoder = FakeDecoder()
    prefetcher = PreviewPrefetcher(pairs, decoder, Settings(prefetch_radius=2))
    prefetcher.request(5)
    prefetcher.prefetch_around(5)
    _drain(qt_app, prefetcher, 5)
    prefetcher.shutdown()
    warmed = {p.name for p in decoder.calls}
    assert {f"IMG_{i:04d}.NEF" for i in (3, 4, 5, 6, 7)} <= warmed
    assert "IMG_0009.NEF" not in warmed


def test_prefetch_does_not_run_off_either_end(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 3)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=5))
    prefetcher.prefetch_around(0)
    prefetcher.prefetch_around(2)
    _drain(qt_app, prefetcher, 3)
    prefetcher.shutdown()
    assert prefetcher.request(-1) is None and prefetcher.request(99) is None


def test_a_failing_frame_reports_an_error_instead_of_killing_the_worker(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 2)
    decoder = FakeDecoder(fail_on={"IMG_0000.NEF"})
    prefetcher = PreviewPrefetcher(pairs, decoder, Settings(prefetch_radius=0))
    prefetcher.request(0)
    prefetcher.request(1)
    _drain(qt_app, prefetcher, 2)
    assert "boom" in prefetcher.request(0).error
    assert prefetcher.request(1).error is None    # the good frame still works
    prefetcher.shutdown()


# ---- sidecar writes performed by the hotkeys ---------------------------

def test_update_sidecar_preserves_the_fields_it_was_not_asked_to_change(tmp_path):
    """Star a frame then reject it: the stars must survive."""
    image = tmp_path / "IMG_0001.NEF"
    image.write_bytes(b"raw")
    update_sidecar(image, rating=4)
    update_sidecar(image, pick="reject")
    result = read_sidecar(image)
    assert result.rating == 4 and result.pick == "reject"


def test_update_sidecar_rejects_unknown_fields(tmp_path):
    image = tmp_path / "IMG_0002.NEF"
    image.write_bytes(b"raw")
    with pytest.raises(AttributeError):
        update_sidecar(image, not_a_field=1)


def test_update_sidecar_keeps_the_score_written_by_scoring(tmp_path):
    image = tmp_path / "IMG_0003.NEF"
    image.write_bytes(b"raw")
    write_sidecar(image, SidecarData(rating=2, label="Green", pick="pick", score=87.5))
    update_sidecar(image, rating=5)
    result = read_sidecar(image)
    assert result.score == pytest.approx(87.5) and result.label == "Green"
    assert result.pick == "pick" and result.rating == 5


# ---- rotation, as a coordinate mapping ---------------------------------

def test_a_display_crop_matches_rotating_the_whole_array(qt_app):
    """Rotation is applied to the viewport-sized crop, never to the source.

    At 1:1 the source is the full decode — a rot90 copy of 63MB per repaint
    is precisely the UI-thread image maths this project exists to avoid. So
    the rect is mapped instead, and this pins the mapping against the
    obvious-but-unaffordable implementation.
    """
    from photocull.ui.image_view import crop_display_region, rotated_size

    source = np.random.default_rng(3).integers(0, 255, (7, 11, 3), dtype=np.uint8)
    for turns in range(4):
        whole = np.rot90(source, (4 - turns) % 4)          # the display array
        height, width = whole.shape[:2]
        assert (width, height) == rotated_size(source.shape[1], source.shape[0], turns)
        for rect in [(0, 0, width, height), (1, 2, 3, 4), (2, 0, 5, 3)]:
            left, top, crop_width, crop_height = rect
            expected = whole[top:top + crop_height, left:left + crop_width]
            assert np.array_equal(crop_display_region(source, rect, turns), expected)


# ---- continuous zoom ---------------------------------------------------

def _view_with_frame(width=400, height=300, full=(4000, 3000)):
    from photocull.ui.image_view import ImageView
    view = ImageView()
    view.resize(800, 600)
    view.set_frame(np.zeros((height, width, 3), dtype=np.uint8), None, full)
    return view


def test_zoom_is_continuous_rather_than_a_toggle(qt_app):
    view = _view_with_frame()
    assert not view.zoomed and view.zoom_label() == "fit"

    view.zoom_by(1)
    first = view.zoom
    view.zoom_by(1)
    assert view.zoom > first          # any level, not just 100%
    assert view.zoom_label().endswith("%")

    view.set_zoom(2.5)
    assert view.zoom_label() == "250%"


def test_z_means_exactly_one_to_one_even_when_fit_is_a_magnification(qt_app):
    """A small frame is displayed larger than 100% by fit, so 1:1 is a step
    *down* — and Z still has to mean 1:1, or it silently does nothing."""
    view = _view_with_frame(width=40, height=30, full=(40, 30))
    assert view._fit_zoom() > 1.0
    view.set_zoomed(True)
    assert view.zoom == 1.0


def test_wheeling_out_lands_back_on_fit(qt_app):
    view = _view_with_frame()
    view.set_zoom(4.0)
    for _ in range(20):
        view.zoom_by(-1)
    assert not view.zoomed and view.zoom_label() == "fit"


def test_zoom_holds_the_point_under_the_cursor(qt_app):
    """Zooming at the middle when you are pointing at a corner means
    chasing the picture around with the mouse."""
    from PySide6.QtCore import QPoint

    view = _view_with_frame()
    view.set_zoom(1.0)
    view._center = [0.5, 0.5]
    anchor = QPoint(700, 120)          # well off-centre
    before = view._image_point_at(anchor)
    view.set_zoom(3.0, anchor)
    after = view._image_point_at(anchor)
    assert before is not None and after is not None
    assert after[0] == pytest.approx(before[0], abs=0.01)
    assert after[1] == pytest.approx(before[1], abs=0.01)


def test_zoom_never_exceeds_its_ceiling(qt_app):
    from photocull.ui.image_view import MAX_ZOOM
    view = _view_with_frame()
    for _ in range(60):
        view.zoom_by(1)
    assert view.zoom == MAX_ZOOM


def test_the_preview_stands_in_until_the_zoom_outgrows_it(qt_app):
    """Cropping the full-res array at every level would put a 63MB copy in
    the paint path for magnifications the preview already covers."""
    view = _view_with_frame(width=1000, height=750, full=(4000, 3000))
    view.set_full_image(np.zeros((3000, 4000, 3), dtype=np.uint8))

    view.set_zoom(0.1)                         # far below preview resolution
    source, _scale = view._zoom_source()
    assert source is view._preview

    view.set_zoom(1.0)
    source, scale = view._zoom_source()
    assert source is view._full and scale == 1.0


# ---- settings that take effect --------------------------------------

def test_changing_a_measurement_setting_drops_what_it_invalidates(qt_app, tmp_path):
    """Without this a changed threshold appears to do nothing: every frame
    on screen was measured under the old one and the cache hands it back."""
    pairs = _pairs(tmp_path, 2)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher.request(0)
    _drain(qt_app, prefetcher, 1)
    assert prefetcher.get_cached(0) is not None

    prefetcher.apply_settings(Settings(shadow_clip_value=40), invalidate=True)
    assert prefetcher.get_cached(0) is None
    prefetcher.shutdown()


def test_settings_that_change_nothing_measurable_keep_the_cache(qt_app, tmp_path):
    pairs = _pairs(tmp_path, 2)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher.request(0)
    _drain(qt_app, prefetcher, 1)

    prefetcher.apply_settings(Settings(review_queue_blur_threshold=50), invalidate=False)
    assert prefetcher.get_cached(0) is not None
    prefetcher.shutdown()


def test_a_decode_already_running_when_settings_change_is_discarded(qt_app, tmp_path):
    """It was measured against the settings the user has just left behind,
    so caching it would show the old answer under the new setting."""
    pairs = _pairs(tmp_path, 1)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher.request(0)                       # in flight
    prefetcher.apply_settings(Settings(preview_max_edge=1280), invalidate=True)
    _drain(qt_app, prefetcher, 1)
    assert prefetcher.get_cached(0) is None     # the stale result was dropped
    prefetcher.shutdown()


def test_the_result_says_which_half_of_the_pair_it_decoded(qt_app, tmp_path):
    from photocull.decode.preview import RAW_PREVIEW

    pairs = _pairs(tmp_path, 1)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher.request(0)
    _drain(qt_app, prefetcher, 1)
    result = prefetcher.request(0)
    assert result.source is not None and result.source.kind == RAW_PREVIEW
    assert result.source.label == "RAW preview"
    prefetcher.shutdown()


def test_eye_detection_is_not_run_unless_it_is_turned_on(qt_app, tmp_path):
    """It is the only feature that touches the network, so it must not
    happen to someone who never asked for it."""
    pairs = _pairs(tmp_path, 1)
    prefetcher = PreviewPrefetcher(pairs, FakeDecoder(), Settings(prefetch_radius=0))
    prefetcher._eyes = None      # any use of it would raise
    prefetcher.request(0)
    _drain(qt_app, prefetcher, 1)
    assert prefetcher.request(0).error is None
    prefetcher.shutdown()



# ---- the clipping overlay and the 1:1 view ------------------------------

def test_the_overlay_no_longer_blocks_the_full_decode(qt_app):
    """The reported bug: with J on, zooming never reached the RAW.

    `_zoom_source` refused the full decode whenever the overlay was on,
    because the only overlay that existed was the one painted onto the
    preview in the worker. So the 1:1 view was silently capped at preview
    resolution, and the clipping you were shown was the camera JPEG's while
    the review queue was quoting the RAW's.
    """
    view = _view_with_frame(width=1000, height=750, full=(4000, 3000))
    view.set_full_image(np.zeros((3000, 4000, 3), dtype=np.uint8))
    view.set_overlay_enabled(True)

    view.set_zoom(1.0)
    source, scale = view._zoom_source()
    assert source is view._full and scale == 1.0
    assert view.showing_full_decode()


def test_the_1_to_1_overlay_measures_the_decode_not_the_preview(qt_app):
    """The point of letting it through: at 1:1 the overlay has to describe
    the pixels being painted. A preview that is clean and a decode that is
    blown must not paint the same thing."""
    from photocull.scoring.exposure import HIGHLIGHT_OVERLAY_COLOR

    view = _view_with_frame(width=1000, height=750, full=(4000, 3000))
    view.set_full_image(np.full((3000, 4000, 3), 255, dtype=np.uint8))
    view.set_overlay_enabled(True)
    view.set_zoom(1.0)

    painted = view.grab().toImage()
    middle = painted.pixelColor(painted.width() // 2, painted.height() // 2)
    assert (middle.red(), middle.green(), middle.blue()) == HIGHLIGHT_OVERLAY_COLOR


def test_the_preview_overlay_is_still_the_precomputed_one(qt_app):
    """Below preview resolution nothing changed, and it must not: composing
    the overlay per repaint at fit size was measured slower than the worker
    doing it once."""
    view = _view_with_frame(width=1000, height=750, full=(4000, 3000))
    overlay = np.full((750, 1000, 3), 7, dtype=np.uint8)
    view.set_frame(view._preview, overlay, (4000, 3000))
    view.set_full_image(np.zeros((3000, 4000, 3), dtype=np.uint8))
    view.set_overlay_enabled(True)

    view.set_zoom(0.1)
    source, _scale = view._zoom_source()
    assert source is overlay


# ---- the preview cache holds one entry per source -----------------------

def test_the_cache_keeps_one_entry_per_preview_source(qt_app, tmp_path):
    """Three sources are three different pictures of the same file. They
    shared one key, so changing source had to throw the whole cache away —
    and a frame the screening pass developed could not be kept beside the
    camera preview of it."""
    from dataclasses import replace

    pair = ImagePair(raw_path=tmp_path / "a.NEF", jpeg_path=None)
    prefetcher = PreviewPrefetcher([pair], FakeDecoder(), Settings())
    embedded = prefetcher.cache_key(pair)

    prefetcher.apply_settings(
        replace(prefetcher.settings, raw_preview_source="full_decode"), False
    )
    assert prefetcher.cache_key(pair) != embedded
    assert set(prefetcher.keys_for(pair)) >= {embedded, prefetcher.cache_key(pair)}


# ---- face boxes ---------------------------------------------------------

def test_a_face_box_maps_into_display_space_and_back_at_every_rotation():
    """The forward mapping is only believable against the one already in
    use, so it is pinned by round-tripping rather than by re-reading it.

    Landing inside the frame is not evidence: all four rotations land
    inside the frame. Only the round trip distinguishes them.
    """
    from photocull.ui.image_view import (
        display_rect_for_source_rect, source_rect_for_display_rect,
    )

    for width, height in ((100, 50), (2560, 1705), (37, 91)):
        for turns in range(4):
            for rect in ((0, 0, 10, 5), (5, 7, 20, 11),
                         (width - 12, height - 9, 12, 9), (0, 0, width, height)):
                display = display_rect_for_source_rect(rect, width, height, turns)
                assert source_rect_for_display_rect(
                    display, width, height, turns) == rect
                # And it must land inside the *rotated* frame, which is
                # where the painter will put it.
                display_width, display_height = (
                    (height, width) if turns % 2 else (width, height)
                )
                assert 0 <= display[0] and 0 <= display[1]
                assert display[0] + display[2] <= display_width
                assert display[1] + display[3] <= display_height


def test_a_face_box_turns_with_the_picture():
    """A quarter turn clockwise sends the top-left corner to the top-right,
    and the box has to go with it or it outlines somebody else."""
    from photocull.ui.image_view import display_rect_for_source_rect

    # A box in the top-left tenth of a 100x50 frame.
    turned = display_rect_for_source_rect((0, 0, 10, 5), 100, 50, 1)
    # The display is now 50 wide; the box must sit against its right edge.
    assert turned == (45, 0, 5, 10)
    assert turned[0] + turned[2] == 50


def test_face_boxes_are_only_drawn_when_the_setting_is_on():
    """They are drawn over the photograph, and culling is looking at the
    photograph. Off must mean nothing is painted over it."""
    QApplication.instance() or QApplication([])
    view = _view_with_frame()
    view.set_faces((((1, 2, 3, 4), "0.90", False),))
    assert view.show_face_boxes is False
    view.set_face_boxes_visible(True)
    assert view.show_face_boxes is True
    view.set_face_boxes_visible(False)
    assert view.show_face_boxes is False


def test_a_flagged_face_uses_the_same_threshold_as_the_review_queue():
    """An amber box on a frame the queue did not flag would be two answers
    to one question."""
    from photocull.config import Settings
    from photocull.scoring.eyes import FaceResult
    from photocull.ui.main_window import MainWindow
    from photocull.ui.prefetch import PreviewResult

    settings = Settings(review_queue_eye_open_threshold=0.62)
    face = FaceResult(
        eye_open=0.90, face_count=2, face_box=(0, 0, 9, 9),
        eye_open_all=(0.90, 0.40), face_boxes=((0, 0, 9, 9), (20, 0, 8, 8)),
    )
    result = PreviewResult(rgb=None, metadata={}, face=face)

    window = MainWindow.__new__(MainWindow)
    window.settings = settings
    outlines = window._face_outlines(result)

    assert [flagged for _box, _label, flagged in outlines] == [False, True]
    assert [label for _box, label, _flagged in outlines] == ["0.90", "0.40"]


def test_a_job_whose_window_has_gone_drops_its_result_instead_of_raising(tmp_path):
    """Leaving one shoot for another closes a window while its workers are
    still decoding. PySide then raises "Signal source has been deleted"
    from inside run(), and prints it as an unhandled error in a QRunnable —
    once per in-flight frame, every time you switch.

    The result is measurements of a folder nobody is looking at, and the
    cache that would have held them went with the window, so dropping it is
    correct rather than merely quiet.
    """
    import numpy as np

    from photocull.ui.prefetch import PreviewJob

    class DeadSignals:
        class finished:
            @staticmethod
            def emit(*_args):
                raise RuntimeError("Signal source has been deleted")

    jpeg = tmp_path / "IMG_0001.JPG"
    write_jpeg(jpeg)
    pair = ImagePair(raw_path=None, jpeg_path=jpeg)

    class Decoder0(Decoder):
        name = "stub"

        def extract_preview(self, path):
            return np.zeros((8, 8, 3), dtype=np.uint8)

        def decode_full(self, path, options=None):
            return np.zeros((8, 8, 3), dtype=np.uint8)

    job = PreviewJob(0, "k", pair, Decoder0(), Settings(), DeadSignals())
    job.run()          # must not raise, and must not print


def test_a_real_signal_still_receives_the_result(tmp_path):
    """The guard above is narrow on purpose — it must not swallow the
    ordinary path, or every frame would silently never arrive."""
    import numpy as np

    from photocull.ui.prefetch import PreviewJob

    got = []

    class Signals:
        class finished:
            @staticmethod
            def emit(*args):
                got.append(args)

    jpeg = tmp_path / "IMG_0002.JPG"
    write_jpeg(jpeg)
    pair = ImagePair(raw_path=None, jpeg_path=jpeg)

    class Decoder0(Decoder):
        name = "stub"

        def extract_preview(self, path):
            return np.zeros((8, 8, 3), dtype=np.uint8)

        def decode_full(self, path, options=None):
            return np.zeros((8, 8, 3), dtype=np.uint8)

    PreviewJob(7, "k", pair, Decoder0(), Settings(), Signals()).run()
    assert got and got[0][0] == 7
