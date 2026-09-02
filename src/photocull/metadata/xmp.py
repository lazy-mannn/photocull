"""Minimal XMP sidecar read/write for rating, pick/reject flag, and color label.

Writes just the standard fields (xmp:Rating, xmp:Label) that darktable,
RawTherapee, and digiKam all read, so the culler's output plugs directly
into whichever editor a photo ends up in. Deliberately not a full XMP
library — this app only ever owns a handful of fields, so a template is
enough and avoids a heavier dependency (e.g. python-xmp-toolkit/exempi).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

XMP_TEMPLATE = """<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about=""
        xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmlns:photocull="https://photocull.local/ns/1.0/"
      xmp:Rating="{rating}"
      xmp:Label="{label}"
      photocull:Pick="{pick}"
      photocull:CompositeScore="{score}"
      photocull:Rotation="{rotation}"
      photocull:OriginalOrientation="{original_orientation}" />
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""

RATING_RE = re.compile(r'xmp:Rating="(-?\d+)"')
LABEL_RE = re.compile(r'xmp:Label="([^"]*)"')
PICK_RE = re.compile(r'photocull:Pick="([^"]*)"')
SCORE_RE = re.compile(r'photocull:CompositeScore="([^"]*)"')
ROTATION_RE = re.compile(r'photocull:Rotation="(-?\d+)"')
ORIGINAL_ORIENTATION_RE = re.compile(r'photocull:OriginalOrientation="([^"]*)"')


@dataclass
class SidecarData:
    rating: int = 0             # 0-5 stars
    label: str = ""             # color label name, empty = none
    pick: str = "unflagged"     # "pick" | "reject" | "unflagged"
    score: float | None = None  # composite score, for the app's own use
    # Extra quarter-turns clockwise to display this frame by, on top of
    # whatever its EXIF Orientation says. Only ever set by the user pressing
    # rotate, for the frames a camera tagged wrongly. It is a display note,
    # not an edit: no pixels are rewritten and no other tool has to honour
    # it. Kept in the sidecar so the correction survives a restart.
    rotation: int = 0           # 0-3
    # The EXIF Orientation a file had before photocull wrote its own into
    # it, so `metadata.orientation.restore()` can put back the exact value
    # rather than a reconstruction. None means the file has never been
    # written to, which is the state every file is in until the user
    # explicitly commits a rotation.
    original_orientation: int | None = None


def sidecar_path_for(image_path: Path) -> Path:
    return image_path.with_suffix(image_path.suffix + ".xmp")


def write_sidecar(image_path: Path, data: SidecarData) -> Path:
    path = sidecar_path_for(image_path)
    content = XMP_TEMPLATE.format(
        rating=data.rating,
        label=data.label,
        pick=data.pick,
        score="" if data.score is None else f"{data.score:.4f}",
        rotation=data.rotation % 4,
        original_orientation=(
            "" if data.original_orientation is None else data.original_orientation
        ),
    )
    path.write_text(content, encoding="utf-8")
    return path


def update_sidecar(image_path: Path, **changes) -> SidecarData:
    """Read-modify-write a sidecar, changing only the named fields.

    Rating and pick/reject are separate keystrokes on the same frame, so
    writing a fresh SidecarData for either one silently resets the other —
    star a frame, then reject it, and the stars are gone. Every UI action
    goes through here for that reason.
    """
    data = read_sidecar(image_path)
    for field_name, value in changes.items():
        if not hasattr(data, field_name):
            raise AttributeError(f"SidecarData has no field {field_name!r}")
        setattr(data, field_name, value)
    write_sidecar(image_path, data)
    return data


def read_sidecar(image_path: Path) -> SidecarData:
    path = sidecar_path_for(image_path)
    if not path.exists():
        return SidecarData()

    content = path.read_text(encoding="utf-8")
    rating_match = RATING_RE.search(content)
    label_match = LABEL_RE.search(content)
    pick_match = PICK_RE.search(content)
    score_match = SCORE_RE.search(content)
    rotation_match = ROTATION_RE.search(content)
    orientation_match = ORIGINAL_ORIENTATION_RE.search(content)

    return SidecarData(
        rating=int(rating_match.group(1)) if rating_match else 0,
        label=label_match.group(1) if label_match else "",
        pick=pick_match.group(1) if pick_match else "unflagged",
        score=float(score_match.group(1)) if score_match and score_match.group(1) else None,
        rotation=int(rotation_match.group(1)) % 4 if rotation_match else 0,
        original_orientation=(
            int(orientation_match.group(1))
            if orientation_match and orientation_match.group(1) else None
        ),
    )
