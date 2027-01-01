"""Media file list management: add/remove/reorder/validate."""

from __future__ import annotations

import os
import subprocess
import threading
import concurrent.futures
from tkinter import filedialog, messagebox
from pathlib import Path

from .constants import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, SUBPROCESS_FLAGS
from .helpers import ext_pattern, shift_items


class MediaMixin:
    """Adds, validates, and reorders the media file list. Expects the host to
    provide self.media_files, self._listbox, self._count_lbl, self._invalid_files,
    self._validation_stop, self._set_status, and self._update_estimate."""

    def _add_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Select Photos and Videos",
            filetypes=[
                ("Media files", ext_pattern(IMAGE_EXTS | VIDEO_EXTS)),
                ("Images", ext_pattern(IMAGE_EXTS)),
                ("Videos", ext_pattern(VIDEO_EXTS)),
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
                # Generous: several large photos decode at once, maybe from
                # a slow or cloud-synced folder, and a timeout means "invalid".
                capture_output=True, timeout=20, creationflags=SUBPROCESS_FLAGS,
            )
            return result.returncode == 0
        except Exception:
            return False

    def _validate_files_async(self, paths: list[str]) -> None:
        """Probe each newly added file in a background thread pool; mark invalid
        ones and clear the mark from any that now open. Each probe spawns an
        ffmpeg process (~50-150 ms), so adding many files serially is slow — fan
        them out across a small pool. Stops promptly if _validation_stop is set
        (e.g. when render begins)."""
        self._validation_stop.clear()

        def _run():
            total = len(paths)
            done = [0]
            lock = threading.Lock()
            workers = min(8, (os.cpu_count() or 4) * 2)

            def probe(path: str) -> None:
                if self._validation_stop.is_set() or path not in self.media_files:
                    return  # cancelled, or removed before we got to it
                ok = self._probe_file(path)
                self.after(0, lambda: self._set_file_valid(path, ok))
                with lock:
                    done[0] += 1
                    c = done[0]
                self.after(0, lambda c=c, t=total: self._set_status(
                    f"Validating media… {c}/{t}"))

            ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
            try:
                futs = [ex.submit(probe, p) for p in paths]
                for fut in concurrent.futures.as_completed(futs):
                    if self._validation_stop.is_set():
                        break
                    fut.result()
            finally:
                ex.shutdown(wait=True, cancel_futures=True)
            # Queued behind every probe's _set_file_valid, so it counts them all.
            self.after(0, self._show_validation_summary)
        threading.Thread(target=_run, daemon=True).start()

    def _show_validation_summary(self) -> None:
        if self._validation_stop.is_set():
            return
        n   = len(self.media_files)
        inv = sum(1 for p in self.media_files if p in self._invalid_files)
        if inv:
            self._set_status(f"Ready — {n} file(s) added, {inv} invalid (will be skipped).")
        else:
            self._set_status(f"Ready — {n} file(s) added and validated.")

    def _set_file_valid(self, path: str, ok: bool) -> None:
        """Record a probe result, redrawing only if it changed the file's mark.
        Runs on the main thread, so it can't race with the file being removed.
        A file that was cut still counts, since Paste doesn't check it again."""
        if path not in self.media_files and path not in self._media_clipboard:
            return
        if ok == (path not in self._invalid_files):
            return
        if ok:
            self._invalid_files.discard(path)
        else:
            self._invalid_files.add(path)
        self._refresh_list()

    def _forget_files(self, paths: list[str]) -> None:
        """Drop the caption and invalid mark of files that have left the project.
        Files still in the list, or cut and awaiting Paste, keep theirs."""
        for p in set(paths).difference(self.media_files, self._media_clipboard):
            self._invalid_files.discard(p)
            self.captions.pop(p, None)

    def _remove_selected(self) -> None:
        sel = self._listbox.curselection()
        removed = [self.media_files[i] for i in sel]
        for i in reversed(sel):
            del self.media_files[i]
        self._forget_files(removed)
        self._listbox.selection_clear(0, "end")
        self._refresh_list()

    def _clear_all(self) -> None:
        if self.media_files and messagebox.askyesno("Clear All", "Remove all media files?"):
            removed = list(self.media_files)
            self.media_files.clear()
            self._forget_files(removed)
            self._refresh_list()

    # ---- Cut / paste ----------------------------------------------------
    # Cut lifts the selected rows out of the list and parks them on an internal
    # clipboard; Paste drops them back in front of the current selection (or at
    # the end when nothing is selected). Captions ride along with the files, so
    # cutting and pasting keeps each photo's text. Bound to Ctrl+X / Ctrl+V.

    def _cut_selected(self) -> None:
        if getattr(self, "_rendering", False):
            return  # don't edit the list out from under a running render
        sel = sorted(self._listbox.curselection())
        if not sel:
            return
        dropped = self._media_clipboard      # an earlier cut that was never pasted
        self._media_clipboard = [self.media_files[i] for i in sel]
        for i in reversed(sel):
            del self.media_files[i]
        self._forget_files(dropped)
        self._listbox.selection_clear(0, "end")
        self._refresh_list()
        n = len(self._media_clipboard)
        self._set_status(
            f"Cut {n} file{'s' if n != 1 else ''} — select a spot and Paste to move "
            f"{'them' if n != 1 else 'it'}.")

    def _paste_clipboard(self) -> None:
        if getattr(self, "_rendering", False):
            return  # don't edit the list out from under a running render
        if not self._media_clipboard:
            return
        # Skip any that already came back into the list (e.g. via a load).
        incoming = [p for p in self._media_clipboard if p not in self.media_files]
        self._media_clipboard = []
        if not incoming:
            return
        sel = self._listbox.curselection()
        insert_at = sel[0] if sel else len(self.media_files)
        insert_at = max(0, min(insert_at, len(self.media_files)))
        self.media_files[insert_at:insert_at] = incoming
        self._refresh_list()
        self._listbox.selection_clear(0, "end")
        for j in range(len(incoming)):
            self._listbox.selection_set(insert_at + j)
        self._listbox.see(insert_at)
        self._set_status(f"Pasted {len(incoming)} file(s).")

    def _move_up(self) -> None:
        self._shift_selected(-1)

    def _move_down(self) -> None:
        self._shift_selected(1)

    def _shift_selected(self, step: int) -> None:
        moved = shift_items(self.media_files, self._listbox.curselection(), step)
        if not moved:
            return
        self._refresh_list()
        self._listbox.selection_clear(0, "end")
        for i in moved:
            self._listbox.selection_set(i)
        self._listbox.see(moved[0] if step < 0 else moved[-1])

    # Drag-and-drop reordering lives in MediaView (it owns the grid/list widgets
    # and their selection); it calls back into _refresh_list after a move.

    def _refresh_list(self) -> None:
        """Rebuild the media browser and the count label, then refresh the
        estimate. The MediaView preserves scroll position across the rebuild."""
        self._media_view.refresh()
        n = len(self.media_files)
        inv = sum(1 for p in self.media_files if p in self._invalid_files)
        if inv:
            lbl = f"{n} files · {inv} invalid"
        else:
            lbl = f"{n} file{'s' if n != 1 else ''}"
        self._count_lbl.config(text=lbl)
        self._update_estimate()
