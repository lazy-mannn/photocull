"""The object that owns whichever window is on screen.

Separate from `main` so that starting a headless scan does not import
Qt. On a machine with no display libraries installed, importing
PySide6.QtWidgets is not merely wasteful — it fails.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject

from photocull.config import Settings, settings_path
from photocull.ui.main_window import MainWindow
from photocull.ui.start_screen import StartScreen, remember_folder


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
