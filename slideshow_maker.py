#!/usr/bin/env python3
"""
Video Slideshow Maker — launcher shim.

The application lives in the ``slideshowmaker`` package. This thin entry point is
kept so ``python slideshow_maker.py`` (and the PyInstaller spec, which builds
from this file) keep working. Equivalent ways to run:

    python slideshow_maker.py
    python -m slideshowmaker

Requirements:
  - Python 3.9+  (standard library only)
  - ffmpeg installed and available in PATH
    Windows: winget install ffmpeg
    macOS:   brew install ffmpeg
    Linux:   sudo apt install ffmpeg
"""

from slideshowmaker.__main__ import main

if __name__ == "__main__":
    main()
