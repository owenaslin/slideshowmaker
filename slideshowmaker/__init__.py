"""Video Slideshow Maker — a tkinter + ffmpeg GUI for building MP4 slideshows."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .app import SlideshowMaker

__version__ = "1.0.0"
__all__ = ["SlideshowMaker"]


def __getattr__(name: str):
    # Import the GUI only when it's asked for, so the non-GUI modules (timing
    # math, ffmpeg helpers) can be imported on a Python without tkinter.
    if name == "SlideshowMaker":
        from .app import SlideshowMaker
        return SlideshowMaker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
