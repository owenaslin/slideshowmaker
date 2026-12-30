"""Media browser: a grid-of-thumbnails / detail-list view with selection,
drag-reorder, and asynchronously generated ffmpeg thumbnails.

It replaces the old tk.Listbox but keeps a Listbox-compatible selection API
(`curselection`, `selection_set`, `selection_clear`, `see`, `yview`) so the
media / preview mixins drive it almost unchanged. Indices are positions in
`host.media_files`; an active filter only changes what's *shown*.
"""

from __future__ import annotations

import os
import queue
import subprocess
import tempfile
import threading
import tkinter as tk
from tkinter import ttk
from pathlib import Path

from . import theme
from .theme import (
    DARK_BG, CARD_BG, ACCENT, ACCENT_SOFT, ACCENT_SOFT_BORDER,
    TEXT_BODY, TEXT_FAINT, BORDER, BADGE_VIDEO,
)
from .constants import VIDEO_EXTS, SUBPROCESS_FLAGS

_GAP = 12          # gap between grid cards (logical px)
_CARD_W = 150      # grid card width (logical px)
_THUMB_BG = "#22242e"   # placeholder behind a not-yet-loaded thumbnail


class _ThumbWorker:
    """Bounded pool that renders one-frame ffmpeg thumbnails off the UI thread.
    Results (a temp PPM path) are handed back to the main thread to become a
    PhotoImage; concurrency is capped so a big folder doesn't fork 200 ffmpegs."""

    def __init__(self, host, workers=3):
        self._host = host
        self._q: queue.Queue = queue.Queue()
        self._seen: set = set()
        self._lock = threading.Lock()
        for _ in range(workers):
            threading.Thread(target=self._loop, daemon=True).start()

    def request(self, path, w, h, callback):
        key = (path, w, h)
        with self._lock:
            if key in self._seen:
                return
            self._seen.add(key)
        self._q.put((path, w, h, callback))

    def _loop(self):
        while True:
            path, w, h, callback = self._q.get()
            tmp = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".ppm", delete=False) as f:
                    tmp = f.name
                cmd = [
                    "ffmpeg", "-y", "-i", path,
                    "-vf", (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                            f"crop={w}:{h}"),
                    "-frames:v", "1", "-f", "image2", tmp,
                ]
                r = subprocess.run(cmd, capture_output=True, timeout=20,
                                   creationflags=SUBPROCESS_FLAGS)
                ok = r.returncode == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 0
            except Exception:
                ok = False
            if ok:
                self._host.after(0, lambda t=tmp, cb=callback: cb(t))
            else:
                # Let a later rebuild retry (e.g. ffmpeg wasn't ready yet).
                with self._lock:
                    self._seen.discard((path, w, h))
                if tmp and os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass


