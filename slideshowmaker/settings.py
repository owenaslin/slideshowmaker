"""Settings-panel callbacks: duration controls, estimate, output/title pickers."""

import tkinter as tk
from tkinter import filedialog
from pathlib import Path

from .constants import IMAGE_EXTS
from .theme import TEXT, GREEN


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

    def _on_title_dur_entry(self, *_) -> None:
        try:
            val = max(0.5, min(float(self.title_image_dur.get()), 120.0))
            self.title_image_dur.set(val)
            self._update_estimate()
        except (ValueError, tk.TclError):
            pass

    def _on_fit_to_music_toggle(self) -> None:
        # Fitting and beat-sync both drive the photo duration, so they're
        # mutually exclusive — turning one on turns the other off.
        if self.fit_to_music.get():
            self.sync_to_beat.set(False)
        self._sync_dur_controls()
        self._update_estimate()

    def _on_sync_to_beat_toggle(self) -> None:
        if self.sync_to_beat.get():
            self.fit_to_music.set(False)
        self._sync_dur_controls()
        self._update_estimate()

    def _sync_dur_controls(self) -> None:
        """Disable the manual photo-duration slider/entry while the duration is
        being driven automatically by 'fit to music'."""
        fit = self.fit_to_music.get()
        for w in (getattr(self, "_dur_scale", None), getattr(self, "_dur_entry", None)):
            if w is None:
                continue
            try:
                w.configure(state="disabled" if fit else "normal")
            except tk.TclError:
                pass

    def _update_estimate(self) -> None:
        # Use the same per-clip duration model as the renderer so the estimate
        # reflects the actual output length (including crossfade padding and any
        # fit-to-music adjustment).
        title_image = (
            self.title_image_path.get()
            if self.use_title_image.get() and self.title_image_path.get()
            else None
        )
        try:
            title_dur = max(0.5, self.title_image_dur.get())
        except (tk.TclError, ValueError):
            return  # value mid-edit (empty / non-numeric); skip until valid
        eff = self._effective_photo_dur(self.media_files, title_image, title_dur)
        durs, t_dur = self._clip_durations(
            self.media_files, title_image, title_dur, photo_dur=eff)
        num_trans = max(0, len(durs) - 1) if t_dur > 0 else 0
        total = max(0.0, sum(durs) - num_trans * t_dur)
        self._est_lbl.config(text=f"{int(total//60)}:{int(total%60):02d}")

        # Reflect the duration actually in effect (fitted value when fitting).
        fitting = self.fit_to_music.get() and bool(self.music_files)
        shown = eff if fitting else max(0.5, self.photo_dur.get())
        self._dur_val_lbl.config(text=f"{shown:.1f} s")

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
            self._update_estimate()

    def _browse_output(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save Slideshow As…",
            defaultextension=".mp4",
            filetypes=[("MP4 Video", "*.mp4"), ("All files", "*.*")],
        )
        if path:
            self.output_path.set(path)
            self._out_lbl.config(text=Path(path).name, fg=GREEN)
