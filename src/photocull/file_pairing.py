"""Pair RAW and JPEG files that share a basename (e.g. IMG_1234.NEF +
IMG_1234.JPG), so rating/pick/reject/delete apply to both at once by default.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# What libraw will attempt, rather than the handful of bodies this has been
# run against. A file whose extension is here but which libraw cannot read
# fails as a decode error on that one frame and nothing else, so the list
# costs nothing to be generous with — while a missing extension makes the
# files invisible, and the folder reads as empty rather than unsupported.
RAW_EXTENSIONS = {
    ".nef", ".nrw",                          # Nikon (nrw is the Coolpix line)
    ".cr2", ".cr3", ".crw",                  # Canon
    ".arw", ".srf", ".sr2",                  # Sony
    ".raf",                                  # Fujifilm
    ".orf",                                  # Olympus / OM System
    ".rw2",                                  # Panasonic
    ".pef", ".ptx",                          # Pentax
    ".srw",                                  # Samsung
    ".rwl",                                  # Leica
    ".x3f",                                  # Sigma
    ".mrw",                                  # Minolta
    ".erf",                                  # Epson
    ".dcr", ".kdc", ".k25", ".dcs",          # Kodak
    ".mef",                                  # Mamiya
    ".mos",                                  # Leaf
    ".3fr", ".fff",                          # Hasselblad
    ".iiq", ".cap", ".eip",                  # Phase One
    ".ari",                                  # Arri
    ".dng",                                  # Adobe, and several bodies natively
}
# Deliberately absent: `.raw`, which is a generic name half the software on
# a computer uses for something else, and `.r3d`, which is video.

JPEG_EXTENSIONS = {".jpg", ".jpeg"}

# Everything the app will pick up, for saying "this folder holds 40 files I
# do not read" rather than "this folder is empty".
IMAGE_EXTENSIONS = RAW_EXTENSIONS | JPEG_EXTENSIONS


@dataclass
class ImagePair:
    raw_path: Path | None
    jpeg_path: Path | None

    @property
    def display_path(self) -> Path:
        """Which file drives the preview: JPEG loads fastest, RAW's embedded
        preview is nearly as fast and more color-accurate — JPEG wins the
        default since speed matters most during rapid culling."""
        return self.jpeg_path or self.raw_path

    @property
    def metadata_path(self) -> Path:
        """Which file best describes the shot when nothing else says.

        The RAW is the negative: it carries the full MakerNotes the AF-point
        extraction needs, and the dimensions the full decode actually
        produces. A JPEG-only frame has only itself to describe it.

        A fallback rather than the rule. The panel reads whichever file is
        *on screen* — see `ui.prefetch.frame_metadata` — because a panel
        that answers "which half best describes the shot" while the picture
        beside it is the other half is describing a file you are not
        looking at. This is what it falls back to when the frame failed to
        decode and there is no file on screen to name.
        """
        return self.raw_path or self.jpeg_path

    @property
    def basename(self) -> str:
        return (self.raw_path or self.jpeg_path).stem


def pair_files(folder: Path) -> list[ImagePair]:
    """Every frame directly inside `folder`, paired by basename.

    Three things it deliberately does not do:

    * **It does not recurse.** A shoot is a folder, and the reject folder
      this app creates is a subfolder of it — walking down would pull the
      rejects back into the cull they were moved out of.
    * **It ignores anything that is not a photograph.** Video, sidecars,
      notes, a `.DS_Store`: skipped, not an error. A card dumped whole is
      the normal case, not the awkward one.
    * **It skips dotfiles.** A macOS `._IMG_0001.JPG` AppleDouble is a
      4KB resource fork with a JPEG extension, and it was appearing in the
      shoot as a frame of its own.
    """
    by_basename: dict[str, ImagePair] = {}
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        ext = path.suffix.lower()
        stem = path.stem
        if ext in RAW_EXTENSIONS:
            pair = by_basename.setdefault(stem, ImagePair(raw_path=None, jpeg_path=None))
            pair.raw_path = path
        elif ext in JPEG_EXTENSIONS:
            pair = by_basename.setdefault(stem, ImagePair(raw_path=None, jpeg_path=None))
            pair.jpeg_path = path

    return list(by_basename.values())


def describe_folder(folder: Path) -> str:
    """Why a folder produced no frames, in its own terms.

    "No RAW or JPEG files in this folder" is the same message whether the
    folder is empty, holds video, or holds four hundred photographs in a
    format this build does not list — and those need different answers from
    the person reading it.
    """
    try:
        entries = list(folder.iterdir())
    except OSError as e:
        return f"could not read {folder.name}: {e}"

    files = [p for p in entries if p.is_file() and not p.name.startswith(".")]
    subfolders = [p for p in entries if p.is_dir() and not p.name.startswith(".")]
    if not files and not subfolders:
        return f"{folder.name} is empty"

    others = [p for p in files if p.suffix.lower() not in IMAGE_EXTENSIONS]
    parts = [f"no photos in {folder.name}"]
    if others:
        kinds = sorted({p.suffix.lower() or "no extension" for p in others})[:5]
        parts.append(
            f"{len(others)} other file(s) here ({', '.join(kinds)}) are not "
            "formats this reads"
        )
    if subfolders:
        parts.append(
            f"{len(subfolders)} subfolder(s) were not looked in — open one "
            "directly if the shoot is inside it"
        )
    return " — ".join(parts)
