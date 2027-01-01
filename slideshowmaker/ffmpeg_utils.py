"""ffmpeg/ffprobe discovery and lightweight media probing helpers."""

from __future__ import annotations

import os
import re
import sys
import glob as _glob
import subprocess
import threading

from .constants import HEIC_EXTS, HEIC_GRID, SUBPROCESS_FLAGS


def find_and_patch_ffmpeg_path() -> None:
    """Make ffmpeg/ffprobe reachable on PATH.

    A frozen build may ship ffmpeg.exe/ffprobe.exe alongside it; that bundled
    copy is preferred so the app works with no system install. Otherwise we use
    whatever is already on PATH, then fall back to common install locations.
    """
    # Prefer binaries bundled with a frozen build (PyInstaller onedir/onefile).
    if getattr(sys, "frozen", False):
        bundle_dirs = []
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundle_dirs.append(meipass)
        bundle_dirs.append(os.path.dirname(sys.executable))
        for d in bundle_dirs:
            if os.path.exists(os.path.join(d, "ffmpeg.exe")):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                return

    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True,
                       timeout=5, creationflags=SUBPROCESS_FLAGS)
        return
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pass

    winget_base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    for match in _glob.glob(os.path.join(winget_base, "**", "bin", "ffmpeg.exe"), recursive=True):
        os.environ["PATH"] = os.path.dirname(match) + os.pathsep + os.environ.get("PATH", "")
        return

    for d in [
        os.path.join(os.path.expanduser("~"), ".slideshow_maker_bin"),
        os.path.join(os.environ.get("PROGRAMFILES", ""), "ffmpeg", "bin"),
        r"C:\ProgramData\chocolatey\bin",
        os.path.join(os.environ.get("USERPROFILE", ""), "scoop", "shims"),
    ]:
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "ffmpeg.exe")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            return


def ffprobe_duration(path: str) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=15,
            creationflags=SUBPROCESS_FLAGS,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def ffprobe_accurate_audio_duration(path: str) -> float:
    """The true decoded length of a file's first audio stream, in seconds.

    `format=duration` is only a container estimate: for VBR MP3s (and some other
    formats) without an accurate Xing/Info header it is computed from the
    bitrate and can be off by many seconds, which throws fit-to-music alignment
    off by the same amount. Fully decoding the audio to null and reading the
    final timestamp is exact and works on every ffmpeg build. Slower (it reads
    the whole file), so this is reserved for music and memoized."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-i", path, "-map", "a:0", "-vn", "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120, creationflags=SUBPROCESS_FLAGS,
        )
        # ffmpeg streams progress to stderr; the largest time= is the final
        # decoded position, i.e. the real audio length.
        best = 0.0
        for m in re.finditer(r"time=\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr):
            h, mn, s = m.groups()
            t = int(h) * 3600 + int(mn) * 60 + float(s)
            best = max(best, t)
        return best
    except Exception:
        return 0.0


def ffprobe_has_audio(path: str) -> bool:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15,
            creationflags=SUBPROCESS_FLAGS,
        )
        return "audio" in r.stdout
    except Exception:
        return False


def make_thumbnail(path: str, w: int, h: int, out: str) -> bool:
    """Write the first frame of a photo or video to `out`, filling w x h.
    Returns whether it worked."""
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    attempts = [["-vf", vf]]
    if os.path.splitext(path)[1].lower() in HEIC_EXTS:
        # A tiled photo can't be read with -vf; one that isn't tiled has no grid.
        attempts.insert(0, ["-filter_complex", f"[{HEIC_GRID}]{vf}[v]", "-map", "[v]"])
    for args in attempts:
        try:
            r = subprocess.run(
                ["ffmpeg", "-y", "-i", path, *args, "-frames:v", "1", "-f", "image2", out],
                capture_output=True, timeout=20, creationflags=SUBPROCESS_FLAGS,
            )
            if r.returncode == 0 and os.path.getsize(out) > 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    return False


# ---------------------------------------------------------------------------
# Cached probing — ffprobe spawns a subprocess (~50-150ms on Windows). The same
# file is probed several times per render and on every live estimate update, so
# memoize by (path, mtime); a changed mtime invalidates a stale entry.
# ---------------------------------------------------------------------------
_probe_lock = threading.Lock()
_duration_cache: dict[str, float] = {}
_has_audio_cache: dict[str, bool] = {}
_audio_dur_cache: dict[str, float] = {}
_video_color_cache: dict[str, tuple[str, str, str]] = {}


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def cached_duration(path: str) -> float:
    key = f"{path}:{_mtime(path)}"
    with _probe_lock:
        if key in _duration_cache:
            return _duration_cache[key]
    val = ffprobe_duration(path)
    with _probe_lock:
        _duration_cache[key] = val
    return val


def ffprobe_video_color(path: str) -> tuple[str, str, str]:
    """(matrix, transfer, range) a video declares, such as ("bt2020nc",
    "arib-std-b67", "tv") for iPhone HDR; "unknown" for what it doesn't say."""
    found: dict[str, str] = {}
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-select_streams", "v:0",
             "-show_entries", "stream=color_space,color_transfer,color_range",
             "-of", "default=noprint_wrappers=1", path],
            capture_output=True, text=True, timeout=15,
            creationflags=SUBPROCESS_FLAGS,
        )
        found = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    except Exception:
        pass
    return tuple(found.get(k, "unknown") for k in ("color_space", "color_transfer", "color_range"))


