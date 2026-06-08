"""Static configuration: supported file types, resolutions, and tunables."""

import subprocess as _subprocess
import sys as _sys

# Windows: the app is a windowed (no-console) build, so every ffmpeg/ffprobe
# child process flashes a console window. Pass this as `creationflags=` to every
# subprocess call to suppress that. Zero (a no-op flag) on non-Windows platforms.
SUBPROCESS_FLAGS = _subprocess.CREATE_NO_WINDOW if _sys.platform == "win32" else 0

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".webp", ".tiff", ".tif", ".heic", ".heif",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".avi", ".mkv", ".wmv",
    ".m4v", ".flv", ".webm", ".ts", ".mts",
}
AUDIO_EXTS = {
    ".mp3", ".wav", ".aac", ".m4a", ".ogg", ".flac", ".wma",
}

RESOLUTIONS = [
    "1920x1080 (1080p landscape)",
    "1280x720  (720p landscape)",
    "3840x2160 (4K landscape)",
    "1080x1920 (1080p portrait / Reels)",
    "1080x1080 (Square)",
]
RES_VALUES = {
    "1920x1080 (1080p landscape)": "1920:1080",
    "1280x720  (720p landscape)":  "1280:720",
    "3840x2160 (4K landscape)":    "3840:2160",
    "1080x1920 (1080p portrait / Reels)": "1080:1920",
    "1080x1080 (Square)":          "1080:1080",
}

PREVIEW_W = 192
PREVIEW_H = 144

# Max inputs in a single crossfade (xfade/acrossfade) graph. A deeper chain
# buffers too many decoded frames at once and ffmpeg aborts with -12 "Cannot
# allocate memory", so larger slideshows are reduced via repeated bounded
# passes instead of one giant graph. This is the base value for 1080p; it is
# scaled down at higher resolutions (see _do_render) where each frame is bigger.
TRANSITION_CHUNK = 8
