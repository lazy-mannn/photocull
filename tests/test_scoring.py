"""Tests for the scoring layer — the parts that don't need real RAW files
or a display, so they run anywhere, including CI.
"""
from datetime import datetime, timedelta

import numpy as np
import pytest
from PIL import Image

from photocull.cache.memory_cache import ByteBudgetLRUCache
from photocull.scoring.blur import blur_score
from photocull.scoring.burst import (
    BurstMember, compute_phash, group_bursts, phash_from_array,
)
from photocull.scoring.composite import (
    ImageScore, flag_for_review, pick_best_in_cluster, review_order,
)
from photocull.scoring.exposure import (
    ClippingConfig, clipping_fractions, clipping_masks, clipping_overlay_rgb,
)


def test_blur_score_sharp_vs_flat():
    rng = np.random.default_rng(0)
    sharp = rng.integers(0, 255, (200, 200), dtype=np.uint8)  # noise = "sharp"
    flat = np.full((200, 200), 128, dtype=np.uint8)           # uniform = "blurry"
    assert blur_score(sharp) > blur_score(flat)


def test_clipping_fractions_detects_blown_highlights():
    image = np.full((100, 100, 3), 255, dtype=np.uint8)
    highlight_frac, shadow_frac = clipping_fractions(image)
    assert highlight_frac == 1.0
    assert shadow_frac == 0.0


def test_burst_grouping_by_time_and_similarity():
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    img_a = Image.new("RGB", (64, 64), (200, 50, 50))
    img_b = Image.new("RGB", (64, 64), (60, 60, 200))  # visually different

    members = [
        BurstMember("a1", base_time, compute_phash(img_a)),
        BurstMember("a2", base_time + timedelta(seconds=1), compute_phash(img_a)),
        BurstMember("b1", base_time + timedelta(seconds=30), compute_phash(img_b)),
    ]
    clusters = group_bursts(members)
    assert len(clusters) == 2
    assert {m.file_id for m in clusters[0]} == {"a1", "a2"}


def test_pick_best_in_cluster_prefers_sharper_less_clipped():
    scores = [
        ImageScore("sharp", blur=200, highlight_clip_frac=0.0, shadow_clip_frac=0.0),
        ImageScore("blurry", blur=20, highlight_clip_frac=0.0, shadow_clip_frac=0.0),
        ImageScore("blown", blur=200, highlight_clip_frac=0.5, shadow_clip_frac=0.0),
    ]
    assert pick_best_in_cluster(scores) == "sharp"


