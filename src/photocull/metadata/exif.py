"""EXIF/metadata reading via exiftool (perl-image-exiftool on Arch).

Subprocess + JSON rather than a Python EXIF library, because exiftool
already knows every camera's proprietary tag layout — including AF point
data — which is the whole reason to shell out instead of parsing tags
ourselves.

Field names below were checked against real Nikon Z 50 NEFs rather than
guessed; see AF_POINT_FIELD_CANDIDATES for what that changed.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

EXIFTOOL_TIMEOUT_SECONDS = 20


class ExifToolError(RuntimeError):
    pass


def _run_exiftool(args: list[str], paths: list[Path]) -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            ["exiftool", "-j", *args, *[str(p) for p in paths]],
            capture_output=True,
            text=True,
            check=True,
            timeout=EXIFTOOL_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise ExifToolError(
            "exiftool not found — install with `pacman -S perl-image-exiftool`"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise ExifToolError(f"exiftool timed out after {EXIFTOOL_TIMEOUT_SECONDS}s") from e
    except subprocess.CalledProcessError as e:
        raise ExifToolError(f"exiftool failed: {e.stderr}") from e

    if not result.stdout.strip():
        return []
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise ExifToolError(f"could not parse exiftool output: {e}") from e


def read_metadata(image_path: Path, numeric: bool = False) -> dict[str, Any]:
    """Read every tag exiftool can find for one file.

    ``numeric=False`` (the default) keeps exiftool's PrintConv formatting,
    which is what a metadata panel wants — "1/60" rather than
    0.01666666667, "33.0 mm" rather than 33. The AF position tags carry no
    PrintConv, so they come back as plain numbers either way and AF
    overlay math doesn't need the numeric mode to be turned on.
    """
    args = ["-n"] if numeric else []
    parsed = _run_exiftool(args, [image_path])
    return parsed[0] if parsed else {}


def read_metadata_batch(image_paths: list[Path], numeric: bool = False) -> dict[str, dict[str, Any]]:
    """Same, for many files in one exiftool spawn, keyed by SourceFile.

    Process startup dominates a single-file read, so scanning a folder
    through one call is far cheaper than one call per frame.
    """
    if not image_paths:
        return {}
    args = ["-n"] if numeric else []
    return {row.get("SourceFile", ""): row for row in _run_exiftool(args, image_paths)}


# Fields worth surfacing prominently in the metadata panel; everything else
# from read_metadata() is still available, just shown in an expandable section.
HEADLINE_FIELDS = [
    "Model", "LensModel", "FocalLength", "Aperture", "ShutterSpeed",
    "ISO", "ExposureCompensation", "WhiteBalance", "DateTimeOriginal",
    "ImageWidth", "ImageHeight",
]

# AF point tags differ per brand — the per-model mapping problem flagged
# earlier. Populated incrementally as brands are added and tested.
#
# Nikon: verified against Z 50 NEFs (AFInfo2Version 0300). The four
# position/size tags were already right; what was missing is
# AFImageWidth/AFImageHeight, without which the numbers are unusable —
# they are pixel coordinates in a *sensor-space* frame of that size
# (5568x3712 on this body, i.e. the cropped active area, NOT the
# ImageWidth/ImageHeight that exiftool reports for the raw). AF
# coordinates stay in unrotated sensor space even for portrait frames, so
# they need the same rotation the image gets — see af_point_display_rect.
# AFCoordinatesAvailable gates the whole thing: it is 0 on frames shot
# without AF lock, where the position tags are simply absent.
#
# Canon: names carried over from the original mapping and NOT yet checked
# against a real CR2/CR3 — no Canon files to hand. Treat as provisional.
AF_POINT_FIELD_CANDIDATES = {
    "Nikon": [
        "AFAreaXPosition", "AFAreaYPosition", "AFAreaWidth", "AFAreaHeight",
        "AFImageWidth", "AFImageHeight", "AFCoordinatesAvailable", "AFAreaMode",
    ],
    "Canon": [
        "AFAreaXPositions", "AFAreaYPositions", "AFAreaWidths", "AFAreaHeights",
        "AFImageWidth", "AFImageHeight", "NumAFPoints", "PrimaryAFPoint",
    ],
}


@dataclass
class AFPoint:
    """One AF box, in the camera's own unrotated sensor coordinate space."""
    x: float
    y: float
    width: float
    height: float
    image_width: float   # coordinate space these are measured in
    image_height: float

    def normalized(self) -> tuple[float, float, float, float]:
        """(x, y, w, h) as 0-1 fractions of the sensor frame."""
        return (
            self.x / self.image_width,
            self.y / self.image_height,
            self.width / self.image_width,
            self.height / self.image_height,
        )


def extract_headline_fields(metadata: dict[str, Any]) -> dict[str, Any]:
    return {field: metadata[field] for field in HEADLINE_FIELDS if field in metadata}


def _coordinates_available(metadata: dict[str, Any]) -> bool:
    """AFCoordinatesAvailable reads 1/0 with -n and "Yes"/"No" without it."""
    value = metadata.get("AFCoordinatesAvailable")
    if value is None:
        return True  # tag absent: fall back to whether positions parsed
    if isinstance(value, str):
        return value.strip().lower() in {"yes", "1", "true"}
    return bool(value)


