"""Background preview decoding, so browsing never waits on libraw.

A preview decode measured ~140ms per 20MP NEF on the development machine.
Doing that inside keyPressEvent means every arrow key freezes the window
for a seventh of a second, which is exactly the sluggishness this app
exists to avoid. So: worker threads decode, a byte-budgeted LRU holds the
results, and the UI thread only ever reads what is already in memory.

Two things that make this behave under fast scrolling:

* **Warm a window, not a frame.** Moving to frame N queues N's neighbours
  too, so holding an arrow key runs into already-decoded frames.
* **Results are addressed, not assumed.** A worker that finishes after the
  user has moved on emits its index and the UI ignores it if stale. Nothing
  is cancelled mid-decode; it just lands in the cache for later.

Everything the UI needs about a frame is computed here — histogram,
clipping, sharpness, the clipping overlay, the perceptual hash — because
the UI thread doing any of it was measured at 160ms per keypress even on
already-cached frames.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from photocull.cache.memory_cache import ByteBudgetLRUCache
from photocull.config import Settings, default_config_dir
from photocull.decode.base import PREVIEW_SOURCES, Decoder, DecodeError
from photocull.decode.preview import PreviewSource, load_preview
from photocull.file_pairing import ImagePair
from photocull.metadata.exif import (
    ExifToolError, capture_time, read_metadata_batch,
)
from photocull.scoring.blur import blur_score_region, measure_sharpness
from photocull.scoring.burst import phash_from_array
from photocull.scoring.composite import ImageScore
from photocull.scoring.eyes import (
    DEFAULT_DETECT_CONFIDENCE, DEFAULT_MAX_FACES, DEFAULT_SEARCH_DEPTH,
    EyeOpenDetector, FaceResult, ensure_finder, ensure_model,
)
from photocull.scoring.exposure import clipping_masks, clipping_overlay_rgb
from photocull.ui.histogram import channel_histograms, normalize_for_display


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


class _WorkerSignals(QObject):
    # QRunnable isn't a QObject, so signals live on a companion object.
    finished = Signal(int, str, object, int)   # index, cache_key, result, generation


class PreviewJob(QRunnable):
    """Decode one frame and measure everything the app knows about it.

    Public because the RAW screening pass in `ui/screening.py` runs exactly
    this, with `raw_preview_source` forced to a full decode. Two copies of
    the measurement pipeline would drift, and then a frame's numbers would
    depend on which pass happened to produce them.
    """

    def __init__(
        self,
        index: int,
        cache_key: str,
        pair: ImagePair,
        decoder: Decoder,
        settings: Settings,
        signals: _WorkerSignals,
        generation: int = 0,
        eyes: "EyeDetection | None" = None,
        build_overlay: bool = True,
    ):
        super().__init__()
        self.index = index
        self.cache_key = cache_key
        self.pair = pair
        self.decoder = decoder
        self.settings = settings
        self.signals = signals
        self.eyes = eyes
        # The screening pass throws the pixels away, so painting a
        # full-size clipping overlay for it is a copy of the frame that
        # nothing will ever look at.
        self.build_overlay = build_overlay
        # Which settings this job was started under. A job already running
        # when the user changes a threshold would otherwise land in the
        # cache measured against the old one, and look like the new setting
        # simply did not work.
        self.generation = generation

    def run(self) -> None:
        rgb, error, metadata, source = None, None, None, None
        try:
            rgb, source = load_preview(
                self.pair, self.decoder, self.settings.raw_preview_source
            )
            rgb = downscale_to_max_edge(rgb, self.settings.preview_max_edge)
        except DecodeError as e:
            error = str(e)
        except Exception as e:  # a worker thread must never take the app down
            error = f"unexpected decode failure: {e}"

        full_size = None
        if error is None:
            try:
                metadata, full_size = frame_metadata(self.pair, source)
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
                    rgb, self.settings.clipping_config()
                )
                pixels = rgb.shape[0] * rgb.shape[1]
                highlight_frac = float(np.count_nonzero(highlight_mask)) / pixels
                shadow_frac = float(np.count_nonzero(shadow_mask)) / pixels
                # Built eagerly rather than on toggle: composing it costs
                # ~15ms, which is nothing here and a visible stutter on the
                # UI thread. The masks it needs are already in hand.
                if self.build_overlay:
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
                detector = self.eyes.get() if self.eyes is not None else None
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
                            if self.settings.eye_check_all_faces else face.eye_open
                        )
                        subject_focus = blur_score_region(gray, face.face_box)

                score = ImageScore(
                    file_id=self.cache_key,
                    blur=sharpness.overall,
                    focus=sharpness.best_region,
                    subject_focus=subject_focus,
                    eye_open_score=eye_open,
                    highlight_clip_frac=highlight_frac,
                    shadow_clip_frac=shadow_frac,
                )
                phash = phash_from_array(rgb)
            except Exception as e:
                error = error or f"could not measure {self.pair.basename}: {e}"

        captured_at = capture_time(metadata) if metadata else None

        if rgb is None:
            rgb = np.zeros((1, 1, 3), dtype=np.uint8)
        try:
            self.signals.finished.emit(
                self.index,
                self.cache_key,
                PreviewResult(
                    rgb, metadata, error, histogram, highlight_frac, shadow_frac,
                    overlay, score, captured_at, phash, source, face, full_size,
                ),
                self.generation,
            )
        except RuntimeError:
            # The window this job belonged to has gone, so there is nobody
            # left to hand the frame to. Leaving one shoot for another closes
            # a window while its workers are still in flight, and PySide
            # raises "Signal source has been deleted" from inside run() —
            # which it then prints as an unhandled error in a QRunnable.
            #
            # Dropping it is correct rather than merely quiet: the result is
            # measurements of a folder nobody is looking at any more, and the
            # cache that would have held them went with the window. Narrow to
            # RuntimeError on purpose — a decode failure is already handled
            # above and must still be reported.
            pass


class PreviewPrefetcher(QObject):
    """Decodes previews off the UI thread and caches them by file path."""

    ready = Signal(int, object)   # index, PreviewResult — index may be stale

    def __init__(self, pairs: list[ImagePair], decoder: Decoder, settings: Settings,
                 budget_bytes: int | None = None, parent=None):
        super().__init__(parent)
        self.pairs = pairs
        self.decoder = decoder
        self.settings = settings

        self.cache = ByteBudgetLRUCache(
            budget_bytes if budget_bytes is not None else settings.effective_cache_bytes()
        )
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(settings.effective_prefetch_threads())
        self._in_flight: set[str] = set()
        self._generation = 0
        self._eyes = EyeDetection(
            max_faces=settings.eye_max_faces,
            search_depth=settings.eye_search_depth,
            confidence=settings.eye_detect_confidence,
        )
        self._signals = _WorkerSignals()
        self._signals.finished.connect(self._on_finished)

    @property
    def eyes(self) -> EyeDetection:
        """The face detector, for anything else that wants the same one.

        It holds a landmarker per thread, so sharing it across pools is
        safe, and sharing it is the point: two of them would hold two
        copies of the models.
        """
        return self._eyes

    def cache_key(self, pair: ImagePair) -> str:
        """Keyed by the path *and* the source that produced the pixels.

        The three preview sources give three different pictures of the same
        file, and they were sharing one key — so changing the source had to
        throw the whole cache away to avoid serving the wrong one, and a
        frame developed by the screening pass could not be kept alongside
        the camera preview of it.

        With the source in the key, switching modes selects a different
        entry rather than invalidating everything, and the screening pass
        can leave its work where browsing will find it.
        """
        return f"{self.settings.raw_preview_source}|{pair.display_path}"

    @staticmethod
    def keys_for(pair: ImagePair) -> list[str]:
        """Every key this pair could be cached under, for invalidation."""
        return [f"{source}|{pair.display_path}" for source in PREVIEW_SOURCES]

    def get_cached(self, index: int) -> PreviewResult | None:
        if not (0 <= index < len(self.pairs)):
            return None
        return self.cache.get(self.cache_key(self.pairs[index]))

    def adopt(self, pair: ImagePair, source: str, result: PreviewResult) -> None:
        """Take a frame someone else decoded, under that source's key.

        The screening pass develops every RAW in the folder and would
        otherwise drop the pixels. Keeping them means switching the preview
        source to "Develop the RAW" afterwards is instant for as much of
        the shoot as the budget holds, rather than a second pass.
        """
        self.cache.put(f"{source}|{pair.display_path}", result, result.nbytes)

    def request(self, index: int) -> PreviewResult | None:
        """Return the frame if it's already decoded, otherwise queue it.

        Never blocks: a cache miss returns None and the caller shows a
        placeholder until `ready` fires. Prefetched frames carry their
        metadata too, so the panel is populated the moment you arrive
        rather than a exiftool spawn later.
        """
        if not (0 <= index < len(self.pairs)):
            return None
        pair = self.pairs[index]
        key = self.cache_key(pair)

        cached = self.cache.get(key)
        if cached is not None:
            return cached

        if key in self._in_flight:
            return None
        self._in_flight.add(key)
        self._pool.start(
            PreviewJob(index, key, pair, self.decoder, self.settings,
                        self._signals, self._generation,
                        self._eyes if self.settings.detect_eyes else None)
        )
        return None

    def prefetch_around(self, index: int, radius: int | None = None) -> None:
        """Queue the frames either side of the cursor, nearest first."""
        radius = self.settings.prefetch_radius if radius is None else radius
        for offset in range(1, radius + 1):
            for neighbour in (index + offset, index - offset):
                if 0 <= neighbour < len(self.pairs):
                    self.request(neighbour)

    def forget(self, pairs: Iterable[ImagePair]) -> None:
        """Drop the cached decode of frames whose files have changed.

        Committing a rotation rewrites the EXIF Orientation the decoder
        turns the frame by, so the cached preview is of the old geometry.
        Nothing else notices: the cache is keyed by path, and the write
        preserves the file's modification time on purpose, so a stale
        entry is indistinguishable from a fresh one and would be served
        for the rest of the session.
        """
        for pair in pairs:
            for key in self.keys_for(pair):
                self.cache.discard(key)

    def apply_settings(self, settings: Settings, invalidate: bool) -> None:
        """Adopt new settings, throwing away work they invalidate.

        Without the invalidation a changed threshold appears to do nothing:
        every frame on screen was measured under the old one and the cache
        hands it straight back.
        """
        self.settings = settings
        self._pool.setMaxThreadCount(settings.effective_prefetch_threads())
        # The face limit and the search depth are both baked into the
        # detector when it is built, so changing either needs a new one
        # rather than a new setting on the old.
        if (settings.eye_max_faces != self._eyes.max_faces
                or settings.eye_search_depth != self._eyes.search_depth
                or settings.eye_detect_confidence != self._eyes.confidence):
            self._eyes = EyeDetection(
                max_faces=settings.eye_max_faces,
                search_depth=settings.eye_search_depth,
                confidence=settings.eye_detect_confidence,
            )
        if invalidate:
            self.cache.clear()
            self._generation += 1
            self._in_flight.clear()

    def request_all(self) -> None:
        """Queue every frame. Used when a view needs the whole shoot scored
        (the review queue) rather than just what's near the cursor."""
        for index in range(len(self.pairs)):
            self.request(index)

    def shutdown(self) -> None:
        """Let running jobs finish before the interpreter tears down.

        Qt objects the workers touch must outlive them, so closing the
        window without this can crash on exit rather than quit.
        """
        self._pool.clear()
        self._pool.waitForDone(5000)

    def _on_finished(
        self, index: int, cache_key: str, result: PreviewResult, generation: int
    ) -> None:
        self._in_flight.discard(cache_key)
        if generation != self._generation:
            return      # measured under settings the user has since changed
        self.cache.put(cache_key, result, result.nbytes)
        self.ready.emit(index, result)