class MediaView(tk.Frame):
    """Cells are keyed by file *path* (a stable identity), not list index, so a
    reorder just repositions the existing widgets — keeping their thumbnails —
    instead of destroying and rebuilding the whole view. Only a change to the
    *set* of shown files (add/remove/filter/view-switch) triggers a full rebuild.
    The public selection API stays index-based for the media/preview mixins."""

    def __init__(self, parent, host):
        super().__init__(parent, bg=DARK_BG)
        self.host = host
        self._scale = getattr(host, "_scale", 1.0)
        self._view = "list"
        self._built_view = None               # view the current cells were built for
        self._filter = ""
        self._sel: set[str] = set()            # selected paths
        self._anchor_path: str | None = None   # shift-range anchor (a path)
        self._cells: dict[str, dict] = {}      # path -> widgets
        self._container = None                  # frame holding the cells
        self._thumbs: dict[tuple, tk.PhotoImage] = {}
        self._worker = _ThumbWorker(host)
        self._cols = 1

        # drag state
        self._press_path: str | None = None
        self._press_y = 0
        self._dragging = False
        self._pending_collapse: str | None = None

        self._canvas = tk.Canvas(self, bg=DARK_BG, highlightthickness=0, bd=0)
        self._sb = ttk.Scrollbar(
            self, orient="vertical", command=self._canvas.yview,
            style="Dark.Vertical.TScrollbar")
        self._canvas.configure(yscrollcommand=self._sb.set)
        self._sb.pack(side="right", fill="y")
        self._canvas.pack(side="left", fill="both", expand=True)

        self._inner = tk.Frame(self._canvas, bg=DARK_BG)
        self._win = self._canvas.create_window((0, 0), window=self._inner, anchor="nw")

        self._inner.bind("<Configure>",
                         lambda *_: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", self._on_canvas_resize)
        for w in (self._canvas, self._inner):
            w.bind("<MouseWheel>", self._on_wheel)

    # ---- geometry -------------------------------------------------------
    def _px(self, v):
        return int(round(v * self._scale))

    def _on_canvas_resize(self, e):
        self._canvas.itemconfig(self._win, width=e.width)
        cols = max(1, (e.width - self._px(36)) // self._px(_CARD_W + _GAP))
        if cols != self._cols and self._view == "grid":
            self._cols = cols
            self.refresh()
        else:
            self._cols = cols

    def _on_wheel(self, e):
        self._canvas.yview_scroll(-1 * (e.delta // 120), "units")

    # ---- index <-> path helpers ----------------------------------------
    def _path(self, i):
        files = self.host.media_files
        return files[i] if 0 <= i < len(files) else None

    def _index(self, path):
        try:
            return self.host.media_files.index(path)
        except ValueError:
            return None

    # ---- public, Listbox-compatible API (index-based) ------------------
    def curselection(self):
        files = self.host.media_files
        return tuple(sorted(i for i, p in enumerate(files) if p in self._sel))

    def selection_clear(self, *_):
        changed = list(self._sel)
        self._sel.clear()
        for p in changed:
            self._restyle(p)

    def selection_set(self, i, j=None):
        if j is None:
            j = i
        files = self.host.media_files
        for k in range(min(i, j), max(i, j) + 1):
            if 0 <= k < len(files):
                self._sel.add(files[k])
                self._restyle(files[k])

    def activate(self, i):
        self._anchor_path = self._path(i)

    def see(self, i):
        path = self._path(i)
        cell = self._cells.get(path)
        if not cell:
            return
        self.update_idletasks()
        y = cell["frame"].winfo_y()
        h = max(1, self._inner.winfo_height())
        self._canvas.yview_moveto(max(0.0, (y - 20) / h))

    def yview(self):
        return self._canvas.yview()

    def yview_moveto(self, frac):
        self._canvas.yview_moveto(frac)

    def yview_scroll(self, n, what):
        self._canvas.yview_scroll(n, what)

    def winfo_height(self):
        return self._canvas.winfo_height()

    # ---- view / filter --------------------------------------------------
    def set_view(self, view):
        if view != self._view:
            self._view = view
            self.refresh()

    def set_filter(self, text):
        self._filter = (text or "").strip().lower()
        self.refresh()

    def _visible_paths(self):
        files = self.host.media_files
        if not self._filter:
            return list(files)
        f = self._filter
        return [p for p in files if f in Path(p).name.lower()]

    # ---- selection mechanics (path-based) ------------------------------
    def _restyle(self, path):
        cell = self._cells.get(path)
        if cell:
            cell["style"](path in self._sel)

    def _click(self, path, event):
        ctrl = bool(event.state & 0x0004)
        shift = bool(event.state & 0x0001)
        anchor_i = self._index(self._anchor_path)
        i = self._index(path)
        if ctrl:
            if path in self._sel:
                self._sel.discard(path)
            else:
                self._sel.add(path)
            self._anchor_path = path
            self._restyle(path)
            self._pending_collapse = None
        elif shift and anchor_i is not None and i is not None:
            self.selection_clear()
            files = self.host.media_files
            for k in range(min(anchor_i, i), max(anchor_i, i) + 1):
                self._sel.add(files[k])
                self._restyle(files[k])
            self._pending_collapse = None
        elif path in self._sel and len(self._sel) > 1:
            # part of a multi-selection: keep it (might be a group drag); defer
            # the collapse-to-one until release.
            self._pending_collapse = path
        else:
            self.selection_clear()
            self._sel = {path}
            self._anchor_path = path
            self._restyle(path)
            self._pending_collapse = None
        self.host._on_list_select(None)

    def notify_select(self):
        """Refresh the inspector for the current selection (after a programmatic
        selection change, mirroring a manual click)."""
        self.host._on_list_select(None)

    # ---- drag-reorder (live, in place) ---------------------------------
    def _on_press(self, path, event):
        self._press_path = path
        self._press_y = event.y_root
        self._dragging = False
        self._click(path, event)

    def _on_motion(self, event):
        if self._press_path is None or getattr(self.host, "_rendering", False):
            return
        if not self._dragging:
            if abs(event.y_root - self._press_y) < 5:
                return
            self._dragging = True
            self._pending_collapse = None
        self._autoscroll(event.y_root)
        target = self._index_at(event.x_root, event.y_root)
        if target is not None:
            self._move_block_to(target)

    def _on_release(self, event):
        if not self._dragging and self._pending_collapse is not None:
            self.selection_clear()
            self._sel = {self._pending_collapse}
            self._anchor_path = self._pending_collapse
            self._restyle(self._pending_collapse)
            self.host._on_list_select(None)
        self._press_path = None
        self._dragging = False
        self._pending_collapse = None

    def _index_at(self, x_root, y_root):
        best = None
        for path, cell in self._cells.items():
            fr = cell["frame"]
            try:
                x, y = fr.winfo_rootx(), fr.winfo_rooty()
                w, h = fr.winfo_width(), fr.winfo_height()
            except tk.TclError:
                continue
            inside_y = y <= y_root <= y + h
            if x <= x_root <= x + w and inside_y:
                return self._index(path)
            if inside_y:                      # same row, different column (grid)
                best = self._index(path)
        return best

    def _autoscroll(self, y_root):
        try:
            top = self._canvas.winfo_rooty()
            h = self._canvas.winfo_height()
        except tk.TclError:
            return
        if y_root < top + 24:
            self._canvas.yview_scroll(-1, "units")
        elif y_root > top + h - 24:
            self._canvas.yview_scroll(1, "units")

    def _move_block_to(self, target):
        """Move the selected block so it lands at `target`, then reposition the
        existing widgets in place (no rebuild, no thumbnail reload)."""
        files = self.host.media_files
        sel_idx = sorted(i for i, p in enumerate(files) if p in self._sel)
        if not sel_idx:
            return
        sel_set = set(sel_idx)
        moving = [files[i] for i in sel_idx]
        rest = [f for i, f in enumerate(files) if i not in sel_set]
        insert_at = sum(1 for i in range(target) if i not in sel_set)
        insert_at = max(0, min(insert_at, len(rest)))
        new_files = rest[:insert_at] + moving + rest[insert_at:]
        if new_files == files:
            return
        self.host.media_files = new_files
        # Reorder doesn't change the file set, count, or total duration, so skip
        # the heavyweight _refresh_list (estimate recompute) — just reposition.
        self.refresh()

    # ---- rendering ------------------------------------------------------
    def refresh(self):
        """Rebuild only when the shown set or view changed; otherwise reposition
        the existing cells (cheap — keeps thumbnails, no widget churn)."""
        visible = self._visible_paths()
        self._sel = {p for p in self._sel if p in self.host.media_files}
        same_set = (self._built_view == self._view
                    and set(visible) == set(self._cells.keys())
                    and self._container is not None)
        if same_set and self._cells:
            self._reposition(visible)
            return

        frac = self._canvas.yview()[0] if self._cells else 0.0
        for w in self._inner.winfo_children():
            w.destroy()
        self._cells.clear()
        self._built_view = self._view
        if self._view == "grid":
            self._build_grid(visible)
        else:
            self._build_list(visible)
        self.update_idletasks()
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))
        self._canvas.yview_moveto(frac)

    def _reposition(self, visible):
        """Place existing cells in `visible` order and refresh their numbers and
        selection styling, without destroying or recreating any widget."""
        files = self.host.media_files
        if self._view == "grid":
            cols = max(1, self._cols)
            self._apply_grid_cols(self._container, cols)
            for n, path in enumerate(visible):
                cell = self._cells.get(path)
                if not cell:
                    continue
                cell["frame"].grid(row=n // cols, column=n % cols,
                                   padx=self._px(_GAP) // 2, pady=self._px(_GAP) // 2,
                                   sticky="nsew")
                self._update_cell(path, cell, files)
        else:
            for path in visible:
                cell = self._cells.get(path)
                if cell:
                    cell["frame"].pack_forget()
            for path in visible:
                cell = self._cells.get(path)
                if not cell:
                    continue
                cell["frame"].pack(fill="x", pady=1)
                self._update_cell(path, cell, files)
        self.update_idletasks()
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _update_cell(self, path, cell, files):
        cell["num"].config(text=f"{files.index(path) + 1:02d}")
        cell["style"](path in self._sel)
        # Validation finishes after the cells are built, so the mark can change.
        invalid = path in self.host._invalid_files
        if invalid != cell["invalid"]:
            cell["invalid"] = invalid
            cell["mark"](invalid)
            self._show_thumb(cell["img"], path, *cell["size"], invalid)

    def _meta(self, path):
        p = Path(path)
        is_video = p.suffix.lower() in VIDEO_EXTS
        invalid = path in self.host._invalid_files
        try:
            size = os.path.getsize(path)
            size_str = f"{size/1_048_576:.1f} MB" if size >= 1_048_576 else f"{size/1024:.0f} KB"
        except OSError:
            size_str = ""
        return p, is_video, invalid, size_str

    def _bind_item(self, widgets, path):
        for w in widgets:
            w.bind("<ButtonPress-1>", lambda e, pth=path: self._on_press(pth, e))
            w.bind("<B1-Motion>", self._on_motion)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<MouseWheel>", self._on_wheel)

    def _show_thumb(self, img_lbl, path, w, h, invalid):
        """Apply a cached thumbnail immediately, or request one if not yet built.
        Cache + dedup are keyed by (path, size) so thumbnails survive a rebuild
        and follow their file across reorders."""
        cached = self._thumbs.get((path, w, h))
        if cached is not None:
            img_lbl.config(image=cached)
        elif not invalid:
            self._worker.request(
                path, w, h,
                lambda t, pth=path, W=w, H=h: self._apply_thumb(pth, t, W, H))

    # -- grid --
    def _apply_grid_cols(self, frame, cols):
        """Give columns 0..cols-1 equal weight and explicitly zero any columns
        configured by a previous (wider) layout, so shrinking the window doesn't
        leave weighted empty columns that spread the cards apart."""
        prev = getattr(self, "_grid_cols_configured", 0)
        for c in range(max(cols, prev)):
            if c < cols:
                frame.columnconfigure(c, weight=1, uniform="cards")
            else:
                frame.columnconfigure(c, weight=0, uniform="")
        self._grid_cols_configured = cols

    def _build_grid(self, visible):
        grid = tk.Frame(self._inner, bg=DARK_BG)
        grid.pack(fill="both", expand=True, padx=self._px(18), pady=(2, self._px(18)))
        self._container = grid
        cols = max(1, self._cols)
        self._grid_cols_configured = 0
        self._apply_grid_cols(grid, cols)
        for n, path in enumerate(visible):
            self._grid_card(grid, path, n // cols, n % cols)

    def _grid_card(self, parent, path, row, col):
        p, is_video, invalid, _ = self._meta(path)
        idx = self._index(path)
        tw, th = self._px(_CARD_W), self._px(int(_CARD_W * 0.7))

        outer = tk.Frame(parent, bg=BORDER)
        outer.grid(row=row, column=col, padx=self._px(_GAP) // 2,
                   pady=self._px(_GAP) // 2, sticky="nsew")
        card = tk.Frame(outer, bg=CARD_BG)
        card.pack(fill="both", expand=True, padx=1, pady=1)

        thumb = tk.Frame(card, bg=_THUMB_BG, width=tw, height=th)
        thumb.pack(fill="x")
        thumb.pack_propagate(False)
        img_lbl = tk.Label(thumb, bg=_THUMB_BG, bd=0)
        img_lbl.place(relx=0.5, rely=0.5, anchor="center")

        badge_txt = "MOV" if is_video else "IMG"
        badge = tk.Label(thumb, font=theme.font(8, "bold", mono=True), bg="#000000")
        badge.place(x=self._px(6), y=self._px(6))
        num = tk.Label(thumb, text=f"{(idx or 0)+1:02d}", font=theme.font(8, mono=True),
                       bg=_THUMB_BG, fg="#c9cad4")
        num.place(relx=1.0, x=-self._px(6), y=self._px(6), anchor="ne")
        if is_video:
            vt = tk.Label(thumb, text="▶", font=theme.font(8, mono=True),
                          bg="#000000", fg="white")
            vt.place(relx=1.0, rely=1.0, x=-self._px(6), y=-self._px(6), anchor="se")

        name = self._truncate(p.name, _CARD_W - 10)
        name_lbl = tk.Label(card, text=name, font=theme.font(9, mono=True),
                            bg=CARD_BG, anchor="w", padx=self._px(9), pady=self._px(6))
        name_lbl.pack(fill="x")

        def style(sel):
            outer.config(bg=ACCENT if sel else BORDER)
            card.config(bg=ACCENT_SOFT if sel else CARD_BG)
            name_lbl.config(bg=ACCENT_SOFT if sel else CARD_BG)

        def mark(bad):
            badge.config(text="[!]" if bad else badge_txt,
                         fg="#ff8844" if bad else "white")
            name_lbl.config(fg="#9aa0aa" if bad else "#c2c3ce")

        self._cells[path] = {"frame": outer, "style": style, "num": num,
                            "img": img_lbl, "size": (tw, th),
                            "mark": mark, "invalid": invalid}
        mark(invalid)
        style(path in self._sel)
        self._bind_item([outer, card, thumb, img_lbl, name_lbl, badge, num], path)
        self._show_thumb(img_lbl, path, tw, th, invalid)

    # -- list --
    def _build_list(self, visible):
        col = tk.Frame(self._inner, bg=DARK_BG)
        col.pack(fill="both", expand=True, padx=self._px(18), pady=(2, self._px(18)))
        self._container = col
        for path in visible:
            self._list_row(col, path)

    def _list_row(self, parent, path):
        p, is_video, invalid, size_str = self._meta(path)
        idx = self._index(path)
        mw, mh = self._px(46), self._px(34)

        row = tk.Frame(parent, bg=DARK_BG)
        row.pack(fill="x", pady=1)
        inner = tk.Frame(row, bg=DARK_BG)
        inner.pack(fill="x", padx=self._px(2), pady=self._px(1))

        num = tk.Label(inner, text=f"{(idx or 0)+1:02d}", width=3, anchor="e",
                       font=theme.font(8, mono=True), bg=DARK_BG, fg="#5f6170")
        num.pack(side="left", padx=(self._px(8), self._px(10)))

        thumb = tk.Frame(inner, bg=_THUMB_BG, width=mw, height=mh)
        thumb.pack(side="left")
        thumb.pack_propagate(False)
        img_lbl = tk.Label(thumb, bg=_THUMB_BG, bd=0)
        img_lbl.place(relx=0.5, rely=0.5, anchor="center")
        if is_video:
            tk.Label(thumb, text="▶", font=theme.font(7, mono=True),
                     bg=_THUMB_BG, fg="white").place(relx=0.5, rely=0.5, anchor="center")

        name = tk.Label(inner, font=theme.font(10, mono=True), bg=DARK_BG, anchor="w")
        name.pack(side="left", fill="x", expand=True, padx=self._px(12))

        size = tk.Label(inner, text=size_str, width=8, anchor="e",
                        font=theme.font(9, mono=True), bg=DARK_BG, fg="#6a6c7a")
        size.pack(side="right", padx=(0, self._px(8)))
        badge = tk.Label(inner, text=("MOV" if is_video else "IMG"), width=4,
                         anchor="center", font=theme.font(8, "bold"),
                         bg=DARK_BG, fg=BADGE_VIDEO if is_video else TEXT_FAINT)
        badge.pack(side="right", padx=self._px(4))

        targets = [row, inner, num, thumb, img_lbl, name, size, badge]

        def style(sel):
            bg = ACCENT_SOFT if sel else DARK_BG
            row.config(bg=ACCENT_SOFT_BORDER if sel else DARK_BG)
            for w in (inner, num, name, size, badge):
                w.config(bg=bg)

        def mark(bad):
            name.config(text=("[!] " if bad else "") + p.name,
                        fg="#ff8844" if bad else TEXT_BODY)

        self._cells[path] = {"frame": row, "style": style, "num": num,
                            "img": img_lbl, "size": (mw, mh),
                            "mark": mark, "invalid": invalid}
        mark(invalid)
        style(path in self._sel)
        self._bind_item(targets, path)
        self._show_thumb(img_lbl, path, mw, mh, invalid)

    # -- thumbnail apply --
    def _apply_thumb(self, path, tmp_path, w, h):
        try:
            photo = tk.PhotoImage(file=tmp_path)
            self._thumbs[(path, w, h)] = photo   # keep a reference, keyed by file
            cell = self._cells.get(path)
            if cell and cell.get("size") == (w, h) and cell.get("img"):
                cell["img"].config(image=photo)
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _truncate(self, name, max_logical):
        # crude ellipsis: mono ~ 6.5px/char at our size
        limit = max(6, int(max_logical / 6.5))
        if len(name) <= limit:
            return name
        return name[:limit - 1] + "…"
