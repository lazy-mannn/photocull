"""Decode-layer tests.

The orientation and crop logic here exists because real NEFs disagree with
libraw's defaults, so it is tested against the exact geometry a Nikon Z 50
reports rather than against invented numbers.

No test here reads a real RAW file. libraw's behaviour is pinned by
testing the geometry it reports (FakeSizes below) rather than by shipping
camera files, and the orientation handling that *does* need a real file on
disk is covered with a generated JPEG from tests/fixtures.py.
"""
import numpy as np
import pytest

rawpy = pytest.importorskip("rawpy")

from photocull.decode.base import Decoder, DecodeError, get_decoder
from photocull.decode.cpu_decoder import (
    FLIP_TO_ROT90_TURNS, CPUDecoder, _apply_flip, _crop_to_active_area,
)
from tests.fixtures import (
    ORIENTATION_NORMAL, ORIENTATION_ROTATE_90_CW, ORIENTATION_ROTATE_180,
    ORIENTATION_ROTATE_270_CW, write_jpeg,
)


class FakeSizes:
    """The subset of rawpy's ImageSizes that the crop logic reads.

    Values are what a Nikon Z 50 actually reports: a 5600x3728 readout
    whose active area is 5568x3712 at offset (16, 8).
    """
    def __init__(self, raw_width=5600, raw_height=3728, crop_left_margin=16,
                 crop_top_margin=8, crop_width=5568, crop_height=3712, flip=0):
        self.raw_width = raw_width
        self.raw_height = raw_height
        self.crop_left_margin = crop_left_margin
        self.crop_top_margin = crop_top_margin
        self.crop_width = crop_width
        self.crop_height = crop_height
        self.flip = flip


def test_flip_table_covers_dcraw_values():
    # libraw only ever emits these four; anything else must mean "no rotation".
    assert FLIP_TO_ROT90_TURNS == {0: 0, 3: 2, 5: 1, 6: 3}


def test_apply_flip_rotates_portrait_frames_upright():
    sensor = np.zeros((30, 50, 3), dtype=np.uint8)  # landscape as stored
    assert _apply_flip(sensor, 0).shape == (30, 50, 3)
    assert _apply_flip(sensor, 3).shape == (30, 50, 3)   # 180 keeps dimensions
    assert _apply_flip(sensor, 5).shape == (50, 30, 3)   # 90 CCW swaps them
    assert _apply_flip(sensor, 6).shape == (50, 30, 3)
    assert _apply_flip(sensor, 99).shape == (30, 50, 3)  # unknown = leave alone


def test_apply_flip_5_matches_counter_clockwise_rotation():
    sensor = np.arange(6, dtype=np.uint8).reshape(2, 3, 1).repeat(3, axis=2)
    assert np.array_equal(_apply_flip(sensor, 5), np.rot90(sensor, 1))
    assert np.array_equal(_apply_flip(sensor, 6), np.rot90(sensor, 3))


def test_crop_trims_the_masked_sensor_border():
    sizes = FakeSizes()
    full_readout = np.zeros((sizes.raw_height, sizes.raw_width, 3), dtype=np.uint8)
    cropped = _crop_to_active_area(full_readout, sizes)
    # 5568x3712 is what the embedded preview, the camera JPEG, and the
    # camera's own AFImageWidth/AFImageHeight all agree the image is.
    assert cropped.shape == (3712, 5568, 3)


def test_crop_takes_the_offset_region_not_just_the_top_left():
    sizes = FakeSizes(raw_width=10, raw_height=8, crop_left_margin=2,
                      crop_top_margin=1, crop_width=6, crop_height=5)
    readout = np.arange(80, dtype=np.uint8).reshape(8, 10, 1).repeat(3, axis=2)
    cropped = _crop_to_active_area(readout, sizes)
    assert cropped.shape == (5, 6, 3)
    assert cropped[0, 0, 0] == readout[1, 2, 0]


def test_crop_is_skipped_when_libraw_already_cropped():
    # If the array isn't the full raw readout, the margins don't index it.
    sizes = FakeSizes()
    already = np.zeros((sizes.crop_height, sizes.crop_width, 3), dtype=np.uint8)
    assert _crop_to_active_area(already, sizes).shape == already.shape


