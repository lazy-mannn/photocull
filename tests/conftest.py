"""Qt needs a platform plugin even for widgets that are never shown; the
offscreen one keeps the suite runnable over SSH and in CI.

Must be set before PySide6 is imported, hence conftest rather than a fixture.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