def test_flag_for_review_catches_blur():
    blurry = ImageScore("x", blur=10, highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    assert flag_for_review(blurry, 100, highlight_threshold=0.02, shadow_threshold=0.15)

    clean = ImageScore("y", blur=200, highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    assert not flag_for_review(clean, 100, highlight_threshold=0.02, shadow_threshold=0.15)


def test_highlights_and_shadows_are_budgeted_separately():
    """Summing them against one threshold is what put a whole night shoot
    in the review queue: crushed shadows are normal, blown highlights are
    not, and 3% of each is not the same fault as 6% of either."""
    dark = ImageScore("night", blur=200, highlight_clip_frac=0.0, shadow_clip_frac=0.09)
    assert not flag_for_review(dark, 100, highlight_threshold=0.02, shadow_threshold=0.15)

    blown = ImageScore("sky", blur=200, highlight_clip_frac=0.09, shadow_clip_frac=0.0)
    assert flag_for_review(blown, 100, highlight_threshold=0.02, shadow_threshold=0.15)


def test_review_order_is_worst_first():
    scores = [
        ImageScore("good", blur=300, highlight_clip_frac=0.0, shadow_clip_frac=0.0),
        ImageScore("awful", blur=5, highlight_clip_frac=0.0, shadow_clip_frac=0.0),
        ImageScore("middling", blur=120, highlight_clip_frac=0.0, shadow_clip_frac=0.0),
    ]
    assert review_order(scores) == ["awful", "middling", "good"]


def test_cache_evicts_oldest_when_over_budget():
    cache = ByteBudgetLRUCache(max_bytes=100)
    cache.put("a", "value-a", size_bytes=60)
    cache.put("b", "value-b", size_bytes=60)  # pushes total over budget, evicts "a"
    assert cache.get("a") is None
    assert cache.get("b") == "value-b"


# ---- the shadow-clipping rule ------------------------------------------

def test_a_saturated_colour_is_not_a_crushed_shadow():
    """The bug that made the review queue useless: (180, 3, 90) is a
    saturated colour, not black, but its green channel is below the shadow
    threshold so an any-channel rule counted it as crushed."""
    image = np.array([[[180, 3, 90]]], dtype=np.uint8)
    _highlight, shadow = clipping_fractions(image)
    assert shadow == 0.0

    _h, legacy_shadow = clipping_fractions(image, ClippingConfig(shadow_rule="any"))
    assert legacy_shadow == 1.0    # what it used to report


def test_genuine_black_still_counts_as_crushed():
    image = np.zeros((10, 10, 3), dtype=np.uint8)
    _highlight, shadow = clipping_fractions(image)
    assert shadow == 1.0


def test_a_saturated_colour_is_not_a_blown_highlight():
    """The mirror of the shadow bug, and it was in the shipped defaults.

    These fractions are measured on the camera's 8-bit preview, where a
    saturated colour reaches the threshold in one channel without anything
    being clipped. Under the old any-channel default a blue sky at
    (184, 212, 249) counted as blown, which read 29.1% on a real daylight
    frame whose actual white area was 5.4% — and against a 2% budget that
    flagged every frame with sky in it.
    """
    sky = np.array([[[184, 212, 252]]], dtype=np.uint8)
    highlight, _shadow = clipping_fractions(sky)
    assert highlight == 0.0

    assert clipping_fractions(sky, ClippingConfig(highlight_rule="any"))[0] == 1.0


def test_genuine_white_still_counts_as_blown():
    image = np.full((4, 4, 3), 255, dtype=np.uint8)
    assert clipping_fractions(image)[0] == 1.0


def test_the_any_channel_rule_is_still_available_for_per_channel_warnings():
    """Editors legitimately want to know a single channel is saturated;
    a culler does not. The rule stays configurable for that reason."""
    one_channel = np.array([[[255, 120, 90]]], dtype=np.uint8)
    assert clipping_fractions(one_channel)[0] == 0.0
    assert clipping_fractions(
        one_channel, ClippingConfig(highlight_rule="any")
    )[0] == 1.0


def test_clipping_thresholds_are_configurable():
    image = np.full((4, 4, 3), 200, dtype=np.uint8)
    assert clipping_fractions(image)[0] == 0.0
    loose = ClippingConfig(highlight_value=180)
    assert clipping_fractions(image, loose)[0] == 1.0


def test_overlay_paints_each_clip_type_its_own_colour():
    image = np.array([[[255, 255, 255], [0, 0, 0], [128, 128, 128]]], dtype=np.uint8)
    highlight_mask, shadow_mask = clipping_masks(image)
    painted = clipping_overlay_rgb(image, highlight_mask, shadow_mask)
    assert tuple(painted[0, 0]) != tuple(painted[0, 1])   # the two ends differ
    assert tuple(painted[0, 2]) == (128, 128, 128)        # clean pixel untouched
    assert tuple(image[0, 0]) == (255, 255, 255)          # source not mutated


# ---- burst grouping without hashes -------------------------------------

def test_bursts_group_on_time_alone_before_previews_are_decoded():
    """A folder scan knows timestamps immediately but no pixels, and an
    ungrouped frame is a worse answer than a provisionally grouped one."""
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    members = [
        BurstMember("a", base_time),
        BurstMember("b", base_time + timedelta(milliseconds=260)),
        BurstMember("c", base_time + timedelta(seconds=45)),
    ]
    clusters = group_bursts(members)
    assert [len(c) for c in clusters] == [2, 1]


def _structured_rgb(seed: int) -> np.ndarray:
    """Structure, not a flat fill.

    phash reduces to a DCT and compares coefficients against their median,
    so any uniform image hashes the same as any other uniform image
    whatever its colour — a flat-fill fixture tests nothing.
    """
    rng = np.random.default_rng(seed)
    blocks = rng.integers(0, 255, (8, 8), dtype=np.uint8)
    return np.repeat(np.repeat(blocks, 10, 0), 10, 1)[..., None].repeat(3, axis=2)


def test_a_hash_splits_frames_a_timestamp_would_have_merged():
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    members = [
        BurstMember("a", base_time, phash_from_array(_structured_rgb(1))),
        BurstMember("b", base_time + timedelta(milliseconds=300),
                    phash_from_array(_structured_rgb(2))),
    ]
    assert len(group_bursts(members)) == 2


def test_a_near_identical_frame_stays_in_the_burst():
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    frame = _structured_rgb(3)
    nudged = frame.copy()
    nudged[0, 0] = 255      # a trivial difference must not split the burst
    members = [
        BurstMember("a", base_time, phash_from_array(frame)),
        BurstMember("b", base_time + timedelta(milliseconds=300),
                    phash_from_array(nudged)),
    ]
    assert len(group_bursts(members)) == 1


def test_phash_from_array_matches_the_pil_path_on_small_input():
    image = np.random.default_rng(0).integers(0, 255, (64, 64, 3), dtype=np.uint8)
    assert phash_from_array(image) == compute_phash(Image.fromarray(image))


# ---- sharpness: whole frame vs the sharpest region ---------------------

def test_the_sharpest_region_finds_a_subject_the_whole_frame_average_hides():
    """The measured reason the review queue flagged most of a shoot.

    A portrait at f/1.8 is mostly out-of-focus background by area, so
    whole-frame Laplacian variance condemns a frame whose subject is tack
    sharp. Measured on a 2560px preview with one detailed patch: 2,970
    whole-frame against 84,147 for the sharpest tile.
    """
    import cv2

    from photocull.scoring.blur import measure_sharpness

    rng = np.random.default_rng(11)
    frame = cv2.GaussianBlur(rng.integers(0, 255, (300, 400), dtype=np.uint8), (0, 0), 8)
    soft = measure_sharpness(frame)
    assert soft.best_region < 50          # nothing in the frame is sharp

    frame[100:160, 150:250] = rng.integers(0, 255, (60, 100), dtype=np.uint8)
    sharp = measure_sharpness(frame)
    assert sharp.best_region > sharp.overall * 5
    assert sharp.best_region > soft.best_region * 100


def test_sharpness_survives_a_degenerate_image():
    from photocull.scoring.blur import measure_sharpness
    assert measure_sharpness(np.zeros((0, 0), dtype=np.uint8)).best_region == 0.0
    assert measure_sharpness(np.zeros((1, 1), dtype=np.uint8)).overall == 0.0


# ---- why a frame is in the queue --------------------------------------

def test_every_flag_states_the_measurement_and_the_threshold():
    """A queue of frames with no stated fault is indistinguishable from a
    broken threshold, which is how it read on its first real shoot."""
    from photocull.scoring.composite import ImageScore, flag_reasons

    score = ImageScore("f", blur=10.0, focus=12.0, highlight_clip_frac=0.30,
                       shadow_clip_frac=0.40, eye_open_score=0.1)
    reasons = flag_reasons(score, 100.0, 0.02, 0.15)
    assert [r.code for r in reasons] == ["soft", "blown", "crushed", "eyes"]
    assert "12" in reasons[0].detail and "100" in reasons[0].detail
    assert "30.0%" in reasons[1].detail and "2.0%" in reasons[1].detail


def test_a_clean_frame_has_nothing_to_report():
    from photocull.scoring.composite import ImageScore, flag_reasons
    clean = ImageScore("f", blur=50.0, focus=900.0, highlight_clip_frac=0.0,
                       shadow_clip_frac=0.0)
    assert flag_reasons(clean, 100.0, 0.02, 0.15) == []


def test_flagging_judges_the_sharpest_region_not_the_whole_frame():
    from photocull.scoring.composite import ImageScore, flag_for_review

    subject_sharp = ImageScore("f", blur=22.0, focus=900.0,
                               highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    assert not flag_for_review(subject_sharp, 100.0, 0.02, 0.15)

    nothing_sharp = ImageScore("f", blur=22.0, focus=30.0,
                               highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    assert flag_for_review(nothing_sharp, 100.0, 0.02, 0.15)


# ---- a threshold taken from the shoot ---------------------------------

def test_the_softness_threshold_can_be_derived_from_the_shoot():
    """Sharpness has no absolute scale. On a real folder, sharp frames
    measured from 180 to 3,143 while a correctly exposed star field
    measured 20, and a fixed 100 flagged 34 of 41 frames."""
    from photocull.scoring.composite import ImageScore, suggest_blur_threshold

    scores = [
        ImageScore(str(i), blur=0.0, focus=value, highlight_clip_frac=0.0,
                   shadow_clip_frac=0.0)
        for i, value in enumerate([100, 200, 300, 400, 500])
    ]
    assert suggest_blur_threshold(scores, fraction_of_median=0.35) == 105.0
    assert suggest_blur_threshold([]) is None


def test_the_derived_threshold_flags_only_the_outliers():
    from photocull.scoring.composite import (
        ImageScore, flag_for_review, suggest_blur_threshold,
    )

    values = [900, 950, 1000, 1100, 20]     # one frame that missed focus
    scores = [
        ImageScore(str(i), blur=0.0, focus=v, highlight_clip_frac=0.0,
                   shadow_clip_frac=0.0)
        for i, v in enumerate(values)
    ]
    threshold = suggest_blur_threshold(scores)
    flagged = [s.file_id for s in scores if flag_for_review(s, threshold, 1.0, 1.0)]
    assert flagged == ["4"]


# ---- subject focus ranks, it does not flag ----------------------------

def test_subject_focus_ranks_a_burst_without_moving_the_flagging_threshold():
    """A face region and a grid tile are different areas, so their variances
    are not on one scale — mixing them in a threshold across a shoot would
    compare numbers that do not mean the same thing. Within a burst every
    frame is the same shot, so ranking by the subject is exactly right."""
    from photocull.scoring.composite import ImageScore, pick_best_in_cluster

    background_sharp = ImageScore("background", blur=100.0, focus=5000.0,
                                  subject_focus=40.0, highlight_clip_frac=0.0,
                                  shadow_clip_frac=0.0)
    subject_sharp = ImageScore("subject", blur=100.0, focus=800.0,
                               subject_focus=900.0, highlight_clip_frac=0.0,
                               shadow_clip_frac=0.0)
    assert pick_best_in_cluster([background_sharp, subject_sharp]) == "subject"
    # ...while flagging still uses the frame-wide measure, unchanged.
    assert background_sharp.sharpness() == 5000.0


def test_eyes_open_lift_a_frame_above_an_otherwise_equal_rival():
    from photocull.scoring.composite import ImageScore, pick_best_in_cluster

    blinked = ImageScore("blinked", blur=50.0, focus=500.0, eye_open_score=0.05,
                         highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    open_eyes = ImageScore("open", blur=50.0, focus=500.0, eye_open_score=0.95,
                           highlight_clip_frac=0.0, shadow_clip_frac=0.0)
    assert pick_best_in_cluster([blinked, open_eyes]) == "open"


# ---- eye-open scoring, without needing the model -----------------------

def test_the_eye_score_follows_the_more_closed_eye():
    """One shut eye spoils a portrait, and averaging would hide it behind
    the open one."""
    from photocull.scoring.eyes import _eye_open_from_blendshapes

    class Category:
        def __init__(self, name, score):
            self.category_name, self.score = name, score

    one_eye_shut = [[Category("eyeBlinkLeft", 0.9), Category("eyeBlinkRight", 0.02)]]
    assert _eye_open_from_blendshapes(one_eye_shut, 0) == pytest.approx(0.1)

    both_open = [[Category("eyeBlinkLeft", 0.03), Category("eyeBlinkRight", 0.02)]]
    assert _eye_open_from_blendshapes(both_open, 0) == pytest.approx(0.97)


def test_a_face_with_no_blendshapes_scores_nothing_rather_than_zero():
    """None means "not measured"; 0.0 would mean "eyes shut", and the
    difference decides whether the frame gets flagged."""
    from photocull.scoring.eyes import _eye_open_from_blendshapes
    assert _eye_open_from_blendshapes([], 0) is None
    assert _eye_open_from_blendshapes([[]], 0) is None


def test_both_models_ship_with_the_app_and_need_no_network(tmp_path):
    """Eye detection has to work on a machine that has never been online.

    Both models live inside the package. The download path is kept only for
    a source checkout with the files missing, and it must still refuse to
    reach the network unasked — `download=False` may never write anything.
    """
    from photocull.scoring.eyes import (
        BUNDLED_MODELS, FINDER_FILENAME, MODEL_FILENAME,
        ensure_finder, ensure_model,
    )

    for name in (MODEL_FILENAME, FINDER_FILENAME):
        shipped = BUNDLED_MODELS / name
        assert shipped.exists(), f"{name} must ship with the package"
        assert shipped.stat().st_size > 0

    # Found without a config directory, without a network, and without
    # writing anything into the config directory it was handed.
    assert ensure_model(tmp_path, download=False) == BUNDLED_MODELS / MODEL_FILENAME
    assert ensure_finder(tmp_path, download=False) == BUNDLED_MODELS / FINDER_FILENAME
    assert not (tmp_path / "models").exists()


def test_a_missing_bundled_model_still_refuses_to_fetch_unasked(tmp_path, monkeypatch):
    """The download is a fallback for a source checkout, not a default.

    Turning eye detection on must never be the thing that makes the app
    reach the network by surprise.
    """
    import photocull.scoring.eyes as eyes

    monkeypatch.setattr(eyes, "BUNDLED_MODELS", tmp_path / "absent")
    assert eyes.ensure_model(tmp_path, download=False) is None
    assert eyes.ensure_finder(tmp_path, download=False) is None
    assert not (tmp_path / "models").exists()


# ---- a face found sideways has to come back in the right place ---------

def test_unrotate_box_matches_numpy():
    """Prove the mapping with content, not bounds.

    A box that merely lands inside the frame is not evidence: all four
    rotations do that. So a marked rectangle is rotated with np.rot90, its
    bounds are found in the rotated array, mapped back, and compared with
    where the marker actually is.
    """
    import numpy as np

    from photocull.scoring.eyes import unrotate_box

    rng = np.random.default_rng(20240826)
    for turns in (0, 1, 2, 3):
        for _ in range(50):
            height, width = (int(v) for v in rng.integers(20, 60, size=2))
            source = np.zeros((height, width), dtype=np.uint8)
            x, y = int(rng.integers(0, width - 5)), int(rng.integers(0, height - 5))
            box_w = int(rng.integers(2, width - x))
            box_h = int(rng.integers(2, height - y))
            source[y:y + box_h, x:x + box_w] = 255

            turned = np.rot90(source, turns)
            rows, cols = np.nonzero(turned)
            in_turned = (int(cols.min()), int(rows.min()),
                         int(cols.max() - cols.min() + 1),
                         int(rows.max() - rows.min() + 1))

            assert unrotate_box(
                in_turned, turned.shape[1], turned.shape[0], turns
            ) == (x, y, box_w, box_h)


def test_an_upright_frame_is_not_turned_and_a_sideways_one_is():
    """The retry must not cost a frame that was already the right way up —
    it runs on every frame with nobody in it, which is most of a shoot.

    It is still here because YuNet is upright-only: rotated 90, 180 or 270
    degrees it finds nothing at all, measured on two real frames at every
    angle. A body that writes no orientation tag (the D5600 writes none,
    ever) hands us portraits still lying on their side.
    """
    import numpy as np

    from photocull.scoring.eyes import ROTATION_RETRIES, EyeOpenDetector

    frame = np.arange(40 * 60 * 3, dtype=np.uint8).reshape(40, 60, 3)
    attempts: list[int] = []

    class OneAngleDetector(EyeOpenDetector):
        """Finds a face only at `found_at` quarter-turns."""

        def __init__(self, found_at: int | None):
            self.found_at = found_at
            self.max_faces = 4
            self._local = None

        def _turns_of(self, candidate):
            return next(
                k for k in (0, 1, 2, 3)
                if np.array_equal(candidate, np.rot90(frame, k))
            )

        def _find(self, candidate, cv2):
            turns = self._turns_of(candidate)
            attempts.append(turns)
            return [(1, 2, 3, 4)] if turns == self.found_at else []

        def _score(self, candidate, box):
            return 0.9

    attempts.clear()
    upright = OneAngleDetector(found_at=0).detect(frame)
    assert upright is not None and upright.found_at_turns == 0
    assert attempts == [0]                      # stops as soon as it succeeds

    attempts.clear()
    sideways = OneAngleDetector(found_at=1).detect(frame)
    assert sideways is not None and sideways.found_at_turns == 1
    assert attempts == [0, 1]

    attempts.clear()
    assert OneAngleDetector(found_at=None).detect(frame) is None
    assert attempts == [0, *ROTATION_RETRIES]


def test_the_scoop_is_generous_and_the_filter_is_the_strict_one():
    """Two thresholds doing opposite jobs, and they must not be swapped.

    YuNet scoops generously; the landmarker decides what was really a face.
    Both numbers were measured, not assumed. At the landmarker's own default
    of 0.5 a YuNet box on a patch of clothing produced blendshapes and
    scored 0.55 — below the closed-eyes threshold, so a false face would
    have flagged a keeper. At 0.85 the filter starts rejecting real faces.
    0.7 was the only value correct on all five known frames at every scoop.
    """
    from photocull.scoring.eyes import (
        DEFAULT_DETECT_CONFIDENCE, VERIFY_CONFIDENCE,
    )

    assert DEFAULT_DETECT_CONFIDENCE <= 0.7, "the scoop must stay generous"
    assert VERIFY_CONFIDENCE > 0.5, "0.5 is the default that let trousers through"
    assert VERIFY_CONFIDENCE < 0.85, "0.85 starts rejecting real faces"
    assert VERIFY_CONFIDENCE > DEFAULT_DETECT_CONFIDENCE, (
        "the filter has to be stricter than the scoop, or it filters nothing"
    )


def test_the_face_confidence_setting_reaches_the_detector():
    """A setting nothing reads is a setting that does not work."""
    from pathlib import Path

    from photocull.scoring.eyes import EyeOpenDetector

    assert EyeOpenDetector(Path("a"), Path("b"), 10, "normal", 0.42).confidence == 0.42
    # Clamped, so a hand-edited settings file cannot ask for nonsense.
    assert EyeOpenDetector(Path("a"), Path("b"), 10, "normal", 5.0).confidence <= 1.0
    assert EyeOpenDetector(Path("a"), Path("b"), 10, "normal", -1.0).confidence > 0


def test_every_search_depth_is_named_in_the_settings_panel():
    """A depth with no label is a depth nobody can choose, and the combo
    box is populated from the labels rather than from the sizes."""
    from photocull.scoring.eyes import (
        DEFAULT_SEARCH_DEPTH, EYE_SEARCH_DEPTH_LABELS, SEARCH_SIZES,
    )

    assert set(EYE_SEARCH_DEPTH_LABELS) == set(SEARCH_SIZES)
    assert DEFAULT_SEARCH_DEPTH in SEARCH_SIZES
    # Coarse to fine, so a bigger number really does mean "look harder".
    assert list(SEARCH_SIZES.values()) == sorted(SEARCH_SIZES.values())


def test_faces_are_reported_largest_first():
    """`eye_open_all[0]` is the number the panel shows, and it has to be
    the subject's — the person the photograph is of."""
    import numpy as np

    from photocull.scoring.eyes import EyeOpenDetector

    class Stub(EyeOpenDetector):
        def __init__(self):
            self.max_faces = 10
            self._local = None

        def _find(self, frame, cv2):
            return sorted(
                [(0, 0, 10, 10), (50, 0, 40, 40), (20, 0, 25, 25)],
                key=lambda b: -(b[2] * b[3]),
            )

        def _score(self, frame, box):
            return box[2] / 100        # so the score identifies the box

    found = Stub().detect(np.zeros((80, 100, 3), dtype=np.uint8))
    assert found is not None
    assert [box[2] for box in found.face_boxes] == [40, 25, 10]
    assert found.eye_open == pytest.approx(0.40)        # the largest
    assert found.worst_eye_open == pytest.approx(0.10)  # the smallest


def test_a_face_that_could_not_be_scored_does_not_become_a_face_at_zero():
    """A face the landmarker declined to judge is "not measured", not "eyes
    shut". Scoring it 0 would flag the frame for a face nothing looked at."""
    import numpy as np

    from photocull.scoring.eyes import EyeOpenDetector

    class Stub(EyeOpenDetector):
        def __init__(self):
            self.max_faces = 10
            self._local = None

        def _find(self, frame, cv2):
            return [(0, 0, 40, 40), (50, 0, 20, 20)]

        def _score(self, frame, box):
            return 0.8 if box[2] == 40 else None

    found = Stub().detect(np.zeros((80, 100, 3), dtype=np.uint8))
    assert found is not None
    assert found.eye_open_all == (pytest.approx(0.8),)
    assert found.face_count == 1
    assert len(found.face_boxes) == 1


def test_the_crop_handed_to_the_landmarker_stays_inside_the_frame():
    """It is widened around the box so the face is not cut off, and a face
    against the edge of the frame must not index outside the array."""
    import numpy as np

    from photocull.scoring.eyes import CROP_PADDING, _padded_crop

    frame = np.zeros((80, 100, 3), dtype=np.uint8)
    middle = _padded_crop(frame, (40, 30, 20, 20), CROP_PADDING)
    assert middle is not None
    assert middle.shape[0] > 20 and middle.shape[1] > 20   # actually widened

    for box in ((0, 0, 20, 20), (80, 60, 20, 20), (95, 75, 10, 10)):
        crop = _padded_crop(frame, box, CROP_PADDING)
        assert crop is not None and crop.size > 0

    assert _padded_crop(frame, (200, 200, 10, 10), CROP_PADDING) is None


# ---- the eye threshold, pinned to what was actually measured -----------

def test_the_eye_threshold_separates_the_scores_a_real_shoot_produced():
    """These ten numbers came off a real two-body shoot, checked frame by
    frame against whether the eyes were open. The first threshold here was
    0.3, on the assumption that a shut eye drives the blink blendshape to
    1.0; it does not, so nothing could ever be flagged. If a future change
    moves the threshold back below 0.62 this test says what breaks."""
    from photocull.config import Settings
    from photocull.scoring.composite import ImageScore, flag_reasons

    closed = [0.54, 0.56, 0.61, 0.62]
    open_eyed = [0.73, 0.76, 0.77, 0.79, 0.88, 0.99]
    threshold = Settings().review_queue_eye_open_threshold

    def flagged_for_eyes(eye_open: float) -> bool:
        score = ImageScore(file_id="f", blur=500.0, focus=500.0,
                           highlight_clip_frac=0.0, shadow_clip_frac=0.0,
                           eye_open_score=eye_open)
        return any(r.code == "eyes" for r in
                   flag_reasons(score, 0.0, 0.02, 0.15, threshold))

    assert all(flagged_for_eyes(v) for v in closed)
    assert not any(flagged_for_eyes(v) for v in open_eyed)


def test_a_frame_with_no_face_is_never_flagged_for_eyes():
    """No face is not a closed eye. Every failure path in the detector
    returns None, and a frame with no eye score has to be judged on its
    other measurements exactly as it was before the feature existed."""
    from photocull.scoring.composite import ImageScore, flag_reasons

    score = ImageScore(file_id="f", blur=500.0, focus=500.0,
                       highlight_clip_frac=0.0, shadow_clip_frac=0.0,
                       eye_open_score=None)
    assert [r.code for r in flag_reasons(score, 0.0, 0.02, 0.15)] == []


def test_every_face_is_scored_and_the_largest_leads():
    """The subject is the largest face, and the rest follow it in size
    order, so `eye_open_all[0]` is always the number the panel shows."""
    from photocull.scoring.eyes import FaceResult

    found = FaceResult(eye_open=0.82, face_count=3, face_box=(0, 0, 9, 9),
                       eye_open_all=(0.82, 0.71, 0.34))
    assert found.eye_open == 0.82           # the subject
    assert found.worst_eye_open == 0.34     # whoever blinked, wherever they are


def test_one_face_makes_subject_and_worst_the_same_number():
    """The default reading must not change on a portrait, which is most of
    a shoot — turning on "judge every face" should do nothing to them."""
    from photocull.scoring.eyes import FaceResult

    found = FaceResult(eye_open=0.55, face_count=1, face_box=(0, 0, 9, 9),
                       eye_open_all=(0.55,))
    assert found.worst_eye_open == found.eye_open


