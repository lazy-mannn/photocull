import pytest

from photocull.config import MIN_CACHE_BYTES, Settings, auto_cache_budget_bytes
from photocull.file_pairing import pair_files
from photocull.metadata.xmp import SidecarData, read_sidecar, write_sidecar


def test_xmp_sidecar_roundtrip(tmp_path):
    image_path = tmp_path / "IMG_0001.NEF"
    image_path.write_bytes(b"fake raw bytes")

    write_sidecar(image_path, SidecarData(rating=4, label="Green", pick="pick", score=123.4567))
    result = read_sidecar(image_path)

    assert result.rating == 4
    assert result.label == "Green"
    assert result.pick == "pick"
    assert abs(result.score - 123.4567) < 1e-3


def test_xmp_sidecar_missing_returns_defaults(tmp_path):
    image_path = tmp_path / "IMG_0002.NEF"
    result = read_sidecar(image_path)
    assert result.rating == 0
    assert result.pick == "unflagged"


def test_pair_files_matches_raw_and_jpeg(tmp_path):
    (tmp_path / "IMG_0001.NEF").write_bytes(b"raw")
    (tmp_path / "IMG_0001.JPG").write_bytes(b"jpg")
    (tmp_path / "IMG_0002.NEF").write_bytes(b"raw only")

    pairs = pair_files(tmp_path)
    by_basename = {p.basename: p for p in pairs}

    assert by_basename["IMG_0001"].raw_path is not None
    assert by_basename["IMG_0001"].jpeg_path is not None
    assert by_basename["IMG_0001"].display_path.suffix == ".JPG"  # JPEG preferred for speed

    assert by_basename["IMG_0002"].jpeg_path is None


def test_auto_cache_budget_respects_floor():
    settings = Settings(cache_budget_bytes=None)
    assert settings.effective_cache_bytes() >= MIN_CACHE_BYTES
    assert auto_cache_budget_bytes() >= MIN_CACHE_BYTES


def test_cache_budget_override_is_used_when_set():
    settings = Settings(cache_budget_bytes=999)
    assert settings.effective_cache_bytes() == 999


# ---- a corrected default has to reach someone who already ran the app --

def test_a_settings_file_written_before_a_default_changed_adopts_the_new_one(tmp_path):
    """The trap this closes: the file is written on first run with every
    default in it, so a fixed default never reaches anyone who has ever
    opened the app. Both of these were fixed against a real shoot and both
    would have been silently undone by an existing config."""
    import json

    from photocull.config import Settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "highlight_clip_rule": "any",           # flagged every frame with sky
        "review_queue_blur_threshold": 100.0,   # flagged 34 of 41 frames
        "shadow_clip_value": 9,                 # ...but this one they chose
    }))
    settings = Settings.load(path)
    assert settings.highlight_clip_rule == "all"
    assert settings.review_queue_blur_threshold == 0.0
    assert settings.shadow_clip_value == 9      # their own choice survives


def test_a_deliberate_choice_of_the_old_value_is_not_overwritten(tmp_path):
    """Once the file says which version it was written against, a value
    equal to a superseded default is a decision, not a leftover."""
    import json

    from photocull.config import SETTINGS_VERSION, Settings

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "settings_version": SETTINGS_VERSION,
        "highlight_clip_rule": "any",
    }))
    assert Settings.load(path).highlight_clip_rule == "any"


def test_saved_settings_record_the_version_they_were_written_against(tmp_path):
    from photocull.config import SETTINGS_VERSION, Settings
    import json

    path = tmp_path / "settings.json"
    Settings().save(path)
    assert json.loads(path.read_text())["settings_version"] == SETTINGS_VERSION


# ---- rotation written into the file, not just the sidecar --------------

