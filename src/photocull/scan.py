"""Culling a folder without opening a window.

The window is for judgement calls. This is for the part before them: run
every measurement over a shoot, print what it found, and optionally write
the results to sidecars. It is the same pipeline the window uses, through
`measure.measure_frame` — two implementations of "how sharp is this frame"
would eventually disagree, and then a score would mean different things
depending on which one produced it.

Nothing here imports Qt, so a scan on a headless box does not need a
display to have been available.

Output is either a table for a person or one JSON object per line for a
program. JSON Lines rather than one array because a shoot takes minutes to
measure and a caller should be able to see frames as they land — `jq -s`
collects them into an array for anyone who wants one.
"""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from photocull.config import Settings
from photocull.decode.base import PREVIEW_FULL_DECODE, Decoder, get_decoder
from photocull.file_pairing import ImagePair, pair_files
from photocull.measure import EyeDetection, measure_frame
from photocull.metadata.xmp import update_sidecar
from photocull.scoring.composite import (
    ImageScore, ReviewReason, flag_reasons, suggest_blur_threshold,
)


def quieten_opencv() -> None:
    """Stop OpenCV writing its own warnings over the progress line.

    Building the YuNet detector makes OpenCV 5 print "Targets are not
    supported by the new graph engine for now" — once per worker thread,
    on stderr, on every run. photocull does not ask for a target and there
    is nothing a user can do about it. Errors are still let through; only
    warnings and below are dropped.
    """
    try:
        import cv2
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    except Exception:
        pass    # an OpenCV without the logging helpers is not worth failing over


def default_jobs() -> int:
    """How many frames to measure at once.

    Capped for memory rather than for CPU: developing a RAW is ~72MB on a
    24MP body before the downscaled copy it is measured on, so four in
    flight is already most of a gigabyte. Unlike the window's screening
    pass this does not leave a core free — there is no interface to keep
    responsive.
    """
    return max(1, min(4, os.cpu_count() or 2))


@dataclass(frozen=True)
class ScannedFrame:
    """One frame, measured.

    Deliberately not a `PreviewResult`: that carries the decoded pixels and
    a clipping overlay, which is 20MB or so a frame. A scan of eight
    hundred frames keeps only this, so what is in memory at once is however
    many are being decoded rather than the whole shoot.
    """
    pair: ImagePair
    score: ImageScore | None
    error: str | None = None

    @property
    def name(self) -> str:
        return self.pair.basename


def _measure_one(
    pair: ImagePair, decoder: Decoder, settings: Settings,
    eyes: EyeDetection | None,
) -> ScannedFrame:
    result = measure_frame(
        pair, decoder, settings, pair.basename, eyes,
        # Nothing is going to look at a painted overlay, and building one
        # copies the frame.
        build_overlay=False,
    )
    return ScannedFrame(pair, result.score, result.error)


def measure_folder(
    folder: Path,
    settings: Settings,
    jobs: int,
    detect_eyes: bool = False,
    from_raw: bool = False,
    on_progress: Callable[[int, int], None] | None = None,
) -> Iterator[ScannedFrame]:
    """Measure every frame in `folder`, in file order, as they finish.

    `from_raw` develops the sensor data instead of reading the camera's
    own preview — the same stricter test the window's screening pass runs,
    at roughly six times the cost per frame. It is what answers "is this
    highlight recoverable", because the camera's JPEG has a tone curve
    baked into it and the raw file does not.
    """
    pairs = pair_files(folder)
    if not pairs:
        return

    if from_raw:
        settings = replace(settings, raw_preview_source=PREVIEW_FULL_DECODE)
    decoder = get_decoder(prefer_gpu=settings.prefer_gpu_decode)
    eyes = EyeDetection(
        max_faces=settings.eye_max_faces,
        search_depth=settings.eye_search_depth,
        confidence=settings.eye_detect_confidence,
    ) if detect_eyes else None

    done = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        # `map` keeps file order while running `jobs` at a time. Each task
        # returns a ScannedFrame rather than the decoded frame, so the
        # buffering that ordering requires holds a few hundred bytes per
        # frame instead of the whole shoot.
        for frame in pool.map(
            lambda pair: _measure_one(pair, decoder, settings, eyes), pairs
        ):
            done += 1
            if on_progress is not None:
                on_progress(done, len(pairs))
            yield frame


