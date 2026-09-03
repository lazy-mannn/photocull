"""The UI font.

photocull used to draw in whatever font the desktop handed Qt, which is
fine on a full desktop and wrong everywhere else — a minimal install may
have no proportional font worth using, and `sans-serif` and `monospace`
are fontconfig aliases rather than fonts, so what they resolve to is a
property of the machine. The font ships with the app now. These tests pin
the three ways that can quietly stop being true.
"""
import re

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from photocull.ui import theme


@pytest.fixture(scope="module")
def qt_app():
    yield QApplication.instance() or QApplication([])


def test_the_bundled_faces_ship_and_qt_can_load_them(qt_app):
    """The files are package data, which is the sort of thing that goes
    missing in a wheel without anything failing to build."""
    for filename in theme.BUNDLED_FONT_FILES:
        path = theme.BUNDLED_FONTS / filename
        assert path.exists(), f"{filename} is not shipping"
        font_id = QFontDatabase.addApplicationFont(str(path))
        assert font_id != -1, f"Qt could not load {filename}"
        assert theme.UI_FONT_FAMILIES[0] in QFontDatabase.applicationFontFamilies(font_id)


def test_the_licence_ships_beside_the_faces():
    """The OFL requires it to travel with the font, and a wheel that drops
    it is not redistributable."""
    licence = (theme.BUNDLED_FONTS / "LICENSE").read_text()
    assert "SIL OPEN FONT LICENSE" in licence


def test_the_stylesheet_asks_for_no_generic_family():
    """A generic family hands the choice back to fontconfig, which is the
    thing shipping the font was meant to stop depending on."""
    rules = re.sub(r"/\*.*?\*/", "", theme.STYLESHEET, flags=re.DOTALL)
    for generic in ("sans-serif", "monospace", "cursive", "fantasy"):
        assert generic not in rules, f"the stylesheet still asks for {generic}"


def test_the_font_stack_names_only_real_families():
    assert all(" " in family or family.isalpha() for family in theme.UI_FONT_FAMILIES)
    assert theme.FONT_STACK.startswith('"Noto Sans"')


def test_apply_theme_sets_the_application_font_too(qt_app):
    """Not just the stylesheet. `ui/panel_widgets.py` elides against
    `QFontMetrics(QApplication.font())`, so setting only the stylesheet
    leaves the panel measuring one font and drawing another — and the
    eliding it does to keep the picture still would be computed for the
    wrong widths."""
    previous_font = qt_app.font()
    previous_sheet = qt_app.styleSheet()
    try:
        theme.apply_theme(qt_app)
        assert qt_app.font().families()[:1] == [theme.UI_FONT_FAMILIES[0]]
        assert theme.FONT_STACK in qt_app.styleSheet()
    finally:
        qt_app.setFont(previous_font)
        qt_app.setStyleSheet(previous_sheet)


def test_missing_font_files_fall_through_to_the_stack(qt_app, monkeypatch, tmp_path):
    """A distro package may strip the bundled files and depend on the
    system's copy instead. That has to degrade to the fallback list, not
    raise."""
    monkeypatch.setattr(theme, "BUNDLED_FONTS", tmp_path / "nothing-here")
    assert theme.load_ui_font() == theme.UI_FONT_FAMILIES
