"""First-run ffmpeg presence check and optional auto-download (Windows)."""

import os
import subprocess
import threading
from tkinter import messagebox

from .constants import SUBPROCESS_FLAGS


class FfmpegSetupMixin:
    """Checks for ffmpeg on startup and offers to download a static build if
    it's missing. Expects the host to provide self._set_status."""

    def _check_ffmpeg(self) -> None:
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True,
                           timeout=10, creationflags=SUBPROCESS_FLAGS)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            if messagebox.askyesno(
                "ffmpeg Not Found",
                "ffmpeg was not found in your system PATH.\n\n"
                "ffmpeg is required to process videos and generate slideshows.\n\n"
                "Would you like to automatically download and install a static build of ffmpeg for Windows?"
            ):
                self._download_ffmpeg_async()
            else:
                self._set_status("Ready — Note: ffmpeg is missing.")

    def _download_ffmpeg_async(self) -> None:
        import urllib.request
        import zipfile
        import shutil

        self._set_status("Downloading ffmpeg... please wait...")
        self.update()

        local_dir = os.path.join(os.path.expanduser("~"), ".slideshow_maker_bin")
        os.makedirs(local_dir, exist_ok=True)

        url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        zip_path = os.path.join(local_dir, "ffmpeg.zip")

        def _run():
            try:
                self.after(0, lambda: self._set_status("Downloading ffmpeg static binaries (~90MB)..."))
                urllib.request.urlretrieve(url, zip_path)

                self.after(0, lambda: self._set_status("Extracting ffmpeg..."))
                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    for member in zip_ref.namelist():
                        filename = os.path.basename(member)
                        if filename in ["ffmpeg.exe", "ffprobe.exe"]:
                            source = zip_ref.open(member)
                            target = open(os.path.join(local_dir, filename), "wb")
                            with source, target:
                                shutil.copyfileobj(source, target)

                os.environ["PATH"] = local_dir + os.pathsep + os.environ.get("PATH", "")

                if os.path.exists(zip_path):
                    os.remove(zip_path)

                self.after(0, lambda: self._set_status("ffmpeg installed successfully! Ready to render."))
                self.after(0, lambda: messagebox.showinfo("ffmpeg Installed", "ffmpeg and ffprobe have been successfully installed and configured!"))
            except Exception as e:
                self.after(0, lambda: self._set_status("ffmpeg installation failed."))
                self.after(0, lambda: messagebox.showerror("Installation Failed", f"Failed to download/extract ffmpeg:\n\n{str(e)}"))

        threading.Thread(target=_run, daemon=True).start()