def reasons_for(
    frame: ScannedFrame, settings: Settings, blur_threshold: float,
) -> list[ReviewReason]:
    """Why this frame would be in the review queue, if it would."""
    if frame.score is None:
        return []
    return flag_reasons(
        frame.score,
        blur_threshold,
        settings.review_queue_highlight_threshold,
        settings.review_queue_shadow_threshold,
        settings.review_queue_eye_open_threshold,
    )


def calibrated_threshold(frames: list[ScannedFrame], fallback: float) -> float:
    """A softness threshold taken from this shoot, as Ctrl+T does.

    A fixed number cannot work across lenses and subjects: the value that
    is generous for a landscape flags every frame of a portrait session.
    """
    scores = [f.score for f in frames if f.score is not None]
    return suggest_blur_threshold(scores) if scores else fallback


# ---- output ------------------------------------------------------------

def table_header(name_width: int) -> str:
    return (f"{'FRAME':<{name_width}}  {'SHARP':>9}  {'FOCUS':>9}  "
            f"{'BLOWN':>7}  {'CRUSHED':>7}  {'EYES':>5}  VERDICT")


def table_row(
    frame: ScannedFrame, reasons: list[ReviewReason], name_width: int,
) -> str:
    if frame.score is None:
        return f"{frame.name:<{name_width}}  {'—':>9}  {'—':>9}  {'—':>7}  " \
               f"{'—':>7}  {'—':>5}  {frame.error or 'not measured'}"
    score = frame.score
    focus = "—" if score.focus is None else f"{score.focus:.0f}"
    eyes = "—" if score.eye_open_score is None else f"{score.eye_open_score:.2f}"
    verdict = ", ".join(reason.summary for reason in reasons) if reasons else "ok"
    return (f"{frame.name:<{name_width}}  {score.blur:>9.0f}  {focus:>9}  "
            f"{score.highlight_clip_frac:>7.1%}  {score.shadow_clip_frac:>7.1%}  "
            f"{eyes:>5}  {verdict}")


def json_row(frame: ScannedFrame, reasons: list[ReviewReason]) -> str:
    """One frame as a JSON object.

    Every field the table shows plus the composite score and the paths, so
    a caller never has to re-derive something the scan already worked out.
    """
    record: dict[str, object] = {
        "frame": frame.name,
        "raw": str(frame.pair.raw_path) if frame.pair.raw_path else None,
        "jpeg": str(frame.pair.jpeg_path) if frame.pair.jpeg_path else None,
    }
    if frame.score is None:
        record["error"] = frame.error or "not measured"
        return json.dumps(record)
    score = frame.score
    record.update({
        "composite": round(score.composite(), 4),
        "sharpness": round(score.blur, 2),
        "focus": None if score.focus is None else round(score.focus, 2),
        "subject_focus": (None if score.subject_focus is None
                          else round(score.subject_focus, 2)),
        "highlight_clipped": round(score.highlight_clip_frac, 6),
        "shadow_clipped": round(score.shadow_clip_frac, 6),
        "eye_open": (None if score.eye_open_score is None
                     else round(score.eye_open_score, 4)),
        "flagged": bool(reasons),
        "reasons": [reason.code for reason in reasons],
        "why": [reason.detail for reason in reasons],
    })
    return json.dumps(record)


def summary(frames: list[ScannedFrame], flagged: dict[str, int]) -> str:
    measured = sum(1 for f in frames if f.score is not None)
    failed = len(frames) - measured
    parts = [f"{len(frames)} frame(s), {measured} measured"]
    if failed:
        parts.append(f"{failed} could not be read")
    if flagged:
        faults = ", ".join(f"{count} {slug}" for slug, count in sorted(flagged.items()))
        parts.append(f"flagged: {faults}")
    else:
        parts.append("nothing flagged")
    return "; ".join(parts)


