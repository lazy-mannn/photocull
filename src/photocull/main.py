"""Entry point, and the object that owns whichever window is on screen.

A folder on the command line still works — it is how the desktop entry
passes one when you open a folder from a file manager, and it is faster
than clicking when you already know where the shoot is. Without one you get
the start screen instead, because an application that cannot be opened
without typing a path is one most people cannot open.
"""
from __future__ import annotations

import argparse
import signal
import socket
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from photocull import __version__
from photocull.config import Settings, load_settings
from photocull.scan import default_jobs, run_scan

# Qt is imported inside run_window, not here. `photocull --scan` has no
# window and must not need a display to have been available — on a box with
# no display libraries installed, importing QtWidgets does not merely waste
# time, it fails. These two are for the annotations only.
if TYPE_CHECKING:
    from PySide6.QtCore import QSocketNotifier
    from PySide6.QtWidgets import QApplication


# ---- the command line -------------------------------------------------

DESCRIPTION = """\
Go through a folder of photographs and decide which ones to keep.

Ratings, picks and rejects are written to XMP sidecar files beside the
originals. Nothing is deleted, and nothing is moved unless you ask for it
from inside the window.
"""

EPILOGUE = """\
With no FOLDER, photocull opens a window to choose one in.

Press F1 in the window for the keys, or comma for the settings.

Qt reads its usual environment variables, which is the way to reach its
options here: QT_QPA_PLATFORM to force a display backend (xcb, wayland,
offscreen), QT_SCALE_FACTOR to scale the interface.
"""


def build_parser() -> argparse.ArgumentParser:
    """The command line.

    Qt's own arguments are deliberately not forwarded. Passing argv through
    to QApplication means a mistyped option is swallowed instead of
    reported, and every Qt option that matters has an environment variable
    — named in the epilogue — that does the same job.
    """
    parser = argparse.ArgumentParser(
        prog="photocull",
        description=DESCRIPTION,
        epilog=EPILOGUE,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "folder",
        nargs="?",
        metavar="FOLDER",
        help="the shoot to open, or to scan",
    )
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"photocull {__version__}",
    )

    window = parser.add_argument_group("window")
    screen = window.add_mutually_exclusive_group()
    screen.add_argument(
        "--fullscreen",
        dest="fullscreen",
        action="store_true",
        default=None,
        help="open full screen, ignoring the saved setting for this run",
    )
    screen.add_argument(
        "--windowed",
        dest="fullscreen",
        action="store_false",
        help="open in a window, ignoring the saved setting for this run",
    )

    scan = parser.add_argument_group(
        "scanning",
        "Measure a shoot without opening a window. Results go to stdout and "
        "progress to stderr, so the output pipes.",
    )
    scan.add_argument(
        "-s", "--scan",
        action="store_true",
        help="measure FOLDER and print the results instead of opening it",
    )
    scan.add_argument(
        "--json",
        action="store_true",
        help="one JSON object per frame per line, rather than a table",
    )
    scan.add_argument(
        "-j", "--jobs",
        type=int,
        metavar="N",
        default=default_jobs(),
        help=f"frames to measure at once (default: {default_jobs()})",
    )
    scan.add_argument(
        "--eyes",
        action="store_true",
        help="also look for faces and score whether the eyes are open",
    )
    scan.add_argument(
        "--from-raw",
        action="store_true",
        help="develop the sensor data instead of reading the camera's "
             "preview: the stricter test, at roughly six times the cost",
    )
    scan.add_argument(
        "--calibrate",
        action="store_true",
        help="take the softness threshold from this shoot rather than from "
             "settings (buffers, so nothing prints until the end)",
    )
    scan.add_argument(
        "--blur-threshold",
        type=float,
        metavar="N",
        help="flag frames whose sharpest area scores below N",
    )
    scan.add_argument(
        "--write-scores",
        action="store_true",
        help="write each composite score to its XMP sidecar",
    )
    scan.add_argument(
        "--reject-below",
        type=float,
        metavar="SCORE",
        help="flag frames scoring below SCORE as rejected, in their "
             "sidecars — nothing is moved or deleted",
    )
    scan.add_argument(
        "-q", "--quiet",
        action="store_true",
        help="no progress or summary on stderr",
    )
    return parser


SCAN_ONLY = (
    ("--json", "json"), ("--eyes", "eyes"), ("--from-raw", "from_raw"),
    ("--calibrate", "calibrate"), ("--blur-threshold", "blur_threshold"),
    ("--write-scores", "write_scores"), ("--reject-below", "reject_below"),
    ("--quiet", "quiet"),
)


def check_scan_arguments(
    parser: argparse.ArgumentParser, arguments: argparse.Namespace
) -> None:
    """Refuse the combinations argparse cannot express.

    Silently ignoring `--json` on a run that opens a window would leave
    someone waiting for output that is never coming.
    """
    if arguments.scan:
        if arguments.folder is None:
            parser.error("--scan needs a FOLDER to scan")
        if arguments.jobs < 1:
            parser.error("--jobs must be at least 1")
        return
    for flag, attribute in SCAN_ONLY:
        value = getattr(arguments, attribute)
        if value not in (False, None):
            parser.error(f"{flag} only means something with --scan")


