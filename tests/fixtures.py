"""Synthetic image fixtures.

The test suite never reads personal photos or anything outside tmp_path.
Where a test needs a real file on disk with real EXIF, it is generated
here — small, deterministic, and thrown away with the tmp directory.

RAW files are deliberately *not* synthesised: forging a valid NEF would
test our forgery, not libraw. The RAW paths are covered instead by pure
logic tests over the geometry cameras report (see FakeSizes in
test_decode.py) and by a fake Decoder (see test_ui_components.py).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

# EXIF Orientation values, as cameras write them.
ORIENTATION_NORMAL = 1
ORIENTATION_ROTATE_180 = 3
ORIENTATION_ROTATE_90_CW = 6
ORIENTATION_ROTATE_270_CW = 8


def gradient_rgb(width: int, height: int) -> np.ndarray:
    """A non-symmetric image, so a wrong rotation is detectable.

    Symmetric test patterns hide exactly the bug these fixtures exist to
    catch — a 180-degree error looks identical.
    """
    image = np.zeros((height, width, 3), dtype=np.uint8)
    image[:, :, 0] = np.linspace(0, 255, width, dtype=np.uint8)[None, :]
    image[:, :, 1] = np.linspace(0, 255, height, dtype=np.uint8)[:, None]
    image[:8, :8] = 255      # a corner marker: unambiguous under rotation
    return image


# EXIF tag numbers, so a fixture can carry the tags a camera writes.
EXIF_SUB_IFD = 0x8769
TAG_ORIENTATION = 0x0112
TAG_DATETIME_ORIGINAL = 0x9003
TAG_SUBSEC_TIME_ORIGINAL = 0x9291


def write_jpeg(
    path: Path,
    width: int = 64,
    height: int = 40,
    orientation: int | None = None,
    captured_at: datetime | None = None,
) -> Path:
    """Write a JPEG, optionally tagged the way a camera tags a rotated frame.

    Cameras record portrait shots as landscape pixels plus an Orientation
    tag; that is the case worth having a real file for, because neither
    PIL nor QPixmap applies the tag on its own. `captured_at` writes the
    sub-second capture tags a burst needs.
    """
    image = Image.fromarray(gradient_rgb(width, height))
    if orientation is None and captured_at is None:
        image.save(path, "JPEG", quality=90)
        return path

    exif = image.getexif()
    if orientation is not None:
        exif[TAG_ORIENTATION] = orientation
    if captured_at is not None:
        # Sub-second precision lives in its own tag; exiftool composes the
        # two into SubSecDateTimeOriginal, which is the one burst grouping
        # needs because DateTimeOriginal alone cannot separate frames shot
        # a quarter of a second apart.
        sub_ifd = exif.get_ifd(EXIF_SUB_IFD)
        sub_ifd[TAG_DATETIME_ORIGINAL] = captured_at.strftime("%Y:%m:%d %H:%M:%S")
        sub_ifd[TAG_SUBSEC_TIME_ORIGINAL] = f"{captured_at.microsecond // 10000:02d}"
    image.save(path, "JPEG", quality=90, exif=exif)
    return path