def test_orientation_composition_adds_quarter_turns():
    from photocull.metadata.orientation import compose_orientation

    assert compose_orientation(1, 1) == 6      # upright + 90 CW
    assert compose_orientation(1, 2) == 3
    assert compose_orientation(1, 3) == 8
    assert compose_orientation(6, 1) == 3      # 90 + 90 = 180
    assert compose_orientation(8, 1) == 1      # 270 + 90 = back to upright
    assert compose_orientation(None, 1) == 6   # a file with no tag reads as 1


def test_composition_keeps_a_mirror_rather_than_dropping_it():
    """The four mirrored orientations are rare, and turning one into its
    unmirrored neighbour would silently flip the picture left for right."""
    from photocull.metadata.orientation import ORIENTATION_PARTS, compose_orientation

    for base in (2, 4, 5, 7):
        for turns in (1, 2, 3):
            assert ORIENTATION_PARTS[compose_orientation(base, turns)][0] is True


def test_four_quarter_turns_return_every_orientation_to_itself():
    from photocull.metadata.orientation import compose_orientation

    for base in range(1, 9):
        assert compose_orientation(base, 4) == base


def test_writing_rotation_tags_the_file_and_clears_the_sidecar(tmp_path):
    """The whole point of committing: a frame photocull knows is sideways
    becomes a frame *every* program knows is sideways."""
    import shutil

    import pytest

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import pair_files
    from photocull.metadata.exif import orientation_value, read_metadata
    from photocull.metadata.orientation import apply_rotations
    from photocull.metadata.xmp import read_sidecar, update_sidecar
    from tests.fixtures import write_jpeg

    image = write_jpeg(tmp_path / "IMG_0001.JPG", orientation=1)
    update_sidecar(image, rotation=1, rating=4)

    pair = pair_files(tmp_path)[0]
    report = apply_rotations([(pair, 1)])

    assert orientation_value(read_metadata(image)) == 6
    assert report.written[0].was == 1 and report.written[0].now == 6

    stored = read_sidecar(image)
    assert stored.rotation == 0          # the file carries it now
    assert stored.original_orientation == 1
    assert stored.rating == 4            # and nothing else was disturbed


def test_the_original_orientation_can_be_put_back_exactly(tmp_path):
    import shutil

    import pytest

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import pair_files
    from photocull.metadata.exif import orientation_value, read_metadata
    from photocull.metadata.orientation import apply_rotations, restore
    from photocull.metadata.xmp import read_sidecar
    from tests.fixtures import write_jpeg

    image = write_jpeg(tmp_path / "IMG_0002.JPG", orientation=8)
    pair = pair_files(tmp_path)[0]
    apply_rotations([(pair, 1)])
    assert orientation_value(read_metadata(image)) == 1

    restore(pair_files(tmp_path))
    assert orientation_value(read_metadata(image)) == 8
    stored = read_sidecar(image)
    assert stored.original_orientation is None
    # The file is back as it was, so the app needs its own note again to
    # keep showing the frame the way the user turned it.
    assert stored.rotation == 1


def test_a_frame_that_was_never_rotated_is_left_alone(tmp_path):
    import shutil

    import pytest

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import pair_files
    from photocull.metadata.exif import orientation_value, read_metadata
    from photocull.metadata.orientation import apply_rotations
    from tests.fixtures import write_jpeg

    image = write_jpeg(tmp_path / "IMG_0003.JPG", orientation=1)
    report = apply_rotations([(pair_files(tmp_path)[0], 0)])

    assert report.written == []
    assert orientation_value(read_metadata(image)) == 1