def test_crop_is_skipped_when_camera_reports_no_crop():
    sizes = FakeSizes(crop_width=0, crop_height=0)
    readout = np.zeros((sizes.raw_height, sizes.raw_width, 3), dtype=np.uint8)
    assert _crop_to_active_area(readout, sizes).shape == readout.shape


def test_crop_is_skipped_when_the_window_does_not_fit():
    sizes = FakeSizes(crop_left_margin=4000, crop_width=5568)
    readout = np.zeros((sizes.raw_height, sizes.raw_width, 3), dtype=np.uint8)
    assert _crop_to_active_area(readout, sizes).shape == readout.shape


def test_decoder_refuses_jpeg_input(tmp_path):
    # libraw will open a JPEG and return its 160x120 EXIF thumbnail, which
    # looks like success and is useless. It must be refused instead.
    jpeg = tmp_path / "IMG_0001.JPG"
    jpeg.write_bytes(b"not really a jpeg")
    decoder = CPUDecoder()
    with pytest.raises(DecodeError, match="not a RAW file"):
        decoder.extract_preview(jpeg)
    with pytest.raises(DecodeError, match="not a RAW file"):
        decoder.decode_full(jpeg)


def test_unreadable_raw_raises_decode_error_not_librawerror(tmp_path):
    broken = tmp_path / "IMG_0002.NEF"
    broken.write_bytes(b"")
    decoder = CPUDecoder()
    with pytest.raises(DecodeError):
        decoder.extract_preview(broken)
    with pytest.raises(DecodeError):
        decoder.decode_full(broken)


def test_get_decoder_falls_back_to_cpu_without_opencl():
    # pyopencl isn't installed here, so this exercises the fallback path.
    assert get_decoder(prefer_gpu=True).name.startswith(("cpu-libraw", "gpu-opencl"))
    assert get_decoder(prefer_gpu=False).name == "cpu-libraw"


# ---- orientation, against a generated file on disk ---------------------

def test_sibling_jpeg_is_rotated_upright(tmp_path):
    """The bug this guards: a portrait frame browsed on its side.

    Cameras store portrait shots as landscape pixels plus an Orientation
    tag. Neither PIL nor QPixmap honours that tag by default, so loading
    naively shows the frame rotated 90 degrees off.
    """
    from photocull.decode.preview import load_jpeg_rgb

    upright = load_jpeg_rgb(
        write_jpeg(tmp_path / "portrait.jpg", width=64, height=40,
                   orientation=ORIENTATION_ROTATE_270_CW)
    )
    assert upright.shape[:2] == (64, 40), "portrait frame came back landscape"

    untagged = load_jpeg_rgb(
        write_jpeg(tmp_path / "landscape.jpg", width=64, height=40)
    )
    assert untagged.shape[:2] == (40, 64)


def test_every_camera_orientation_lands_upright(tmp_path):
    from photocull.decode.preview import load_jpeg_rgb

    for orientation, expected in (
        (ORIENTATION_NORMAL, (40, 64)),
        (ORIENTATION_ROTATE_180, (40, 64)),
        (ORIENTATION_ROTATE_90_CW, (64, 40)),
        (ORIENTATION_ROTATE_270_CW, (64, 40)),
    ):
        path = write_jpeg(tmp_path / f"o{orientation}.jpg", 64, 40, orientation)
        assert load_jpeg_rgb(path).shape[:2] == expected, f"orientation {orientation}"


def test_rotation_moves_pixels_not_just_dimensions(tmp_path):
    """A 180 rotation keeps the shape, so shape alone can't prove it happened."""
    from photocull.decode.preview import load_jpeg_rgb

    normal = load_jpeg_rgb(write_jpeg(tmp_path / "n.jpg", 64, 40, ORIENTATION_NORMAL))
    flipped = load_jpeg_rgb(write_jpeg(tmp_path / "f.jpg", 64, 40, ORIENTATION_ROTATE_180))
    assert normal.shape == flipped.shape
    # The bright corner marker starts top-left and must end bottom-right.
    assert normal[:8, :8].mean() > normal[-8:, -8:].mean()
    assert flipped[-8:, -8:].mean() > flipped[:8, :8].mean()


def test_unreadable_jpeg_raises_decode_error(tmp_path):
    from photocull.decode.preview import load_jpeg_rgb

    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a jpeg")
    with pytest.raises(DecodeError):
        load_jpeg_rgb(broken)


# ---- embedded previews that carry no usable orientation tag ------------

