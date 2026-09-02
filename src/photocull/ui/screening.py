"""Screen a whole shoot against the RAW data rather than the camera's JPEG.

Browsing measures the camera's own preview, because that is what makes
arrow-keying through a shoot feel instant. It is also the camera's
*interpretation*: a picture control and a tone curve are baked into it, so
a highlight that reads as blown there may still be sitting in the raw file
waiting to be pulled back, and one that reads as fine may already be gone.

This pass answers the other question — what does the sensor data say — for
every frame in the folder, and it is deliberately something you start and
walk away from. A full decode measured 723ms against 122ms for the camera
preview on a 20MP NEF, so a 600-frame card is minutes, not seconds.

**It is the same measurement, on different pixels.** The work is done by
`PreviewJob` with `raw_preview_source` forced to a full decode, which is
the exact code path browsing uses. That matters more than it looks: the
scores it produces have to be interchangeable with the ones browsing
produces, and a second copy of the pipeline would drift until they were
not. In particular the frame is downscaled to the same `preview_max_edge`
before anything is measured, because Laplacian variance scales with
resolution — measuring one frame at 6000px and its neighbour at 2560px
would put two numbers that cannot be compared into one threshold.

**Nothing is written.** The results live in memory and feed the review
queue; Ctrl+S is still the only thing that puts a score in a sidecar.

**The pixels are offered to the browsing cache on the way past.** They cost
700ms each to make and the preview cache is keyed by source, so a frame
developed here is exactly the entry "Develop the RAW" browsing would want —
and a review queue is far easier to trust when the picture you are judging
is the one the verdict was measured on. The cache is byte-budgeted, so a
shoot larger than the budget keeps the most recent frames and no more; that
is a cache behaving like a cache, not a promise being broken.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from photocull.config import Settings
from photocull.decode.base import PREVIEW_FULL_DECODE, Decoder
from photocull.decode.preview import RAW_FULL
from photocull.file_pairing import ImagePair
from photocull.scoring.composite import ImageScore
from photocull.scoring.eyes import FaceResult
from photocull.ui.prefetch import EyeDetection, PreviewJob, PreviewResult


@dataclass(frozen=True)
class ScreenedFrame:
    """One frame's verdict from the RAW, without the frame.

    Deliberately not a `PreviewResult`: a screening pass covers the whole
    folder, and keeping a decoded array per frame in *this* dictionary
    would be tens of gigabytes on a real card. This is what survives for
    every frame screened, however long ago. The pixels go to the preview
    cache instead, which has a byte budget and evicts.
    """
    key: str
    score: ImageScore | None
    captured_at: datetime | None = None
    phash: object = None
    face: FaceResult | None = None
    # Whether the pixels behind these numbers really were developed sensor
    # data. False for a JPEG-only frame, which has no RAW to develop and is
    # screened on the only pixels it has — worth saying rather than
    # implying the whole folder got the deeper look.
    developed: bool = False
    error: str | None = None


@dataclass(frozen=True)
class ScreeningReport:
    done: int
    total: int
    developed: int
    failed: int
    stopped: bool

    def summary(self) -> str:
        if self.total == 0:
            return "every frame had already been screened"
        what = f"screened {self.done} of {self.total} frame(s) against the RAW"
        if self.stopped:
            what = f"stopped after {self.done} of {self.total} frame(s)"
        extra = []
        if self.developed != self.done:
            extra.append(f"{self.done - self.developed} had no RAW to develop")
        if self.failed:
            extra.append(f"{self.failed} could not be decoded")
        return what + (f" — {', '.join(extra)}" if extra else "")


def default_screening_threads() -> int:
    """How many full decodes to run at once.

    Capped for memory rather than for CPU. A full decode is ~72MB on a 24MP
    body before the downscaled copy it is measured on, so the ceiling is
    about what can be in flight at once without the screening pass becoming
    the reason the machine starts swapping. One core is left for the
    browsing prefetch, so the app stays usable while this runs — the point
    is to walk away from it, not to be locked out of it.
    """
    return max(1, min(3, (os.cpu_count() or 2) - 1))


class _ScreeningSignals(QObject):
    # `finished` has the shape PreviewJob emits through. `skipped` is for a
    # job that was queued and then cancelled: it still reports, because the
    # pass ends by counting jobs back rather than by asking the pool
    # whether it looks idle.
    finished = Signal(int, str, object, int)   # index, key, result, generation
    skipped = Signal(int)                      # generation


class _ScreenJob(QRunnable):
    """One queued frame, which may have been cancelled before its turn.

    Cancelling by draining the queue would be simpler, but `QThreadPool`
    does not say how many runnables it threw away, and a pass that cannot
    count its own jobs back cannot tell when it has finished. So every job
    reports exactly once, and a cancelled one reports immediately without
    decoding.
    """

    def __init__(self, job: PreviewJob, cancelled: threading.Event,
                 signals: _ScreeningSignals, generation: int):
        super().__init__()
        self._job = job
        self._cancelled = cancelled
        self._signals = signals
        self._generation = generation

    def run(self) -> None:
        if self._cancelled.is_set():
            self._signals.skipped.emit(self._generation)
            return
        self._job.run()


class RawScreener(QObject):
    """Runs the measurement pass over a folder, in the background.

    Stop does not interrupt a decode: libraw is in the middle of a C call
    and there is nothing safe to interrupt it with. Up to `threads` frames
    therefore finish after Stop is pressed, which is a second or so — and
    their results are kept, since they cost the same either way.
    """

    progress = Signal(int, int)          # measured, queued
    scored = Signal(object, object, object)   # ScreenedFrame, ImagePair, PreviewResult
    completed = Signal(object)           # ScreeningReport

    def __init__(self, decoder: Decoder, settings: Settings,
                 eyes: EyeDetection | None = None, parent=None):
        super().__init__(parent)
        self.decoder = decoder
        self.settings = settings
        self.eyes = eyes
        # Held so a result can be handed back with the frame it belongs to.
        self._pairs: list[ImagePair] = []
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(self._thread_count(settings))
        self._signals = _ScreeningSignals()
        self._signals.finished.connect(self._on_finished)
        self._signals.skipped.connect(self._on_skipped)
        self._cancelled = threading.Event()
        self._generation = 0
        self._submitted = 0
        self._returned = 0
        self._measured = 0
        self._developed = 0
        self._failed = 0

    @staticmethod
    def _thread_count(settings: Settings) -> int:
        configured = getattr(settings, "screening_threads", 0)
        return configured if configured > 0 else default_screening_threads()

    @staticmethod
    def key_for(pair: ImagePair) -> str:
        """Keyed by path, not by index.

        Every other measurement in the window is keyed by position in
        `pairs`, and a reject move renumbers all of them. A screening pass
        is long enough that losing it to a rescan would be the difference
        between the feature working and nobody using it.
        """
        return str(pair.display_path)

    @property
    def running(self) -> bool:
        return self._returned < self._submitted

    @property
    def stopping(self) -> bool:
        return self.running and self._cancelled.is_set()

    @property
    def measured(self) -> int:
        """Frames actually decoded and scored in the current pass."""
        return self._measured

    @property
    def queued(self) -> int:
        """Frames the current pass set out to do."""
        return self._submitted

    def apply_settings(self, settings: Settings) -> None:
        self.settings = settings
        self._pool.setMaxThreadCount(self._thread_count(settings))

    def start(self, pairs: list[ImagePair]) -> int:
        """Queue every frame given. Returns how many were queued.

        The caller decides what to skip — frames already screened, frames
        browsing has already measured from the RAW — because it is the one
        holding the results.
        """
        if self.running:
            return 0
        self._generation += 1
        self._cancelled = threading.Event()
        self._submitted = len(pairs)
        self._returned = 0
        self._measured = 0
        self._developed = 0
        self._failed = 0
        if not pairs:
            self.completed.emit(ScreeningReport(0, 0, 0, 0, False))
            return 0

        # Forced here rather than asked of the caller: a screening pass
        # that quietly measured the camera JPEG because that is what the
        # browsing setting says would be the same pass twice, reported as
        # something deeper.
        self._pairs = list(pairs)
        settings = replace(self.settings, raw_preview_source=PREVIEW_FULL_DECODE)
        # Eye detection stays opt-in here as everywhere else. Handing the
        # detector over unconditionally would spend 26-142ms a frame, across
        # a whole folder, for someone who had deliberately left it switched
        # off — minutes of work nobody asked for, added by a button about
        # exposure.
        eyes = self.eyes if settings.detect_eyes else None
        for index, pair in enumerate(pairs):
            self._pool.start(_ScreenJob(
                PreviewJob(
                    index, self.key_for(pair), pair, self.decoder, settings,
                    self._signals, self._generation, eyes,
                ),
                self._cancelled, self._signals, self._generation,
            ))
        self.progress.emit(0, self._submitted)
        return self._submitted

    def stop(self) -> None:
        """Cancel what has not started. What is running finishes and counts."""
        if self.running:
            self._cancelled.set()

    def shutdown(self) -> None:
        self._cancelled.set()
        self._pool.waitForDone(15000)

    def _on_skipped(self, generation: int) -> None:
        if generation != self._generation:
            return
        self._returned += 1
        self._settle()

    def _on_finished(self, index: int, key: str, result: PreviewResult,
                     generation: int) -> None:
        if generation != self._generation:
            return          # a pass the user has since restarted
        self._returned += 1
        self._measured += 1
        developed = bool(result.source is not None and result.source.kind == RAW_FULL)
        if developed:
            self._developed += 1
        if result.score is None:
            self._failed += 1
        pair = self._pairs[index] if 0 <= index < len(self._pairs) else None
        self.scored.emit(
            ScreenedFrame(
                key=key,
                score=result.score,
                captured_at=result.captured_at,
                phash=result.phash,
                face=result.face,
                developed=developed,
                error=result.error,
            ),
            pair,
            result,
        )
        self.progress.emit(self._measured, self._submitted)
        self._settle()

    def _settle(self) -> None:
        if self.running:
            return
        self.completed.emit(ScreeningReport(
            self._measured, self._submitted, self._developed, self._failed,
            self._cancelled.is_set(),
        ))