def cached_video_color(path: str) -> tuple[str, str, str]:
    key = f"{path}:{_mtime(path)}"
    with _probe_lock:
        if key in _video_color_cache:
            return _video_color_cache[key]
    val = ffprobe_video_color(path)
    with _probe_lock:
        _video_color_cache[key] = val
    return val


def cached_has_audio(path: str) -> bool:
    key = f"{path}:{_mtime(path)}"
    with _probe_lock:
        if key in _has_audio_cache:
            return _has_audio_cache[key]
    val = ffprobe_has_audio(path)
    with _probe_lock:
        _has_audio_cache[key] = val
    return val


def cached_audio_duration(path: str) -> float:
    """Accurate (sample-counted) audio length, memoized. Blocks while decoding
    the file on the first call for a given (path, mtime); falls back to the fast
    container estimate if sample counting fails."""
    key = f"{path}:{_mtime(path)}"
    with _probe_lock:
        if key in _audio_dur_cache:
            return _audio_dur_cache[key]
    val = ffprobe_accurate_audio_duration(path)
    if val <= 0:
        val = ffprobe_duration(path)
    with _probe_lock:
        _audio_dur_cache[key] = val
    return val


def peek_audio_duration(path: str) -> float | None:
    """The accurate audio length if already cached, else None (never blocks).
    Lets the live estimate stay responsive while warming happens in the
    background."""
    key = f"{path}:{_mtime(path)}"
    with _probe_lock:
        return _audio_dur_cache.get(key)


# ---------------------------------------------------------------------------
# Video-encoder detection. `ffmpeg -encoders` lists what the *build* supports,
# not what the *hardware* can actually do, so each hardware candidate is
# smoke-tested with a tiny encode before we trust it. The result is cached per
# `preferred` mode so we pay the probe cost once per session.
# ---------------------------------------------------------------------------

# The three user-facing quality tiers (see encoder_video_args). "Balanced" is
# the default: noticeably better looking and smaller than the old "ultrafast"
# baseline, for a modest speed cost.
QUALITY_TIERS = ("Fast", "Balanced", "High quality")

