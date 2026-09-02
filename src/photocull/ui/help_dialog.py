"""The keymap and the concept notes, as a browsable window.

Built as the same shell as the settings panel — a nav column, a stack of
pages, a footer — because they are the same kind of thing and a help window
that looks like a different application is two things to learn instead of
one. Both take their styling from `ui/theme.py` rather than from inline
colours, which is what the first version did and what left it looking like
a different app.

Two deliberate choices about the content:

* **Keys are drawn as keys.** A right-aligned monospace column reads as
  code. A chip with a border reads as something to press, and the eye finds
  the one it is looking for without reading the descriptions.
* **One concept per page.** They are paragraphs, not captions — the answer
  to "why is this frame in the queue" is four sentences long — and five of
  them stacked under the keymap was a wall nobody scrolled to.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QScrollArea, QStackedWidget, QVBoxLayout,
    QWidget,
)

from photocull.ui.shortcuts import CONCEPT_NOTES, SHORTCUT_SECTIONS

# Alternatives inside one binding — "Ctrl+[ / Ctrl+]" — get a chip each.
# Splitting on this and nothing else keeps "1 – 5" and "Scroll wheel" whole,
# which are ranges and names rather than alternatives.
KEY_SEPARATOR = " / "


def _keys_widget(keys: str) -> QWidget:
    """One binding, as chips with a dim separator between alternatives."""
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(4)
    layout.addStretch(1)
    for index, key in enumerate(keys.split(KEY_SEPARATOR)):
        if index:
            separator = QLabel("/")
            separator.setProperty("role", "kbd-sep")
            layout.addWidget(separator)
        chip = QLabel(key)
        chip.setProperty("role", "kbd")
        layout.addWidget(chip)
    return row


def _keys_page() -> QWidget:
    """Every binding, grouped the way the keymap groups them."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(0)

    title = QLabel("Keys")
    title.setProperty("role", "page-title")
    layout.addWidget(title)
    blurb = QLabel(
        "Everything the window responds to. Nothing here deletes anything; "
        "the two keys that change an original file both ask first."
    )
    blurb.setProperty("role", "page-blurb")
    blurb.setWordWrap(True)
    layout.addWidget(blurb)

    for section, (heading, rows) in enumerate(SHORTCUT_SECTIONS):
        layout.addSpacing(18 if section else 16)
        label = QLabel(heading.upper())
        label.setProperty("role", "group-title")
        layout.addWidget(label)
        layout.addSpacing(6)

        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setVerticalSpacing(6)
        grid.setHorizontalSpacing(14)
        # The keys column is fixed and the description takes the rest, so
        # the chips line up down the page instead of shuffling left and
        # right with the length of each binding.
        grid.setColumnMinimumWidth(0, 170)
        grid.setColumnStretch(1, 1)
        for row, (keys, description) in enumerate(rows):
            grid.addWidget(_keys_widget(keys), row, 0)
            text = QLabel(description)
            text.setProperty("role", "key-description")
            text.setWordWrap(True)
            grid.addWidget(text, row, 1)
        layout.addWidget(grid_host)

    layout.addStretch(1)
    return page


def _concept_page(title: str, body: str) -> QWidget:
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(10)

    heading = QLabel(title)
    heading.setProperty("role", "page-title")
    layout.addWidget(heading)

    for paragraph in [p for p in body.split("\n\n") if p.strip()]:
        text = QLabel(paragraph.strip())
        text.setProperty("role", "body")
        text.setWordWrap(True)
        layout.addWidget(text)

    layout.addStretch(1)
    return page


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("photocull — keys and concepts")
        self.setMinimumSize(720, 500)
        self.resize(780, 580)

        self.pages = QStackedWidget()
        self.nav = QListWidget()
        self.nav.setProperty("role", "settings-nav")
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Focusable, unlike the settings nav: this window is modal, so the
        # arrow keys cannot be taken away from the shoot while it is open,
        # and arrowing down a list of topics is how a help window should
        # behave.

        for title, page in [("Keys", _keys_page())] + [
            (short, _concept_page(heading, body))
            for short, heading, body in CONCEPT_NOTES
        ]:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
            QListWidgetItem(title, self.nav)

        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)

        nav_column = QWidget()
        nav_column.setProperty("role", "nav-column")
        nav_column.setFixedWidth(178)
        nav_layout = QVBoxLayout(nav_column)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(0)
        nav_heading = QLabel("HELP")
        nav_heading.setProperty("role", "nav-heading")
        nav_layout.addWidget(nav_heading)
        nav_layout.addWidget(self.nav, 1)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(nav_column)
        divider = QFrame()
        divider.setProperty("role", "rule")
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedWidth(1)
        body.addWidget(divider)
        body.addWidget(self.pages, 1)

        note = QLabel(
            "F1 or ? opens this from anywhere. Every number the window shows "
            "also explains itself on hover."
        )
        note.setProperty("role", "settings-note")
        note.setWordWrap(True)

        # Deliberately not the accent button the settings panel gives Save:
        # the only thing to do here is read, and an amber Close would be the
        # loudest thing on a page of explanations.
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        footer = QWidget()
        footer.setProperty("role", "settings-footer")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(22, 10, 14, 10)
        footer_layout.addWidget(note, 1)
        footer_layout.addWidget(buttons)

        rule = QFrame()
        rule.setProperty("role", "rule")
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setFixedHeight(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(body, 1)
        outer.addWidget(rule)
        outer.addWidget(footer)
