"""RGB histogram drawn from the preview pixels already in memory.

Reads the same downscaled array the viewer paints, so it costs a numpy
pass rather than another decode. Clipping counts come from
scoring.exposure, so the number under the histogram and the red/blue
overlay can never disagree about what "clipped" means.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from photocull.scoring.exposure import clipping_fractions
from photocull.ui.theme import tip

BINS = 256
CHANNEL_COLORS = ((255, 80, 80), (80, 220, 120), (90, 150, 255))  # R, G, B


def channel_histograms(rgb_image: np.ndarray) -> np.ndarray:
    """(3, BINS) counts for R, G, B.

    np.bincount per channel rather than np.histogram: the data is already
    uint8, so the bins are known and the extra generality costs time on
    every frame.
    """
    if rgb_image is None or rgb_image.ndim != 3 or rgb_image.shape[2] < 3:
        return np.zeros((3, BINS), dtype=np.int64)
    return np.stack([
        np.bincount(rgb_image[:, :, channel].ravel(), minlength=BINS)[:BINS]
        for channel in range(3)
    ])


def normalize_for_display(histograms: np.ndarray) -> np.ndarray:
    """Scale to 0-1 against a high percentile rather than the true maximum.

    A single spike — a blown sky, a black backdrop — otherwise flattens
    the rest of the curve into the baseline and the histogram stops
    telling you anything about the midtones.
    """
    if histograms.size == 0:
        return histograms.astype(np.float64)

    interior = histograms[:, 1:-1]  # ignore the 0 and 255 spikes when scaling
    # The percentile is what handles a normal photo, where it sits just
    # below the tallest interior bin and shrugs off one or two outliers.
    # It collapses to zero when interior content is sparse, so fall back to
    # the interior maximum — never to the overall maximum first, since that
    # is the clipped spike this function exists to ignore.
    ceiling = float(np.percentile(interior, 99.5)) if interior.size else 0.0
    if ceiling <= 0 and interior.size:
        ceiling = float(interior.max())
    if ceiling <= 0:
        ceiling = float(histograms.max())
    if ceiling <= 0:
        return np.zeros_like(histograms, dtype=np.float64)
    return np.clip(histograms / ceiling, 0.0, 1.0)


class HistogramWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setToolTip(tip(
            "How many pixels sit at each brightness, per channel, on the "
            "frame as displayed. The curve is scaled against a high "
            "percentile rather than its own peak — a blown sky or a black "
            "backdrop is one enormous spike that would otherwise flatten "
            "everything else into the baseline.\n\n"
            "The percentages beneath are the same measurement the J overlay "
            "paints, so the number and the overlay can never disagree about "
            "what counts as clipped."
        ))
        self._normalized = np.zeros((3, BINS))
        self._highlight_frac = 0.0
        self._shadow_frac = 0.0
        self._has_image = False
        self.setMinimumHeight(110)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_image(self, rgb_image: np.ndarray | None) -> None:
        """Measure and display an image directly.

        Convenient for tests and one-off use; the app itself goes through
        set_data() with figures the prefetch worker already computed, so
        this numpy pass never lands on the UI thread.
        """
        if rgb_image is None or rgb_image.size <= 3:
            self.clear()
            return
        self.set_data(
            normalize_for_display(channel_histograms(rgb_image)),
            *clipping_fractions(rgb_image),
        )

    def set_data(
        self,
        normalized_histogram: np.ndarray | None,
        highlight_frac: float,
        shadow_frac: float,
    ) -> None:
        """Display figures computed elsewhere (normally the prefetch worker)."""
        if normalized_histogram is None or normalized_histogram.shape != (3, BINS):
            self.clear()
            return
        self._normalized = normalized_histogram
        self._highlight_frac = highlight_frac
        self._shadow_frac = shadow_frac
        self._has_image = True
        self.update()

    def clear(self) -> None:
        self._has_image = False
        self._normalized = np.zeros((3, BINS))
        self._highlight_frac = self._shadow_frac = 0.0
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(0, 0, -1, -1)
        painter.fillRect(rect, QColor(20, 20, 22))
        painter.setPen(QPen(QColor(60, 60, 66), 1))
        painter.drawRect(rect)

        plot_height = rect.height() - 18   # leave a strip for the readout
        if not self._has_image or plot_height <= 0:
            painter.setPen(QColor(120, 120, 128))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "no image")
            painter.end()
            return

        # Quarter-stop grid, so you can see where the midpoint sits.
        painter.setPen(QPen(QColor(45, 45, 50), 1))
        for fraction in (0.25, 0.5, 0.75):
            x = rect.left() + fraction * rect.width()
            painter.drawLine(QPointF(x, rect.top() + 1), QPointF(x, rect.top() + plot_height))

        # Additive blending so overlapping channels read as grey where all
        # three agree, which is how a neutral image should look.
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        step = rect.width() / (BINS - 1)
        for channel, (r, g, b) in enumerate(CHANNEL_COLORS):
            path = QPainterPath()
            baseline = rect.top() + plot_height
            path.moveTo(rect.left(), baseline)
            for bin_index in range(BINS):
                x = rect.left() + bin_index * step
                y = baseline - self._normalized[channel, bin_index] * (plot_height - 2)
                path.lineTo(QPointF(x, y))
            path.lineTo(rect.right(), baseline)
            path.closeSubpath()
            painter.fillPath(path, QColor(r, g, b, 110))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        readout_rect = rect.adjusted(6, plot_height, -6, 0)
        painter.setPen(QColor(200, 200, 208))
        font = painter.font()
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1.5))
        painter.setFont(font)
        painter.drawText(
            readout_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"shadow {self._shadow_frac * 100:.2f}%",
        )
        painter.drawText(
            readout_rect,
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"highlight {self._highlight_frac * 100:.2f}%",
        )
        painter.end()