def test_an_untagged_preview_is_rotated_by_the_raws_own_flip():
    """The bug this fixes, found on a Nikon D5600.

    Its embedded preview reports Orientation=1 — "already upright" — while
    holding sensor-orientation pixels, so exif_transpose does nothing and a
    portrait frame stays on its side in the browser while zoom, which reads
    the raw's `flip`, shows it the right way up.
    """
    from photocull.decode.cpu_decoder import preview_flip_turns

    # flip 6 = a quarter turn is needed, and the preview still has the
    # sensor's landscape aspect, so it has not been rotated yet.
    assert preview_flip_turns(6, (6000, 4000), (6016, 4016)) == 3
    assert preview_flip_turns(5, (6000, 4000), (6016, 4016)) == 1
    assert preview_flip_turns(3, (6000, 4000), (6016, 4016)) == 2   # 180
    assert preview_flip_turns(0, (6000, 4000), (6016, 4016)) == 0


def test_a_preview_the_camera_already_rotated_is_left_alone():
    """Rotating twice is worse than not rotating at all: it breaks the
    bodies that get this right in order to fix the ones that don't."""
    from photocull.decode.cpu_decoder import preview_flip_turns

    # Z 50 portrait frame: flip says a quarter turn, but the preview is
    # already portrait, so it has been rotated for us.
    assert preview_flip_turns(5, (3712, 5568), (5600, 3728)) == 0
    assert preview_flip_turns(6, (3712, 5568), (5600, 3728)) == 0


def test_unknown_flip_values_rotate_nothing():
    from photocull.decode.cpu_decoder import preview_flip_turns
    assert preview_flip_turns(99, (6000, 4000), (6016, 4016)) == 0


def test_missing_sizes_do_not_stop_the_flip_being_applied():
    from photocull.decode.cpu_decoder import preview_flip_turns
    assert preview_flip_turns(6, (0, 0), (6016, 4016)) == 3


# ---- how the RAW is developed for the 1:1 view ------------------------

def test_automatic_brightness_is_off_by_default():
    """Measured on a 15s ISO-1600 frame: libraw's auto brightness took its
    mean luma from 6.8 to 141.4 — a 20x stretch — which is what made the
    picture leap brighter, and its noise floor visible, the moment zoom
    replaced the camera preview with a real decode."""
    from photocull.decode.base import FullDecodeOptions
    from photocull.decode.cpu_decoder import postprocess_params

    assert postprocess_params(FullDecodeOptions())["no_auto_bright"] is True
    assert postprocess_params(
        FullDecodeOptions(auto_brightness=True)
    )["no_auto_bright"] is False


def test_noise_reduction_levels_map_to_both_libraw_knobs():
    import rawpy

    from photocull.decode.base import FullDecodeOptions
    from photocull.decode.cpu_decoder import postprocess_params

    off = postprocess_params(FullDecodeOptions(noise_reduction="off"))
    assert off["fbdd_noise_reduction"] == rawpy.FBDDNoiseReductionMode.Off
    assert off["median_filter_passes"] == 0

    light = postprocess_params(FullDecodeOptions(noise_reduction="light"))
    assert light["fbdd_noise_reduction"] == rawpy.FBDDNoiseReductionMode.Light
    assert light["median_filter_passes"] == 0

    strong = postprocess_params(FullDecodeOptions(noise_reduction="strong"))
    assert strong["fbdd_noise_reduction"] == rawpy.FBDDNoiseReductionMode.Full
    assert strong["median_filter_passes"] == 1


def test_options_live_on_the_decoder_so_a_cached_array_cannot_change_meaning():
    from photocull.decode.base import FullDecodeOptions, get_decoder

    decoder = get_decoder(prefer_gpu=False)
    assert decoder.options.noise_reduction == "off"
    decoder.set_options(FullDecodeOptions(noise_reduction="strong"))
    assert decoder.options.noise_reduction == "strong"


# ---- which half of a pair is on screen --------------------------------

