"""ffmpeg/ffprobe discovery and lightweight media probing helpers."""

import os
import re
import sys
import glob as _glob
import subprocess
import threading

from .constants import SUBPROCESS_FLAGS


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


# ---------------------------------------------------------------------------
# Cached probing — ffprobe spawns a subprocess (~50-150ms on Windows). The same
# file is probed several times per render and on every live estimate update, so
# memoize by (path, mtime); a changed mtime invalidates a stale entry.
# ---------------------------------------------------------------------------
_probe_lock = threading.Lock()
_duration_cache: dict[str, float] = {}
_has_audio_cache: dict[str, bool] = {}
_audio_dur_cache: dict[str, float] = {}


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

# Per-encoder argument templates. {q} is substituted with the quality value
# (mapped from the libx264 CRF the call site would have used). "sessions" hints
# how many of these can run in parallel usefully (GPU encoders have few NVENC/
# QSV sessions; software x264 scales with the worker pool).
#
# NOTE: the same numeric {q} is reused across encoders even though their quality
# scales aren't equivalent (x264 CRF vs QSV global_quality vs NVENC cq vs AMF
# qp). They're all roughly "lower = better" in a similar 0-51 range, so a shared
# value is a reasonable approximation, but output quality/size will vary by GPU.
_ENCODER_SPECS: dict[str, dict] = {
    "libx264":    {"args": ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "{q}"], "sessions": 99},
    "h264_qsv":   {"args": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "{q}"], "sessions": 3},
    "h264_nvenc": {"args": ["-c:v", "h264_nvenc", "-preset", "p1", "-cq", "{q}"], "sessions": 3},
    "h264_amf":   {"args": ["-c:v", "h264_amf", "-quality", "speed", "-qp_i", "{q}", "-qp_p", "{q}"], "sessions": 3},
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


def encoder_video_args(encoder: str, q: int) -> list[str]:
    """Codec + quality args for `encoder`, with quality value `q`
    (the libx264 CRF the call site would otherwise have passed)."""
    spec = _ENCODER_SPECS.get(encoder, _ENCODER_SPECS["libx264"])
    return [a.replace("{q}", str(q)) for a in spec["args"]]


def encoder_sessions(encoder: str) -> int:
    """How many parallel encode sessions of `encoder` are useful."""
    return _ENCODER_SPECS.get(encoder, _ENCODER_SPECS["libx264"])["sessions"]
