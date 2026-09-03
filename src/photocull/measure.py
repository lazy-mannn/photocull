"""Measuring one frame: decode it, then work out everything about it.

Kept out of `ui/` on purpose. The window runs this on a worker thread and
the headless scan runs it in a thread pool, and there must be exactly one
copy — a frame's numbers must not depend on which pass produced them.
Importing this must not drag in Qt: a scan that never opens a window
should not need a display to have been available.
"""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from photocull.config import Settings, default_config_dir
from photocull.decode.base import Decoder, DecodeError
from photocull.decode.preview import PreviewSource, load_preview
from photocull.file_pairing import ImagePair
from photocull.metadata.exif import ExifToolError, capture_time, read_metadata_batch
from photocull.scoring.blur import blur_score_region, measure_sharpness
from photocull.scoring.burst import phash_from_array
from photocull.scoring.composite import ImageScore
from photocull.scoring.exposure import (
    channel_histograms, clipping_masks, clipping_overlay_rgb,
    normalize_for_display,
)
from photocull.scoring.eyes import (
    DEFAULT_DETECT_CONFIDENCE, DEFAULT_MAX_FACES, DEFAULT_SEARCH_DEPTH,
    EyeOpenDetector, FaceResult, ensure_finder, ensure_model,
)


def downscale_to_max_edge(image: np.ndarray, max_edge: int) -> np.ndarray:
    """Shrink so the long edge is at most max_edge, preserving aspect.

    Painting a 5568px-wide pixmap scaled down on every repaint costs more
    than the decode did; previews are reduced once, in the worker.
    """
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_edge or longest == 0:
        return image
    scale = max_edge / longest
    return cv2.resize(
        image,
        (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
        interpolation=cv2.INTER_AREA,
    )


def _row_for(rows: dict[str, dict], path: Path | None) -> dict | None:
    """One file's tags out of a batch read.

    exiftool keys its output by the path it was handed, so a direct lookup
    normally works; the filename fallback is there because that is a
    contract with another program rather than with ourselves.
    """
    if path is None:
        return None
    row = rows.get(str(path))
    if row is not None:
        return row
    for key, value in rows.items():
        if Path(key).name == path.name:
            return value
    return None


def _image_size(metadata: dict | None) -> tuple[int, int] | None:
    if not metadata:
        return None
    try:
        width = int(metadata.get("ImageWidth"))
        height = int(metadata.get("ImageHeight"))
    except (TypeError, ValueError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def frame_metadata(
    pair: ImagePair, source: PreviewSource | None
) -> tuple[dict, tuple[int, int] | None]:
    """The tags of the file on screen, and the size a full decode will be.

    Two questions that used to share one answer, and should not. The panel
    describes what you are looking at: asking to browse the sibling JPEG and
    being told `FileType: NEF` is the panel describing a file that is not on
    screen. Zoom has to size its stand-in for the decode it is waiting for,
    which is the RAW whenever there is one — a Nikon JPEG is 6000x4000 where
    its NEF develops to 6016x4016, and sizing from the wrong one makes the
    picture jump the moment the decode lands.

    Both come out of one exiftool spawn. Process startup is most of what a
    metadata read costs, so asking for two files is barely dearer than one
    and much cheaper than asking twice.
    """
    shown = source.path if source is not None else pair.metadata_path
    wanted = [shown]
    if pair.raw_path is not None and pair.raw_path != shown:
        wanted.append(pair.raw_path)
    rows = read_metadata_batch(wanted)
    metadata = _row_for(rows, shown) or {}
    sizing = _row_for(rows, pair.raw_path) if pair.raw_path is not None else None
    return metadata, _image_size(sizing or metadata)


class EyeDetection:
    """Builds the face detector once, on whichever worker needs it first.

    Lazily and off the UI thread on purpose: building the two models takes
    long enough that a folder opening is not the moment to do it. A failure
    is remembered, so a machine where they cannot be loaded pays for one
    attempt rather than one per frame.
    """

    def __init__(self, config_dir: Path | None = None,
                 max_faces: int = DEFAULT_MAX_FACES,
                 search_depth: str = DEFAULT_SEARCH_DEPTH,
                 confidence: float = DEFAULT_DETECT_CONFIDENCE):
        self._config_dir = config_dir or default_config_dir()
        self.max_faces = max_faces
        self.search_depth = search_depth
        self.confidence = confidence
        self._lock = threading.Lock()
        self._detector: EyeOpenDetector | None = None
        self._tried = False

    def get(self) -> EyeOpenDetector | None:
        with self._lock:
            if self._tried:
                return self._detector
            self._tried = True
            # Both or neither. One model finds faces and the other scores
            # their eyes, so half the pair is no use: without the finder
            # nothing is located, and without the landmarker nothing found
            # can be judged.
            model = ensure_model(self._config_dir)
            finder = ensure_finder(self._config_dir)
            if model is not None and finder is not None:
                self._detector = EyeOpenDetector(
                    model, finder, self.max_faces, self.search_depth,
                    self.confidence,
                )
            return self._detector


class PreviewResult:
    """One decoded frame, with everything the UI needs precomputed.

    The measurements are worked out here, in the worker, rather than in
    paintEvent. Together they are ~70ms of numpy and OpenCV on a 2560px
    preview — small next to a decode, but enough to make arrowing through
    *cached* frames stutter if it happened on the UI thread, which is
    exactly the failure this whole module exists to prevent.
    """

    def __init__(
        self,
        rgb: np.ndarray,
        metadata: dict | None,
        error: str | None = None,
        histogram: np.ndarray | None = None,
        highlight_frac: float = 0.0,
        shadow_frac: float = 0.0,
        overlay_rgb: np.ndarray | None = None,
        score: ImageScore | None = None,
        captured_at: datetime | None = None,
        phash=None,
        source: PreviewSource | None = None,
        face: FaceResult | None = None,
        full_size: tuple[int, int] | None = None,
    ):
        self.rgb = rgb
        self.metadata = metadata or {}
        self.error = error
        self.histogram = histogram          # (3, 256), already normalized 0-1
        self.highlight_frac = highlight_frac
        self.shadow_frac = shadow_frac
        self.overlay_rgb = overlay_rgb      # preview with clipped pixels painted
        self.score = score
        self.captured_at = captured_at
        self.phash = phash
        self.source = source                # which file these pixels came from
        self.face = face                    # largest detected face, if looked for
        # What decode_full() will produce, from the RAW's own tags. Worked
        # out here rather than in the window: it is only needed so zoom can
        # size a stand-in, and parsing it per repaint is UI-thread maths.
        self.full_size = full_size

    @property
    def nbytes(self) -> int:
        total = int(self.rgb.nbytes) if self.rgb is not None else 0
        if self.histogram is not None:
            total += int(self.histogram.nbytes)
        if self.overlay_rgb is not None:
            total += int(self.overlay_rgb.nbytes)
        return total


def measure_frame(
    pair: ImagePair,
    decoder: Decoder,
    settings: Settings,
    file_id: str,
    eyes: EyeDetection | None = None,
    build_overlay: bool = True,
) -> PreviewResult:
    """Decode one frame and measure everything the app knows about it.

    Never raises. A frame that cannot be decoded comes back as a result
    carrying the reason, because one unreadable file in a folder of eight
    hundred must not stop the other seven hundred and ninety-nine being
    measured.
    """
    rgb, error, metadata, source = None, None, None, None
    try:
        rgb, source = load_preview(
            pair, decoder, settings.raw_preview_source
        )
        rgb = downscale_to_max_edge(rgb, settings.preview_max_edge)
    except DecodeError as e:
        error = str(e)
    except Exception as e:  # a worker thread must never take the app down
        error = f"unexpected decode failure: {e}"

    full_size = None
    if error is None:
        try:
            metadata, full_size = frame_metadata(pair, source)
        except ExifToolError as e:
            metadata = {"_error": str(e)}
        except Exception as e:
            metadata = {"_error": f"unexpected metadata failure: {e}"}

    histogram, highlight_frac, shadow_frac = None, 0.0, 0.0
    overlay, score, phash, face = None, None, None, None
    if rgb is not None:
        try:
            histogram = normalize_for_display(channel_histograms(rgb))

            highlight_mask, shadow_mask = clipping_masks(
                rgb, settings.clipping_config()
            )
            pixels = rgb.shape[0] * rgb.shape[1]
            highlight_frac = float(np.count_nonzero(highlight_mask)) / pixels
            shadow_frac = float(np.count_nonzero(shadow_mask)) / pixels
            # Built eagerly rather than on toggle: composing it costs
            # ~15ms, which is nothing here and a visible stutter on the
            # UI thread. The masks it needs are already in hand.
            if build_overlay:
                overlay = clipping_overlay_rgb(rgb, highlight_mask, shadow_mask)

            # Both sharpness measures, from one Laplacian pass. The
            # best-region one is what decides "did this frame miss
            # focus" — see scoring/blur.py for why the whole-frame
            # number cannot answer that on a shallow depth of field.
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            sharpness = measure_sharpness(gray)

            # A face gives two things at once: whether the eyes were
            # open, and a region to measure focus in that is the
            # subject rather than whatever else in the frame happens
            # to be sharp.
            subject_focus, eye_open = None, None
            detector = eyes.get() if eyes is not None else None
            if detector is not None:
                face = detector.detect(rgb)
                if face is not None:
                    # Which face the frame is judged on. The subject by
                    # default; the most closed pair of eyes in the frame
                    # when the user has said a group shot is only good if
                    # nobody blinked. Focus is always measured on the
                    # subject — a sharp frame is not made soft by someone
                    # out of focus behind it.
                    eye_open = (
                        face.worst_eye_open
                        if settings.eye_check_all_faces else face.eye_open
                    )
                    subject_focus = blur_score_region(gray, face.face_box)

            score = ImageScore(
                file_id=file_id,
                blur=sharpness.overall,
                focus=sharpness.best_region,
                subject_focus=subject_focus,
                eye_open_score=eye_open,
                highlight_clip_frac=highlight_frac,
                shadow_clip_frac=shadow_frac,
            )
            phash = phash_from_array(rgb)
        except Exception as e:
            error = error or f"could not measure {pair.basename}: {e}"

    captured_at = capture_time(metadata) if metadata else None

    if rgb is None:
        rgb = np.zeros((1, 1, 3), dtype=np.uint8)
    return PreviewResult(
        rgb, metadata, error, histogram, highlight_frac, shadow_frac,
        overlay, score, captured_at, phash, source, face, full_size,
    )
