"""Committing manual rotations into the files themselves.

Pressing rotate writes `photocull:Rotation` to a sidecar, which is instant,
reversible, and invisible to everything except this app. That is the right
default, but it is not enough on its own: a body that records no
orientation at all — the D5600 tags every frame "Horizontal", portraits
included — produces files that every other tool will also show on their
side, forever. The sidecar fixes the frame here and nowhere else.

So this module exists to push those corrections into the originals' EXIF
Orientation, where darktable, a file manager's thumbnailer and everything
else will honour them.

**It is the second operation in the app that touches an original, and it
follows the first one's rules.** Like `reject.py` it is never a hotkey
side effect; it is an explicit, confirmed step. Unlike `reject.py` it does
modify the file rather than move it, so:

* Only the Orientation tag is written. No pixels are touched, no other tag
  is rewritten, and the file's modification time is preserved (`-P`).
* The previous value is recorded in the sidecar first, so `restore()` puts
  back exactly what was there. That is a better undo than exiftool's
  `_original` backups, which would mean a full extra copy of every RAW.
* Nothing is assumed about whether the write took. LibRaw is what this app
  decodes with, and whether it picks up a freshly written Orientation on a
  given RAW format is not something to take on faith — so every write is
  read back through libraw and reported as verified or not. An unverified
  write keeps its sidecar rotation, so the frame stays upright here even
  if the file only convinced other tools.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from photocull.file_pairing import RAW_EXTENSIONS, ImagePair
from photocull.metadata.exif import ExifToolError, orientation_value, read_metadata
from photocull.metadata.xmp import read_sidecar, update_sidecar

EXIFTOOL_TIMEOUT_SECONDS = 30

# Each EXIF Orientation as (mirrored horizontally, clockwise quarter turns),
# in the order EXIF applies them: mirror first, then rotate.
ORIENTATION_PARTS: dict[int, tuple[bool, int]] = {
    1: (False, 0),   # horizontal (normal)
    2: (True, 0),    # mirror horizontal
    3: (False, 2),   # rotate 180
    4: (True, 2),    # mirror vertical
    5: (True, 3),    # mirror horizontal and rotate 270 CW
    6: (False, 1),   # rotate 90 CW
    7: (True, 1),    # mirror horizontal and rotate 90 CW
    8: (False, 3),   # rotate 270 CW
}
PARTS_TO_ORIENTATION = {parts: value for value, parts in ORIENTATION_PARTS.items()}

# libraw's flip, as clockwise quarter turns, so a written Orientation can be
# checked against what the decoder will actually do with the file. The
# counter-clockwise form libraw is usually read in lives in
# decode.cpu_decoder.FLIP_TO_ROT90_TURNS; this is that, turned around.
FLIP_TO_TURNS_CW = {0: 0, 3: 2, 5: 3, 6: 1}


def compose_orientation(base: int | None, turns_cw: int) -> int:
    """`base` with `turns_cw` further clockwise quarter turns applied.

    Mirroring is carried through rather than dropped: the four mirrored
    orientations are rare but they do occur, and turning one into its
    unmirrored neighbour would silently flip the picture left-for-right.
    """
    mirrored, rotation = ORIENTATION_PARTS.get(base or 1, (False, 0))
    return PARTS_TO_ORIENTATION[(mirrored, (rotation + turns_cw) % 4)]


def turns_cw_for(orientation: int | None) -> int:
    """Clockwise quarter turns an orientation asks a viewer to apply."""
    return ORIENTATION_PARTS.get(orientation or 1, (False, 0))[1]


@dataclass
class OrientationWrite:
    """One frame's files, and what happened to them."""
    basename: str
    files: list[Path]
    was: int              # orientation before, 1 if the file carried none
    now: int              # orientation written
    turns_cw: int         # the manual correction folded in
    verified: bool        # libraw agrees the file now reads that way

    def describe(self) -> str:
        state = "verified" if self.verified else "written but not confirmed"
        return (f"{self.basename}: orientation {self.was} -> {self.now} "
                f"({self.turns_cw * 90}°, {state})")


