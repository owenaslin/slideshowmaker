"""Media file list management: add/remove/reorder/validate."""

import os
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox
from pathlib import Path

from .constants import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, SUBPROCESS_FLAGS


class MediaMixin:
    """Adds, validates, and reorders the media file list. Expects the host to
    provide self.media_files, self._listbox, self._count_lbl, self._invalid_files,
    self._validation_stop, self._set_status, and self._update_estimate."""

    def _add_files(self) -> None:
        all_ext = " ".join(f"*{e}" for e in sorted(IMAGE_EXTS | VIDEO_EXTS))
        paths = filedialog.askopenfilenames(
            title="Select Photos and Videos",
            filetypes=[
                ("Media files", all_ext),
                ("Images", " ".join(f"*{e}" for e in sorted(IMAGE_EXTS))),
                ("Videos", " ".join(f"*{e}" for e in sorted(VIDEO_EXTS))),
                ("All files", "*.*"),
            ],
        )
        newly_added = [p for p in paths if self._add_media_path(p)]
        if newly_added:
            self._refresh_list()
            self._set_status(f"Added {len(newly_added)} file(s). Validating…")
            self._validate_files_async(newly_added)

    def _add_folder(self) -> None:
        folder = filedialog.askdirectory(title="Select Folder Containing Media")
        if not folder:
            return
        newly_added = []
        for f in sorted(Path(folder).iterdir()):
            if f.is_file() and f.suffix.lower() in IMAGE_EXTS | VIDEO_EXTS:
                if self._add_media_path(str(f)):
                    newly_added.append(str(f))
        if newly_added:
            self._refresh_list()
            self._set_status(f"Added {len(newly_added)} file(s) from folder. Validating…")
            self._validate_files_async(newly_added)
        else:
            self._set_status("No supported media files found in that folder.")

    def _add_media_path(self, path: str) -> bool:
        p = Path(path)
        if p.name.startswith("._"):
            return False  # silently skip Apple Double metadata files
        ext = p.suffix.lower()
        if ext in AUDIO_EXTS:
            return False  # silently skip audio files
        if path not in self.media_files:
            self.media_files.append(path)
            return True
        return False

    def _probe_file(self, path: str) -> bool:
        """Returns True if the file can be opened and its first frame decoded by ffmpeg."""
        try:
            result = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", path, "-vframes", "1", "-f", "null", "-"],
                capture_output=True, timeout=5, creationflags=SUBPROCESS_FLAGS,
            )
            return result.returncode == 0
        except Exception:
            return False

    def _validate_files_async(self, paths: list[str]) -> None:
        """Probe each newly added file in a background thread; mark invalid ones.
        Stops immediately if _validation_stop is set (e.g. when render begins)."""
        self._validation_stop.clear()

        def _run():
            total = len(paths)
            for idx, path in enumerate(paths, start=1):
                if self._validation_stop.is_set():
                    return  # render started (or closing); leave status as-is
                if path not in self.media_files:
                    continue  # was removed before we got to it
                if not self._probe_file(path):
                    self._invalid_files.add(path)
                    self.after(0, self._refresh_list)
                self.after(0, lambda c=idx, t=total: self._set_status(
                    f"Validating media… {c}/{t}"))
            if not self._validation_stop.is_set():
                n   = len(self.media_files)
                inv = sum(1 for p in self.media_files if p in self._invalid_files)
                if inv:
                    msg = f"Ready — {n} file(s) added, {inv} invalid (will be skipped)."
                else:
                    msg = f"Ready — {n} file(s) added and validated."
                self.after(0, lambda m=msg: self._set_status(m))
        threading.Thread(target=_run, daemon=True).start()

    def _remove_selected(self) -> None:
        for i in reversed(self._listbox.curselection()):
            del self.media_files[i]
        self._refresh_list()

    def _clear_all(self) -> None:
        if self.media_files and messagebox.askyesno("Clear All", "Remove all media files?"):
            self.media_files.clear()
            self._refresh_list()

    def _move_up(self) -> None:
        sel = list(self._listbox.curselection())
        if not sel or sel[0] == 0:
            return
        for i in sel:
            self.media_files[i - 1], self.media_files[i] = (
                self.media_files[i], self.media_files[i - 1])
        self._refresh_list()
        for i in sel:
            self._listbox.selection_set(i - 1)
        self._listbox.see(sel[0] - 1)

    def _move_down(self) -> None:
        sel = list(self._listbox.curselection())
        if not sel or sel[-1] >= len(self.media_files) - 1:
            return
        for i in reversed(sel):
            self.media_files[i], self.media_files[i + 1] = (
                self.media_files[i + 1], self.media_files[i])
        self._refresh_list()
        for i in sel:
            self._listbox.selection_set(i + 1)
        self._listbox.see(sel[-1] + 1)

    # ---- Drag-and-drop reordering --------------------------------------
    # A press on a row that's part of a multi-selection keeps the whole
    # selection so it can be dragged as a group; otherwise the default click
    # (single-select / Ctrl-toggle / Shift-range) runs as usual. We only treat
    # the gesture as a drag once the pointer moves past a small threshold, so a
    # plain click still selects normally.

    def _drag_start(self, event: tk.Event) -> str | None:
        idx = self._listbox.nearest(event.y)
        self._drag_idx = idx if 0 <= idx < len(self.media_files) else None
        self._drag_start_y = event.y
        self._dragging = False
        self._drag_pending_click = None
        if self._drag_idx is None:
            return None

        ctrl  = bool(event.state & 0x0004)
        shift = bool(event.state & 0x0001)
        sel = self._listbox.curselection()
        if not ctrl and not shift and self._drag_idx in sel and len(sel) > 1:
            # Keep the group selected; defer the collapse-to-one click until
            # release in case this turns into a drag instead.
            self._drag_pending_click = self._drag_idx
            return "break"
        return None

    def _drag_motion(self, event: tk.Event) -> str | None:
        if self._drag_idx is None:
            return None  # press landed outside the rows; let default handle it
        # Suppress the Listbox's default B1-Motion rubber-band selection — it
        # would otherwise clobber the block selection we maintain while dragging.
        if not self._dragging:
            if abs(event.y - self._drag_start_y) < 4:
                return "break"  # ignore jitter so a click isn't mistaken for a drag
            self._dragging = True
            self._drag_pending_click = None
        self._autoscroll_list(event.y)
        target = self._listbox.nearest(event.y)
        if 0 <= target < len(self.media_files):
            self._move_selection_to(target)
        return "break"

    def _drag_end(self, _: tk.Event) -> None:
        # Press-release with no drag on a multi-selected row: collapse the
        # selection to just that row (the click we deferred in _drag_start).
        if not self._dragging and self._drag_pending_click is not None:
            self._listbox.selection_clear(0, "end")
            self._listbox.selection_set(self._drag_pending_click)
            self._listbox.activate(self._drag_pending_click)
            self._on_list_select(None)
        self._drag_idx = None
        self._dragging = False
        self._drag_pending_click = None

    def _autoscroll_list(self, y: int) -> None:
        """Scroll the list while dragging near its top or bottom edge."""
        height = self._listbox.winfo_height()
        if y < 18:
            self._listbox.yview_scroll(-1, "units")
        elif y > height - 18:
            self._listbox.yview_scroll(1, "units")

    def _move_selection_to(self, target: int) -> None:
        """Move every selected file so the block lands at `target`, keeping the
        moved files selected. Non-contiguous selections coalesce into one block,
        like dragging several items in a file manager."""
        sel = sorted(self._listbox.curselection())
        if not sel:
            return
        sel_set = set(sel)
        moving = [self.media_files[i] for i in sel]
        rest   = [f for i, f in enumerate(self.media_files) if i not in sel_set]
        insert_at = sum(1 for i in range(target) if i not in sel_set)
        insert_at = max(0, min(insert_at, len(rest)))
        new_files = rest[:insert_at] + moving + rest[insert_at:]
        if new_files == self.media_files:
            return
        self.media_files = new_files
        self._refresh_list()
        self._listbox.selection_clear(0, "end")
        for j in range(len(moving)):
            self._listbox.selection_set(insert_at + j)
        self._listbox.activate(insert_at)
        self._drag_idx = target

    def _refresh_list(self) -> None:
        # Preserve the scroll position so reordering/validating doesn't snap the
        # view back to the top.
        try:
            top = self._listbox.yview()[0]
        except (tk.TclError, IndexError):
            top = None
        self._listbox.delete(0, "end")
        for i, path in enumerate(self.media_files):
            p = Path(path)
            if path in self._invalid_files:
                self._listbox.insert("end", f"  [!]  {p.name}")
                self._listbox.itemconfig(i, fg="#ff8844")
            else:
                icon = "[V]" if p.suffix.lower() in VIDEO_EXTS else "[I]"
                self._listbox.insert("end", f"  {icon}  {p.name}")
        n = len(self.media_files)
        inv = sum(1 for p in self.media_files if p in self._invalid_files)
        lbl = f"({n} file{'s' if n != 1 else ''}"
        if inv:
            lbl += f", {inv} invalid"
        lbl += ")"
        self._count_lbl.config(text=lbl)
        if top is not None:
            self._listbox.yview_moveto(top)
        self._update_estimate()
