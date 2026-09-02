"""Turn an ImagePair into display-oriented RGB pixels.

Sits below ui/ on purpose: choosing between the sibling JPEG and the RAW's
embedded preview, and getting orientation right, is image logic that should
be testable without a display. The prefetch thread is the only caller that
matters for speed.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from photocull.decode.base import (
    PREVIEW_FULL_DECODE, PREVIEW_JPG_SIBLING, Decoder, DecodeError,
)
from photocull.file_pairing import ImagePair


def load_jpeg_rgb(jpeg_path: Path) -> np.ndarray:
    """Load a JPEG as upright RGB.

    exif_transpose is not optional: cameras record portrait frames as
    landscape pixels plus an Orientation tag, and neither PIL nor
    QPixmap applies it on its own.
    """
    try:
        with Image.open(jpeg_path) as image:
            return np.asarray(ImageOps.exif_transpose(image).convert("RGB"))
    except (UnidentifiedImageError, OSError) as e:
        raise DecodeError(f"could not read {Path(jpeg_path).name}: {e}") from e


RAW_PREVIEW = "raw-preview"
RAW_FULL = "raw-full"
JPEG = "jpeg"


@dataclass(frozen=True)
class PreviewSource:
    """Which file the pixels on screen actually came from.

    Worth carrying rather than inferring from the pair: with a RAW+JPEG
    pair either half can end up on screen — by preference, or because the
    preferred one failed and the fallback below quietly took over — and
    "am I looking at the RAW or the JPEG" is a question with different
    answers for sharpness and for colour.
    """
    path: Path
    kind: str            # RAW_PREVIEW | RAW_FULL | JPEG
    fell_back: bool = False   # the preferred source failed and this is the other one

    @property
    def label(self) -> str:
        """What to call these pixels in the window.

        "RAW preview" and "RAW, developed" are both the RAW and are not the
        same thing at all: one is the camera's own JPEG rendering carried
        inside the file, the other is the sensor data developed here. The
        window says which, because they disagree about exposure.
        """
        return {
            RAW_FULL: "RAW, developed",
            RAW_PREVIEW: "RAW preview",
        }.get(self.kind, "JPEG")


def _attempts(pair: ImagePair, raw_preview_source: str) -> list[tuple[Path, str]]:
    """Files to try, in preference order, as (path, how to read it).

    The fast readers stay in the list behind the slow one rather than being
    replaced by it: a RAW that libraw cannot develop should still put the
    camera's own preview on screen instead of stranding the frame, and that
    is the same fallback the other two modes rely on.
    """
    raw, jpeg = pair.raw_path, pair.jpeg_path
    attempts: list[tuple[Path, str]] = []
    if raw is not None and raw_preview_source == PREVIEW_FULL_DECODE:
        attempts.append((raw, RAW_FULL))
    if raw is not None and raw_preview_source != PREVIEW_JPG_SIBLING:
        attempts.append((raw, RAW_PREVIEW))
    if jpeg is not None:
        attempts.append((jpeg, JPEG))
    if raw is not None and raw_preview_source == PREVIEW_JPG_SIBLING:
        attempts.append((raw, RAW_PREVIEW))
    return attempts


def load_preview(
    pair: ImagePair,
    decoder: Decoder,
    raw_preview_source: str = "embedded",
) -> tuple[np.ndarray, PreviewSource]:
    """Fast, display-oriented preview for one pair, and where it came from.

    Falls back to the other member of the pair if the preferred source
    fails, so one unreadable file doesn't strand a frame that has a
    perfectly good sibling.
    """
    errors: list[str] = []
    for path, kind in _attempts(pair, raw_preview_source):
        try:
            if kind == RAW_FULL:
                pixels = decoder.decode_full(path)
            elif kind == RAW_PREVIEW:
                pixels = decoder.extract_preview(path)
            else:
                pixels = load_jpeg_rgb(path)
            return pixels, PreviewSource(path, kind, fell_back=bool(errors))
        except DecodeError as e:
            errors.append(str(e))

    raise DecodeError(f"no readable preview for {pair.basename}: {'; '.join(errors) or 'no files'}")


