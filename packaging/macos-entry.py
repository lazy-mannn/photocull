"""Entry point for the macOS bundle.

PyInstaller wants a script rather than a console-script entry point, and a
bundle launched from Finder gets no arguments — which is exactly the case
photocull's start screen exists for.
"""
from photocull.main import main

if __name__ == "__main__":
    main()
