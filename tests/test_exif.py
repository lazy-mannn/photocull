"""EXIF/AF-point tests.

Every metadata dict below uses values dumped from real Nikon Z 50 NEFs, so
these fail if the field names or the coordinate convention drift back to
what was there before they were checked against a camera.
"""
from datetime import datetime

import pytest

from photocull.metadata.exif import (
    AF_POINT_FIELD_CANDIDATES, af_point_display_rect, capture_time,
    extract_af_point, extract_headline_fields, orientation_value,
    parse_capture_time,
)

# TRS_3945.NEF, portrait, eye-detect AF on a face.
Z50_PORTRAIT = {
    "Make": "NIKON CORPORATION",
    "Model": "NIKON Z 50",
    "Orientation": "Rotate 270 CW",
    "AFCoordinatesAvailable": "Yes",
    "AFAreaXPosition": 4413,
    "AFAreaYPosition": 1839,
    "AFAreaWidth": 105,
    "AFAreaHeight": 107,
    "AFImageWidth": 5568,
    "AFImageHeight": 3712,
}

# TRS_3941.NEF: shot without AF lock, so the position tags are simply absent.
Z50_NO_AF = {
    "Make": "NIKON CORPORATION",
    "Model": "NIKON Z 50",
    "Orientation": "Horizontal (normal)",
    "AFCoordinatesAvailable": "No",
}


def test_af_candidates_include_the_coordinate_space():
    """AFImageWidth/AFImageHeight were the missing piece.

    Without them the position tags are bare pixel numbers with no frame to
    scale against, so no overlay can be drawn — the reason this mapping
    was wrong in the first place.
    """
    nikon = AF_POINT_FIELD_CANDIDATES["Nikon"]
    assert "AFImageWidth" in nikon
    assert "AFImageHeight" in nikon
    assert "AFCoordinatesAvailable" in nikon


def test_af_point_is_read_as_a_centre_not_a_corner():
    """exiftool documents the position as the centre of the AF area."""
    af = extract_af_point(Z50_PORTRAIT)
    assert af is not None
    assert af.x == pytest.approx(4413 - 105 / 2)
    assert af.y == pytest.approx(1839 - 107 / 2)
    assert af.image_width == 5568 and af.image_height == 3712


def test_af_point_normalized_is_a_fraction_of_the_sensor_frame():
    x, y, width, height = extract_af_point(Z50_PORTRAIT).normalized()
    assert 0.0 < x < 1.0 and 0.0 < y < 1.0
    assert x + width <= 1.0 and y + height <= 1.0


def test_af_point_absent_when_camera_recorded_no_coordinates():
    assert extract_af_point(Z50_NO_AF) is None


def test_af_point_absent_when_coordinates_are_zeroed():
    # exiftool notes these read as zeroes when the camera never settled on
    # a target; that is not a box in the top-left corner.
    zeroed = dict(Z50_PORTRAIT, AFAreaXPosition=0, AFAreaYPosition=0)
    assert extract_af_point(zeroed) is None


def test_af_point_absent_for_unknown_brands():
    assert extract_af_point(dict(Z50_PORTRAIT, Make="ACME CAMERAS")) is None


def test_af_point_absent_when_fields_are_missing_entirely():
    partial = {k: v for k, v in Z50_PORTRAIT.items() if k != "AFImageWidth"}
    assert extract_af_point(partial) is None


def test_orientation_value_reads_both_exiftool_forms():
    assert orientation_value({"Orientation": 8}) == 8
    assert orientation_value({"Orientation": "Rotate 270 CW"}) == 8
    assert orientation_value({"Orientation": "Rotate 90 CW"}) == 6
    assert orientation_value({"Orientation": "Horizontal (normal)"}) == 1
    assert orientation_value({}) is None
    assert orientation_value({"Orientation": "nonsense"}) is None


def test_display_rect_rotates_the_box_with_the_image():
    """AF coordinates stay in unrotated sensor space, so a portrait frame
    needs the box rotated too or it lands on the wrong edge."""
    af = extract_af_point(Z50_PORTRAIT)
    sensor_x, sensor_y, sensor_w, sensor_h = af.normalized()
    x, y, width, height = af_point_display_rect(af, orientation=8)

    assert (width, height) == pytest.approx((sensor_h, sensor_w))  # aspect swaps
    assert x == pytest.approx(sensor_y)
    assert y == pytest.approx(1.0 - sensor_x - sensor_w)


def test_display_rect_stays_inside_the_frame_for_every_orientation():
    af = extract_af_point(Z50_PORTRAIT)
    for orientation in (1, 3, 6, 8, None):
        x, y, width, height = af_point_display_rect(af, orientation)
        assert 0.0 <= x and 0.0 <= y
        assert x + width <= 1.0 + 1e-9
        assert y + height <= 1.0 + 1e-9


def test_display_rect_is_identity_for_upright_frames():
    af = extract_af_point(Z50_PORTRAIT)
    assert af_point_display_rect(af, 1) == pytest.approx(af.normalized())


def test_headline_fields_only_returns_what_the_file_has():
    fields = extract_headline_fields({"Model": "NIKON Z 50", "ISO": 2500})
    assert fields == {"Model": "NIKON Z 50", "ISO": 2500}


# ---- capture timestamps ------------------------------------------------

def test_subsecond_precision_survives_parsing():
    """DateTimeOriginal is 1-second resolution and bursts fire faster than
    that — 0.26s apart on the test shoot — so without the sub-second tag
    every burst collapses into a single timestamp."""
    parsed = parse_capture_time("2026:08:24 22:15:03.26")
    assert parsed == datetime(2026, 8, 24, 22, 15, 3, 260000)


def test_a_timezone_offset_is_parsed_and_dropped():
    """Frames in one shoot share an offset, and mixing aware and naive
    datetimes would raise the moment one frame carried one and the next
    didn't."""
    parsed = parse_capture_time("2026:08:24 22:15:03.26+03:00")
    assert parsed == datetime(2026, 8, 24, 22, 15, 3, 260000)
    assert parsed.tzinfo is None


def test_placeholder_stamps_are_rejected():
    assert parse_capture_time("0000:00:00 00:00:00") is None
    assert parse_capture_time("") is None
    assert parse_capture_time(None) is None
    assert parse_capture_time("not a date") is None


def test_capture_time_prefers_the_subsecond_tag():
    metadata = {
        "DateTimeOriginal": "2026:08:24 22:15:03",
        "SubSecDateTimeOriginal": "2026:08:24 22:15:03.26",
        "CreateDate": "2026:08:24 22:15:03",
    }
    assert capture_time(metadata).microsecond == 260000


def test_capture_time_falls_back_when_the_subsecond_tag_is_absent():
    assert capture_time({"DateTimeOriginal": "2026:08:24 22:15:03"}) == \
        datetime(2026, 8, 24, 22, 15, 3)
    assert capture_time({}) is None
