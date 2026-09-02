"""GPU-accelerated demosaic/processing path (phase 3).

Sensor unpack still goes through libraw (cheap — not the bottleneck); this
backend is meant to take over the demosaic + tone-processing step, via
OpenCL for cross-vendor support on Linux and continued (if deprecated)
support on Mac.

Currently a detection-and-fallback stub: raises on init if no OpenCL device
is available, which is exactly what makes get_decoder()'s fallback work.
The actual demosaic kernel is phase-3 work — see STATUS.md.

**That kernel was measured and then deliberately not written.** On a 24MP
NEF the decode is 715ms, of which libraw's unpack is 292ms of bit-serial
entropy decoding no GPU can take, and postprocess is 423ms that is already
OpenMP-parallel at 6.9x. Demosaic itself is only ~105ms of the total, and
bilinear demosaic measures *slower* than the adaptive default — so the cost
is memory traffic over a 72MB output, not arithmetic, which is the one
thing a GPU cannot help with. Meanwhile nothing waits on this path: the
preview stands in and the keypress never blocks.

A perfect kernel therefore buys ~15% of a background operation, against a
real risk of breaking zoom on RAW files only (HANDOFF findings 2, 5, 8).
Finding 20 has the whole table. Reopen this only if the decode ever becomes
something the user actually waits on — and measure again first.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from photocull.decode.base import Decoder
from photocull.decode.cpu_decoder import CPUDecoder


class GPUDecoder(Decoder):
    def __init__(self):
        import pyopencl as cl  # raises ImportError if not installed
        platforms = cl.get_platforms()
        devices = [d for p in platforms for d in p.get_devices()]
        if not devices:
            raise RuntimeError("no OpenCL devices found")
        self._context = cl.Context(devices=[devices[0]])
        self._device_name = devices[0].name
        # Sensor unpack (not the bottleneck) still uses libraw via CPUDecoder;
        # only decode_full's demosaic step is meant to move to a GPU kernel.
        self._cpu_fallback = CPUDecoder()

    @property
    def name(self) -> str:
        return f"gpu-opencl:{self._device_name}"

    def extract_preview(self, raw_path: Path) -> np.ndarray:
        # Preview extraction is already cheap on CPU — no GPU benefit here.
        return self._cpu_fallback.extract_preview(raw_path)

    def decode_full(self, raw_path: Path) -> np.ndarray:
        # Not a TODO. The demosaic kernel was benchmarked away — see the
        # module docstring. This class exists so the decoder interface
        # has a second implementation and get_decoder()'s fallback is
        # exercised rather than theoretical.
        return self._cpu_fallback.decode_full(raw_path)
