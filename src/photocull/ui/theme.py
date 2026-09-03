"""One dark theme for the whole window, and the tooltip helper.

Colours were previously set inline, per widget, which is how the tag list
ended up with dark text on a dark background for half its rows: the default
alternating-row tint is a *light* one, and nothing that set a foreground
colour knew that. They live here now so the next widget added inherits a
palette rather than inventing one.

The tooltips matter as much as the colours. Almost every number this window
shows is a measurement with a threshold behind it, and a number with no
stated meaning is decoration. `tip()` exists because Qt does not wrap long
plain-text tooltips reliably — an unwrapped one renders as a single line
wider than the screen, which is the same as having no tooltip at all.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

# The palette. Deliberately low-contrast around the image: a bright chrome
# next to a photograph changes how the photograph reads, which is the one
# thing a culling window must not do.
IMAGE_BACKGROUND = "#101012"
PANEL = "#17171a"
SUNKEN = "#141417"   # nav columns and footers, behind the page
RAISED = "#1c1c20"
RAISED_ALT = "#232329"
BORDER = "#2e2e35"
BORDER_STRONG = "#3a3a44"

TEXT = "#e8e8ee"
TEXT_VALUE = "#d0d0d8"
TEXT_DIM = "#8a8a95"
TEXT_FAINT = "#6d6d78"

ACCENT = "#f0cd78"      # the badge amber, used for anything the app recommends
GOOD = "#7fb27f"
WARN = "#d8a05a"
BAD = "#d1706a"

TOOLTIP_WIDTH = 62      # characters, at the tooltip font size

# ---- the font ---------------------------------------------------------

# The UI font ships with the app. It used to be whatever the desktop handed
# Qt, which is fine on a full desktop and wrong everywhere else: a minimal
# install may have no proportional font at all, and `sans-serif` and
# `monospace` are not fonts but *fontconfig aliases* — on a machine whose
# aliases point at a bitmap face, every number in this window renders
# unreadably at the 10-12px the panel uses, and nothing in the app can tell.
# Shipping the file removes the variable.
#
# Noto Sans, because it is narrower than the usual alternatives at the same
# size, which is the difference between a lens name fitting the side panel
# and widening it. Latin, Greek and Cyrillic are covered; Qt falls back per
# glyph to the system for anything outside that, so a CJK filename still
# draws.
BUNDLED_FONTS = Path(__file__).resolve().parent.parent / "fonts"
BUNDLED_FONT_FILES = ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf")

# Behind the bundled file, real family names only. A generic family here
# would put the fontconfig alias back and with it the bug this replaced.
UI_FONT_FAMILIES = (
    "Noto Sans", "DejaVu Sans", "Liberation Sans", "Helvetica", "Arial",
)
FONT_STACK = ", ".join(f'"{family}"' for family in UI_FONT_FAMILIES)


def load_ui_font() -> tuple[str, ...]:
    """Register the bundled faces and return the family stack to ask for.

    Missing files are not an error. A distro package may reasonably strip
    them and depend on the system's copy instead, and the stack behind them
    is there to survive exactly that.
    """
    loaded: list[str] = []
    for filename in BUNDLED_FONT_FILES:
        path = BUNDLED_FONTS / filename
        if not path.exists():
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id == -1:
            continue    # unreadable or not a font Qt understands; use the stack
        loaded.extend(QFontDatabase.applicationFontFamilies(font_id))

    ordered = list(loaded) + list(UI_FONT_FAMILIES)
    return tuple(dict.fromkeys(ordered))    # first occurrence wins


def tip(text: str) -> str:
    """Wrap a tooltip so it renders as a readable block.

    Paragraphs separated by a blank line stay separated; everything else is
    filled to a fixed width. Qt renders plain-text tooltips on one line
    otherwise, and a tooltip wider than the screen helps nobody.
    """
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    return "\n\n".join(
        textwrap.fill(" ".join(paragraph.split()), TOOLTIP_WIDTH)
        for paragraph in paragraphs
    )


STYLESHEET = f"""
QWidget {{
    background: {PANEL};
    color: {TEXT_VALUE};
    font-family: {FONT_STACK};
    font-size: 12px;
}}
QMainWindow, QDialog {{ background: {PANEL}; }}