@dataclass
class OrientationReport:
    written: list[OrientationWrite] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def unverified(self) -> list[OrientationWrite]:
        return [w for w in self.written if not w.verified]

    def summary(self) -> str:
        if not self.written and not self.skipped:
            return "no rotated frames to write"
        files = sum(len(w.files) for w in self.written)
        parts = [f"wrote orientation into {len(self.written)} frame(s) ({files} files)"]
        if self.unverified:
            parts.append(f"{len(self.unverified)} unconfirmed")
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        return ", ".join(parts)


def image_files(pair: ImagePair) -> list[Path]:
    """Both halves of the pair — the JPEG needs the same tag as the RAW,
    or the two disagree the moment anything reads the other one."""
    return [p for p in (pair.raw_path, pair.jpeg_path) if p is not None]


def _update_all(paths: list[Path], **changes) -> None:
    """Apply the same sidecar change to every file of a pair.

    Mirrors `MainWindow._sidecar_targets`: a RAW+JPEG pair is one editable
    unit and every user action writes both, so anything undoing one of
    those actions has to reach both too.
    """
    for path in paths:
        update_sidecar(path, **changes)


def _write_one(path: Path, value: int) -> None:
    """Set Orientation on one file, and nothing else.

    `-overwrite_original` rather than exiftool's default backup: the
    previous value goes in the sidecar, which restores it exactly, and the
    alternative is a full duplicate of every RAW in the shoot. `-P` keeps
    the file's modification time, so committing a rotation does not
    reshuffle a folder sorted by date.
    """
    try:
        subprocess.run(
            ["exiftool", "-overwrite_original", "-P", "-n",
             f"-Orientation={value}", str(path)],
            capture_output=True, text=True, check=True,
            timeout=EXIFTOOL_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as e:
        raise ExifToolError(
            "exiftool not found — install with `pacman -S perl-image-exiftool`"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise ExifToolError(f"exiftool timed out after {EXIFTOOL_TIMEOUT_SECONDS}s") from e
    except subprocess.CalledProcessError as e:
        raise ExifToolError(
            f"{path.name}: {e.stderr.strip() or 'exiftool could not write orientation'}"
        ) from e


def _write_tag(paths: list[Path], value: int, revert_to: int) -> None:
    """Set Orientation on every file of a pair, or on none of them.

    One exiftool call per file, rather than one call for the pair, because
    a batch is not atomic: handed a good JPEG and an unreadable NEF,
    exiftool writes the JPEG, reports an error, and exits non-zero. Treating
    that as "the frame was skipped" left the JPEG carrying the new tag while
    its sidecar still claimed the manual turn — the frame then rotated
    twice, which is the one outcome this whole module is built to avoid.

    So a failure rewinds whatever already succeeded. `revert_to` is the
    orientation those files had a moment ago, read before anything was
    written.
    """
    done: list[Path] = []
    try:
        for path in paths:
            _write_one(path, value)
            done.append(path)
    except ExifToolError as failure:
        rewound, stuck = [], []
        for path in done:
            try:
                _write_one(path, revert_to)
                rewound.append(path.name)
            except ExifToolError:
                stuck.append(path.name)
        note = f"{failure}"
        if rewound:
            note += f" (rewound {', '.join(rewound)})"
        if stuck:
            note += f" — COULD NOT REWIND {', '.join(stuck)}"
        raise ExifToolError(note) from failure


def _reads_back_as(path: Path, expected: int) -> bool:
    """Does the decoder now see the orientation we just wrote?

    RAW goes through libraw, because libraw is what decodes it and a tag
    exiftool is happy with is not evidence libraw reads it from the same
    place. Anything else is checked with exiftool, which is also what
    displays it.
    """
    if path.suffix.lower() in RAW_EXTENSIONS:
        try:
            import rawpy

            with rawpy.imread(str(path)) as raw:
                return FLIP_TO_TURNS_CW.get(raw.sizes.flip, -1) == turns_cw_for(expected)
        except Exception:
            return False
    try:
        return orientation_value(read_metadata(path)) == expected
    except (ExifToolError, OSError):
        return False


def apply_rotations(
    rotations: list[tuple[ImagePair, int]],
    clear_sidecar: bool = True,
) -> OrientationReport:
    """Fold each frame's manual rotation into its files' EXIF Orientation.

    `rotations` pairs a frame with the clockwise quarter turns the user
    applied to it. A verified write clears the sidecar rotation, because
    the file now carries the correction and applying both would turn the
    frame twice. An unverified one keeps it, so the frame stays upright in
    this app whatever the file convinced other tools of.
    """
    report = OrientationReport()
    for pair, turns_cw in rotations:
        turns_cw %= 4
        if not turns_cw:
            continue
        paths = image_files(pair)
        if not paths:
            report.skipped.append((pair.basename, "no image files"))
            continue
        try:
            was = orientation_value(read_metadata(paths[0])) or 1
        except (ExifToolError, OSError) as e:
            report.skipped.append((pair.basename, str(e)))
            continue

        now = compose_orientation(was, turns_cw)
        # Only the *first* commit records an undo value. `was` is whatever
        # the file says right now, which on a second commit is a value
        # photocull itself wrote — storing that would make Ctrl+Shift+U
        # restore the frame to a rotation the camera never gave it, and the
        # real original would be gone with no way back.
        already = read_sidecar(paths[0]).original_orientation
        # Recorded before the write, so an interrupted run still leaves
        # enough behind to put the file back. Written to every sidecar the
        # pair owns, not just the display path's, because that is where the
        # rotation being cleared was written — a RAW+JPEG pair gets one
        # sidecar each, and clearing only one leaves the other claiming a
        # turn the file now carries itself.
        if already is None:
            _update_all(paths, original_orientation=was)
        try:
            _write_tag(paths, now, revert_to=was)
        except ExifToolError as e:
            # Nothing was left written, so nothing is left to undo — and a
            # stale undo value would make restore() clear a rotation the
            # user still needs. An undo value that predates this call is
            # left alone: it belongs to a write that did land.
            if already is None:
                _update_all(paths, original_orientation=None)
            report.skipped.append((pair.basename, str(e)))
            continue

        verified = all(_reads_back_as(path, now) for path in paths)
        if verified and clear_sidecar:
            _update_all(paths, rotation=0)
        report.written.append(OrientationWrite(
            basename=pair.basename, files=paths, was=was, now=now,
            turns_cw=turns_cw, verified=verified,
        ))
    return report


def restore(pairs: list[ImagePair]) -> OrientationReport:
    """Put back the orientation each file had before photocull wrote to it.

    The counterpart to `reject.restore_rejected()`: the operation that
    touches originals has to have a way back, and here it is exact rather
    than approximate, because the old integer was recorded before the
    write rather than reconstructed after it.
    """
    report = OrientationReport()
    for pair in pairs:
        data = read_sidecar(pair.display_path)
        if data.original_orientation is None:
            continue
        paths = image_files(pair)
        if not paths:
            report.skipped.append((pair.basename, "no image files"))
            continue
        try:
            was = orientation_value(read_metadata(paths[0])) or 1
            _write_tag(paths, data.original_orientation, revert_to=was)
        except (ExifToolError, OSError) as e:
            report.skipped.append((pair.basename, str(e)))
            continue
        _update_all(
            paths,
            original_orientation=None,
            rotation=(turns_cw_for(was) - turns_cw_for(data.original_orientation)) % 4,
        )
        report.written.append(OrientationWrite(
            basename=pair.basename, files=paths, was=was,
            now=data.original_orientation, turns_cw=0,
            verified=all(_reads_back_as(p, data.original_orientation) for p in paths),
        ))
    return report
