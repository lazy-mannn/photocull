"""CPU decode via rawpy/libraw. The always-available fallback, and the
default until the GPU demosaic path (phase 2) is built.

libraw handles Nikon NEF and Canon CR2/CR3/CRW (and most other brands)
through the same code path, so adding Canon support later is not a
separate integration — it already works once the format is tested against.

Two things here exist because real files misbehave, not because libraw is
wrong; both were found running this against a real Nikon Z 50 shoot:

1. **Orientation.** The embedded preview is stored in *sensor* orientation
   with an EXIF Orientation tag telling the viewer to rotate it, while
   ``postprocess()`` auto-rotates its output. Taken literally that means
   browsing shows portrait frames on their side and zoom silently snaps
   them upright. Both paths here return upright pixels instead.

   Not every body writes that tag. Some embedded previews carry no EXIF at
   all, or carry Orientation=1 while holding sensor-orientation pixels, and
   then honouring the tag alone leaves every portrait frame on its side in
   the browser while zoom shows it upright — the same visible symptom as
   having no correction at all. When the tag is missing or says "normal",
   the raw's own ``flip`` is used instead, guarded by the preview's shape
   so a preview the camera already rotated is not rotated twice.

2. **Active-area crop.** ``postprocess()`` returns the full sensor readout
   including the masked border — 5600x3728 on that body — while every other
   producer of that file (the embedded preview, the camera JPEG, and the
   camera's own AFImageWidth/AFImageHeight tags) agrees the image is
   5568x3712. Full-res decode is cropped to the active area so it lines up
   with the preview pixel-for-pixel, which is what zoom and any coordinate
   overlay depend on.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image, ImageOps, UnidentifiedImageError

from photocull.decode.base import (
    NR_LIGHT, NR_OFF, NR_STRONG, Decoder, DecodeError, FullDecodeOptions,
)
from photocull.file_pairing import RAW_EXTENSIONS

# libraw inherits dcraw's `flip` convention: the rotation needed to bring
# sensor-orientation pixels upright, as a count of counter-clockwise
# quarter turns for np.rot90. Anything unexpected means "don't rotate"
# rather than "rotate wrongly".
FLIP_TO_ROT90_TURNS = {0: 0, 3: 2, 5: 1, 6: 3}

# EXIF Orientation values that mean "the pixels are not upright". 1 is
# excluded deliberately: a preview tagged 1 that is visibly in sensor
# orientation is the case this module exists to catch.
EXIF_ORIENTATION_TAG = 0x0112


def preview_flip_turns(
    flip: int,
    preview_size: tuple[int, int],
    sensor_size: tuple[int, int],
) -> int:
    """Quarter-turns (CCW, for np.rot90) to bring an untagged preview upright.

    Both sizes are (width, height); ``sensor_size`` is the raw's active
    area in unrotated sensor space.

    The shape guard is the part that matters. Applying the flip blind would
    rotate a preview the camera had *already* rotated, turning a working
    portrait frame into a broken one — so a quarter-turn is only applied
    when the preview still has the sensor's own aspect, which is the only
    state it can be in if it needs rotating.
    """
    turns = FLIP_TO_ROT90_TURNS.get(flip, 0)
    if turns not in (1, 3):
        return turns

    preview_width, preview_height = preview_size
    sensor_width, sensor_height = sensor_size
    if not (preview_width and preview_height and sensor_width and sensor_height):
        return turns
    if (preview_width >= preview_height) != (sensor_width >= sensor_height):
        return 0    # already upright: its aspect no longer matches the sensor
    return turns


def _apply_flip(image: np.ndarray, flip: int) -> np.ndarray:
    turns = FLIP_TO_ROT90_TURNS.get(flip, 0)
    if turns == 0:
        return image
    return np.ascontiguousarray(np.rot90(image, turns))


def _crop_to_active_area(image: np.ndarray, sizes) -> np.ndarray:
    """Trim the masked sensor border off an unrotated postprocess() result.

    Only crops when the array is unambiguously the full raw readout and the
    reported crop window fits inside it. Cameras/libraw versions that don't
    report a crop, or that already cropped, fall through untouched — a
    wrong crop is far worse than no crop.
    """
    left = getattr(sizes, "crop_left_margin", 0) or 0
    top = getattr(sizes, "crop_top_margin", 0) or 0
    width = getattr(sizes, "crop_width", 0) or 0
    height = getattr(sizes, "crop_height", 0) or 0

    if width <= 0 or height <= 0:
        return image
    if (image.shape[0], image.shape[1]) != (sizes.raw_height, sizes.raw_width):
        return image  # libraw already cropped this one; leave it alone
    if top + height > image.shape[0] or left + width > image.shape[1]:
        return image

    return image[top:top + height, left:left + width]


def postprocess_params(options: FullDecodeOptions) -> dict:
    """libraw settings for one full decode, from the user-facing options.

    ``no_auto_bright=True`` is the important one and is the default. With
    libraw's automatic brightness left on, every frame is stretched until
    its top 1% clips — an amount that differs per frame — so the picture
    jumped brighter the moment zoom replaced the camera's own preview with
    a decode. It is a per-image exposure change dressed up as a decode
    setting.

    The two noise-reduction knobs are not one axis, which is why the levels
    are named rather than numbered: FBDD works on the sensor data before
    demosaic and is what removes the coloured speckle in a dark sky, while
    a median pass afterwards attacks the colour artefacts demosaic itself
    invents. Strong runs both.
    """
    fbdd = {
        NR_OFF: rawpy.FBDDNoiseReductionMode.Off,
        NR_LIGHT: rawpy.FBDDNoiseReductionMode.Light,
        NR_STRONG: rawpy.FBDDNoiseReductionMode.Full,
    }.get(options.noise_reduction, rawpy.FBDDNoiseReductionMode.Off)
    return {
        "use_camera_wb": True,
        "output_bps": 8,
        "no_auto_bright": not options.auto_brightness,
        "fbdd_noise_reduction": fbdd,
        "median_filter_passes": 1 if options.noise_reduction == NR_STRONG else 0,
    }


class CPUDecoder(Decoder):
    @property
    def name(self) -> str:
        return "cpu-libraw"

    def extract_preview(self, raw_path: Path) -> np.ndarray:
        raw_path = Path(raw_path)
        if raw_path.suffix.lower() not in RAW_EXTENSIONS:
            # libraw will happily open a JPEG and hand back its 160x120
            # EXIF thumbnail, which looks like a successful decode and is
            # useless. Refuse instead of returning a postage stamp.
            raise DecodeError(f"not a RAW file: {raw_path.name}")

        try:
            with rawpy.imread(str(raw_path)) as raw:
                sizes = raw.sizes
                flip = sizes.flip
                sensor_size = (sizes.width, sizes.height)
                thumb = raw.extract_thumb()
                thumb_format, thumb_data = thumb.format, thumb.data
                if thumb_format == rawpy.ThumbFormat.JPEG:
                    # Copy out of libraw-owned memory before the context
                    # manager frees it.
                    jpeg_bytes = bytes(thumb_data)
                else:
                    # Bitmap thumb: no EXIF of its own, so it needs the
                    # same sensor-orientation flip the raw data gets.
                    bitmap = np.asarray(thumb_data).copy()
                    turns = preview_flip_turns(
                        flip, (bitmap.shape[1], bitmap.shape[0]), sensor_size
                    )
                    return bitmap if turns == 0 else np.ascontiguousarray(
                        np.rot90(bitmap, turns)
                    )
        except rawpy.LibRawError as e:
            raise DecodeError(f"could not read preview from {raw_path.name}: {e}") from e

        try:
            with Image.open(BytesIO(jpeg_bytes)) as pil_image:
                orientation = pil_image.getexif().get(EXIF_ORIENTATION_TAG)
                if orientation and orientation > 1:
                    # A real tag: honour it, mirrors included.
                    upright = ImageOps.exif_transpose(pil_image)
                    return np.asarray(upright.convert("RGB"))
                # No usable tag. The preview is in sensor orientation unless
                # its own aspect says the camera already rotated it.
                turns = preview_flip_turns(flip, pil_image.size, sensor_size)
                pixels = np.asarray(pil_image.convert("RGB"))
        except (UnidentifiedImageError, OSError) as e:
            raise DecodeError(f"corrupt embedded preview in {raw_path.name}: {e}") from e

        return pixels if turns == 0 else np.ascontiguousarray(np.rot90(pixels, turns))

    def decode_full(self, raw_path: Path) -> np.ndarray:
        raw_path = Path(raw_path)
        if raw_path.suffix.lower() not in RAW_EXTENSIONS:
            raise DecodeError(f"not a RAW file: {raw_path.name}")

        try:
            with rawpy.imread(str(raw_path)) as raw:
                sizes = raw.sizes
                # user_flip=0 keeps the output in sensor orientation so the
                # crop margins (which are sensor-space) index correctly.
                # Rotation is applied after the crop, below.
                rgb = raw.postprocess(user_flip=0, **postprocess_params(self.options))
        except rawpy.LibRawError as e:
            raise DecodeError(f"could not decode {raw_path.name}: {e}") from e

        return _apply_flip(_crop_to_active_area(rgb, sizes), sizes.flip)