def test_a_pair_is_written_all_or_nothing(tmp_path):
    """exiftool is not atomic across a batch. Handed a good JPEG and an
    unreadable NEF it writes the JPEG, reports the error and exits
    non-zero — so treating that as "skipped" left the JPEG carrying the new
    tag while its sidecar still claimed the manual turn, and the frame
    rotated twice. A failure anywhere in a pair has to rewind the rest."""
    import shutil

    import pytest

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import pair_files
    from photocull.metadata.exif import orientation_value, read_metadata
    from photocull.metadata.orientation import apply_rotations
    from photocull.metadata.xmp import read_sidecar, update_sidecar
    from tests.fixtures import write_jpeg

    jpeg = write_jpeg(tmp_path / "IMG_0004.JPG", orientation=1)
    raw = tmp_path / "IMG_0004.NEF"
    raw.write_bytes(b"not a valid NEF, so exiftool will refuse it")
    for path in (jpeg, raw):
        update_sidecar(path, rotation=1)

    pair = pair_files(tmp_path)[0]
    assert pair.raw_path is not None and pair.jpeg_path is not None
    report = apply_rotations([(pair, 1)])

    assert report.written == []
    assert report.skipped and "IMG_0004" == report.skipped[0][0]
    # The half that could be written was put back.
    assert orientation_value(read_metadata(jpeg)) == 1
    # And both sidecars still describe the world as it is: the manual turn
    # is still needed, and there is nothing to undo.
    for path in (jpeg, raw):
        stored = read_sidecar(path)
        assert stored.rotation == 1
        assert stored.original_orientation is None


def test_a_committed_rotation_reaches_the_sidecar_of_both_halves(tmp_path):
    """Every user action writes a sidecar next to the RAW *and* the JPEG,
    so the operation that undoes one has to reach both. Clearing only the
    display path's left the other claiming a turn the file had just taken
    on itself."""
    import shutil

    import pytest

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import ImagePair
    from photocull.metadata.orientation import apply_rotations
    from photocull.metadata.xmp import read_sidecar, update_sidecar
    from tests.fixtures import write_jpeg

    # Two real, writable images standing in for the two halves, so the
    # write is confirmed for both and the clear actually runs.
    first = write_jpeg(tmp_path / "IMG_0005.JPG", orientation=1)
    second = write_jpeg(tmp_path / "IMG_0005_b.JPG", orientation=1)
    for path in (first, second):
        update_sidecar(path, rotation=1)

    pair = ImagePair(raw_path=second, jpeg_path=first)

    apply_rotations([(pair, 1)])

    for path in (first, second):
        stored = read_sidecar(path)
        assert stored.rotation == 0, f"{path.name} kept a turn the file now carries"
        assert stored.original_orientation == 1


def test_a_second_commit_keeps_the_orientation_the_camera_gave(tmp_path):
    """The undo value belongs to the camera, not to the previous commit.

    Rotating again after a commit and committing again used to store the
    orientation photocull itself had just written. Ctrl+Shift+U then put
    the frame back to a rotation it had never actually been at, and the
    real original was gone with nothing left pointing at it.
    """
    import shutil

    if shutil.which("exiftool") is None:
        pytest.skip("exiftool not installed")

    from photocull.file_pairing import pair_files
    from photocull.metadata.exif import orientation_value, read_metadata
    from photocull.metadata.orientation import apply_rotations, restore
    from photocull.metadata.xmp import read_sidecar, update_sidecar
    from tests.fixtures import write_jpeg

    image = write_jpeg(tmp_path / "IMG_0007.JPG", orientation=1)
    pair = pair_files(tmp_path)[0]

    update_sidecar(image, rotation=1)
    apply_rotations([(pair, 1)])
    assert orientation_value(read_metadata(image)) == 6
    assert read_sidecar(image).original_orientation == 1

    # A second turn, committed on top of the first.
    update_sidecar(image, rotation=1)
    apply_rotations([(pair, 1)])
    assert orientation_value(read_metadata(image)) == 3      # 90 + 90
    assert read_sidecar(image).original_orientation == 1     # still the camera's

    restore([pair])
    assert orientation_value(read_metadata(image)) == 1
    # Both turns are handed back to the sidecar, so the frame still looks
    # the way the user left it while the file reads as it always did.
    assert read_sidecar(image).rotation == 2


