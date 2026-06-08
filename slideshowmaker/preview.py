"""Thumbnail preview + per-slide caption handling."""

import os
import subprocess
import tempfile
import threading
import tkinter as tk
from pathlib import Path

from .constants import VIDEO_EXTS, PREVIEW_W, PREVIEW_H, SUBPROCESS_FLAGS


class PreviewMixin:
    """Generates a thumbnail for the selected media file and tracks its caption.
    Expects the host to provide self._listbox, self.media_files, self._preview_lbl,
    self._preview_name, self._preview_info, self._preview_photo, self._preview_job,
    self._caption_var, and self.captions."""

    def _on_list_select(self, _: tk.Event) -> None:
        sel = self._listbox.curselection()
        if not sel:
            return
        path = self.media_files[sel[0]]

        # Show filename + file size immediately
        p = Path(path)
        try:
            size_mb = os.path.getsize(path) / 1_048_576
            size_str = f"{size_mb:.1f} MB"
        except OSError:
            size_str = "unknown size"

        ext = p.suffix.lower()
        kind = "Video" if ext in VIDEO_EXTS else "Image"
        self._preview_name.config(text=p.name)
        self._preview_info.config(text=f"{kind}  ·  {size_str}")

        # Clear old thumbnail and trigger async load
        self._preview_lbl.config(image="", text="Loading…")
        self._preview_photo = None

        # Cancel any pending delayed call
        if self._preview_job:
            self.after_cancel(self._preview_job)
        # Small delay so rapid scrolling doesn't spam ffmpeg
        self._preview_job = self.after(
            250, lambda p=path: threading.Thread(
                target=self._load_preview, args=(p,), daemon=True
            ).start()
        )
        self._caption_var.set(self.captions.get(path, ""))

    def _load_preview(self, path: str) -> None:
        """Run in background thread: generate thumbnail via ffmpeg, update UI."""
        with tempfile.NamedTemporaryFile(suffix=".ppm", delete=False) as _f:
            tmp = _f.name
        try:
            cmd = [
                "ffmpeg", "-y",
                "-i", path,
                "-vf", (
                    f"scale={PREVIEW_W}:{PREVIEW_H}:"
                    "force_original_aspect_ratio=decrease,"
                    f"pad={PREVIEW_W}:{PREVIEW_H}:(ow-iw)/2:(oh-ih)/2:color=#0d0d1a"
                ),
                "-frames:v", "1",
                "-f", "image2", tmp,
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=20,
                                    creationflags=SUBPROCESS_FLAGS)

            if result.returncode == 0 and os.path.exists(tmp):
                # Must create PhotoImage on main thread; schedule it
                # (_apply_preview deletes tmp when done).
                self.after(0, lambda t=tmp, p=path: self._apply_preview(t, p))
            else:
                self.after(0, lambda: self._preview_lbl.config(
                    image="", text="No preview\navailable"))
                if os.path.exists(tmp):
                    os.remove(tmp)
        except Exception:
            self.after(0, lambda: self._preview_lbl.config(
                image="", text="No preview\navailable"))
            if os.path.exists(tmp):
                os.remove(tmp)

    def _apply_preview(self, tmp_path: str, source_path: str) -> None:
        """Called on main thread: load PPM into a PhotoImage and display it."""
        try:
            photo = tk.PhotoImage(file=tmp_path)
            self._preview_photo = photo          # keep reference!
            self._preview_lbl.config(image=photo, text="")

            # Enrich info with pixel dimensions from the PhotoImage
            w, h = photo.width(), photo.height()
            p = Path(source_path)
            ext = p.suffix.lower()
            try:
                size_mb = os.path.getsize(source_path) / 1_048_576
                size_str = f"{size_mb:.1f} MB"
            except OSError:
                size_str = ""
            kind = "Video" if ext in VIDEO_EXTS else "Image"
            self._preview_info.config(text=f"{kind}  ·  {w}×{h}  ·  {size_str}")
        except Exception:
            self._preview_lbl.config(image="", text="No preview\navailable")
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _on_caption_change(self, *_) -> None:
        sel = self._listbox.curselection()
        if not sel:
            return
        path = self.media_files[sel[0]]
        self.captions[path] = self._caption_var.get()
