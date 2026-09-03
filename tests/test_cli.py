"""The command line, and the interrupt that took nine months to notice.

Nothing here opens a shoot. These are the parts of the program a shell
talks to: what it prints, what it exits with, and whether Ctrl+C works.
"""
import os
import signal
import subprocess
import sys

import pytest

pytest.importorskip("PySide6")

from photocull import __version__
from photocull.main import build_parser, resolve_folder


# ---- arguments ---------------------------------------------------------

def test_help_and_version_exit_zero(capsys):
    """Both are a successful run, not an error. A `--help` that exits
    non-zero breaks any script that checks."""
    for flag in ("--help", "--version"):
        with pytest.raises(SystemExit) as exit_code:
            build_parser().parse_args([flag])
        assert exit_code.value.code == 0, flag


def test_version_prints_the_package_version(capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--version"])
    assert capsys.readouterr().out.strip() == f"photocull {__version__}"


def test_an_unknown_option_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as exit_code:
        build_parser().parse_args(["--develop-my-film"])
    assert exit_code.value.code == 2
    assert "--develop-my-film" in capsys.readouterr().err


def test_the_two_window_flags_are_mutually_exclusive(capsys):
    with pytest.raises(SystemExit) as exit_code:
        build_parser().parse_args(["--fullscreen", "--windowed"])
    assert exit_code.value.code == 2


def test_the_window_flags_override_nothing_unless_given():
    """`None` rather than a default, so "not asked for" stays
    distinguishable from "asked for windowed" — the saved setting has to
    survive a run that says nothing about it."""
    assert build_parser().parse_args([]).fullscreen is None
    assert build_parser().parse_args(["--fullscreen"]).fullscreen is True
    assert build_parser().parse_args(["--windowed"]).fullscreen is False


# ---- the folder argument -----------------------------------------------

def test_a_folder_resolves(tmp_path):
    assert resolve_folder(build_parser(), str(tmp_path)) == tmp_path.resolve()


def test_a_missing_folder_fails_on_stderr_with_code_two(tmp_path, capsys):
    """It used to print to stdout and exit 1, so a caller could not tell it
    apart from a real failure and `photocull ... | head` ate the message."""
    with pytest.raises(SystemExit) as exit_code:
        resolve_folder(build_parser(), str(tmp_path / "not-here"))
    assert exit_code.value.code == 2
    printed = capsys.readouterr()
    assert "no such folder" in printed.err
    assert printed.out == ""


def test_a_file_is_not_a_folder(tmp_path, capsys):
    photograph = tmp_path / "IMG_0001.JPG"
    photograph.write_bytes(b"not really")
    with pytest.raises(SystemExit) as exit_code:
        resolve_folder(build_parser(), str(photograph))
    assert exit_code.value.code == 2
    assert "not a folder" in capsys.readouterr().err


# ---- Ctrl+C ------------------------------------------------------------

# Sent from another process on purpose. Raising the signal inside the
# process would prove nothing: Python would run the handler on the very
# next bytecode, which is the one case that always worked. The bug was a
# signal arriving while Qt sat idle in C++ with no bytecodes to run, and
# only a real signal from outside reproduces it.
IDLE_APP = """
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from photocull.main import install_signal_handlers

app = QApplication(sys.argv[:1])
window = QWidget()
window.show()
handlers = install_signal_handlers(app)

def announce():
    sys.stdout.write("ready\\n")
    sys.stdout.flush()

QTimer.singleShot(0, announce)
# Never hang the suite. An ignored signal must report itself as a distinct
# exit code rather than as a test that sits there.
QTimer.singleShot(20000, lambda: app.exit(17))
sys.exit(app.exec())
"""


@pytest.mark.parametrize("number, expected", [
    (signal.SIGINT, 130),       # 128 + the signal, which is what a shell reports
    (signal.SIGTERM, 143),
])
def test_a_signal_quits_an_idle_window(tmp_path, number, expected):
    script = tmp_path / "idle_app.py"
    script.write_text(IDLE_APP)

    process = subprocess.Popen(
        [sys.executable, str(script)],
        stdout=subprocess.PIPE, text=True,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    try:
        assert process.stdout.readline().strip() == "ready", "the app never started"
        process.send_signal(number)
        assert process.wait(timeout=40) == expected
    finally:
        if process.poll() is None:
            process.kill()
        process.stdout.close()