def extract_af_point(metadata: dict[str, Any]) -> AFPoint | None:
    """The focus box for this frame, or None if the camera didn't record one.

    Returns None rather than a zeroed box when AF coordinates are
    unavailable — on the test shoot that was 5 frames out of 12, and
    drawing a box at 0,0 for those would be worse than drawing nothing.
    """
    make = str(metadata.get("Make", ""))
    if not any(brand.lower() in make.lower() for brand in AF_POINT_FIELD_CANDIDATES):
        return None
    if not _coordinates_available(metadata):
        return None

    try:
        x = float(metadata["AFAreaXPosition"])
        y = float(metadata["AFAreaYPosition"])
        width = float(metadata["AFAreaWidth"])
        height = float(metadata["AFAreaHeight"])
        image_width = float(metadata["AFImageWidth"])
        image_height = float(metadata["AFImageHeight"])
    except (KeyError, TypeError, ValueError):
        return None

    if image_width <= 0 or image_height <= 0 or width <= 0 or height <= 0:
        return None
    if x == 0 and y == 0:
        # ExifTool's Nikon.pm notes these read as zeroes when the camera
        # never settled on a focus target, which is not the same as a box
        # in the top-left corner.
        return None

    # ExifTool documents the position as the "center of AF area in AFImage
    # coordinates" (origin at the top-left image corner). Convert to a
    # top-left-origin rect so it composites like any other rect.
    return AFPoint(
        x=x - width / 2.0,
        y=y - height / 2.0,
        width=width,
        height=height,
        image_width=image_width,
        image_height=image_height,
    )


# exiftool reports Orientation as a number with -n and as a phrase without
# it; the panel reads human-readable metadata, so both forms must resolve.
ORIENTATION_NAMES = {
    "horizontal (normal)": 1,
    "mirror horizontal": 2,
    "rotate 180": 3,
    "mirror vertical": 4,
    "mirror horizontal and rotate 270 cw": 5,
    "rotate 90 cw": 6,
    "mirror horizontal and rotate 90 cw": 7,
    "rotate 270 cw": 8,
}


def orientation_value(metadata: dict[str, Any]) -> int | None:
    """EXIF Orientation as an integer, whichever form exiftool returned."""
    raw = metadata.get("Orientation")
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    text = str(raw).strip()
    if text.isdigit():
        return int(text)
    return ORIENTATION_NAMES.get(text.lower())


def af_point_display_rect(
    af_point: AFPoint,
    orientation: int | None,
) -> tuple[float, float, float, float]:
    """Rotate a sensor-space AF box into display space.

    Returns (x, y, w, h) as 0-1 fractions of the *displayed* (upright)
    image, so the UI can multiply by whatever size it is painting at.
    Mirrored EXIF orientations are treated as unrotated — cameras don't
    emit them, and guessing wrong would put the box in the wrong corner.
    """
    x, y, w, h = af_point.normalized()
    if orientation == 3:        # 180
        return (1.0 - x - w, 1.0 - y - h, w, h)
    if orientation == 6:        # display is the sensor frame rotated 90 CW
        return (1.0 - y - h, x, h, w)
    if orientation == 8:        # ...rotated 90 CCW
        return (y, 1.0 - x - w, h, w)
    return (x, y, w, h)


# Bursts fire faster than one frame per second — 0.26s apart on the test
# shoot — so DateTimeOriginal's one-second resolution cannot separate
# them and every burst collapses into one timestamp. SubSecDateTimeOriginal
# is the tag that carries fractional seconds; the others are fallbacks for
# bodies that don't write it.
CAPTURE_TIME_FIELDS = ("SubSecDateTimeOriginal", "DateTimeOriginal", "CreateDate")

# "2026:08:24 22:15:03.26+03:00" — exiftool may append a subsecond part, a
# timezone offset, or both, and either may be absent.
_CAPTURE_TIME_RE = re.compile(
    r"^(?P<stamp>\d{4}:\d{2}:\d{2}[ T]\d{2}:\d{2}:\d{2})"
    r"(?P<subsec>\.\d+)?"
    r"(?P<tz>[+-]\d{2}:?\d{2}|Z)?$"
)


def parse_capture_time(value: Any) -> datetime | None:
    """Parse one exiftool date string into a naive local datetime.

    Timezone offsets are parsed but discarded: burst grouping only ever
    compares frames from the same camera in the same shoot, so the offset
    is constant and dropping it avoids mixing aware and naive datetimes
    when one frame carries an offset and the next doesn't.
    """
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if not isinstance(value, str):
        return None
    match = _CAPTURE_TIME_RE.match(value.strip())
    if match is None:
        return None
    stamp = match.group("stamp").replace("T", " ")
    try:
        parsed = datetime.strptime(stamp, "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None  # 0000:00:00, and other placeholder stamps cameras write
    subsec = match.group("subsec")
    if subsec:
        parsed = parsed.replace(microsecond=int(round(float(subsec) * 1_000_000)))
    return parsed


def capture_time(metadata: dict[str, Any]) -> datetime | None:
    """Best available capture timestamp, preferring sub-second precision."""
    for field in CAPTURE_TIME_FIELDS:
        parsed = parse_capture_time(metadata.get(field))
        if parsed is not None:
            return parsed
    return None