QLabel {{ background: transparent; }}
QLabel[role="heading"] {{
    color: {TEXT_DIM};
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 8px 0 2px 0;
}}
QLabel[role="title"] {{ color: {TEXT}; font-size: 14px; font-weight: 600; }}
QLabel[role="field"] {{ color: {TEXT_DIM}; }}
QLabel[role="value"] {{ color: {TEXT_VALUE}; }}
QLabel[role="hint"] {{ color: {TEXT_FAINT}; font-size: 11px; }}

QFrame[role="rule"] {{ background: {BORDER}; max-height: 1px; border: 0; }}

QToolButton {{
    background: transparent;
    color: {TEXT_DIM};
    border: 0;
    padding: 3px 4px;
}}
QToolButton:hover {{ color: {TEXT}; }}
QToolButton:checked {{ color: {ACCENT}; }}

QPushButton {{
    background: {RAISED};
    color: {TEXT_VALUE};
    border: 1px solid {BORDER};
    border-radius: 3px;
    padding: 4px 10px;
}}
QPushButton:hover {{ border-color: {BORDER_STRONG}; color: {TEXT}; }}
QPushButton:pressed {{ background: {RAISED_ALT}; }}
QPushButton:disabled {{ color: {TEXT_FAINT}; border-color: {BORDER}; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {RAISED};
    color: {TEXT_VALUE};
    border: 1px solid {BORDER};
    border-radius: 3px;
    padding: 3px 6px;
    selection-background-color: {BORDER_STRONG};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {ACCENT};
}}
QComboBox QAbstractItemView {{
    background: {RAISED};
    color: {TEXT_VALUE};
    border: 1px solid {BORDER};
    selection-background-color: {BORDER_STRONG};
}}

QCheckBox {{ color: {TEXT_VALUE}; spacing: 6px; }}
QCheckBox::indicator {{
    width: 13px; height: 13px;
    border: 1px solid {BORDER_STRONG};
    border-radius: 2px;
    background: {RAISED};
}}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

/* ---- the two panelled dialogs: settings and help --------------------- */

/* Both are the same shell — a nav column, a stack of pages, a footer — so
   they share every rule here. A help window that looks like a different
   application from the settings window is two things to learn instead of
   one. */

QWidget[role="nav-column"] {{ background: {SUNKEN}; }}
QListWidget[role="settings-nav"] {{
    background: transparent;
    border: none;
    outline: none;
    padding: 6px 8px 12px 8px;
}}
QListWidget[role="settings-nav"]::item {{
    padding: 7px 10px;
    margin: 1px 0;
    border-radius: 5px;
    /* The selected item gets an accent bar down its left edge. Reserving
       the same width on every row stops the text stepping sideways as the
       selection moves. */
    border-left: 2px solid transparent;
    color: {TEXT_DIM};
}}
QListWidget[role="settings-nav"]::item:hover {{
    background: {RAISED};
    color: {TEXT};
}}
QListWidget[role="settings-nav"]::item:selected {{
    background: {RAISED_ALT};
    border-left: 2px solid {ACCENT};
    color: {TEXT};
    font-weight: 600;
}}
QLabel[role="nav-heading"] {{
    color: {TEXT_FAINT};
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 14px 12px 4px 12px;
}}

QLabel[role="page-title"] {{
    color: {TEXT};
    font-size: 17px;
    font-weight: 600;
}}
QLabel[role="page-blurb"] {{
    color: {TEXT_DIM};
    font-size: 11px;
}}
QLabel[role="group-title"] {{
    color: {TEXT_FAINT};
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1px;
}}
QLabel[role="settings-note"] {{
    color: {TEXT_FAINT};
    font-size: 11px;
}}
QWidget[role="settings-footer"] {{
    background: {SUNKEN};
}}

/* A callout, for the one or two places where the cost of a choice is too
   large to leave in a tooltip. Coloured by severity through the `tone`
   property rather than by a stylesheet set on the widget, so it restyles
   with the rest of the app. */