def test_the_panel_describes_the_raw_not_the_jpeg_beside_it(tmp_path):
    """The reported confusion: every frame of a RAW+JPEG shoot reported
    `FileType: JPEG`, under a Source row correctly saying the pixels came
    out of the NEF. Reading the sibling made the panel describe a different
    file from the one on screen."""
    from photocull.file_pairing import pair_files

    (tmp_path / "IMG_0001.NEF").write_bytes(b"raw")
    (tmp_path / "IMG_0001.JPG").write_bytes(b"jpeg")
    (tmp_path / "IMG_0002.JPG").write_bytes(b"jpeg")

    pairs = {p.basename: p for p in pair_files(tmp_path)}
    assert pairs["IMG_0001"].metadata_path.suffix == ".NEF"
    # Still the JPEG for display, which is the fast one to decode.
    assert pairs["IMG_0001"].display_path.suffix == ".JPG"
    # A frame with no RAW has only itself to describe it.
    assert pairs["IMG_0002"].metadata_path.suffix == ".JPG"


# ---- what a folder actually contains ------------------------------------

def test_a_folder_dumped_straight_off_a_card_is_read_sensibly(tmp_path):
    """A card dumped whole is the normal case. Video, notes, sidecars and
    the reject folder this app makes are all skipped rather than being
    errors, and subfolders are not walked into — the rejects live in one."""
    from photocull.file_pairing import pair_files

    for name in ("IMG_0001.NEF", "IMG_0001.JPG", "IMG_0002.ARW",
                 "clip.MOV", "notes.txt", "IMG_0001.NEF.xmp"):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "_rejected").mkdir()
    (tmp_path / "_rejected" / "IMG_9999.NEF").write_bytes(b"")

    assert [p.basename for p in pair_files(tmp_path)] == ["IMG_0001", "IMG_0002"]


def test_a_mac_resource_fork_is_not_a_frame(tmp_path):
    """`._IMG_0001.JPG` is a 4KB AppleDouble sidecar with a JPEG extension,
    and it was appearing in the shoot as a frame of its own."""
    from photocull.file_pairing import pair_files

    (tmp_path / "IMG_0001.JPG").write_bytes(b"")
    (tmp_path / "._IMG_0001.JPG").write_bytes(b"")
    (tmp_path / ".DS_Store").write_bytes(b"")

    assert [p.basename for p in pair_files(tmp_path)] == ["IMG_0001"]


def test_the_raw_list_covers_more_than_the_two_bodies_this_was_built_on(tmp_path):
    """A missing extension makes the files invisible and the folder reads as
    empty, which is indistinguishable from the app being broken. A listed
    extension libraw cannot read costs one frame an error message."""
    from photocull.file_pairing import pair_files

    for name in ("a.NEF", "b.CR3", "c.ARW", "d.RAF", "e.ORF",
                 "f.RW2", "g.PEF", "h.SRW", "i.DNG", "j.X3F", "k.RWL"):
        (tmp_path / name).write_bytes(b"")

    assert len(pair_files(tmp_path)) == 11


def test_an_empty_looking_folder_says_why_it_is_empty(tmp_path):
    """"No RAW or JPEG files here" is the same message whether the folder is
    empty, holds video, or holds the shoot one level down — and those need
    different answers from the person reading it."""
    from photocull.file_pairing import describe_folder

    assert "is empty" in describe_folder(tmp_path)

    (tmp_path / "clip.mov").write_bytes(b"")
    (tmp_path / "card").mkdir()
    message = describe_folder(tmp_path)
    assert ".mov" in message
    assert "subfolder" in message and "open one directly" in message


def test_recent_folders_do_not_duplicate_and_do_not_grow_forever(tmp_path):
    from pathlib import Path

    from photocull.ui.start_screen import MAX_RECENT, remember_folder

    recent = []
    for i in range(MAX_RECENT + 4):
        recent = remember_folder(recent, tmp_path / f"shoot{i}")
    assert len(recent) == MAX_RECENT
    assert recent[0].endswith(f"shoot{MAX_RECENT + 3}")

    again = remember_folder(recent, Path(recent[3]))
    assert again[0] == recent[3]
    assert len(again) == len(set(again)) == MAX_RECENT
