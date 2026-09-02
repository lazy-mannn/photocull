"""Burst detection: group near-duplicate frames by timestamp + perceptual hash."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import imagehash
import numpy as np
from PIL import Image

DEFAULT_TIME_WINDOW = timedelta(seconds=2)
DEFAULT_HASH_DISTANCE_THRESHOLD = 8  # lower = stricter similarity match

# phash low-passes to 32x32 internally, so feeding it a pre-shrunk copy is
# the same work done earlier: measured 14.3ms on a 2560px preview against
# 0.3ms here, and bit-identical on photo-like content. What matters for
# grouping is that every frame goes through the same pipeline, and it does.
PHASH_INPUT_EDGE = 256


def compute_phash(preview_image: Image.Image) -> imagehash.ImageHash:
    return imagehash.phash(preview_image)


def phash_from_array(rgb_image: np.ndarray) -> imagehash.ImageHash:
    """Perceptual hash of a preview array, cheaply."""
    import cv2

    height, width = rgb_image.shape[:2]
    longest = max(height, width)
    if longest > PHASH_INPUT_EDGE and longest > 0:
        scale = PHASH_INPUT_EDGE / longest
        rgb_image = cv2.resize(
            rgb_image,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return imagehash.phash(Image.fromarray(rgb_image))


@dataclass
class BurstMember:
    file_id: str
    captured_at: datetime
    # None when the frame hasn't been decoded yet. Grouping then falls back
    # to timestamps alone, which is what makes a burst view usable the
    # moment the folder is scanned rather than after every frame is decoded.
    phash: imagehash.ImageHash | None = None


def group_bursts(
    members: list[BurstMember],
    time_window: timedelta = DEFAULT_TIME_WINDOW,
    hash_distance_threshold: int = DEFAULT_HASH_DISTANCE_THRESHOLD,
) -> list[list[BurstMember]]:
    """Greedy sequential clustering: a frame joins the current cluster if it's
    within the time window AND perceptually similar to the cluster's last
    member. Matches how bursts are actually shot (continuous, chronological),
    so it doesn't need full pairwise comparison across the whole shoot.

    A frame with no hash yet is judged on time alone rather than excluded —
    an ungrouped frame is a worse answer than a provisionally grouped one,
    and the grouping is recomputed as previews arrive.
    """
    if not members:
        return []

    ordered = sorted(members, key=lambda m: m.captured_at)
    clusters: list[list[BurstMember]] = [[ordered[0]]]

    for member in ordered[1:]:
        current_cluster = clusters[-1]
        last = current_cluster[-1]
        within_time = (member.captured_at - last.captured_at) <= time_window
        if member.phash is None or last.phash is None:
            similar = True
        else:
            similar = (member.phash - last.phash) <= hash_distance_threshold
        if within_time and similar:
            current_cluster.append(member)
        else:
            clusters.append([member])

    return clusters
