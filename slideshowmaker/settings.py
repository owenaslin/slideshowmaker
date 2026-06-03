"""Settings-panel callbacks: duration controls, estimate, output/title pickers."""

import tkinter as tk
from tkinter import filedialog
from pathlib import Path

from .constants import IMAGE_EXTS
from .theme import TEXT, GREEN
from .ffmpeg_utils import ffprobe_duration


class SettingsMixin:
    """Handles the timing controls, the live duration estimate, and the
    title-image / output-path file pickers."""

    def _on_dur_change(self, *_) -> None:
        self._dur_val_lbl.config(text=f"{self.photo_dur.get():.1f} s")
        self._update_estimate()

    def _on_dur_entry(self, *_) -> None:
        try:
            val = max(0.5, min(float(self.photo_dur.get()), 120.0))
            self.photo_dur.set(val)
            self._dur_val_lbl.config(text=f"{val:.1f} s")
            self._update_estimate()
        except (ValueError, tk.TclError):
            pass

    def _on_trans_dur_change(self, *_) -> None:
        self._trans_dur_lbl.config(text=f"{self.transition_dur.get():.1f} s")
        self._update_estimate()

    def _update_estimate(self) -> None:
        dur = max(0.5, self.photo_dur.get())
        total = sum(
            dur if Path(p).suffix.lower() in IMAGE_EXTS
            else (ffprobe_duration(p) or dur)
            for p in self.media_files
        )
        if self.use_title_image.get() and self.title_image_path.get():
            total += max(0.5, self.title_image_dur.get())

        if self.transition_type.get() != "None (Cut)":
            num_clips = len(self.media_files) + (1 if self.use_title_image.get() and self.title_image_path.get() else 0)
            num_trans = max(0, num_clips - 1)
            t_dur = self.transition_dur.get()
            durs = [dur if Path(p).suffix.lower() in IMAGE_EXTS else (ffprobe_duration(p) or dur) for p in self.media_files]
            if self.use_title_image.get() and self.title_image_path.get():
                durs.insert(0, max(0.5, self.title_image_dur.get()))
            if durs:
                min_dur = min(durs)
                t_dur = min(t_dur, min_dur / 2.0)
            total -= num_trans * t_dur

        total = max(0.0, total)
        self._est_lbl.config(text=f"{int(total//60)}:{int(total%60):02d}")

    def _browse_title_image(self) -> None:
        img_ext = " ".join(f"*{e}" for e in sorted(IMAGE_EXTS))
        path = filedialog.askopenfilename(
            title="Select Title Image",
            filetypes=[("Images", img_ext), ("All files", "*.*")],
        )
        if path:
            self.title_image_path.set(path)
            self._title_file_lbl.config(text=Path(path).name, fg=TEXT)
            self.use_title_image.set(True)

    def _browse_output(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save Slideshow As…",
            defaultextension=".mp4",
            filetypes=[("MP4 Video", "*.mp4"), ("All files", "*.*")],
        )
        if path:
            self.output_path.set(path)
            self._out_lbl.config(text=Path(path).name, fg=GREEN)
