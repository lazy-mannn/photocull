"""Measure the UI-thread cost per keypress.

The project's main performance invariant is that the UI thread never
decodes and never does image maths. This is how that gets checked after a
change, rather than assumed — the last two "obvious" optimisations in this
codebase were both slower than what they replaced.

Frames are generated, not read. Run it with no arguments:

    python tools/bench_ui.py

It writes ~200MB of synthetic 20MP JPEGs to a temporary directory and
deletes them afterwards unless --keep is given.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def generate_shoot(folder: Path, count: int, width: int, height: int) -> None:
    """Synthetic frames with real EXIF: two bursts, then singles.

    Deliberately not smooth: grain is what makes the sharpness score and the
    perceptual hash do real work, and a clipped corner at each end gives the
    clipping overlay something to find.
    """
    import numpy as np
    from PIL import Image

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tests.fixtures import (
        EXIF_SUB_IFD, TAG_DATETIME_ORIGINAL, TAG_SUBSEC_TIME_ORIGINAL,
    )

    folder.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)
    grid_y, grid_x = np.mgrid[0:height, 0:width].astype(np.float32)
    base_time = datetime(2026, 1, 1, 12, 0, 0)
    offsets = [0.0, 0.26, 0.52, 180.0, 180.28, 180.55] + [
        600.0 + 300 * i for i in range(max(0, count - 6))
    ]

    for index in range(count):
        base = (np.sin(grid_x / 400 + index) * 60 + np.cos(grid_y / 300) * 50 + 128)
        frame = np.stack([base, base * 0.92 + 15, base * 1.08 - 12], -1)
        frame += rng.normal(0, 6, frame.shape)
        frame[:200, :200] = 255      # a blown corner
        frame[-200:, -200:] = 0      # and a crushed one
        image = Image.fromarray(frame.clip(0, 255).astype("uint8"))
        stamp = base_time + timedelta(seconds=offsets[index])
        exif = image.getexif()
        sub_ifd = exif.get_ifd(EXIF_SUB_IFD)
        sub_ifd[TAG_DATETIME_ORIGINAL] = stamp.strftime("%Y:%m:%d %H:%M:%S")
        sub_ifd[TAG_SUBSEC_TIME_ORIGINAL] = f"{stamp.microsecond // 10000:02d}"
        image.save(folder / f"IMG_{index:04d}.JPG", quality=92, exif=exif)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--width", type=int, default=5568)
    parser.add_argument("--height", type=int, default=3712)
    parser.add_argument("--folder", type=Path, default=None,
                        help="use an existing folder of generated frames")
    parser.add_argument("--keep", action="store_true",
                        help="don't delete the generated frames")
    args = parser.parse_args()

    workspace = Path(tempfile.mkdtemp(prefix="photocull-bench-"))
    # Never write into the user's real config directory from a benchmark.
    os.environ["XDG_CONFIG_HOME"] = str(workspace / "config")
    shoot = args.folder or (workspace / "shoot")

    from PySide6.QtCore import QCoreApplication, QDeadlineTimer, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from photocull.config import Settings
    from photocull.ui.main_window import MainWindow

    try:
        if args.folder is None:
            print(f"generating {args.frames} × {args.width}x{args.height} frames…")
            generate_shoot(shoot, args.frames, args.width, args.height)

        # Held, not used: Qt collects an unreferenced QApplication.
        _app = QApplication.instance() or QApplication([])
        window = MainWindow(shoot, Settings(prefetch_radius=3))
        window.resize(1600, 1000)
        window.show()
        for _ in range(20):
            QCoreApplication.processEvents()

        def settle(timeout_ms: int = 180_000) -> None:
            deadline = QDeadlineTimer(timeout_ms)
            while not deadline.hasExpired():
                QCoreApplication.processEvents()
                if not window.prefetcher._in_flight and not window.full_prefetcher.is_busy():
                    return

        def press(key, label: str, repeats: int, repaint: bool) -> None:
            costs = []
            for _ in range(repeats):
                start = time.perf_counter()
                window.keyPressEvent(
                    QKeyEvent(QKeyEvent.Type.KeyPress, key,
                              Qt.KeyboardModifier.NoModifier, "")
                )
                if repaint:
                    window.view.repaint()
                    window.histogram.repaint()
                costs.append((time.perf_counter() - start) * 1000)
            median = sorted(costs)[len(costs) // 2]
            print(f"  {label:42s} median {median:6.2f} ms   max {max(costs):6.2f} ms")

        frames = len(window.pairs)
        print(f"frames: {frames}   view: {window.view.size().toTuple()}")

        print("\ncold — nothing cached ahead:")
        window.position = 0
        press(Qt.Key.Key_Right, "arrow, handler only", 5, repaint=False)

        print("\nwarming the whole shoot…")
        started = time.perf_counter()
        window.prefetcher.request_all()
        settle()
        print(f"  {frames} frames in {time.perf_counter() - started:.1f}s "
              f"({window.settings.effective_prefetch_threads()} threads)")
        print(f"  scored {len(window._scores)}/{frames}   "
              f"bursts {[len(b) for b in window._bursts]}")
        print(f"  preview cache {window.prefetcher.cache.current_bytes / 1e6:.0f} MB")

        print("\nwarm — everything cached:")
        window.position = 0
        press(Qt.Key.Key_Right, "arrow, handler only", 7, repaint=False)
        window.position = 0
        press(Qt.Key.Key_Right, "arrow, handler + repaint", 7, repaint=True)
        window.position = 0
        press(Qt.Key.Key_J, "toggle clipping overlay", 1, repaint=True)
        press(Qt.Key.Key_Right, "arrow with overlay on", 7, repaint=True)
        press(Qt.Key.Key_J, "toggle clipping overlay off", 1, repaint=True)

        print("\nzoom:")
        press(Qt.Key.Key_Z, "press Z (decode not yet ready)", 1, repaint=True)
        settle()
        window.position = 0
        press(Qt.Key.Key_Right, "arrow at 100%", 5, repaint=True)
        costs = []
        for _ in range(20):
            start = time.perf_counter()
            window.view.pan_by(0.01, 0.0)
            window.view.repaint()
            costs.append((time.perf_counter() - start) * 1000)
        print(f"  {'pan one step at 100%':42s} median {sorted(costs)[10]:6.2f} ms")

        def repaints(label: str, prepare, repeats: int = 7) -> None:
            costs = []
            for step in range(repeats):
                prepare(step)
                start = time.perf_counter()
                window.view.repaint()
                costs.append((time.perf_counter() - start) * 1000)
            median = sorted(costs)[len(costs) // 2]
            print(f"  {label:42s} median {median:6.2f} ms   max {max(costs):6.2f} ms")

        # Rotation is applied to the viewport-sized crop rather than to the
        # source array, so it must not scale with the size of the decode.
        # This is the measurement that claim rests on.
        window.view.set_zoom(1.0)
        repaints("repaint at 100%, unrotated", lambda step: None)
        window.view.set_rotation(1)
        repaints("repaint at 100%, rotated 90°", lambda step: None)
        window.view.set_rotation(0)

        # The clipping overlay at 1:1 is measured on the crop, because the
        # full decode has no precomputed overlay and should not have one.
        # This is what that costs, and it is the number that decides whether
        # J is allowed to ride on the full decode at all.
        window.view.set_overlay_enabled(True)
        repaints("repaint at 100%, clipping overlay", lambda step: None)
        window.view.set_overlay_enabled(False)

        # Wheel zoom re-crops and re-scales on every notch, which is the
        # one path that does work proportional to the zoom level.
        def zoom_step(step: int) -> None:
            window.view.set_zoom(1.0 + 0.25 * (step % 8))
        repaints("wheel zoom, one notch", zoom_step)

        print(f"  full cache {window.full_prefetcher.cache.current_bytes / 1e6:.0f} MB")

        window.close()
    finally:
        if args.keep:
            print(f"\nkept: {workspace}")
        else:
            shutil.rmtree(workspace, ignore_errors=True)


if __name__ == "__main__":
    main()