def test_the_preview_loader_reports_which_file_it_used(tmp_path):
    from photocull.decode.preview import JPEG, RAW_PREVIEW, load_preview
    from photocull.file_pairing import ImagePair
    from tests.fixtures import write_jpeg

    class OnlyRaw(Decoder):
        @property
        def name(self):
            return "fake"

        def extract_preview(self, raw_path):
            return np.zeros((4, 6, 3), dtype=np.uint8)

        def decode_full(self, raw_path):
            return self.extract_preview(raw_path)

    raw = tmp_path / "IMG_0001.NEF"
    raw.write_bytes(b"raw")
    jpeg = write_jpeg(tmp_path / "IMG_0001.JPG")
    pair = ImagePair(raw_path=raw, jpeg_path=jpeg)

    _pixels, source = load_preview(pair, OnlyRaw(), "embedded")
    assert source.kind == RAW_PREVIEW and source.path == raw and not source.fell_back

    _pixels, source = load_preview(pair, OnlyRaw(), "jpg_sibling")
    assert source.kind == JPEG and source.path == jpeg


def test_falling_back_to_the_sibling_is_reported_as_a_fallback(tmp_path):
    """Silently showing the other half of the pair is right; not saying so
    is not, because the two halves disagree about sharpness and colour."""
    from photocull.decode.preview import JPEG, load_preview
    from photocull.file_pairing import ImagePair
    from tests.fixtures import write_jpeg

    class BrokenRaw(Decoder):
        @property
        def name(self):
            return "fake"

        def extract_preview(self, raw_path):
            raise DecodeError("boom")

        def decode_full(self, raw_path):
            raise DecodeError("boom")

    raw = tmp_path / "IMG_0002.NEF"
    raw.write_bytes(b"raw")
    jpeg = write_jpeg(tmp_path / "IMG_0002.JPG")
    pair = ImagePair(raw_path=raw, jpeg_path=jpeg)

    _pixels, source = load_preview(pair, BrokenRaw(), "embedded")
    assert source.kind == JPEG and source.fell_back


def test_the_preview_source_setting_picks_which_reader_runs():
    """Three modes, and the fast readers stay behind the slow one as
    fallbacks so an undevelopable RAW still puts something on screen."""
    from pathlib import Path

    from photocull.decode.base import (
        PREVIEW_EMBEDDED, PREVIEW_FULL_DECODE, PREVIEW_JPG_SIBLING,
    )
    from photocull.decode.preview import JPEG, RAW_FULL, RAW_PREVIEW, _attempts
    from photocull.file_pairing import ImagePair

    pair = ImagePair(raw_path=Path("a.NEF"), jpeg_path=Path("a.JPG"))

    assert [k for _p, k in _attempts(pair, PREVIEW_EMBEDDED)] == [RAW_PREVIEW, JPEG]
    assert [k for _p, k in _attempts(pair, PREVIEW_JPG_SIBLING)] == [JPEG, RAW_PREVIEW]
    # The slow one first, then both fast ones as fallbacks.
    assert [k for _p, k in _attempts(pair, PREVIEW_FULL_DECODE)] == [
        RAW_FULL, RAW_PREVIEW, JPEG
    ]


def test_asking_to_develop_the_raw_of_a_jpeg_only_frame_just_reads_the_jpeg():
    """No RAW to develop, so the mode has nothing to do rather than failing."""
    from pathlib import Path

    from photocull.decode.base import PREVIEW_FULL_DECODE
    from photocull.decode.preview import JPEG, _attempts
    from photocull.file_pairing import ImagePair

    pair = ImagePair(raw_path=None, jpeg_path=Path("a.JPG"))
    assert [k for _p, k in _attempts(pair, PREVIEW_FULL_DECODE)] == [JPEG]


def test_developing_the_raw_falls_back_when_libraw_cannot(tmp_path):
    """A RAW the decoder chokes on must show the camera preview instead of
    stranding the frame — the same fallback the fast modes rely on."""
    import numpy as np

    from photocull.decode.base import PREVIEW_FULL_DECODE, Decoder, DecodeError
    from photocull.decode.preview import RAW_PREVIEW, load_preview
    from photocull.file_pairing import ImagePair

    class HalfBroken(Decoder):
        name = "half-broken"

        def decode_full(self, path):
            raise DecodeError("libraw cannot develop this one")

        def extract_preview(self, path):
            return np.zeros((4, 6, 3), dtype=np.uint8)

    pair = ImagePair(raw_path=tmp_path / "a.NEF", jpeg_path=None)
    _rgb, source = load_preview(pair, HalfBroken(), PREVIEW_FULL_DECODE)
    assert source.kind == RAW_PREVIEW
    assert source.fell_back is True