def resolve_folder(parser: argparse.ArgumentParser, value: str) -> Path:
    """Turn the FOLDER argument into a directory, or fail like a CLI should.

    `parser.error` writes to stderr and exits 2, which is what the shell
    expects from a bad argument — the previous version printed to stdout
    and exited 1, so a script could not tell it apart from a real failure
    and `photocull ... | head` swallowed the message.
    """
    folder = Path(value).expanduser()
    try:
        folder = folder.resolve(strict=True)
    except OSError:
        parser.error(f"no such folder: {value}")
    if not folder.is_dir():
        parser.error(f"not a folder: {folder}")
    return folder


def install_signal_handlers(
    app: QApplication,
) -> tuple[socket.socket, socket.socket, QSocketNotifier]:
    """Make Ctrl+C at the terminal quit, the way every other program does.

    `signal.signal` alone is not enough and looks like it should be. Python
    runs a signal handler between bytecodes, and while Qt is waiting for
    events it is inside C++ with no bytecodes to run — so SIGINT sat
    pending until the user happened to move the mouse, and on an idle
    window that is never. This is the documented way out: the C-level
    handler writes the signal number into a socket, that wakes the event
    loop, and the notifier's callback is Python, which is the bytecode the
    pending handler needs in order to run.

    Returns the objects that have to outlive this function. Letting the
    socket pair be collected closes the write end and disarms all of it,
    silently.
    """
    from PySide6.QtCore import QSocketNotifier

    reader, writer = socket.socketpair()
    for end in (reader, writer):
        end.setblocking(False)
    signal.set_wakeup_fd(writer.fileno())

    notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read)

    def drain() -> None:
        try:
            reader.recv(4096)
        except OSError:
            pass    # nothing to read; the handler has already run
    notifier.activated.connect(lambda *_: drain())

    def stop(number: int, _frame) -> None:
        # A second one means the first did not take — hand the signal back
        # to the kernel so Ctrl+C still works if shutdown wedges.
        signal.signal(number, signal.SIG_DFL)
        if number == signal.SIGINT:
            # The shell has just echoed ^C where the cursor was. Anything
            # printed after this belongs on its own line.
            print(file=sys.stderr)

        # Close the windows so the workers are stopped and the panel width
        # is written, but take the quit out of Qt's hands first: closing
        # the last window makes Qt call quit(), which is exit(0), and that
        # would race this exit code and usually win.
        app.setQuitOnLastWindowClosed(False)
        app.closeAllWindows()
        app.exit(128 + number)      # the shell's convention: 130 for SIGINT

    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, stop)

    return reader, writer, notifier


def run_window(folder: Path | None, settings: Settings) -> int:
    """Open the interface. Qt is imported here and nowhere above it."""
    from PySide6.QtWidgets import QApplication

    from photocull.ui.session import Session
    from photocull.ui.theme import apply_theme

    app = QApplication(sys.argv[:1])
    apply_theme(app)
    reader, writer, notifier = install_signal_handlers(app)

    session = Session(settings, parent=app)
    if folder is not None:
        session.open_folder(folder)
    else:
        session.show_start()

    try:
        return app.exec()
    finally:
        # Order matters. A wakeup fd left pointing at a closed descriptor
        # is a write to whatever gets that number next, so it is reset
        # before the socket pair goes.
        signal.set_wakeup_fd(-1)
        notifier.setEnabled(False)
        reader.close()
        writer.close()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(sys.argv[1:] if argv is None else argv)
    check_scan_arguments(parser, arguments)

    folder = None
    if arguments.folder is not None:
        folder = resolve_folder(parser, arguments.folder)

    settings = load_settings()

    if arguments.scan:
        try:
            return run_scan(
                folder,
                settings,
                jobs=arguments.jobs,
                as_json=arguments.json,
                detect_eyes=arguments.eyes or settings.detect_eyes,
                from_raw=arguments.from_raw,
                calibrate=arguments.calibrate,
                blur_threshold=arguments.blur_threshold,
                write_scores=arguments.write_scores,
                reject_below=arguments.reject_below,
                quiet=arguments.quiet,
            )
        except KeyboardInterrupt:
            # A scan is a plain Python loop, so Ctrl+C arrives here as an
            # exception rather than through the Qt handler. A traceback is
            # not what a shell should get for a deliberate interrupt.
            print("\ninterrupted", file=sys.stderr)
            return 128 + signal.SIGINT

    if arguments.fullscreen is not None:
        settings = replace(settings, start_fullscreen=arguments.fullscreen)
    return run_window(folder, settings)


if __name__ == "__main__":
    sys.exit(main())
