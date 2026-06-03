"""Entry point: enable HiDPI awareness, ensure ffmpeg is reachable, run the app.

Run with `python -m slideshowmaker` or via the root `slideshow_maker.py` shim.
"""

import ctypes

from .ffmpeg_utils import find_and_patch_ffmpeg_path
from .app import SlideshowMaker


def _enable_dpi_awareness() -> None:
    """Tell Windows this process is DPI-aware so the UI isn't bitmap-stretched
    (blurry) on a scaled HiDPI display. Must run before any Tk window exists.
    No-op / harmless on non-Windows platforms."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor v2
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()     # legacy fallback
        except (AttributeError, OSError):
            pass


def main() -> None:
    _enable_dpi_awareness()
    find_and_patch_ffmpeg_path()
    app = SlideshowMaker()
    app.mainloop()


if __name__ == "__main__":
    main()
