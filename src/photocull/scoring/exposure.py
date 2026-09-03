"""Clipping / exposure scoring from pixel values.

Both clip types default to **all channels**, and both defaults were set by
measuring a real shoot rather than by reasoning about what clipping means.

The reasoning said "any channel" for highlights: one channel at 255 is
unrecoverable data loss even when the other two are fine. That is true of
raw sensor data, and wrong here — these fractions are measured on the
camera's own 8-bit preview, where a saturated colour reaches 250 in one
channel without anything being clipped at all. Measured on a real folder:

| frame | any channel | all channels | what the difference was |
|---|---|---|---|
| daylight, blue sky | 29.1% | 5.4% | mean (184, 212, 249) — sky, not white |
| warm sunlit portrait | 9.5% | 1.5% | mean (248, 226, 206) — skin |
| genuinely blown | 15.5% | 14.6% | mean (247, 235, 232) — actually white |

Against a 2% budget the any-channel rule flagged every frame with sky in
it. Shadows had already been through exactly this: under "any", a
saturated colour like (180, 3, 90) counts as crushed black because its
green channel is low, which read 20-50% shadow-clipped on a night shoot
where the all-channels figure was 0-9%.

Both rules and both thresholds stay configurable, because "clipped" is a
judgement call that depends on the body and on how the preview was
rendered — an editor watching for per-channel saturation genuinely wants
"any". See `Settings.clipping_config()`.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

HIGHLIGHT_CLIP_VALUE = 250   # near-max for 8-bit preview data
SHADOW_CLIP_VALUE = 5

ANY_CHANNEL = "any"
ALL_CHANNELS = "all"

# Overlay colours. Deliberately not pure red/blue: a pure-red overlay is
# invisible against a blown red highlight, which is the pixel it is
# warning about.
HIGHLIGHT_OVERLAY_COLOR = (255, 40, 40)
SHADOW_OVERLAY_COLOR = (60, 120, 255)


@dataclass(frozen=True)
class ClippingConfig:
    """What counts as clipped. See the module docstring for why the two
    rules differ by default."""
    highlight_value: int = HIGHLIGHT_CLIP_VALUE
    shadow_value: int = SHADOW_CLIP_VALUE
    highlight_rule: str = ALL_CHANNELS
    shadow_rule: str = ALL_CHANNELS


DEFAULT_CLIPPING = ClippingConfig()


def _fold_channels(channel_mask: np.ndarray, rule: str) -> np.ndarray:
    """Fold an (H, W, 3) boolean mask down to (H * W,) by OR or AND.

    Runs on every frame, so it is written for speed rather than brevity:
    compare the whole buffer once, then fold the three channels together
    with column ops. `np.any(..., axis=-1)` and `max(axis=-1)` both reduce
    over a length-3 strided axis, which numpy handles badly — measured
    122ms and 169ms respectively on a 4MP preview, against 11ms here.
    """
    flat = channel_mask.reshape(-1, channel_mask.shape[-1])
    combined = flat[:, 0].copy()
    for channel in range(1, flat.shape[1]):
        if rule == ALL_CHANNELS:
            combined &= flat[:, channel]
        else:
            combined |= flat[:, channel]
    return combined


def clipping_masks(
    rgb_image: np.ndarray,
    config: ClippingConfig = DEFAULT_CLIPPING,
) -> tuple[np.ndarray, np.ndarray]:
    """(highlight_mask, shadow_mask), each a boolean (H, W).

    Separate masks rather than one combined one, so the overlay can show
    *which* end a pixel is stuck at — a blown highlight and a crushed
    shadow need different fixes and the overlay is useless if it can't
    tell you which you're looking at.
    """
    height, width = rgb_image.shape[:2]
    highlights = _fold_channels(rgb_image >= config.highlight_value, config.highlight_rule)
    shadows = _fold_channels(rgb_image <= config.shadow_value, config.shadow_rule)
    return highlights.reshape(height, width), shadows.reshape(height, width)


def clipping_fractions(
    rgb_image: np.ndarray,
    config: ClippingConfig = DEFAULT_CLIPPING,
) -> tuple[float, float]:
    """Returns (highlight_clipped_fraction, shadow_clipped_fraction), each 0-1."""
    total_pixels = rgb_image.shape[0] * rgb_image.shape[1]
    if total_pixels == 0:
        return (0.0, 0.0)
    highlights, shadows = clipping_masks(rgb_image, config)
    return (
        float(np.count_nonzero(highlights)) / total_pixels,
        float(np.count_nonzero(shadows)) / total_pixels,
    )


def clipping_overlay_rgb(
    rgb_image: np.ndarray,
    highlight_mask: np.ndarray,
    shadow_mask: np.ndarray,
) -> np.ndarray:
    """A copy of the preview with clipped pixels painted.

    Costs ~15ms and one extra 13MB buffer on a 2560px preview, which is
    why it is built in the prefetch worker and cached rather than composed
    during paint. Compositing at display resolution instead was measured
    *slower* (21.8ms), because downscaling the two masks costs more than
    the full-resolution assignment it was meant to avoid.
    """
    painted = rgb_image.copy()
    painted[highlight_mask] = HIGHLIGHT_OVERLAY_COLOR
    painted[shadow_mask] = SHADOW_OVERLAY_COLOR
    return painted


# ---- histograms -------------------------------------------------------

# Here rather than beside the widget that draws them. They are numpy over
# the same pixels the clipping counts are taken from, and the headless
# scan needs them without importing Qt — which a module under `ui/` drags
# in whether or not a window is ever opened.

BINS = 256


def channel_histograms(rgb_image: np.ndarray) -> np.ndarray:
    """(3, BINS) counts for R, G, B.

    np.bincount per channel rather than np.histogram: the data is already
    uint8, so the bins are known and the extra generality costs time on
    every frame.
    """
    if rgb_image is None or rgb_image.ndim != 3 or rgb_image.shape[2] < 3:
        return np.zeros((3, BINS), dtype=np.int64)
    return np.stack([
        np.bincount(rgb_image[:, :, channel].ravel(), minlength=BINS)[:BINS]
        for channel in range(3)
    ])


def normalize_for_display(histograms: np.ndarray) -> np.ndarray:
    """Scale to 0-1 against a high percentile rather than the true maximum.

    A single spike — a blown sky, a black backdrop — otherwise flattens
    the rest of the curve into the baseline and the histogram stops
    telling you anything about the midtones.
    """
    if histograms.size == 0:
        return histograms.astype(np.float64)

    interior = histograms[:, 1:-1]  # ignore the 0 and 255 spikes when scaling
    # The percentile is what handles a normal photo, where it sits just
    # below the tallest interior bin and shrugs off one or two outliers.
    # It collapses to zero when interior content is sparse, so fall back to
    # the interior maximum — never to the overall maximum first, since that
    # is the clipped spike this function exists to ignore.
    ceiling = float(np.percentile(interior, 99.5)) if interior.size else 0.0
    if ceiling <= 0 and interior.size:
        ceiling = float(interior.max())
    if ceiling <= 0:
        ceiling = float(histograms.max())
    if ceiling <= 0:
        return np.zeros_like(histograms, dtype=np.float64)
    return np.clip(histograms / ceiling, 0.0, 1.0)
