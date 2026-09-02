"""Tests for the one operation that touches original files.

The invariant being pinned: rejects move, never vanish, and a name
collision at the destination is refused rather than resolved.
"""
from pathlib import Path

from photocull.file_pairing import ImagePair, pair_files
from photocull.metadata.xmp import read_sidecar, update_sidecar
from photocull.reject import (
    files_for, move_rejected, plan_rejects, restore_rejected,
)
from tests.fixtures import write_jpeg


def _shoot(tmp_path: Path, count: int = 3) -> list[ImagePair]:
    for i in range(count):
        write_jpeg(tmp_path / f"IMG_{i:04d}.JPG")
        (tmp_path / f"IMG_{i:04d}.NEF").write_bytes(b"raw")
    return pair_files(tmp_path)


def test_plan_only_lists_frames_flagged_reject(tmp_path):
    pairs = _shoot(tmp_path)
    update_sidecar(pairs[1].display_path, pick="reject")
    update_sidecar(pairs[2].display_path, rating=5)

    moves = plan_rejects(pairs)
    assert [m.basename for m in moves] == ["IMG_0001"]


def test_a_rejected_pair_takes_both_halves_and_its_sidecars(tmp_path):
    pairs = _shoot(tmp_path, 1)
    for path in (pairs[0].raw_path, pairs[0].jpeg_path):
        update_sidecar(path, pick="reject")

    names = {p.name for p in files_for(pairs[0])}
    assert names == {"IMG_0000.NEF", "IMG_0000.JPG",
                     "IMG_0000.NEF.xmp", "IMG_0000.JPG.xmp"}

    report = move_rejected(plan_rejects(pairs), tmp_path)
    assert report.frame_count == 1
    assert {p.name for p in report.moved} == names
    assert not (tmp_path / "IMG_0000.NEF").exists()
    assert (tmp_path / "_rejected" / "IMG_0000.NEF").exists()
    assert (tmp_path / "_rejected" / "IMG_0000.NEF.xmp").exists()


def test_nothing_is_deleted_only_moved(tmp_path):
    pairs = _shoot(tmp_path, 2)
    original = (tmp_path / "IMG_0000.JPG").read_bytes()
    update_sidecar(pairs[0].display_path, pick="reject")

    move_rejected(plan_rejects(pairs), tmp_path)
    assert (tmp_path / "_rejected" / "IMG_0000.JPG").read_bytes() == original


def test_a_name_collision_is_skipped_not_overwritten(tmp_path):
    """Two shoots merged into one folder can genuinely both contain
    IMG_0001.NEF. Losing one of them is not an acceptable outcome."""
    pairs = _shoot(tmp_path, 1)
    update_sidecar(pairs[0].display_path, pick="reject")
    (tmp_path / "_rejected").mkdir()
    (tmp_path / "_rejected" / "IMG_0000.NEF").write_bytes(b"a different photo")

    report = move_rejected(plan_rejects(pairs), tmp_path)
    assert (tmp_path / "_rejected" / "IMG_0000.NEF").read_bytes() == b"a different photo"
    assert (tmp_path / "IMG_0000.NEF").exists()          # left where it was
    assert any("already exists" in why for _path, why in report.skipped)


def test_the_reject_folder_is_not_picked_up_as_frames(tmp_path):
    pairs = _shoot(tmp_path, 2)
    update_sidecar(pairs[0].display_path, pick="reject")
    move_rejected(plan_rejects(pairs), tmp_path)

    remaining = pair_files(tmp_path)
    assert [p.basename for p in remaining] == ["IMG_0001"]


def test_restore_puts_everything_back(tmp_path):
    pairs = _shoot(tmp_path, 2)
    update_sidecar(pairs[0].display_path, rating=1)
    update_sidecar(pairs[0].display_path, pick="reject")
    move_rejected(plan_rejects(pairs), tmp_path)

    report = restore_rejected(tmp_path)
    assert len(report.moved) == 3        # NEF, JPG, and the one sidecar
    assert not (tmp_path / "_rejected").exists()
    assert {p.basename for p in pair_files(tmp_path)} == {"IMG_0000", "IMG_0001"}
    # The rating survived the round trip, so restoring is genuinely an undo.
    assert read_sidecar(tmp_path / "IMG_0000.JPG").rating == 1


def test_moving_nothing_creates_nothing(tmp_path):
    _shoot(tmp_path, 2)
    report = move_rejected([], tmp_path)
    assert not (tmp_path / "_rejected").exists()
    assert report.summary() == "nothing rejected"