# ---- writing back ------------------------------------------------------

def write_back(
    frames: list[ScannedFrame],
    scores: bool = False,
    reject_below: float | None = None,
) -> tuple[int, int]:
    """Put results into XMP sidecars. Returns (scored, rejected) file counts.

    Sidecars only, as everywhere else in this program: no original is
    touched, nothing is moved, and a reject written here is the same flag
    the X key writes — `Ctrl+Shift+X` in the window is still the only thing
    that moves a file, and it asks first.

    Both halves of a RAW+JPEG pair get the sidecar, because the pair is one
    editable unit and rating half of it leaves darktable seeing an unrated
    NEF.
    """
    scored = rejected = 0
    for frame in frames:
        if frame.score is None:
            continue
        targets = [p for p in (frame.pair.raw_path, frame.pair.jpeg_path)
                   if p is not None]
        composite = round(frame.score.composite(), 4)
        reject = reject_below is not None and composite < reject_below
        for path in targets:
            changes: dict[str, object] = {}
            if scores:
                changes["score"] = composite
            if reject:
                changes["pick"] = "reject"
            if changes:
                update_sidecar(path, **changes)
        if scores and targets:
            scored += len(targets)
        if reject and targets:
            rejected += len(targets)
    return scored, rejected


# ---- the whole run -----------------------------------------------------

def run_scan(
    folder: Path,
    settings: Settings,
    jobs: int,
    as_json: bool = False,
    detect_eyes: bool = False,
    from_raw: bool = False,
    calibrate: bool = False,
    blur_threshold: float | None = None,
    write_scores: bool = False,
    reject_below: float | None = None,
    quiet: bool = False,
    out=None,
    err=None,
) -> int:
    """Scan `folder` and print the results. Returns a process exit code.

    Progress goes to stderr and results to stdout, so the output stays
    pipeable while a person watching still sees something happen during
    the several minutes a shoot takes.
    """
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    quieten_opencv()

    pairs = pair_files(folder)
    if not pairs:
        print(f"photocull: no photographs in {folder}", file=err)
        return 1

    name_width = max(len(pair.basename) for pair in pairs)
    threshold = (blur_threshold if blur_threshold is not None
                 else settings.review_queue_blur_threshold)

    def progress(done: int, total: int) -> None:
        if not quiet:
            print(f"\rmeasuring {done}/{total}", end="", file=err, flush=True)

    # Calibrating needs every frame's sharpness before any verdict can be
    # given, so it buffers. Without it, rows go out as they are measured.
    streaming = not calibrate
    if streaming and not as_json:
        print(table_header(name_width), file=out, flush=True)

    frames: list[ScannedFrame] = []
    flagged: dict[str, int] = {}

    def emit(frame: ScannedFrame) -> list[ReviewReason]:
        reasons = reasons_for(frame, settings, threshold)
        for reason in reasons:
            flagged[reason.code] = flagged.get(reason.code, 0) + 1
        print(json_row(frame, reasons) if as_json
              else table_row(frame, reasons, name_width), file=out, flush=True)
        return reasons

    for frame in measure_folder(
        folder, settings, jobs, detect_eyes, from_raw, progress
    ):
        frames.append(frame)
        if streaming:
            emit(frame)

    if not quiet:
        print("", file=err)     # end the progress line

    if calibrate:
        threshold = calibrated_threshold(frames, threshold)
        if not quiet:
            print(f"softness threshold from this shoot: {threshold:.0f}", file=err)
        if not as_json:
            print(table_header(name_width), file=out, flush=True)
        for frame in frames:
            emit(frame)

    if write_scores or reject_below is not None:
        scored, rejected = write_back(frames, write_scores, reject_below)
        print(f"wrote scores to {scored} sidecar(s), "
              f"rejected {rejected}", file=err)

    if not quiet:
        print(summary(frames, flagged), file=err)
    # One unreadable frame in a folder of eight hundred is not a failed
    # run. Nothing measurable at all is.
    return 0 if any(f.score is not None for f in frames) else 1
