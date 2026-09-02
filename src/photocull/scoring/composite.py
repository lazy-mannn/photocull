"""Combine individual scores into an overall quality score, flag frames for
review, and pick the best frame within a burst cluster.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# Sharpness spans four orders of magnitude — a soft frame measures single
# digits, a detailed one six figures — while clipping is a fraction. Mixing
# them linearly meant exposure stopped mattering the moment the sharpness
# measure changed scale. The log puts sharpness on a 0-125ish scale where
# the clipping penalty is still able to move a frame.
SHARPNESS_LOG_WEIGHT = 25.0
CLIPPING_PENALTY_WEIGHT = 100.0
EYES_OPEN_WEIGHT = 30.0

# Below this, a detected face is judged to have its eyes shut.
#
# Measured, not guessed. On ten faces across a real two-body shoot, eyes
# that are visibly closed and eyes that are visibly open separate cleanly
# but not where you would expect:
#
#     closed   0.54  0.56  0.61  0.62
#     open     0.73  0.76  0.77  0.79  0.88  0.99
#
# This started at 0.3, on the assumption that a shut eye drives MediaPipe's
# blink blendshape to 1.0. It does not — the highest blink seen on a
# properly closed eye was 0.46 — so the flag could not fire on any frame
# ever taken, and three closed-eyed frames of a burst sailed through.
#
# 0.68 sits in the middle of a gap that is only 0.11 wide, so treat it as
# the best available estimate rather than a settled constant: it is
# Settings.review_queue_eye_open_threshold and can be moved per shoot.
EYES_CLOSED_BELOW = 0.68


@dataclass
class ImageScore:
    file_id: str
    blur: float                  # whole-frame Laplacian variance
    highlight_clip_frac: float   # 0-1, lower = better
    shadow_clip_frac: float      # 0-1, lower = better
    eye_open_score: float | None = None  # 0-1, higher = better; None if no faces detected
    # Sharpness of the sharpest region of the frame. None when only the
    # whole-frame measure was taken. This is the one that decides whether a
    # frame missed focus: whole-frame variance is dominated by however much
    # of the picture is out-of-focus background, so a portrait shot wide
    # open scores like a failure however well the eye landed.
    focus: float | None = None
    # Sharpness measured on the detected face, when there was one. Used for
    # ranking rather than for flagging: a face-sized region and a grid tile
    # are different areas, so mixing the two in one threshold across a
    # shoot would compare numbers that are not on the same scale. Within a
    # burst every frame is the same shot, so ranking by it is exactly the
    # "which frame nailed the eye" question.
    subject_focus: float | None = None

    def sharpness(self) -> float:
        """The sharpness number to judge this frame by, for flagging."""
        return self.blur if self.focus is None else self.focus

    def ranking_sharpness(self) -> float:
        """The sharpness to rank this frame by against its rivals."""
        return self.sharpness() if self.subject_focus is None else self.subject_focus

    def composite(self) -> float:
        """Weighted combination — higher is better.

        Starting-point weights; expect to tune them against real shoots.
        """
        score = SHARPNESS_LOG_WEIGHT * math.log10(
            1.0 + max(0.0, self.ranking_sharpness())
        )
        score -= (self.highlight_clip_frac + self.shadow_clip_frac) * CLIPPING_PENALTY_WEIGHT
        if self.eye_open_score is not None:
            score += self.eye_open_score * EYES_OPEN_WEIGHT
        return score


@dataclass
class ReviewReason:
    """Why one frame is in the review queue, in the frame's own numbers.

    The queue was unreadable without this: a list of frames with no stated
    fault is indistinguishable from a broken threshold, which is exactly
    how it was read the first time it ran on a real shoot.
    """
    code: str        # "soft" | "blown" | "crushed" | "eyes"
    summary: str     # short label for a status line
    detail: str      # the measurement and the threshold it failed


def flag_reasons(
    score: ImageScore,
    blur_threshold: float,
    highlight_threshold: float,
    shadow_threshold: float,
    eye_open_threshold: float = EYES_CLOSED_BELOW,
) -> list[ReviewReason]:
    """Every reason this frame would land in the review queue.

    Highlights and shadows get separate thresholds rather than one budget
    for their sum. They are not equivalent faults: a blown highlight is
    lost data at any exposure, while crushed shadows are what a night
    shoot or a low-key portrait is *supposed* to look like. Summing them
    against a single 2% threshold meant a whole dark shoot landed in the
    queue and the queue stopped meaning anything.
    """
    reasons: list[ReviewReason] = []
    sharpness = score.sharpness()
    if sharpness < blur_threshold:
        reasons.append(ReviewReason(
            "soft", "soft",
            f"sharpest area scores {sharpness:.0f}, below the {blur_threshold:.0f} threshold",
        ))
    if score.highlight_clip_frac > highlight_threshold:
        reasons.append(ReviewReason(
            "blown", "blown highlights",
            f"{score.highlight_clip_frac:.1%} of pixels blown, over the "
            f"{highlight_threshold:.1%} budget",
        ))
    if score.shadow_clip_frac > shadow_threshold:
        reasons.append(ReviewReason(
            "crushed", "crushed shadows",
            f"{score.shadow_clip_frac:.1%} of pixels crushed, over the "
            f"{shadow_threshold:.1%} budget",
        ))
    if score.eye_open_score is not None and score.eye_open_score < eye_open_threshold:
        reasons.append(ReviewReason(
            "eyes", "eyes closed",
            f"eye-open score {score.eye_open_score:.2f}, below {eye_open_threshold:.2f}",
        ))
    return reasons


def flag_for_review(
    score: ImageScore,
    blur_threshold: float,
    highlight_threshold: float,
    shadow_threshold: float,
    eye_open_threshold: float = EYES_CLOSED_BELOW,
) -> bool:
    """True if this image should land in the human review queue."""
    return bool(flag_reasons(
        score, blur_threshold, highlight_threshold, shadow_threshold,
        eye_open_threshold,
    ))


def suggest_blur_threshold(
    scores: list[ImageScore],
    fraction_of_median: float = 0.35,
) -> float | None:
    """A softness threshold derived from the shoot in front of you.

    A fixed number cannot work across lenses, sensors and subjects — the
    same 100 that is generous for a landscape flags every frame of a
    portrait session. Taking a fraction of the shoot's own median means
    "much softer than the rest of this shoot", which is the judgement a
    human actually makes. Returns None when there is nothing to learn from.
    """
    values = sorted(s.sharpness() for s in scores)
    if not values:
        return None
    middle = len(values) // 2
    median = (values[middle] if len(values) % 2
              else (values[middle - 1] + values[middle]) / 2.0)
    return round(median * fraction_of_median, 1)


def review_order(scores: list[ImageScore]) -> list[str]:
    """file_ids worst-first, which is the order the review queue walks.

    Worst-first because the point of the queue is to delete the obvious
    failures quickly; anything that survives to the end of the list was
    probably fine anyway.
    """
    return [s.file_id for s in sorted(scores, key=lambda s: s.composite())]


def pick_best_in_cluster(scores: list[ImageScore]) -> str:
    """Returns the file_id of the recommended pick within a burst group."""
    return max(scores, key=lambda s: s.composite()).file_id