QFrame[role="callout"] {{
    background: {RAISED};
    border: 1px solid {BORDER};
    border-left: 3px solid {BORDER_STRONG};
    border-radius: 4px;
}}
QFrame[role="callout"][tone="warn"] {{ border-left-color: {WARN}; }}
QFrame[role="callout"][tone="accent"] {{ border-left-color: {ACCENT}; }}
QLabel[role="callout-text"] {{ color: {TEXT_DIM}; font-size: 11px; }}
QLabel[role="field-note"] {{ color: {WARN}; font-size: 11px; }}

/* A key, drawn as a key. The help window was a monospace column, which
   reads as code rather than as something to press — hence the border and
   the shadow edge, and no monospace family: a keycap does not need one, and
   asking for the `monospace` alias reintroduces the fontconfig lottery. */
QLabel[role="kbd"] {{
    background: {RAISED_ALT};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-bottom: 2px solid {BORDER_STRONG};
    border-radius: 4px;
    padding: 2px 7px;
    font-size: 11px;
}}
QLabel[role="kbd-sep"] {{ color: {TEXT_FAINT}; }}
QLabel[role="key-description"] {{ color: {TEXT_VALUE}; }}
QLabel[role="body"] {{ color: {TEXT_VALUE}; }}

QPushButton[role="primary"] {{
    background: {ACCENT};
    color: #17150f;
    border: 1px solid {ACCENT};
    font-weight: 600;
}}
QPushButton[role="primary"]:hover {{ background: #f7d98d; border-color: #f7d98d; }}
QPushButton[role="primary"]:disabled {{
    background: {RAISED};
    color: {TEXT_FAINT};
    border-color: {BORDER};
}}

/* ---- the start screen ------------------------------------------------ */

QLabel[role="start-title"] {{
    color: {TEXT};
    font-size: 26px;
    font-weight: 600;
}}
QPushButton[role="recent"] {{
    background: {RAISED};
    border: 1px solid {BORDER};
    border-radius: 5px;
    text-align: left;
    padding: 0;
}}
QPushButton[role="recent"]:hover {{ border-color: {ACCENT}; background: {RAISED_ALT}; }}
QPushButton[role="recent"]:disabled {{ background: {PANEL}; border-color: {BORDER}; }}
QLabel[role="recent-name"] {{ color: {TEXT}; font-weight: 600; }}
QLabel[role="recent-path"] {{ color: {TEXT_FAINT}; font-size: 11px; }}
QPushButton[role="recent"]:disabled QLabel {{ color: {TEXT_FAINT}; }}

QProgressBar {{
    background: {SUNKEN};
    border: 1px solid {BORDER};
    border-radius: 3px;
    height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 2px; }}

QTreeWidget {{
    background: {RAISED};
    alternate-background-color: {RAISED_ALT};
    color: {TEXT_VALUE};
    border: 1px solid {BORDER};
}}
QTreeWidget::item {{ padding: 1px 2px; }}
QHeaderView::section {{
    background: {RAISED_ALT};
    color: {TEXT_DIM};
    border: 0;
    padding: 4px;
}}

QScrollBar:vertical {{ background: {PANEL}; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{
    background: {BORDER_STRONG}; border-radius: 5px; min-height: 24px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: {PANEL}; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{
    background: {BORDER_STRONG}; border-radius: 5px; min-width: 24px;
}}

QStatusBar {{ background: {RAISED}; color: {TEXT_DIM}; border-top: 1px solid {BORDER}; }}
QStatusBar::item {{ border: 0; }}

QToolTip {{
    background: #101014;
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    padding: 6px 8px;
}}

QSplitter::handle {{ background: {BORDER}; width: 1px; }}
"""


def apply_theme(app) -> None:
    """Load the bundled font and dress the application in it.

    Both halves are needed. `setFont` is what `QFontMetrics(QApplication
    .font())` in `ui/panel_widgets.py` measures, so eliding is computed
    against the font actually drawn; the stylesheet is what the widgets
    that Qt styles through it inherit. Setting only one leaves the two
    disagreeing, and the panel elides text to a width it is not drawn at.
    """
    families = load_ui_font()
    font = app.font()
    font.setFamilies(list(families))
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)
    app.setStyleSheet(STYLESHEET)
