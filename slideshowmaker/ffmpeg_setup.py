"""First-run ffmpeg presence check and optional auto-download (Windows)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from tkinter import messagebox

from .constants import SUBPROCESS_FLAGS


class FfmpegSetupMixin:
    """Checks for ffmpeg on startup. If it's missing, offers to download a static
    build on Windows, or explains how to install it elsewhere. Expects the host
    to provide self._set_status."""

    def _check_ffmpeg(self) -> None:
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True,
                           timeout=10, creationflags=SUBPROCESS_FLAGS)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            if sys.platform != "win32":
                # The download below is a Windows build, so don't offer it here.
                how = ("Install it with Homebrew:\n\n    brew install ffmpeg"
                       if sys.platform == "darwin" else
                       "Install it with your package manager, for example:\n\n"
                       "    sudo apt install ffmpeg")
                messagebox.showwarning(
                    "ffmpeg Not Found",
                    "ffmpeg was not found in your system PATH.\n\n"
                    "ffmpeg is required to process videos and generate slideshows.\n\n"
                    f"{how}\n\nThen restart the app.")
                self._set_status("Ready — Note: ffmpeg is missing.")
            elif messagebox.askyesno(
                "ffmpeg Not Found",
                "ffmpeg was not found in your system PATH.\n\n"
                "ffmpeg is required to process videos and generate slideshows.\n\n"
                "Would you like to automatically download and install a static build of ffmpeg for Windows?"
            ):
                self._download_ffmpeg_async()
            else:
                self._set_status("Ready — Note: ffmpeg is missing.")

    def _download_ffmpeg_async(self) -> None:
        import hashlib
        import urllib.request
        import zipfile
        import shutil

        self._set_status("Downloading ffmpeg... please wait...")

        local_dir = os.path.join(os.path.expanduser("~"), ".slideshow_maker_bin")
        os.makedirs(local_dir, exist_ok=True)

        url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        zip_path = os.path.join(local_dir, "ffmpeg.zip")

        def _run():
            try:
                # The binaries get put on PATH and executed, so verify the
                # download before trusting it. HTTPS (cert-checked by urllib)
                # guards transport; the published SHA-256 companion guards
                # integrity; a smoke-test confirms the result actually runs.
                expected_sha = None
                try:
                    with urllib.request.urlopen(url + ".sha256", timeout=30) as r:
                        expected_sha = r.read().decode("utf-8", "replace").split()[0].strip().lower()
                except Exception:
                    expected_sha = None  # fall back to structural validation only

                self.after(0, lambda: self._set_status("Downloading ffmpeg static binaries (~90MB)..."))
                sha = hashlib.sha256()
                with urllib.request.urlopen(url, timeout=60) as resp, open(zip_path, "wb") as out:
                    while True:
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        out.write(chunk)
                        sha.update(chunk)

                if expected_sha and sha.hexdigest().lower() != expected_sha:
                    raise RuntimeError(
                        "Checksum mismatch — the download may be corrupt or "
                        "tampered with. Installation aborted."
                    )
                if not zipfile.is_zipfile(zip_path):
                    raise RuntimeError("Downloaded file is not a valid zip archive.")

                self.after(0, lambda: self._set_status("Extracting ffmpeg..."))
                extracted = 0
                with zipfile.ZipFile(zip_path, "r") as zip_ref:
                    if zip_ref.testzip() is not None:
                        raise RuntimeError("Downloaded archive is corrupt.")
                    for member in zip_ref.namelist():
                        filename = os.path.basename(member)
                        if filename in ("ffmpeg.exe", "ffprobe.exe"):
                            with zip_ref.open(member) as source, \
                                    open(os.path.join(local_dir, filename), "wb") as target:
                                shutil.copyfileobj(source, target)
                            extracted += 1
                if extracted < 2:
                    raise RuntimeError("Archive did not contain ffmpeg.exe and ffprobe.exe.")

                # Confirm the extracted binary runs before adding it to PATH.
                ffmpeg_exe = os.path.join(local_dir, "ffmpeg.exe")
                test = subprocess.run([ffmpeg_exe, "-version"], capture_output=True,
                                      timeout=15, creationflags=SUBPROCESS_FLAGS)
                if test.returncode != 0:
                    raise RuntimeError("The downloaded ffmpeg failed to run.")

                os.environ["PATH"] = local_dir + os.pathsep + os.environ.get("PATH", "")

                if os.path.exists(zip_path):
                    os.remove(zip_path)

                note = "verified" if expected_sha else "downloaded"
                self.after(0, lambda: self._set_status(
                    f"ffmpeg installed successfully ({note})! Ready to render."))
                self.after(0, lambda: messagebox.showinfo(
                    "ffmpeg Installed",
                    "ffmpeg and ffprobe have been successfully installed and configured!"))
            except Exception as e:
                try:
                    if os.path.exists(zip_path):
                        os.remove(zip_path)
                except OSError:
                    pass
                self.after(0, lambda: self._set_status("ffmpeg installation failed."))
                self.after(0, lambda err=e: messagebox.showerror(
                    "Installation Failed", f"Failed to download/extract ffmpeg:\n\n{err}"))

        threading.Thread(target=_run, daemon=True).start()
