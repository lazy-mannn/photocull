"""The image area: fit-to-window browsing, continuous zoom with pan, the
clipping overlay, and a manual rotation override.

Zoom holds its level and its position across frames rather than resetting.
That is the whole point of it during a cull — you park on an eye at 200%
and arrow through a burst watching which frame actually nailed focus.
Resetting to fit on every frame would make that impossible.

Nothing here decodes or measures. It receives arrays the prefetch worker
already prepared and turns them into pixels; the only per-paint work is
cropping a viewport-sized region and handing it to Qt. Rotation is applied
to the *crop*, not to the source array, for that reason: rotating a 72MB
full-res decode on the UI thread would cost more than the frame it was
meant to fix.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor, QImage, QPainter, QPen, QPixmap, QTransform,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from photocull.scoring.exposure import (
    DEFAULT_CLIPPING, ClippingConfig, clipping_masks, clipping_overlay_rgb,
)
from photocull.ui.theme import GOOD, IMAGE_BACKGROUND, TEXT_FAINT, WARN, tip

BACKGROUND = QColor(IMAGE_BACKGROUND)
MESSAGE_COLOR = QColor(TEXT_FAINT)

# Face boxes. Drawn as an outline with no fill, because the point of
# turning them on is to look at the face inside one and decide whether the
# detector got it right — a tint over the skin defeats the exercise.
FACE_BOX_OPEN = QColor(GOOD)
FACE_BOX_CLOSED = QColor(WARN)
FACE_BOX_WIDTH = 2
FACE_LABEL_BACKGROUND = QColor(20, 20, 24, 205)

# Zoom is continuous, not a toggle. One wheel notch is a 25% step, which
# takes fit→100% in a handful of notches on a typical window without ever
# flying past the level you wanted.
ZOOM_STEP = 1.25
MIN_ZOOM = 0.02
MAX_ZOOM = 16.0
ZOOM_100 = 1.0
# Wheeling out past the fit level snaps back to fit rather than leaving the
# picture floating a hair inside the window. Only the wheel does this: Z
# means 100% exactly, even on a small frame where fit is a magnification
# and 1:1 is therefore a step *down*.
FIT_SNAP_MARGIN = 1.02


def numpy_to_qimage(rgb: np.ndarray) -> QImage:
    """Wrap an RGB array as a QImage that owns its pixels.

    QImage does not copy the buffer it is handed, so without the explicit
    copy() the image would point at memory the cache may evict — a crash
    that only shows up once you've browsed far enough to trigger eviction.
    """
    contiguous = np.ascontiguousarray(rgb)
    height, width, channels = contiguous.shape
    image = QImage(
        contiguous.data, width, height, channels * width, QImage.Format.Format_RGB888
    )
    return image.copy()


def rotated_size(width: int, height: int, turns_cw: int) -> tuple[int, int]:
    """(width, height) after `turns_cw` quarter turns clockwise."""
    return (height, width) if turns_cw % 2 else (width, height)


def source_rect_for_display_rect(
    rect: tuple[int, int, int, int],
    source_width: int,
    source_height: int,
    turns_cw: int,
) -> tuple[int, int, int, int]:
    """Map a rect in rotated display space back to the unrotated source.

    Rotating the whole array and cropping the result would be the obvious
    way to do this and is why it isn't done: at 1:1 the array is the full
    decode, and a rot90 copy of 72MB per repaint is exactly the kind of
    UI-thread image maths this project is built to keep out. Mapping the
    rect instead means only the viewport-sized crop is ever rotated.
    """
    left, top, width, height = rect
    turns_cw %= 4
    if turns_cw == 1:
        return (top, source_height - left - width, height, width)
    if turns_cw == 2:
        return (source_width - left - width, source_height - top - height, width, height)
    if turns_cw == 3:
        return (source_width - top - height, left, height, width)
    return (left, top, width, height)


def display_rect_for_source_rect(
    rect: tuple[int, int, int, int],
    source_width: int,
    source_height: int,
    turns_cw: int,
) -> tuple[int, int, int, int]:
    """Map a rect in the unrotated source into rotated display space.

    The exact inverse of `source_rect_for_display_rect`, and needed for the
    same reason in the other direction: face boxes are measured on the
    preview array, and the picture on screen may be turned. Pinned by
    round-tripping against that function rather than by re-reading this
    arithmetic, which is the only way either of them is believable.
    """
    left, top, width, height = rect
    turns_cw %= 4
    if turns_cw == 1:
        return (source_height - top - height, left, height, width)
    if turns_cw == 2:
        return (source_width - left - width, source_height - top - height, width, height)
    if turns_cw == 3:
        return (top, source_width - left - width, height, width)
    return (left, top, width, height)


def crop_display_region(
    source: np.ndarray,
    rect: tuple[int, int, int, int],
    turns_cw: int,
) -> np.ndarray:
    """The pixels inside a display-space rect, rotated upright."""
    height, width = source.shape[:2]
    left, top, crop_width, crop_height = source_rect_for_display_rect(
        rect, width, height, turns_cw
    )
    crop = source[top:top + crop_height, left:left + crop_width]
    turns_cw %= 4
    if turns_cw == 0:
        return crop
    # np.rot90 turns counter-clockwise, so clockwise is the complement.
    return np.ascontiguousarray(np.rot90(crop, 4 - turns_cw))


class ImageView(QWidget):
    # The window listens for this so a wheel zoom triggers the same
    # background full decode that pressing Z does.
    zoom_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        # The picture is the thing the keyboard belongs to, so it is what
        # holds focus. Everything in the side panel refuses it.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tip(
            "Scroll to zoom where you are pointing, drag to pan, double click "
            "for 100%. Z jumps straight to 100% and Esc goes back to fit; the "
            "level and position are kept as you move between frames, which is "
            "how you park on an eye and arrow through a burst.\n\n"
            "J overlays clipping. Ctrl+[ and Ctrl+] rotate a frame whose "
            "camera tagged it wrongly."
        ))

        self._preview: np.ndarray | None = None      # fit-mode source
        self._overlay: np.ndarray | None = None      # preview with clipping painted
        self._full: np.ndarray | None = None         # 1:1 source, when decoded
        self._full_size: tuple[int, int] | None = None   # (w, h) expected at 100%
        # What counts as clipped, for the overlay painted on a 1:1 crop.
        # The worker's precomputed overlay covers the preview; the full
        # decode has no precomputed one because a painted copy of a 72MB
        # array is not something to keep per frame.
        self._clipping: ClippingConfig = DEFAULT_CLIPPING

        self._fit_pixmap: QPixmap | None = None
        self._fit_key: tuple | None = None           # what the cached pixmap was built from

        # 0 = fit to window; otherwise displayed pixels per full-res pixel,
        # so 1.0 is 100%. Kept across frames on purpose, like the centre.
        self.zoom = 0.0
        self.rotation = 0                            # extra quarter turns clockwise
        # (box, label, flagged) per face, boxes in *preview array* pixels.
        self._faces: tuple[tuple[tuple[int, int, int, int], str, bool], ...] = ()
        self.show_face_boxes = False
        self.show_overlay = False
        self._center = [0.5, 0.5]
        self._message = ""
        self._badge = ""
        self._drag_origin: QPoint | None = None

    # ---- content -------------------------------------------------------

    def set_frame(
        self,
        preview: np.ndarray | None,
        overlay: np.ndarray | None = None,
        full_size: tuple[int, int] | None = None,
    ) -> None:
        self._preview = preview
        self._overlay = overlay
        self._full = None
        self._full_size = full_size
        self._fit_pixmap = None
        self._message = ""
        self.update()

    def set_full_image(self, full: np.ndarray | None) -> None:
        """Hand over the full-resolution decode once it lands."""
        self._full = full
        if full is not None:
            self._full_size = (full.shape[1], full.shape[0])
        self.update()

    def set_faces(
        self, faces: tuple[tuple[tuple[int, int, int, int], str, bool], ...]
    ) -> None:
        """The detected faces for the frame on screen, in preview pixels."""
        self._faces = tuple(faces)
        if self.show_face_boxes:
            self.update()

    def set_face_boxes_visible(self, visible: bool) -> None:
        if visible == self.show_face_boxes:
            return
        self.show_face_boxes = visible
        self.update()

    def set_clipping_config(self, config: ClippingConfig) -> None:
        """Keep the 1:1 overlay measuring what the rest of the app measures."""
        if config != self._clipping:
            self._clipping = config
            self.update()

    def set_message(self, text: str) -> None:
        self._preview = self._overlay = self._full = None
        self._fit_pixmap = None
        self._message = text
        self.update()

    def set_badge(self, text: str) -> None:
        if text != self._badge:
            self._badge = text
            self.update()

    def has_image(self) -> bool:
        return self._preview is not None

    # ---- rotation ------------------------------------------------------

    def set_rotation(self, turns_cw: int) -> None:
        """Extra quarter turns clockwise, on top of the file's own orientation."""
        turns_cw %= 4
        if turns_cw == self.rotation:
            return
        self.rotation = turns_cw
        self._fit_pixmap = None
        self.update()

    # ---- zoom and pan --------------------------------------------------

    @property
    def zoomed(self) -> bool:
        return self.zoom > 0.0

    def set_zoomed(self, zoomed: bool) -> None:
        """Toggle between fit and 1:1, which is what the Z key does."""
        self.set_zoom(ZOOM_100 if zoomed else 0.0)

    def set_zoom(
        self, zoom: float, anchor: QPoint | None = None, snap_to_fit: bool = False
    ) -> None:
        """Set the magnification, optionally keeping `anchor` over the same
        pixel of the picture — which is what makes wheel zoom feel like it
        is zooming where you are pointing rather than at the middle."""
        held = self._image_point_at(anchor) if anchor is not None else None

        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom)) if zoom > 0 else 0.0
        if snap_to_fit and zoom <= self._fit_zoom() * FIT_SNAP_MARGIN:
            zoom = 0.0
        changed = zoom != self.zoom
        self.zoom = zoom

        self.setCursor(
            Qt.CursorShape.OpenHandCursor if self.zoomed else Qt.CursorShape.ArrowCursor
        )
        if held is not None and self.zoomed:
            self._hold_point_at(held, anchor)
        self.update()
        if changed:
            self.zoom_changed.emit()

    def zoom_by(self, steps: float, anchor: QPoint | None = None) -> None:
        """Zoom `steps` notches in (positive) or out (negative)."""
        current = self.zoom if self.zoomed else self._fit_zoom()
        self.set_zoom(current * (ZOOM_STEP ** steps), anchor, snap_to_fit=True)

    def zoom_label(self) -> str:
        return "fit" if not self.zoomed else f"{self.zoom * 100:.0f}%"

    def set_overlay_enabled(self, enabled: bool) -> None:
        self.show_overlay = enabled
        self._fit_pixmap = None
        self.update()

    def pan_by(self, dx_fraction: float, dy_fraction: float) -> None:
        self._center[0] = min(1.0, max(0.0, self._center[0] + dx_fraction))
        self._center[1] = min(1.0, max(0.0, self._center[1] + dy_fraction))
        self.update()

    def recenter(self) -> None:
        self._center = [0.5, 0.5]
        self.update()

    # ---- geometry ------------------------------------------------------

    def _display_source(self) -> np.ndarray | None:
        if self.show_overlay and self._overlay is not None:
            return self._overlay
        return self._preview

    def _display_size(self, image: np.ndarray) -> tuple[int, int]:
        return rotated_size(image.shape[1], image.shape[0], self.rotation)

    def _reference_size(self) -> tuple[int, int] | None:
        """Display-space size of the frame at 100%."""
        source = self._display_source()
        if self._full_size is not None:
            return rotated_size(*self._full_size, self.rotation)
        if source is not None:
            return self._display_size(source)
        return None

    def _fit_zoom(self) -> float:
        """The magnification fit-to-window is currently showing."""
        reference = self._reference_size()
        if reference is None or min(reference) <= 0:
            return 0.0
        return min(self.width() / reference[0], self.height() / reference[1])

    def _zoom_scale(self) -> float:
        """How much to magnify the preview to stand in for the full decode.

        Keeping the level identical to the eventual full-res view is what
        stops the picture jumping when the decode lands — the failure that
        made portrait frames snap upright in an earlier build.
        """
        source = self._display_source()
        if source is None or self._full_size is None:
            return 1.0
        # Long edge, not width. Cameras report ImageWidth/ImageHeight in
        # unrotated sensor space, so on a portrait frame comparing widths
        # gives a scale 50% out and the preview stand-in is magnified to a
        # different level than the decode that replaces it.
        preview_long = max(source.shape[:2])
        full_long = max(self._full_size)
        if preview_long <= 0:
            return 1.0
        return max(1.0, full_long / preview_long)

    def _zoom_source(self) -> tuple[np.ndarray, float] | None:
        """The array to crop from at the current zoom, and its display scale.

        `scale` is displayed pixels per pixel *of that array*. The preview
        is used until the zoom asks for more detail than it holds, which
        keeps a 72MB array out of the paint path at moderate magnifications
        and means zooming out never gets slower the further you go.
        """
        preview = self._display_source()
        if preview is None:
            return None
        preview_ratio = 1.0 / self._zoom_scale()   # preview px per full-res px
        if self._full is not None and self.zoom > preview_ratio:
            return self._full, self.zoom
        return preview, self.zoom / preview_ratio

    def wants_full_decode(self) -> bool:
        """Whether the zoom has gone past what the preview can answer.

        Public because three things outside this widget need it and were
        each recomputing `zoom > 1 / _zoom_scale()` against a private
        method — the status line, the Showing row, and the decision to ask
        for a decode at all.
        """
        return self.zoomed and self.zoom > 1.0 / self._zoom_scale()

    def showing_full_decode(self) -> bool:
        """Whether the pixels being painted right now are the full decode.

        Not the same as `wants_full_decode()`: the decode takes ~700ms to
        arrive, and until it does the preview is what is on screen.
        """
        chosen = self._zoom_source()
        return chosen is not None and self._full is not None and chosen[0] is self._full

    def _crop_rect(self, source: np.ndarray, scale: float) -> tuple[int, int, int, int]:
        """The display-space region of `source` the viewport is showing."""
        display_width, display_height = self._display_size(source)
        crop_width = min(display_width, max(1, int(round(self.width() / scale))))
        crop_height = min(display_height, max(1, int(round(self.height() / scale))))
        left = int(round(self._center[0] * display_width - crop_width / 2))
        top = int(round(self._center[1] * display_height - crop_height / 2))
        left = min(max(0, left), display_width - crop_width)
        top = min(max(0, top), display_height - crop_height)
        return left, top, crop_width, crop_height

    def _paint_offset(self, painted_width: int, painted_height: int) -> tuple[int, int]:
        return ((self.width() - painted_width) // 2,
                (self.height() - painted_height) // 2)

    def _image_point_at(self, position: QPoint) -> tuple[float, float] | None:
        """Normalized display coordinates of the picture under a screen point."""
        source = self._display_source()
        if source is None:
            return None

        if not self.zoomed:
            pixmap = self._fit_pixmap
            if pixmap is None or pixmap.width() <= 0 or pixmap.height() <= 0:
                return None
            offset_x, offset_y = self._paint_offset(pixmap.width(), pixmap.height())
            return (
                (position.x() - offset_x) / pixmap.width(),
                (position.y() - offset_y) / pixmap.height(),
            )

        chosen = self._zoom_source()
        if chosen is None:
            return None
        zoom_source, scale = chosen
        display_width, display_height = self._display_size(zoom_source)
        left, top, crop_width, crop_height = self._crop_rect(zoom_source, scale)
        offset_x, offset_y = self._paint_offset(
            int(round(crop_width * scale)), int(round(crop_height * scale))
        )
        return (
            (left + (position.x() - offset_x) / scale) / display_width,
            (top + (position.y() - offset_y) / scale) / display_height,
        )

    def _hold_point_at(self, point: tuple[float, float], position: QPoint) -> None:
        """Move the centre so `point` lands under `position` again."""
        chosen = self._zoom_source()
        if chosen is None:
            return
        zoom_source, scale = chosen
        display_width, display_height = self._display_size(zoom_source)
        crop_width = min(display_width, max(1, int(round(self.width() / scale))))
        crop_height = min(display_height, max(1, int(round(self.height() / scale))))
        offset_x, offset_y = self._paint_offset(
            int(round(crop_width * scale)), int(round(crop_height * scale))
        )
        left = point[0] * display_width - (position.x() - offset_x) / scale
        top = point[1] * display_height - (position.y() - offset_y) / scale
        self._center = [
            min(1.0, max(0.0, (left + crop_width / 2) / display_width)),
            min(1.0, max(0.0, (top + crop_height / 2) / display_height)),
        ]

    # ---- painting ------------------------------------------------------

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), BACKGROUND)

        source = self._display_source()
        if source is None:
            painter.setPen(MESSAGE_COLOR)
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, self._message or "no image"
            )
            painter.end()
            return

        if self.zoomed:
            self._paint_zoomed(painter)
        else:
            self._paint_fit(painter, source)

        self._paint_badge(painter)
        painter.end()

    def _paint_fit(self, painter: QPainter, source: np.ndarray) -> None:
        # Rescaling on every paint costs more than the decode did, so the
        # scaled pixmap is rebuilt only when the frame, the rotation or the
        # window changes.
        key = (id(source), self.width(), self.height(), self.rotation)
        if self._fit_pixmap is None or self._fit_key != key:
            pixmap = QPixmap.fromImage(numpy_to_qimage(source))
            if self.rotation:
                pixmap = pixmap.transformed(QTransform().rotate(90 * self.rotation))
            self._fit_pixmap = pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._fit_key = key

        pixmap = self._fit_pixmap
        offset_x, offset_y = self._paint_offset(pixmap.width(), pixmap.height())
        painter.drawPixmap(offset_x, offset_y, pixmap)
        display_width, display_height = self._display_size(source)
        if display_width:
            self._paint_faces(
                painter, source, (0, 0, display_width, display_height),
                pixmap.width() / display_width, (offset_x, offset_y),
            )

    def _paint_zoomed(self, painter: QPainter) -> None:
        chosen = self._zoom_source()
        if chosen is None:
            return
        source, scale = chosen
        rect = self._crop_rect(source, scale)
        crop = crop_display_region(source, rect, self.rotation)
        if crop.size == 0:
            return
        if self.show_overlay and source is self._full:
            # Measured here, on the crop, because there is no precomputed
            # overlay for the full decode — and there should not be, since
            # painting one costs a second 72MB array per frame. The crop is
            # viewport-sized, which is the same rule rotation follows for
            # the same reason: ~4ms of numpy on a 1MP crop against ~90ms on
            # the array it came from.
            #
            # The alternative was what this used to do: refuse the full
            # decode whenever the overlay was on. That quietly capped the
            # 1:1 view at preview resolution — and, worse, showed the
            # camera JPEG's clipping while the review queue was quoting the
            # RAW's.
            highlight, shadow = clipping_masks(crop, self._clipping)
            crop = clipping_overlay_rgb(crop, highlight, shadow)

        pixmap = QPixmap.fromImage(numpy_to_qimage(crop))
        target_width = max(1, int(round(rect[2] * scale)))
        target_height = max(1, int(round(rect[3] * scale)))
        if (target_width, target_height) != (pixmap.width(), pixmap.height()):
            # Nearest-neighbour on the way up: at 1:1 and beyond the point
            # is to see the actual pixels, and smoothing invents detail the
            # file does not have. Smooth on the way down, where nearest
            # would alias fine detail into noise.
            mode = (Qt.TransformationMode.FastTransformation if scale >= 1.0
                    else Qt.TransformationMode.SmoothTransformation)
            pixmap = pixmap.scaled(target_width, target_height,
                                   Qt.AspectRatioMode.KeepAspectRatio, mode)
        offset_x, offset_y = self._paint_offset(pixmap.width(), pixmap.height())
        painter.drawPixmap(offset_x, offset_y, pixmap)
        self._paint_faces(painter, source, rect, scale, (offset_x, offset_y))

    def _paint_faces(
        self,
        painter: QPainter,
        source: np.ndarray,
        rect: tuple[int, int, int, int],
        scale: float,
        offset: tuple[int, int],
    ) -> None:
        """Outline each detected face over whatever is currently painted.

        Both paint paths end the same way — some display-space rect of
        `source`, magnified by `scale`, drawn at `offset` — so the mapping
        is written once and used by both. `rect` is the whole frame when
        fitted and the viewport crop when zoomed.

        The boxes were measured on the preview array. At 1:1 the picture on
        screen may be the full decode instead, which is the same photograph
        at a different size, so they are grown by the ratio between the two
        rather than re-detected: running a detector on the UI thread is the
        one thing this widget must never do.
        """
        if not self.show_face_boxes or not self._faces:
            return
        preview = self._preview
        if preview is None or source is None or preview.shape[1] == 0:
            return
        ratio = source.shape[1] / preview.shape[1]
        source_height, source_width = source.shape[:2]
        crop_left, crop_top = rect[0], rect[1]

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for (x, y, width, height), label, flagged in self._faces:
            grown = (round(x * ratio), round(y * ratio),
                     max(1, round(width * ratio)), max(1, round(height * ratio)))
            left, top, box_width, box_height = display_rect_for_source_rect(
                grown, source_width, source_height, self.rotation
            )
            box = QRect(
                offset[0] + int(round((left - crop_left) * scale)),
                offset[1] + int(round((top - crop_top) * scale)),
                max(1, int(round(box_width * scale))),
                max(1, int(round(box_height * scale))),
            )
            colour = FACE_BOX_CLOSED if flagged else FACE_BOX_OPEN
            pen = QPen(colour)
            pen.setWidth(FACE_BOX_WIDTH)
            painter.setPen(pen)
            painter.drawRect(box)
            if label:
                self._paint_face_label(painter, box, label, colour)

    def _paint_face_label(
        self, painter: QPainter, box: QRect, label: str, colour: QColor
    ) -> None:
        """The eye score, above its box unless that would leave the window.

        A number with no box is meaningless and a box with no number is only
        half the answer, so the label follows the box rather than sitting in
        a corner — on a group shot there are several and they have to be
        told apart.
        """
        metrics = painter.fontMetrics()
        text_width = metrics.horizontalAdvance(label) + 8
        text_height = metrics.height() + 2
        top = box.top() - text_height - 2
        if top < 0:
            top = min(box.bottom() + 2, self.height() - text_height)
        left = min(max(0, box.left()), max(0, self.width() - text_width))
        plate = QRect(left, top, text_width, text_height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(FACE_LABEL_BACKGROUND)
        painter.drawRect(plate)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(colour)
        painter.drawText(plate, Qt.AlignmentFlag.AlignCenter, label)

    def _paint_badge(self, painter: QPainter) -> None:
        if not self._badge:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        metrics = painter.fontMetrics()
        width = metrics.horizontalAdvance(self._badge) + 18
        height = metrics.height() + 8
        box = QRect(14, 14, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(20, 20, 24, 205))
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor(240, 205, 120))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self._badge)

    # ---- mouse ---------------------------------------------------------

    def wheelEvent(self, event) -> None:
        """Wheel zooms, anchored where the pointer is."""
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        self.zoom_by(delta / 120.0, event.position().toPoint())
        event.accept()

    def mousePressEvent(self, event) -> None:
        if self.zoomed and event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_origin is None:
            return
        chosen = self._zoom_source()
        if chosen is None:
            return
        source, scale = chosen
        current = event.position().toPoint()
        delta = current - self._drag_origin
        self._drag_origin = current

        display_width, display_height = self._display_size(source)
        span_width = display_width * scale
        span_height = display_height * scale
        if span_width <= 0 or span_height <= 0:
            return
        # Dragging moves the picture with the cursor, so the centre moves
        # the other way.
        self.pan_by(-delta.x() / span_width, -delta.y() / span_height)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_origin = None
        if self.zoomed:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mouseDoubleClickEvent(self, event) -> None:
        """Double-click toggles 100%, anchored where you clicked."""
        anchor = event.position().toPoint()
        self.set_zoom(0.0 if self.zoomed else ZOOM_100, anchor)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_pixmap = None
        self.update()
