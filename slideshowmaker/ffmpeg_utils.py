"""ffmpeg/ffprobe discovery and lightweight media probing helpers."""

import os
import glob as _glob
import subprocess


def find_and_patch_ffmpeg_path() -> None:
    """Add ffmpeg to PATH if installed via winget but not yet on PATH."""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, timeout=5)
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
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def ffprobe_has_audio(path: str) -> bool:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15,
        )
        return "audio" in r.stdout
    except Exception:
        return False
