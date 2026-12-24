"""Save / load the working project (media layout, captions, music, settings)
to a JSON file so a slideshow can be set aside and resumed — adding more
images or videos — later."""

from __future__ import annotations

import json
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path

from .theme import TEXT, TEXT_DIM

PROJECT_VERSION = 1
PROJECT_EXT = ".ssproj"


class ProjectMixin:
    """Persists the working state to a JSON project file and restores it.
    Expects the host to provide the media/music lists, the caption map, the
    settings tk.Variables, and the list-refresh/validation helpers."""

    # Settings stored verbatim: each name is both the JSON key and the
    # attribute holding the tk.Variable to read/write.
    _PROJECT_VARS = (
        "photo_dur", "resolution", "fps", "video_encoder", "video_quality",
        "loop_music", "fade_music_out", "fade_music_dur",
        "crossfade_songs", "crossfade_songs_dur",
        "mute_videos", "transition_type", "transition_dur",
        "use_blur_bg", "use_ducking", "sync_to_beat", "fit_to_music",
        "use_title_image", "title_image_path", "title_image_dur",
        "output_path",
    )

    def _save_project(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save Layout",
            defaultextension=PROJECT_EXT,
            filetypes=[("Slideshow project", f"*{PROJECT_EXT}"), ("All files", "*.*")],
        )
        if not path:
            return
        data = {
            "version": PROJECT_VERSION,
            "media_files": list(self.media_files),
            # Only keep captions for files still in the list, and only non-empty.
            "captions": {p: self.captions[p] for p in self.media_files
                         if self.captions.get(p)},
            "music_files": list(self.music_files),
            "settings": {name: getattr(self, name).get() for name in self._PROJECT_VARS},
        }
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except OSError as e:
            messagebox.showerror("Save Layout", f"Could not save the layout:\n{e}")
            return
        self._set_status(f"Layout saved to {Path(path).name}.")

    def _load_project(self) -> None:
        if getattr(self, "_rendering", False):
            return  # a render reads the media/caption state live; don't swap it
        path = filedialog.askopenfilename(
            title="Load Layout",
            filetypes=[("Slideshow project", f"*{PROJECT_EXT}"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            messagebox.showerror("Load Layout", f"Could not open the layout:\n{e}")
            return
        if not isinstance(data, dict) or not isinstance(data.get("media_files"), list):
            messagebox.showerror("Load Layout", "That file is not a valid layout.")
            return

        # Restore settings first; some (e.g. fit-to-music) drive the estimate
        # redraw that _refresh_list triggers below.
        for name, value in (data.get("settings") or {}).items():
            if name in self._PROJECT_VARS:
                try:
                    getattr(self, name).set(value)
                except tk.TclError:
                    pass

        self.media_files = [p for p in data["media_files"] if isinstance(p, str)]
        self.music_files = [p for p in data.get("music_files", []) if isinstance(p, str)]
        self.captions = {k: v for k, v in (data.get("captions") or {}).items()
                         if isinstance(k, str) and isinstance(v, str)}
        self._invalid_files.clear()
        self._media_clipboard = []

        self._sync_loaded_labels()
        self._refresh_list()
        self._refresh_music_list()
        # _refresh_list cleared the listbox selection, so reset the preview and
        # caption box too — otherwise they keep showing the previous project's
        # file. Safe to clear the caption var now: with no row selected, its
        # trace callback (_on_caption_change) is a no-op.
        self._reset_preview_panel()

        n = len(self.media_files)
        missing = sum(1 for p in self.media_files if not Path(p).exists())
        if missing:
            self._set_status(
                f"Loaded {Path(path).name} — {n} file(s), {missing} no longer on disk.")
        else:
            self._set_status(f"Loaded {Path(path).name} — {n} file(s). Validating…")
        # Re-probe the restored media so invalid/missing files are flagged.
        if self.media_files:
            self._validate_files_async(list(self.media_files))

    def _sync_loaded_labels(self) -> None:
        """Refresh the title-image / output-path labels and the duration
        controls to match the settings just restored from a layout file."""
        ti = self.title_image_path.get()
        if ti:
            self._title_file_lbl.config(text=Path(ti).name, fg=TEXT)
        else:
            self._title_file_lbl.config(text="No image selected", fg=TEXT_DIM)

        self._set_output_label(self.output_path.get() or None)

        # The transition-duration readout is only refreshed by its own slider
        # callback, so update it explicitly to match the restored value.
        self._trans_dur_lbl.config(text=f"{self.transition_dur.get():.1f} s")

        self._sync_dur_controls()
        self._sync_fade_controls()
        self._sync_crossfade_controls()
        self._refresh_music_count_label()
