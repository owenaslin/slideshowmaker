"""Static configuration: supported file types, resolutions, and tunables."""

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

# Above this many clips, crossfade transitions are built with a two-level
# chunked xfade instead of one giant filter graph (which hangs at scale).
TRANSITION_CHUNK = 30
