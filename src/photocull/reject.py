"""Moving rejected frames out of the shoot folder.

This is the one place in the app that touches an original file, and it is
deliberately not a hotkey side effect: pressing X only ever writes
`photocull:Pick="reject"` to a sidecar. Acting on those rejects is a
separate step the user confirms.

Even then nothing is deleted. Rejects move to a subfolder of the shoot,
sidecars included, so the operation is undone by dragging the folder's
contents back — or by `restore_rejected()`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from photocull.file_pairing import ImagePair
from photocull.metadata.xmp import read_sidecar, sidecar_path_for


@dataclass
class RejectMove:
    """Everything belonging to one rejected frame: both halves of a
    RAW+JPEG pair and any sidecars they own."""
    basename: str
    sources: list[Path] = field(default_factory=list)


@dataclass
class RejectReport:
    destination: Path
    moved: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    # Basenames whose files actually moved. Counted here rather than
    # derived from the filenames, because a sidecar's stem is the image
    # name plus its extension — IMG_0001.NEF.xmp stems to "IMG_0001.NEF",
    # which made one frame look like three.
    frames: list[str] = field(default_factory=list)

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    def summary(self) -> str:
        if not self.moved and not self.skipped:
            return "nothing rejected"
        parts = [f"moved {self.frame_count} frame(s) ({len(self.moved)} files) "
                 f"to {self.destination.name}/"]
        if self.skipped:
            parts.append(f"{len(self.skipped)} skipped")
        return ", ".join(parts)


def files_for(pair: ImagePair) -> list[Path]:
    """The pair's images and their sidecars, in a stable order."""
    paths: list[Path] = []
    for image_path in (pair.raw_path, pair.jpeg_path):
        if image_path is None:
            continue
        paths.append(image_path)
        sidecar = sidecar_path_for(image_path)
        if sidecar.exists():
            paths.append(sidecar)
    return paths


def plan_rejects(pairs: list[ImagePair]) -> list[RejectMove]:
    """Which frames are flagged reject, and what would move with them.

    Read from the sidecars rather than from any in-memory state, so the
    plan reflects what is actually on disk — including rejects flagged in
    an earlier session.
    """
    moves: list[RejectMove] = []
    for pair in pairs:
        if read_sidecar(pair.display_path).pick != "reject":
            continue
        sources = files_for(pair)
        if sources:
            moves.append(RejectMove(basename=pair.basename, sources=sources))
    return moves


def move_rejected(
    moves: list[RejectMove],
    folder: Path,
    subfolder_name: str = "_rejected",
) -> RejectReport:
    """Move planned rejects into `folder/subfolder_name`.

    A name already taken at the destination is skipped, never overwritten:
    the point of this step is that it cannot lose a photograph, and two
    shoots merged into one folder can genuinely contain two IMG_0001.NEF.
    """
    destination = folder / subfolder_name
    report = RejectReport(destination=destination)
    if not moves:
        return report

    destination.mkdir(parents=True, exist_ok=True)

    for move in moves:
        moved_any = False
        for source in move.sources:
            if not source.exists():
                report.skipped.append((source, "no longer on disk"))
                continue
            target = destination / source.name
            if target.exists():
                report.skipped.append((source, f"{target.name} already exists"))
                continue
            try:
                source.rename(target)
            except OSError as e:
                # rename() fails across filesystems; the destination is
                # inside the shoot folder so that should not happen, but a
                # failed move must report rather than abort the rest.
                report.skipped.append((source, str(e)))
                continue
            report.moved.append(target)
            moved_any = True
        if moved_any:
            report.frames.append(move.basename)

    return report


def restore_rejected(folder: Path, subfolder_name: str = "_rejected") -> RejectReport:
    """Move everything in the reject subfolder back into the shoot.

    The undo half of move_rejected, so a mis-aimed cleanup is one action
    to reverse rather than a file manager session.
    """
    source_dir = folder / subfolder_name
    report = RejectReport(destination=folder)
    if not source_dir.is_dir():
        return report

    for source in sorted(source_dir.iterdir()):
        if not source.is_file():
            continue
        target = folder / source.name
        if target.exists():
            report.skipped.append((source, f"{target.name} already exists"))
            continue
        try:
            source.rename(target)
        except OSError as e:
            report.skipped.append((source, str(e)))
            continue
        report.moved.append(target)

    # Only remove the folder if it emptied; anything left is a skip the
    # user still needs to see.
    if not any(source_dir.iterdir()):
        source_dir.rmdir()
    return report
