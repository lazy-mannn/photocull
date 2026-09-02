"""Decoder interface: swappable CPU/GPU backends behind one contract.

UI and cache code depend only on this interface, so the GPU backend can be
added or improved later without touching anything upstream of it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# Noise reduction levels offered for the full-resolution decode, coarsest
# last. Named rather than numeric because the two libraw knobs behind them
# (FBDD before demosaic, median passes after) are not one axis.
NR_OFF = "off"
NR_LIGHT = "light"
NR_STRONG = "strong"
NOISE_REDUCTION_LEVELS = (NR_OFF, NR_LIGHT, NR_STRONG)


# Which pixels drive browsing. "embedded" and "jpg_sibling" are both the
# camera's own JPEG rendering and cost tens of milliseconds; "full_decode"
# develops the sensor data for every frame, which is the honest picture and
# ~6x slower: measured on a 20MP NEF, 122ms for the embedded preview against
# 723ms for a full decode.
PREVIEW_EMBEDDED = "embedded"
PREVIEW_JPG_SIBLING = "jpg_sibling"
PREVIEW_FULL_DECODE = "full_decode"
PREVIEW_SOURCES = (PREVIEW_EMBEDDED, PREVIEW_JPG_SIBLING, PREVIEW_FULL_DECODE)


@dataclass(frozen=True)
class FullDecodeOptions:
    """How to develop the RAW for the 1:1 view.

    Defaults are deliberately "what the file says", not "what looks nice":

    * ``auto_brightness`` off. libraw's automatic brightness stretches each
      frame so its top 1% clips, which is per-frame and unpredictable — it
      is why the picture visibly *jumped* the moment zoom swapped the camera
      preview for a real decode, by an amount that changed frame to frame.

      Off does not make the two identical, and an earlier version of this
      comment wrongly said it did. The preview is the camera's own JPEG
      rendering, with the body's picture control and tone curve baked in;
      the 1:1 view is a neutral development of the sensor data. On a Nikon
      body the neutral one is the darker of the two, so the exposure appears
      to drop on zoom. That gap is constant and honest, where the auto-bright
      gap was neither.
    * ``noise_reduction`` off. The speckle visible at 100% in a dark sky is
      real sensor noise that the camera's own JPEG engine hides; smoothing
      it by default would mean the 1:1 view stops being evidence about the
      file. The control is in the panel next to the picture instead.
    """
    auto_brightness: bool = False
    noise_reduction: str = NR_OFF


class DecodeError(RuntimeError):
    """Any failure to turn a file on disk into pixels.

    Backends raise this instead of leaking rawpy's LibRaw* exception zoo, so
    the UI can catch one type and skip a bad frame without crashing a cull.
    """


class Decoder(ABC):
    # Class-level default so a decoder that never calls super().__init__()
    # — the fakes in the test suite, for instance — still has options.
    options: FullDecodeOptions = FullDecodeOptions()

    def set_options(self, options: FullDecodeOptions) -> None:
        """Change how full decodes are developed, for decodes from now on.

        Options live on the decoder rather than in decode_full()'s
        signature so that changing them cannot change the meaning of a
        cached array: the caller clears the full-res cache and asks again.
        """
        self.options = options

    @abstractmethod
    def extract_preview(self, raw_path: Path) -> np.ndarray:
        """Fast path: pull the embedded JPEG preview from a RAW file.
        This is what drives normal browsing/culling speed.

        Returns display-oriented RGB — upright, already rotated. Both this
        and decode_full() return the same orientation and the same pixel
        dimensions for a given file, so zoom doesn't jump.
        """
        raise NotImplementedError

    @abstractmethod
    def decode_full(self, raw_path: Path) -> np.ndarray:
        """Full demosaic decode. Slower — only called on zoom, and cached
        afterward by the caller. Same orientation/dimensions as
        extract_preview() for the same file."""
        raise NotImplementedError

    @property
    @abstractmethod
    def name(self) -> str:
        raise NotImplementedError


def get_decoder(prefer_gpu: bool = True) -> Decoder:
    """Returns the GPU decoder if available and requested, otherwise CPU.
    This is the single fallback point the rest of the app relies on.

    Development options are set on the decoder afterwards with
    set_options(), so the caller can change them without rebuilding it.
    """
    if prefer_gpu:
        try:
            from photocull.decode.gpu_decoder import GPUDecoder
            return GPUDecoder()
        except Exception:
            pass  # no OpenCL device, missing pyopencl, etc. — fall through
    from photocull.decode.cpu_decoder import CPUDecoder
    return CPUDecoder()
