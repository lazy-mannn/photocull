"""The headless scan.

Everything here runs on generated frames in `tmp_path`, as everywhere else
in this suite: no test reads a photograph off the machine it runs on.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from photocull.config import Settings
from photocull.file_pairing import ImagePair
from photocull.main import build_parser, check_scan_arguments
from photocull.metadata.xmp import read_sidecar
from photocull.scan import (
    ScannedFrame, default_jobs, json_row, reasons_for, run_scan, table_row,
)
from photocull.scoring.composite import ImageScore
from tests.fixtures import write_jpeg


def a_shoot(tmp_path, count=3):
    for index in range(count):
        write_jpeg(tmp_path / f"IMG_{index:04d}.JPG", width=160, height=100)
    return tmp_path


# ---- the promise that makes this headless ------------------------------

@pytest.mark.parametrize("module", ["photocull.measure", "photocull.scan",
                                    "photocull.main"])
def test_scanning_never_imports_qt(module):
    """A scan on a box with no display libraries must not fail on an import
    it never needed. Checked in a subprocess because the rest of this suite
    has PySide6 loaded long before we get here."""
    probe = (
        f"import sys, {module}; "
        "loaded = [m for m in sys.modules if m.startswith('PySide6')]; "
        "print(loaded)"
    )
    result = subprocess.run([sys.executable, "-c", probe],
                            capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]", f"{module} pulled in {result.stdout}"


# ---- arguments ---------------------------------------------------------

def test_scan_flags_are_refused_without_scan(capsys):
    """Quietly ignoring --json on a run that opens a window leaves someone
    waiting for output that is never coming."""
    parser = build_parser()
    with pytest.raises(SystemExit) as exit_code:
        check_scan_arguments(parser, parser.parse_args(["/tmp", "--json"]))
    assert exit_code.value.code == 2
    assert "--json only means something with --scan" in capsys.readouterr().err


def test_scan_needs_a_folder(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit):
        check_scan_arguments(parser, parser.parse_args(["--scan"]))
    assert "needs a FOLDER" in capsys.readouterr().err


def test_jobs_must_be_positive(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit):
        check_scan_arguments(parser, parser.parse_args(["/tmp", "-s", "-j", "0"]))
    assert "--jobs must be at least 1" in capsys.readouterr().err


def test_default_jobs_is_at_least_one():
    assert default_jobs() >= 1


# ---- output ------------------------------------------------------------

def test_a_scan_prints_a_row_per_frame(tmp_path, capsys):
    folder = a_shoot(tmp_path, count=3)
    assert run_scan(folder, Settings(), jobs=2, quiet=True) == 0

    printed = capsys.readouterr().out.splitlines()
    assert printed[0].startswith("FRAME")
    assert len(printed) == 4                      # header plus three frames
    for index in range(3):
        assert f"IMG_{index:04d}" in printed[index + 1]


def test_json_output_is_one_object_per_line(tmp_path, capsys):
    folder = a_shoot(tmp_path, count=2)
    run_scan(folder, Settings(), jobs=1, as_json=True, quiet=True)

    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == 2
    for row in rows:
        assert row["jpeg"].endswith(".JPG")
        assert row["raw"] is None
        assert isinstance(row["composite"], float)
        assert row["flagged"] is False
        assert row["reasons"] == []


def test_an_empty_folder_is_a_failure(tmp_path, capsys):
    """Exit 1 rather than printing an empty table and claiming success —
    a caller that pointed at the wrong path needs to be told."""
    assert run_scan(tmp_path, Settings(), jobs=1, quiet=True) == 1
    assert "no photographs" in capsys.readouterr().err


def test_progress_and_summary_go_to_stderr(tmp_path, capsys):
    """stdout is the results and nothing else, or the output does not pipe."""
    run_scan(a_shoot(tmp_path, count=2), Settings(), jobs=1)
    printed = capsys.readouterr()
    assert "measuring" in printed.err
    assert "2 frame(s), 2 measured" in printed.err
    assert "measuring" not in printed.out


def test_quiet_says_nothing_on_stderr(tmp_path, capsys):
    run_scan(a_shoot(tmp_path, count=2), Settings(), jobs=1, quiet=True)
    printed = capsys.readouterr()
    assert printed.err == ""
    assert printed.out != ""


# ---- verdicts ----------------------------------------------------------

BROKEN = ImagePair(raw_path=None, jpeg_path=Path("/nowhere/IMG_0001.JPG"))


def _score(**changes) -> ImageScore:
    values = dict(file_id="IMG_0001", blur=500.0, highlight_clip_frac=0.0,
                  shadow_clip_frac=0.0)
    values.update(changes)
    return ImageScore(**values)


def test_verdicts_come_from_the_same_rules_as_the_review_queue(tmp_path):
    """The scan must not invent its own thresholds. A frame the window
    would flag and the scan would not is two programs disagreeing about
    one folder."""
    settings = Settings(review_queue_highlight_threshold=0.02)
    frame = ScannedFrame(pair=BROKEN, score=_score(highlight_clip_frac=0.5))
    reasons = reasons_for(frame, settings, blur_threshold=0.0)
    assert [reason.code for reason in reasons] == ["blown"]
    assert "50.0%" in reasons[0].detail


def test_a_frame_that_could_not_be_read_still_gets_a_row():
    """One unreadable file in a folder of eight hundred must not stop the
    other seven hundred and ninety-nine being reported."""
    frame = ScannedFrame(pair=BROKEN, score=None, error="broken JPEG")
    assert "broken JPEG" in table_row(frame, [], name_width=10)


def test_an_unreadable_frame_says_so_in_json():
    frame = ScannedFrame(pair=BROKEN, score=None, error="broken JPEG")
    row = json.loads(json_row(frame, []))
    assert row["error"] == "broken JPEG"
    assert "composite" not in row


# ---- writing back ------------------------------------------------------

def test_write_scores_puts_the_composite_in_the_sidecar(tmp_path):
    folder = a_shoot(tmp_path, count=2)
    run_scan(folder, Settings(), jobs=1, write_scores=True, quiet=True)

    for index in range(2):
        sidecar = read_sidecar(folder / f"IMG_{index:04d}.JPG")
        assert sidecar.score is not None
        assert sidecar.pick == "unflagged"      # scores alone flag nothing


def test_reject_below_flags_only_what_is_under_the_line(tmp_path, capsys):
    folder = a_shoot(tmp_path, count=2)
    run_scan(folder, Settings(), jobs=1, as_json=True, quiet=True)
    composite = json.loads(capsys.readouterr().out.splitlines()[0])["composite"]

    # Everything scores the same here, so one run either side of that score
    # pins the comparison rather than assuming which way it points.
    run_scan(folder, Settings(), jobs=1, reject_below=composite - 1, quiet=True)
    assert read_sidecar(folder / "IMG_0000.JPG").pick == "unflagged"

    run_scan(folder, Settings(), jobs=1, reject_below=composite + 1, quiet=True)
    assert read_sidecar(folder / "IMG_0000.JPG").pick == "reject"


def test_nothing_is_written_unless_asked(tmp_path):
    """A scan is a read. Sidecars appear only for --write-scores or
    --reject-below."""
    folder = a_shoot(tmp_path, count=2)
    run_scan(folder, Settings(), jobs=1, quiet=True)
    assert list(folder.glob("*.xmp")) == []
