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

from PySide6.QtCore import QObject, QSocketNotifier
from PySide6.QtWidgets import QApplication

from photocull import __version__
from photocull.config import Settings, load_settings, settings_path
from photocull.ui.main_window import MainWindow
from photocull.ui.start_screen import StartScreen, remember_folder
from photocull.ui.theme import apply_theme


class Session(QObject):
    """Swaps between the start screen and a culling window.

    They are separate windows rather than two pages of one, because they
    want opposite things: the start screen is a normal window with a title
    bar, and the culling window opens full screen with nothing beside the
    photograph. Something has to hold the reference to whichever is up, or
    Python collects it out from under the user.
    """

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.settings = settings
        self._start: StartScreen | None = None
        self._window: MainWindow | None = None

    def show_start(self) -> None:
        if self._start is None:
            self._start = StartScreen(self.settings.recent_folders)
            self._start.folder_chosen.connect(self.open_folder)
        else:
            self._start.set_recent(self.settings.recent_folders)
        self._start.show()
        self._start.raise_()
        self._start.activateWindow()

    def open_folder(self, folder: Path) -> None:
        self._adopt_window_choices()
        self.settings = replace(
            self.settings,
            recent_folders=remember_folder(self.settings.recent_folders, folder),
        )
        self._remember()

        previous = self._window
        self._window = MainWindow(folder, self.settings)
        self._window.open_folder_requested.connect(self._back_to_start)
        self._window.set_fullscreen(self.settings.start_fullscreen)
        if self._start is not None:
            self._start.hide()
        if previous is not None:
            previous.close()

    def _back_to_start(self) -> None:
        """Ctrl+O. The culling window stays open behind the chooser, so
        cancelling leaves you where you were rather than nowhere."""
        self._adopt_window_choices()
        self.show_start()

    def _adopt_window_choices(self) -> None:
        """Take back the choices the culling window owns while it is up.

        Full screen is toggled in there with F11, and the next folder has to
        open the way the last one was left — otherwise choosing a window and
        then opening another shoot silently puts you back in full screen.
        """
        if self._window is None:
            return
        self.settings = replace(
            self.settings,
            start_fullscreen=self._window.settings.start_fullscreen,
            side_panel_width=self._window.settings.side_panel_width,
        )

    def _remember(self) -> None:
        """Persist the workspace choices and nothing else.

        Same rule as the side panel's width: settings applied live from the
        panel are not saved unless Save is pressed, so writing the whole
        object here would quietly keep every threshold that was only being
        tried out.
        """
        path = settings_path()
        try:
            stored = Settings.load(path)
            replace(
                stored,
                recent_folders=self.settings.recent_folders,
                start_fullscreen=self.settings.start_fullscreen,
            ).save(path)
        except OSError:
            pass    # read-only home; a recent list is not worth an error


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
        help="the shoot to open",
    )
    parser.add_argument(
        "-V", "--version",
        action="version",
        version=f"photocull {__version__}",
    )
    screen = parser.add_mutually_exclusive_group()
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
    return parser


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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(sys.argv[1:] if argv is None else argv)

    folder = None
    if arguments.folder is not None:
        folder = resolve_folder(parser, arguments.folder)

    settings = load_settings()
    if arguments.fullscreen is not None:
        settings = replace(settings, start_fullscreen=arguments.fullscreen)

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


if __name__ == "__main__":
    sys.exit(main())