# ---- full-resolution decode, for zoom -----------------------------------

class _FullDecodeSignals(QObject):
    finished = Signal(int, str, object, str, int)  # index, key, ndarray|None, error, gen


class _FullDecodeJob(QRunnable):
    def __init__(self, index: int, key: str, pair: ImagePair, decoder: Decoder,
                 signals: _FullDecodeSignals, generation: int = 0):
        super().__init__()
        self.index, self.key, self.pair = index, key, pair
        self.decoder, self.signals = decoder, signals
        self.generation = generation

    def run(self) -> None:
        rgb, error = None, ""
        try:
            if self.pair.raw_path is not None:
                rgb = self.decoder.decode_full(self.pair.raw_path)
            else:
                from photocull.decode.preview import load_jpeg_rgb
                rgb = load_jpeg_rgb(self.pair.jpeg_path)
        except DecodeError as e:
            error = str(e)
        except Exception as e:
            error = f"unexpected decode failure: {e}"
        self.signals.finished.emit(self.index, self.key, rgb, error, self.generation)


class FullImagePrefetcher(QObject):
    """Full demosaic decodes for zoom, scheduled one at a time.

    Deliberately not a QThreadPool queue. A full decode is ~800ms and
    ~72MB on a 24MP body, so arrowing through a shoot would otherwise pile
    up a backlog of jobs for frames the user left long ago, each holding that
    much when it
    lands. Instead there is one job in flight and a want-list that the
    caller is free to throw away.
    """

    ready = Signal(int, object)   # index, ndarray

    def __init__(self, pairs: list[ImagePair], decoder: Decoder, settings: Settings,
                 budget_bytes: int | None = None, parent=None):
        super().__init__(parent)
        self.pairs = pairs
        self.decoder = decoder
        self.settings = settings
        self.cache = ByteBudgetLRUCache(
            budget_bytes if budget_bytes is not None else settings.effective_cache_bytes()
        )
        self.errors: dict[str, str] = {}
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._wanted: list[int] = []
        self._active: str | None = None
        self._generation = 0
        self._signals = _FullDecodeSignals()
        self._signals.finished.connect(self._on_finished)

    @staticmethod
    def cache_key(pair: ImagePair) -> str:
        return str(pair.raw_path or pair.jpeg_path)

    def get_cached(self, index: int) -> np.ndarray | None:
        if not (0 <= index < len(self.pairs)):
            return None
        return self.cache.get(self.cache_key(self.pairs[index]))

    def forget(self, pairs: Iterable[ImagePair]) -> None:
        """The zoom decode of a rewritten file is stale for the same reason
        the preview is, and it is the one the user inspects most closely."""
        for pair in pairs:
            key = self.cache_key(pair)
            self.cache.discard(key)
            self.errors.pop(key, None)

    def request(self, index: int) -> np.ndarray | None:
        """Return the full decode if it's ready, otherwise want it."""
        if not (0 <= index < len(self.pairs)):
            return None
        key = self.cache_key(self.pairs[index])
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        if key in self.errors:
            return None
        if index not in self._wanted and key != self._active:
            self._wanted.append(index)
        self._pump()
        return None

    def apply_settings(self, settings: Settings, invalidate: bool) -> None:
        """Adopt new settings; drop decoded arrays if they were developed
        with different options (noise reduction, brightness, backend)."""
        self.settings = settings
        if invalidate:
            self.cache.clear()
            self.errors.clear()
            self._wanted.clear()
            self._generation += 1

    def cancel_pending(self) -> None:
        """Forget everything not yet started. The running job still
        finishes — interrupting libraw mid-decode isn't worth the risk."""
        self._wanted.clear()

    def is_busy(self) -> bool:
        return self._active is not None

    def prefetch_around(self, index: int) -> None:
        for offset in range(1, self.settings.zoom_prefetch_radius + 1):
            for neighbour in (index + offset, index - offset):
                if 0 <= neighbour < len(self.pairs):
                    self.request(neighbour)

    def _pump(self) -> None:
        while self._active is None and self._wanted:
            index = self._wanted.pop(0)
            key = self.cache_key(self.pairs[index])
            if self.cache.get(key) is not None or key in self.errors:
                continue
            self._active = key
            self._pool.start(
                _FullDecodeJob(index, key, self.pairs[index], self.decoder,
                               self._signals, self._generation)
            )

    def shutdown(self) -> None:
        self._wanted.clear()
        self._pool.clear()
        self._pool.waitForDone(10000)

    def _on_finished(self, index: int, key: str, rgb, error: str, generation: int) -> None:
        if self._active == key:
            self._active = None
        if generation != self._generation:
            self._pump()
            return      # developed with options the user has since changed
        if rgb is None:
            # Remembered so a broken file isn't retried on every arrival.
            self.errors[key] = error or "decode failed"
        else:
            self.cache.put(key, rgb, int(rgb.nbytes))
            self.ready.emit(index, rgb)
        self._pump()
