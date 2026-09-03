"""The screen you land on when no folder was named.

photocull was a terminal command that took a path, which is fine for the
person who wrote it and no good for anyone else — a photo application that
cannot be opened without typing a path is one most people cannot open at
all. This is the other door: pick a folder, or take one you had open
recently, or drop one on the window.

It is a normal window with a title bar, unlike the culling view, which
opens full screen so nothing sits next to the photograph. The two are
different jobs and they look it.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from photocull.file_pairing import describe_folder, pair_files
from photocull.ui.theme import tip

# How many folders to keep. Long enough to cover a few shoots in flight,
# short enough that the list stays scannable rather than becoming history.
MAX_RECENT = 8


def remember_folder(recent: list[str], folder: Path) -> list[str]:
    """Put `folder` at the front, without duplicating it."""
    path = str(folder)
    kept = [p for p in recent if p != path]
    return [path, *kept][:MAX_RECENT]


class _RecentRow(QPushButton):
    """One remembered folder: its name, where it is, and what is in it."""

    def __init__(self, folder: Path, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.setProperty("role", "recent")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(1)

        name = QLabel(folder.name or str(folder))
        name.setProperty("role", "recent-name")
        layout.addWidget(name)

        detail = QLabel(self._describe(folder))
        detail.setProperty("role", "recent-path")
        layout.addWidget(detail)

        self.setToolTip(tip(str(folder)))
        self.setEnabled(folder.is_dir())
        # A QPushButton sizes itself from its own text and icon, and this
        # one has neither — its content is the layout inside it. Without
        # this the row collapses to a sliver with both lines drawn on top
        # of each other.
        self.setMinimumHeight(layout.sizeHint().height())

    def sizeHint(self):
        return self.layout().sizeHint()

    @staticmethod
    def _describe(folder: Path) -> str:
        if not folder.is_dir():
            return f"{folder} — no longer there"
        try:
            count = len(pair_files(folder))
        except OSError:
            return str(folder)
        return f"{count} frame{'' if count == 1 else 's'}   ·   {folder}"


class StartScreen(QWidget):
    """Choose a shoot. Emits the folder; the caller opens the window."""

    folder_chosen = Signal(object)          # Path

    def __init__(self, recent: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("photocull")
        self.setMinimumSize(560, 420)
        self.resize(640, 520)
        self.setAcceptDrops(True)

        title = QLabel("photocull")
        title.setProperty("role", "start-title")
        blurb = QLabel(
            "Open a shoot to rate, pick and reject it. Nothing is moved or "
            "deleted unless you ask for it by name."
        )
        blurb.setProperty("role", "page-blurb")
        blurb.setWordWrap(True)

        self.choose = QPushButton("Choose a folder…")
        self.choose.setProperty("role", "primary")
        self.choose.setToolTip(tip(
            "Pick the folder a card was dumped into. Subfolders are not "
            "looked in — open one directly if the shoot is inside it."
        ))
        self.choose.clicked.connect(self._browse)

        self.note = QLabel("")
        self.note.setProperty("role", "field-note")
        self.note.setWordWrap(True)
        self.note.setVisible(False)

        recent_heading = QLabel("RECENT")
        recent_heading.setProperty("role", "group-title")

        self.recent_box = QWidget()
        self.recent_layout = QVBoxLayout(self.recent_box)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setSpacing(4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.recent_box)

        footer = QLabel(
            "You can also drop a folder here, or pass one on the command "
            "line: photocull /path/to/a/shoot — and photocull --help "
            "lists the rest, including measuring a shoot without "
            "opening it."
        )
        footer.setProperty("role", "settings-note")
        footer.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 26, 28, 20)
        layout.setSpacing(8)
        layout.addWidget(title)
        layout.addWidget(blurb)
        layout.addSpacing(14)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.choose)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(self.note)
        layout.addSpacing(14)
        layout.addWidget(recent_heading)
        layout.addWidget(scroll, 1)
        layout.addWidget(footer)

        self.set_recent(recent or [])

    # ---- recent folders ------------------------------------------------

    def set_recent(self, recent: list[str]) -> None:
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if not recent:
            empty = QLabel("Nothing yet — the folders you open will collect here.")
            empty.setProperty("role", "settings-note")
            self.recent_layout.addWidget(empty)
        for path in recent:
            row = _RecentRow(Path(path))
            row.clicked.connect(lambda _=False, p=Path(path): self._choose(p))
            self.recent_layout.addWidget(row)
        self.recent_layout.addStretch(1)

    # ---- choosing ------------------------------------------------------

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Open a shoot", "", QFileDialog.Option.ShowDirsOnly
        )
        if chosen:
            self._choose(Path(chosen))

    def _choose(self, folder: Path) -> None:
        """Open it, or say why it cannot be opened, rather than opening an
        empty window and leaving the person to work out what went wrong."""
        if not folder.is_dir():
            self._complain(f"{folder} is not a folder any more.")
            return
        if not pair_files(folder):
            self._complain(describe_folder(folder))
            return
        self.note.setVisible(False)
        self.folder_chosen.emit(folder)

    def _complain(self, message: str) -> None:
        self.note.setText(message)
        self.note.setVisible(True)

    # ---- dropping ------------------------------------------------------

    def dragEnterEvent(self, event) -> None:
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            # Dropping a photograph means the folder it is in, which is what
            # someone dragging one frame out of a file manager intends.
            self._choose(path if path.is_dir() else path.parent)
            return
