"""Media file list management: add/remove/reorder/validate."""

import os
import subprocess
import threading
import concurrent.futures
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
        """Probe each newly added file in a background thread pool; mark invalid
        ones. Each probe spawns an ffmpeg process (~50-150 ms), so adding many
        files serially is slow — fan them out across a small pool. Stops promptly
        if _validation_stop is set (e.g. when render begins)."""
        self._validation_stop.clear()

        def _run():
            total = len(paths)
            done = [0]
            lock = threading.Lock()
            workers = min(8, (os.cpu_count() or 4) * 2)

            def probe(path: str) -> None:
                if self._validation_stop.is_set() or path not in self.media_files:
                    return  # cancelled, or removed before we got to it
                if not self._probe_file(path):
                    self._invalid_files.add(path)   # set.add is atomic under the GIL
                    self.after(0, self._refresh_list)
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
        self._listbox.selection_clear(0, "end")
        self._refresh_list()

    def _clear_all(self) -> None:
        if self.media_files and messagebox.askyesno("Clear All", "Remove all media files?"):
            self.media_files.clear()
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
        self._media_clipboard = [self.media_files[i] for i in sel]
        for i in reversed(sel):
            del self.media_files[i]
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
        sel = list(self._listbox.curselection())
        if not sel or sel[0] == 0:
            return
        for i in sel:
            self.media_files[i - 1], self.media_files[i] = (
                self.media_files[i], self.media_files[i - 1])
        self._refresh_list()
        self._listbox.selection_clear(0, "end")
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
        self._listbox.selection_clear(0, "end")
        for i in sel:
            self._listbox.selection_set(i + 1)
        self._listbox.see(sel[-1] + 1)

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
