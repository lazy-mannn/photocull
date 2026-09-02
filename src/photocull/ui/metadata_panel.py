"""Metadata panel: headline shooting settings, then the full dump on demand.

The headline block is what you actually check while culling — was it sharp
enough, what ISO, which lens. The full tag list is hundreds of rows on a
modern body, so it lives behind a toggle rather than pushing the useful
fields off screen, with a filter box because scrolling several hundred
rows to find one tag is not searching.

Every row that has a known meaning carries it as a tooltip. A tag name is
not a description: `ExposureCompensation` is guessable, `AFCoordinatesAvailable`
and `FocusDistance` are not, and the panel is worth nothing if you have to
look tags up elsewhere.

Values come from exiftool in PrintConv form ("1/60", "33.0 mm"), which is
why metadata.exif.read_metadata defaults to non-numeric mode.
"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from photocull.metadata.exif import (
    HEADLINE_FIELDS, af_point_display_rect, extract_af_point,
    extract_headline_fields, orientation_value,
)
from photocull.ui import theme
from photocull.ui.panel_widgets import ElidedLabel, name_column_width
from photocull.ui.theme import tip

# exiftool includes bookkeeping tags that say nothing about the photograph.
NOISE_TAGS = {
    "SourceFile", "ExifToolVersion", "FileName", "Directory",
    "FilePermissions", "FileTypeExtension", "FileAccessDate",
    "FileInodeChangeDate", "FileModifyDate",
}

# Shorter names for the headline rows. They share a fixed column with the
# analysis panel above, so a tag name that is a compound word — FocalLength,
# WhiteBalance — is given the spacing a person would write.
FRIENDLY_LABELS = {
    "LensModel": "Lens",
    "DateTimeOriginal": "Captured",
    "ExposureCompensation": "Exp. comp",
    "ImageWidth": "Width",
    "ImageHeight": "Height",
    "ShutterSpeed": "Shutter",
    "FocalLength": "Focal length",
    "WhiteBalance": "White bal.",
}

# What a tag actually means, for the tooltip. Deliberately says what the
# value tells you about the photograph rather than restating the name.
TAG_DESCRIPTIONS: dict[str, str] = {
    "Make": "Camera manufacturer, as the camera writes it.",
    "Model": "Camera body.",
    "LensModel": "Lens, as reported by the body. Third-party lenses sometimes lie here.",
    "LensID": "Lens identified from its electronic ID rather than its name string.",
    "FocalLength": "Focal length used for this frame, before any crop factor.",
    "FocalLengthIn35mmFormat": "The same field of view expressed as a full-frame focal length.",
    "Aperture": "f-number the shot was taken at. Lower = wider = shallower depth of field.",
    "FNumber": "f-number the shot was taken at.",
    "ShutterSpeed": "Exposure time. Handheld blur usually starts below 1/focal length.",
    "ExposureTime": "Exposure time in seconds.",
    "ISO": "Sensor sensitivity. Higher amplifies noise along with signal — this is "
           "what makes speckle visible at 100% on a dark frame.",
    "ExposureCompensation": "Stops of exposure you dialled away from the meter's reading.",
    "ExposureProgram": "Whether the body was in manual, aperture priority, and so on.",
    "MeteringMode": "How the body measured the light — matrix, centre-weighted, spot.",
    "WhiteBalance": "Whether white balance was automatic or a fixed preset.",
    "ColorTemperature": "White balance as a colour temperature in kelvin.",
    "Flash": "Whether the flash fired, and why it did or didn't.",
    "DateTimeOriginal": "When the shutter opened, to the second.",
    "SubSecDateTimeOriginal": "The same instant with fractional seconds — the tag burst "
                              "grouping needs, since a burst fires faster than one frame a second.",
    "CreateDate": "When the file was created, usually identical to capture time.",
    "Orientation": "How the camera says the frame should be rotated for display. "
                   "This is the tag a sideways portrait frame gets wrong.",
    "ImageWidth": "Pixel width as recorded, in unrotated sensor space — so a portrait "
                  "frame reports a landscape size.",
    "ImageHeight": "Pixel height as recorded, in unrotated sensor space.",
    "Megapixels": "Recorded pixel count.",
    "FocusDistance": "How far the lens was focused, as the body estimated it. Rough.",
    "FocusMode": "Single-servo, continuous, or manual focus.",
    "AFAreaMode": "Which AF area pattern was active — single point, wide, subject tracking.",
    "AFPointsInFocus": "Which AF points the body considered in focus at capture.",
    "AFCoordinatesAvailable": "Whether the body recorded where it focused. Frames shot "
                              "without AF lock have no coordinates at all.",
    "AFAreaXPosition": "Horizontal centre of the AF box, in AFImageWidth coordinates.",
    "AFAreaYPosition": "Vertical centre of the AF box, in AFImageHeight coordinates.",
    "AFAreaWidth": "Width of the AF box in the same coordinate space.",
    "AFAreaHeight": "Height of the AF box in the same coordinate space.",
    "AFImageWidth": "The coordinate space the AF position is measured in — the cropped "
                    "active area, not the raw sensor readout.",
    "AFImageHeight": "The coordinate space the AF position is measured in.",
    "ShutterCount": "Total actuations on this body. Useful for judging its age.",
    "ShotType": "Whether the frame came from a burst or a single release.",
    "ReleaseMode": "Single, continuous low, continuous high, self-timer.",
    "VibrationReduction": "Whether in-body or in-lens stabilisation was active.",
    "ActiveD-Lighting": "Nikon's in-camera shadow lift. Affects the JPEG and the embedded "
                        "preview, not the raw data — one reason the 1:1 decode can look darker.",
    "PictureControlName": "The in-camera look applied to the JPEG and the embedded preview.",
    "NoiseReduction": "In-camera noise reduction, applied to the JPEG rather than the raw.",
    "LongExposureNoiseReduction": "Whether the body shot a dark frame and subtracted it. "
                                  "Applies to the JPEG; the raw keeps its hot pixels.",
    "HighISONoiseReduction": "In-camera high-ISO smoothing — again, the JPEG, not the raw.",
    "Quality": "The recording quality the body was set to.",
    "FileType": "Container format as exiftool identified it.",
    "FileSize": "Size on disk.",
    "BitsPerSample": "Bit depth per channel as stored.",
    "ColorSpace": "Colour space tagged on the JPEG — sRGB or Adobe RGB.",
    "GPSLatitude": "Where the frame was taken, if the body or a phone tagged it.",
    "GPSLongitude": "Where the frame was taken, if the body or a phone tagged it.",
    "Rating": "Star rating already written into the file or its sidecar.",
    "PreviewImageSize": "Size of the JPEG preview embedded in the raw — the image browsing "
                        "actually shows you.",
    "ThumbnailImageSize": "Size of the small embedded thumbnail.",
}


def describe_tag(tag: str, value: Any) -> str:
    """Tooltip for one row of the tag list."""
    description = TAG_DESCRIPTIONS.get(tag)
    if description:
        return f"{tag}\n{tip(description)}"
    # No curated description: at least show the value in full, since the
    # column elides long ones.
    return f"{tag}\n{value}"


def _restyle(widget: QLabel, style: str) -> None:
    """setStyleSheet re-polishes the widget whether or not anything changed,
    and this runs on every keypress. See ui/status_bar.py for the same
    guard and the measurement behind it."""
    if widget.property("applied_style") != style:
        widget.setStyleSheet(style)
        widget.setProperty("applied_style", style)


class MetadataPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        self.title = ElidedLabel("—")
        self.title.setProperty("role", "title")
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.title.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.headline_form = QFormLayout()
        self.headline_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.headline_form.setContentsMargins(0, 4, 0, 4)
        self.headline_form.setVerticalSpacing(3)
        self._headline_values: dict[str, QLabel] = {}
        # The wrapped description half of each row's tooltip, built once.
        # The value half changes every frame and the description does not,
        # and re-wrapping eleven descriptions per keypress was measured at
        # 0.28ms of the UI thread — most of the handler's whole budget.
        self._headline_tooltips: dict[str, str] = {}
        for field in HEADLINE_FIELDS:
            value_label = ElidedLabel("—")
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value_label.setStyleSheet(f"color: {theme.TEXT_VALUE};")
            # A label with selectable text takes click focus, and arrow keys
            # then move the focus ring instead of the cursor through the
            # shoot. Nothing in this panel may steal the keyboard.
            value_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            name = QLabel(FRIENDLY_LABELS.get(field, field))
            name.setStyleSheet(f"color: {theme.TEXT_DIM};")
            name.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            # Same fixed column as the analysis panel above it, so the two
            # blocks read as one panel rather than two forms that happen to
            # be stacked.
            name.setFixedWidth(name_column_width())
            name.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            tooltip = describe_tag(field, "")
            name.setToolTip(tooltip)
            value_label.setToolTip(tooltip)
            self.headline_form.addRow(name, value_label)
            self._headline_values[field] = value_label
            self._headline_tooltips[field] = tooltip

        self.af_label = QLabel("AF point: —")
        self.af_label.setStyleSheet(f"color: {theme.TEXT_DIM};")
        self.af_label.setWordWrap(True)
        self.af_label.setToolTip(tip(
            "Where the camera says it focused, as a fraction of the frame as "
            "displayed. AF coordinates are recorded in unrotated sensor space, "
            "so on a portrait frame they are rotated to match what you see."
        ))

        self.toggle = QToolButton()
        self.toggle.setText("Show all tags")
        self.toggle.setCheckable(True)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setToolTip(tip(
            "Every tag exiftool can read from this file — several hundred on a "
            "modern body. Hover any row for what that tag means."
        ))
        # Left/Right on a focused button is focus navigation in Qt, which is
        # why the arrow keys stopped moving through the shoot after clicking
        # this. The window keeps the keyboard; the button is mouse-only.
        self.toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.toggle.toggled.connect(self._on_toggled)

        self.filter_box = QLineEdit()
        self.filter_box.setPlaceholderText("filter tags…")
        self.filter_box.setClearButtonEnabled(True)
        self.filter_box.setVisible(False)
        self.filter_box.setToolTip(tip(
            "Matches tag names and values as you type. Esc gives the keyboard "
            "back to the shoot."
        ))
        self.filter_box.textChanged.connect(self._apply_filter)

        self.full_tree = QTreeWidget()
        self.full_tree.setColumnCount(2)
        self.full_tree.setHeaderLabels(["Tag", "Value"])
        self.full_tree.setRootIsDecorated(False)
        self.full_tree.setAlternatingRowColors(True)
        self.full_tree.setVisible(False)
        self.full_tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Both row colours come from the theme. Qt's default alternating
        # tint is a light one, which left dark text on a dark background —
        # legible on exactly half the rows.

        # Absorbs the leftover height when the tag list is collapsed;
        # without it QVBoxLayout spreads that space between the rows above
        # and the headline block floats in the middle of the panel.
        self.spacer = QWidget()
        self.spacer.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        toggle_row = QHBoxLayout()
        toggle_row.addWidget(self.toggle)
        toggle_row.addWidget(self.filter_box, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        layout.addWidget(self.title)
        layout.addLayout(self.headline_form)
        layout.addWidget(self.af_label)
        layout.addLayout(toggle_row)
        layout.addWidget(self.spacer, 1)
        layout.addWidget(self.full_tree, 1)

        self._metadata: dict[str, Any] = {}

    def _on_toggled(self, checked: bool) -> None:
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        self.toggle.setText("Hide all tags" if checked else "Show all tags")
        self.full_tree.setVisible(checked)
        self.filter_box.setVisible(checked)
        self.spacer.setVisible(not checked)
        if checked and self.full_tree.topLevelItemCount() == 0:
            self._populate_full_tree()

    def _populate_full_tree(self) -> None:
        self.full_tree.setUpdatesEnabled(False)
        self.full_tree.clear()
        for tag in sorted(self._metadata):
            if tag in NOISE_TAGS or tag.startswith("_"):
                continue
            value = self._metadata[tag]
            item = QTreeWidgetItem([tag, str(value)])
            tooltip = describe_tag(tag, value)
            item.setToolTip(0, tooltip)
            item.setToolTip(1, tooltip)
            self.full_tree.addTopLevelItem(item)
        self.full_tree.resizeColumnToContents(0)
        self.full_tree.setUpdatesEnabled(True)
        self._apply_filter(self.filter_box.text())

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for row in range(self.full_tree.topLevelItemCount()):
            item = self.full_tree.topLevelItem(row)
            hidden = bool(needle) and needle not in (
                item.text(0) + " " + item.text(1)
            ).lower()
            item.setHidden(hidden)

    def set_metadata(self, title: str, metadata: dict[str, Any]) -> None:
        self._metadata = metadata or {}
        self.title.setText(title)

        error = self._metadata.get("_error")
        headline = extract_headline_fields(self._metadata)
        for field, label in self._headline_values.items():
            value = "—" if error and field not in headline else str(
                headline.get(field, "—")
            )
            if label.text() == value:
                continue    # most rows of a shoot say the same thing
            label.setText(value)
            # The row is elided to fit, so the hover has to carry the whole
            # value — otherwise a long lens name is unreadable rather than
            # merely abbreviated. Only when it is actually cut: setting a
            # tooltip is cheap, building one is not, and this runs on every
            # keypress.
            # Always, not only when it is currently cut: whether a row is
            # elided changes with the panel's width, and a hover that lost
            # the value when you widened the panel would be worse than one
            # that repeats it.
            label.setToolTip(f"{self._headline_tooltips[field]}\n\n{value}")

        if error:
            self.af_label.setText(error)
            _restyle(self.af_label, f"color: {theme.WARN};")
        else:
            af_point = extract_af_point(self._metadata)
            if af_point is None:
                self.af_label.setText("AF point: not recorded")
            else:
                # Report where the box sits on the picture as displayed.
                # AF coordinates are recorded in unrotated sensor space, so
                # on a portrait frame the raw numbers name the wrong edge.
                x, y, width, height = af_point_display_rect(
                    af_point, orientation_value(self._metadata)
                )
                self.af_label.setText(
                    f"AF point: {x + width / 2:.1%}, {y + height / 2:.1%} "
                    f"({af_point.width:.0f}x{af_point.height:.0f}px)"
                )
            _restyle(self.af_label, f"color: {theme.TEXT_DIM};")

        # Rebuild the full list only when it's on screen; otherwise defer to
        # the next expand, so arrowing through a shoot doesn't pay for a
        # few hundred rows nobody is looking at.
        self.full_tree.clear()
        if self.toggle.isChecked():
            self._populate_full_tree()