# Per-encoder argument templates. {preset} and {q} are substituted per quality
# tier from the maps below. "sessions" hints how many of these can run in
# parallel usefully (GPU encoders have few NVENC/QSV sessions; software x264
# scales with the worker pool).
#
# Each encoder has its OWN preset names and quality scale — x264 CRF vs QSV
# global_quality vs NVENC cq vs AMF qp aren't equivalent — so the per-tier maps
# are tuned per encoder rather than sharing one number. All are roughly
# "lower = better"; exact output size/quality still varies by GPU.
_ENCODER_SPECS: dict[str, dict] = {
    "libx264": {
        "template": ["-c:v", "libx264", "-preset", "{preset}", "-crf", "{q}"],
        "presets":  {"Fast": "ultrafast", "Balanced": "veryfast", "High quality": "medium"},
        "q":        {"Fast": 23, "Balanced": 21, "High quality": 18},
        "sessions": 99,
    },
    "h264_qsv": {
        "template": ["-c:v", "h264_qsv", "-preset", "{preset}", "-global_quality", "{q}"],
        "presets":  {"Fast": "veryfast", "Balanced": "faster", "High quality": "medium"},
        "q":        {"Fast": 25, "Balanced": 23, "High quality": 20},
        "sessions": 6,
    },
    "h264_nvenc": {
        "template": ["-c:v", "h264_nvenc", "-preset", "{preset}", "-cq", "{q}"],
        "presets":  {"Fast": "p1", "Balanced": "p4", "High quality": "p6"},
        "q":        {"Fast": 25, "Balanced": 23, "High quality": 20},
        "sessions": 3,
    },
    "h264_amf": {
        "template": ["-c:v", "h264_amf", "-quality", "{preset}", "-qp_i", "{q}", "-qp_p", "{q}"],
        "presets":  {"Fast": "speed", "Balanced": "balanced", "High quality": "quality"},
        "q":        {"Fast": 25, "Balanced": 23, "High quality": 20},
        "sessions": 3,
    },
}

# Hardware candidates tried in order for "auto"/"hardware".
_HW_CANDIDATES = ["h264_qsv", "h264_nvenc", "h264_amf"]

_encoder_cache: dict[str, str] = {}   # preferred -> chosen encoder name
_encoder_cache_lock = threading.Lock()


def _encoder_works(name: str) -> bool:
    """Smoke-test an encoder with a tiny throwaway encode."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "lavfi",
             "-i", "color=c=black:s=128x72:d=0.2",
             "-c:v", name, "-f", "null", "-"],
            capture_output=True, timeout=20,
            creationflags=SUBPROCESS_FLAGS,
        )
        return r.returncode == 0
    except Exception:
        return False


def _choose_encoder(preferred: str) -> str:
    if preferred == "software":
        return "libx264"
    for cand in _HW_CANDIDATES:
        if _encoder_works(cand):
            return cand
    return "libx264"


def detect_video_encoder(preferred: str = "auto") -> str:
    """Return the encoder name to use for the given mode
    ("auto" | "hardware" | "software"). Cached per mode for the session."""
    pref = (preferred or "auto").lower()
    if pref not in ("auto", "hardware", "software"):
        pref = "auto"
    with _encoder_cache_lock:
        if pref in _encoder_cache:
            return _encoder_cache[pref]
    chosen = _choose_encoder(pref)
    with _encoder_cache_lock:
        _encoder_cache[pref] = chosen
    return chosen


def encoder_video_args(encoder: str, quality: str = "Balanced") -> list[str]:
    """Codec + preset + quality args for `encoder` at the given quality tier
    ("Fast" | "Balanced" | "High quality"). Unknown tiers fall back to
    "Balanced"."""
    spec = _ENCODER_SPECS.get(encoder, _ENCODER_SPECS["libx264"])
    if quality not in spec["presets"]:
        quality = "Balanced"
    preset = spec["presets"][quality]
    q = spec["q"][quality]
    return [a.replace("{preset}", preset).replace("{q}", str(q)) for a in spec["template"]]


def encoder_sessions(encoder: str) -> int:
    """How many parallel encode sessions of `encoder` are useful."""
    return _ENCODER_SPECS.get(encoder, _ENCODER_SPECS["libx264"])["sessions"]
