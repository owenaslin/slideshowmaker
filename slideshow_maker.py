#!/usr/bin/env python3
"""
Video Slideshow Maker — launcher shim.

The application now lives in the ``slideshowmaker`` package. This thin entry
point is kept so ``python slideshow_maker.py`` (and the PyInstaller spec) keep
working. Run any of:

    python slideshow_maker.py
    python -m slideshowmaker

Requirements:
  - Python 3.8+  (standard library only)
  - ffmpeg installed and available in PATH
    Windows: winget install ffmpeg
    macOS:   brew install ffmpeg
    Linux:   sudo apt install ffmpeg
"""

from slideshowmaker.__main__ import main
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import subprocess
import os
import shutil
import threading
import tempfile
import glob as _glob
import concurrent.futures
from pathlib import Path

# On Windows, prevent a console window from flashing for each ffmpeg/ffprobe
# subprocess. CREATE_NO_WINDOW only exists on Windows; 0 is a no-op elsewhere.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _find_and_patch_ffmpeg_path() -> None:
    """Add ffmpeg to PATH if installed via winget but not yet on PATH."""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True,
                       timeout=5, creationflags=_NO_WINDOW)
        return
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pass

    winget_base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    for match in _glob.glob(os.path.join(winget_base, "**", "bin", "ffmpeg.exe"), recursive=True):
        os.environ["PATH"] = os.path.dirname(match) + os.pathsep + os.environ.get("PATH", "")
        return

    for d in [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "ffmpeg", "bin"),
        r"C:\ProgramData\chocolatey\bin",
        os.path.join(os.environ.get("USERPROFILE", ""), "scoop", "shims"),
    ]:
        if os.path.isdir(d) and os.path.exists(os.path.join(d, "ffmpeg.exe")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            return


_find_and_patch_ffmpeg_path()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".webp", ".tiff", ".tif", ".heic", ".heif",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".avi", ".mkv", ".wmv",
    ".m4v", ".flv", ".webm", ".ts", ".mts",
}
AUDIO_EXTS = {
    ".mp3", ".wav", ".aac", ".m4a", ".ogg", ".flac", ".wma",
}

RESOLUTIONS = [
    "1920x1080 (1080p landscape)",
    "1280x720  (720p landscape)",
    "3840x2160 (4K landscape)",
    "1080x1920 (1080p portrait / Reels)",
    "1080x1080 (Square)",
]
RES_VALUES = {
    "1920x1080 (1080p landscape)": "1920:1080",
    "1280x720  (720p landscape)":  "1280:720",
    "3840x2160 (4K landscape)":    "3840:2160",
    "1080x1920 (1080p portrait / Reels)": "1080:1920",
    "1080x1080 (Square)":          "1080:1080",
}

DARK_BG   = "#1b1b2e"
PANEL_BG  = "#252540"
BTN_BG    = "#3a3a60"
BTN_HOVER = "#5050a0"
ACCENT    = "#6c63ff"
TEXT      = "#e0e0f0"
TEXT_DIM  = "#888899"
GREEN     = "#56cf6e"
RED       = "#e05050"
LIST_BG   = "#12121f"
SEL_BG    = "#4040a0"

PREVIEW_W = 192
PREVIEW_H = 144


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def ffprobe_duration(path: str) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=15, creationflags=_NO_WINDOW,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def make_hover(btn: tk.Button, normal: str, hover: str) -> None:
    btn.bind("<Enter>", lambda _: btn.config(bg=hover))
    btn.bind("<Leave>", lambda _: btn.config(bg=normal))


def small_btn(parent, text, cmd, bg=BTN_BG):
    b = tk.Button(
        parent, text=text, command=cmd,
        bg=bg, fg=TEXT, relief="flat",
        padx=8, pady=4, font=("Segoe UI", 9),
        cursor="hand2",
        activebackground=BTN_HOVER, activeforeground="white",
    )
    b.pack(side="left", padx=2)
    make_hover(b, bg, BTN_HOVER)
    return b


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------

class SlideshowMaker(tk.Tk):
    def __init__(self):
        super().__init__()

        self.title("Video Slideshow Maker")
        self.geometry("1150x780")
        self.minsize(900, 620)
        self.configure(bg=DARK_BG)

        # State
        self.media_files: list[str] = []
        self.music_files: list[str] = []
        self.output_path  = tk.StringVar()
        self.photo_dur    = tk.DoubleVar(value=4.0)
        self.resolution   = tk.StringVar(value=RESOLUTIONS[0])
        self.fps          = tk.StringVar(value="30")
        self.loop_music   = tk.BooleanVar(value=True)
        self.mute_videos  = tk.BooleanVar(value=False)

        self._ffmpeg_proc:  subprocess.Popen | None = None
        self._ffmpeg_procs: list[subprocess.Popen] = []   # parallel clip workers
        self._procs_lock    = threading.Lock()
        self._rendering     = False
        self._preview_photo: tk.PhotoImage | None = None  # keep ref alive
        self._preview_job:  str | None = None             # pending after() id
        self._drag_idx:     int | None = None
        self._invalid_files: set[str] = set()             # files ffprobe can't open
        self._durations: dict[str, float] = {}            # cached ffprobe durations
        self._validation_stop = threading.Event()         # set this to abort validation

        # Title image
        self.use_title_image  = tk.BooleanVar(value=False)
        self.title_image_path = tk.StringVar(value="")
        self.title_image_dur  = tk.DoubleVar(value=5.0)

        self._apply_style()
        self._build_ui()
        self.after(200, self._check_ffmpeg)

    # ------------------------------------------------------------------
    # Style
    # ------------------------------------------------------------------

    def _apply_style(self) -> None:
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("TProgressbar", troughcolor=PANEL_BG, background=ACCENT, thickness=12)
        s.configure("TCombobox", fieldbackground=BTN_BG, background=BTN_BG,
                    foreground=TEXT, selectbackground=SEL_BG)
        s.configure("TCheckbutton", background=PANEL_BG, foreground=TEXT, focuscolor=PANEL_BG)
        s.configure("TSeparator", background="#444466")
        s.map("TCheckbutton",
              background=[("active", PANEL_BG)], foreground=[("active", TEXT)])
        s.map("TCombobox",
              fieldbackground=[("readonly", BTN_BG)],
              selectbackground=[("readonly", SEL_BG)])

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        # Header
        hdr = tk.Frame(self, bg=PANEL_BG, pady=10, padx=16)
        hdr.pack(fill="x")
        tk.Label(hdr, text="🎬  Video Slideshow Maker",
                 font=("Segoe UI", 15, "bold"), bg=PANEL_BG, fg=TEXT).pack(side="left")
        tk.Label(hdr, text="Powered by ffmpeg",
                 font=("Segoe UI", 9), bg=PANEL_BG, fg=TEXT_DIM).pack(side="right", padx=4)

        # Main area
        main = tk.Frame(self, bg=DARK_BG)
        main.pack(fill="both", expand=True, padx=10, pady=8)

        self._build_left_panel(main)
        self._build_right_panel(main)
        self._build_bottom()

    # ---- Left panel: media list + preview --------------------------------

    def _build_left_panel(self, parent: tk.Frame) -> None:
        left = tk.Frame(parent, bg=DARK_BG)
        left.pack(side="left", fill="both", expand=True)

        # ---- Media files section ----
        hrow = tk.Frame(left, bg=DARK_BG)
        hrow.pack(fill="x", pady=(0, 4))
        tk.Label(hrow, text="Media Files", font=("Segoe UI", 11, "bold"),
                 bg=DARK_BG, fg=TEXT).pack(side="left")
        self._count_lbl = tk.Label(hrow, text="(0 files)",
                                   font=("Segoe UI", 9), bg=DARK_BG, fg=TEXT_DIM)
        self._count_lbl.pack(side="left", padx=6)

        btn_row = tk.Frame(left, bg=DARK_BG)
        btn_row.pack(fill="x", pady=(0, 4))
        small_btn(btn_row, "+ Add Files",  self._add_files)
        small_btn(btn_row, "+ Add Folder", self._add_folder)
        small_btn(btn_row, "↑ Up",         self._move_up)
        small_btn(btn_row, "↓ Down",       self._move_down)
        small_btn(btn_row, "✕ Remove",     self._remove_selected)
        small_btn(btn_row, "Clear All",    self._clear_all, bg="#502040")

        list_frame = tk.Frame(left, bg=DARK_BG)
        list_frame.pack(fill="both", expand=True)

        sb = ttk.Scrollbar(list_frame)
        sb.pack(side="right", fill="y")

        self._listbox = tk.Listbox(
            list_frame,
            bg=LIST_BG, fg=TEXT,
            selectbackground=SEL_BG, selectforeground="white",
            font=("Consolas", 9), relief="flat", borderwidth=0,
            yscrollcommand=sb.set, selectmode="extended", activestyle="none",
        )
        self._listbox.pack(fill="both", expand=True)
        sb.config(command=self._listbox.yview)

        self._listbox.bind("<<ListboxSelect>>", self._on_list_select)
        self._listbox.bind("<ButtonPress-1>",  self._drag_start)
        self._listbox.bind("<B1-Motion>",       self._drag_motion)
        self._listbox.bind("<ButtonRelease-1>", self._drag_end)

        # ---- Preview panel ----
        self._build_preview_panel(left)

    def _build_preview_panel(self, parent: tk.Frame) -> None:
        frame = tk.Frame(parent, bg=PANEL_BG, height=PREVIEW_H + 20)
        frame.pack(fill="x", pady=(6, 0))
        frame.pack_propagate(False)

        # Thumbnail slot
        thumb_outer = tk.Frame(frame, bg="#0d0d1a",
                               width=PREVIEW_W, height=PREVIEW_H)
        thumb_outer.pack(side="left", padx=(8, 6), pady=8)
        thumb_outer.pack_propagate(False)

        self._preview_lbl = tk.Label(
            thumb_outer,
            text="Select a file\nto preview",
            font=("Segoe UI", 9), bg="#0d0d1a", fg=TEXT_DIM,
            justify="center",
        )
        self._preview_lbl.place(relx=0.5, rely=0.5, anchor="center")

        # Info text
        info_frame = tk.Frame(frame, bg=PANEL_BG)
        info_frame.pack(side="left", fill="both", expand=True, pady=8)

        self._preview_name = tk.Label(
            info_frame, text="",
            font=("Segoe UI", 10, "bold"), bg=PANEL_BG, fg=TEXT,
            anchor="w", wraplength=300,
        )
        self._preview_name.pack(fill="x")

        self._preview_info = tk.Label(
            info_frame, text="",
            font=("Segoe UI", 9), bg=PANEL_BG, fg=TEXT_DIM,
            anchor="w", justify="left",
        )
        self._preview_info.pack(fill="x", pady=(4, 0))

    # ---- Right panel: settings + music playlist --------------------------

    def _build_right_panel(self, parent: tk.Frame) -> None:
        right = tk.Frame(parent, bg=PANEL_BG, width=310)
        right.pack(side="right", fill="y", padx=(10, 0))
        right.pack_propagate(False)

        # Make it scrollable
        canvas = tk.Canvas(right, bg=PANEL_BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(right, orient="vertical", command=canvas.yview)
        self._settings_frame = tk.Frame(canvas, bg=PANEL_BG)

        self._settings_frame.bind(
            "<Configure>",
            lambda *_: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=self._settings_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-1 * (e.delta // 120), "units"))

        self._build_settings(self._settings_frame)

    def _build_settings(self, parent: tk.Frame) -> None:
        def section(text):
            tk.Label(parent, text=text, font=("Segoe UI", 10, "bold"),
                     bg=PANEL_BG, fg=ACCENT).pack(anchor="w", padx=14, pady=(12, 2))
            ttk.Separator(parent, orient="horizontal").pack(fill="x", padx=10)

        def lbl(text):
            tk.Label(parent, text=text, font=("Segoe UI", 9),
                     bg=PANEL_BG, fg=TEXT_DIM).pack(anchor="w", padx=14, pady=(6, 0))

        # ---- Timing ----
        section("Timing")
        lbl("Photo duration (seconds):")

        dur_row = tk.Frame(parent, bg=PANEL_BG)
        dur_row.pack(fill="x", padx=14, pady=(2, 0))

        self._dur_val_lbl = tk.Label(dur_row, text="4.0 s", width=6,
                                     font=("Segoe UI", 11, "bold"), bg=PANEL_BG, fg=TEXT)
        self._dur_val_lbl.pack(side="right")

        ttk.Scale(dur_row, from_=0.5, to=30.0, variable=self.photo_dur,
                  orient="horizontal", command=self._on_dur_change,
                  ).pack(side="left", fill="x", expand=True)

        entry_row = tk.Frame(parent, bg=PANEL_BG)
        entry_row.pack(fill="x", padx=14, pady=(4, 0))
        tk.Label(entry_row, text="Or type:", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(side="left")
        e = tk.Entry(entry_row, textvariable=self.photo_dur, width=6,
                     bg=BTN_BG, fg=TEXT, insertbackground=TEXT,
                     relief="flat", font=("Segoe UI", 9))
        e.pack(side="left", padx=4)
        e.bind("<Return>", self._on_dur_entry)
        e.bind("<FocusOut>", self._on_dur_entry)
        tk.Label(entry_row, text="seconds", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(side="left")

        lbl("Estimated total duration:")
        self._est_lbl = tk.Label(parent, text="—",
                                 font=("Segoe UI", 12, "bold"), bg=PANEL_BG, fg=GREEN)
        self._est_lbl.pack(anchor="w", padx=14)

        # ---- Video ----
        section("Video")
        lbl("Resolution:")
        res_cb = ttk.Combobox(parent, textvariable=self.resolution,
                              values=RESOLUTIONS, state="readonly", width=28)
        res_cb.pack(padx=14, anchor="w", pady=(2, 0))
        res_cb.bind("<<ComboboxSelected>>", lambda _: self._update_estimate())

        lbl("Frame rate:")
        ttk.Combobox(parent, textvariable=self.fps,
                     values=["24", "25", "30", "60"], state="readonly", width=8,
                     ).pack(padx=14, anchor="w", pady=(2, 0))

        ttk.Checkbutton(parent, text="Mute original video audio",
                        variable=self.mute_videos).pack(padx=14, anchor="w", pady=(8, 0))

        # ---- Title image ----
        section("Title Image")

        ttk.Checkbutton(parent, text="Include title image at start",
                        variable=self.use_title_image,
                        ).pack(padx=14, anchor="w", pady=(6, 0))

        title_pick_row = tk.Frame(parent, bg=PANEL_BG)
        title_pick_row.pack(fill="x", padx=14, pady=(4, 0))

        title_btn = tk.Button(
            title_pick_row, text="Select Image…",
            command=self._browse_title_image,
            bg=BTN_BG, fg=TEXT, relief="flat", padx=8, pady=4,
            font=("Segoe UI", 9), cursor="hand2",
            activebackground=BTN_HOVER, activeforeground="white",
        )
        title_btn.pack(side="left")
        make_hover(title_btn, BTN_BG, BTN_HOVER)

        self._title_file_lbl = tk.Label(
            title_pick_row, text="No image selected",
            font=("Segoe UI", 8), bg=PANEL_BG, fg=TEXT_DIM,
            anchor="w", wraplength=160,
        )
        self._title_file_lbl.pack(side="left", padx=6)

        title_dur_row = tk.Frame(parent, bg=PANEL_BG)
        title_dur_row.pack(fill="x", padx=14, pady=(4, 0))
        tk.Label(title_dur_row, text="Duration:", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(side="left")
        tk.Entry(title_dur_row, textvariable=self.title_image_dur, width=5,
                 bg=BTN_BG, fg=TEXT, insertbackground=TEXT,
                 relief="flat", font=("Segoe UI", 9),
                 ).pack(side="left", padx=4)
        tk.Label(title_dur_row, text="seconds", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(side="left")

        # ---- Music playlist ----
        section("Music Playlist")

        music_btn_row = tk.Frame(parent, bg=PANEL_BG)
        music_btn_row.pack(fill="x", padx=14, pady=(4, 4))
        small_btn(music_btn_row, "+ Add",    self._add_music)
        small_btn(music_btn_row, "↑",        self._move_music_up)
        small_btn(music_btn_row, "↓",        self._move_music_down)
        small_btn(music_btn_row, "✕ Remove", self._remove_music)

        mlist_frame = tk.Frame(parent, bg=PANEL_BG)
        mlist_frame.pack(fill="x", padx=14, pady=(0, 4))

        msb = ttk.Scrollbar(mlist_frame)
        msb.pack(side="right", fill="y")

        self._music_listbox = tk.Listbox(
            mlist_frame,
            bg=LIST_BG, fg=TEXT,
            selectbackground=SEL_BG, selectforeground="white",
            font=("Consolas", 8), relief="flat", borderwidth=0,
            height=5, yscrollcommand=msb.set,
        )
        self._music_listbox.pack(fill="x")
        msb.config(command=self._music_listbox.yview)

        self._music_count_lbl = tk.Label(parent, text="No songs added",
                                         font=("Segoe UI", 8), bg=PANEL_BG, fg=TEXT_DIM)
        self._music_count_lbl.pack(anchor="w", padx=14)

        ttk.Checkbutton(parent, text="Loop playlist to fill slideshow",
                        variable=self.loop_music).pack(padx=14, anchor="w", pady=(6, 0))

        # ---- Output ----
        section("Output")
        self._out_lbl = tk.Label(parent, text="No output path set",
                                 font=("Segoe UI", 8), wraplength=260,
                                 bg=PANEL_BG, fg=TEXT_DIM, anchor="w")
        self._out_lbl.pack(anchor="w", padx=14, pady=(4, 2))

        out_btn = tk.Button(parent, text="Set Output Path…", command=self._browse_output,
                            bg=BTN_BG, fg=TEXT, relief="flat", padx=8, pady=5,
                            font=("Segoe UI", 9), cursor="hand2",
                            activebackground=BTN_HOVER, activeforeground="white")
        out_btn.pack(anchor="w", padx=14)
        make_hover(out_btn, BTN_BG, BTN_HOVER)

        tk.Frame(parent, bg=PANEL_BG, height=20).pack()  # bottom padding

    # ---- Bottom bar ------------------------------------------------------

    def _build_bottom(self) -> None:
        bottom = tk.Frame(self, bg=DARK_BG)
        bottom.pack(fill="x", padx=10, pady=(0, 10))

        self._prog_var = tk.DoubleVar(value=0)
        ttk.Progressbar(bottom, variable=self._prog_var, maximum=100,
                        ).pack(fill="x")

        self._status_var = tk.StringVar(value="Ready — add media files to get started.")
        tk.Label(bottom, textvariable=self._status_var,
                 font=("Segoe UI", 9), bg=DARK_BG, fg=TEXT_DIM, anchor="w",
                 ).pack(fill="x", pady=(2, 6))

        btn_row = tk.Frame(bottom, bg=DARK_BG)
        btn_row.pack(fill="x")

        self._render_btn = tk.Button(
            btn_row, text="▶   Create Slideshow", command=self._start_render,
            bg=ACCENT, fg="white", relief="flat", padx=24, pady=11,
            font=("Segoe UI", 12, "bold"), cursor="hand2",
            activebackground="#8a80ff", activeforeground="white",
        )
        self._render_btn.pack(side="left")
        make_hover(self._render_btn, ACCENT, "#8a80ff")

        self._cancel_btn = tk.Button(
            btn_row, text="Cancel", command=self._cancel_render,
            bg="#6a2020", fg="white", relief="flat", padx=16, pady=11,
            font=("Segoe UI", 10), cursor="hand2", state="disabled",
            activebackground=RED, activeforeground="white",
        )
        self._cancel_btn.pack(side="left", padx=10)
        make_hover(self._cancel_btn, "#6a2020", RED)

    # ------------------------------------------------------------------
    # Media file management
    # ------------------------------------------------------------------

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
        ext = Path(path).suffix.lower()
        if ext in AUDIO_EXTS:
            return False  # silently skip audio files
        if path not in self.media_files:
            self.media_files.append(path)
            return True
        return False

    def _probe_file(self, path: str) -> float | None:
        """Probe a file with ffprobe. Returns its duration in seconds if it can
        be opened and read, or None if ffprobe fails (file is unusable)."""
        try:
            result = subprocess.run(
                ["ffprobe", "-v", "error",
                 "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1",
                 path],
                capture_output=True, text=True, timeout=5,
                creationflags=_NO_WINDOW,
            )
            if result.returncode != 0:
                return None
            try:
                return float(result.stdout.strip())
            except ValueError:
                return 0.0  # opened fine but no duration (e.g. some images)
        except Exception:
            return None

    def _validate_files_async(self, paths: list[str]) -> None:
        """Probe each newly added file in a background thread; cache its duration
        and mark invalid ones. Stops immediately if _validation_stop is set
        (e.g. when render begins)."""
        self._validation_stop.clear()

        def _run():
            cached_any = False
            for path in paths:
                if self._validation_stop.is_set():
                    break
                if path not in self.media_files:
                    continue  # was removed before we got to it
                dur = self._probe_file(path)
                if dur is None:
                    self._invalid_files.add(path)
                    self.after(0, self._refresh_list)  # show the [!] marker now
                else:
                    self._durations[path] = dur
                    cached_any = True
            # One final refresh so the estimate reflects all cached durations
            # (avoids rebuilding the whole listbox once per file).
            if cached_any and not self._validation_stop.is_set():
                self.after(0, self._refresh_list)
        threading.Thread(target=_run, daemon=True).start()

    def _remove_selected(self) -> None:
        for i in reversed(self._listbox.curselection()):
            path = self.media_files[i]
            del self.media_files[i]
            if path not in self.media_files:  # last reference removed
                self._invalid_files.discard(path)
                self._durations.pop(path, None)
        self._refresh_list()

    def _clear_all(self) -> None:
        if self.media_files and messagebox.askyesno("Clear All", "Remove all media files?"):
            self.media_files.clear()
            self._invalid_files.clear()
            self._durations.clear()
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

    def _drag_start(self, event: tk.Event) -> None:
        self._drag_idx = self._listbox.nearest(event.y)

    def _drag_motion(self, event: tk.Event) -> None:
        if self._drag_idx is None:
            return
        target = self._listbox.nearest(event.y)
        if target != self._drag_idx:
            self.media_files[self._drag_idx], self.media_files[target] = (
                self.media_files[target], self.media_files[self._drag_idx])
            self._refresh_list()
            self._listbox.selection_set(target)
            self._drag_idx = target

    def _drag_end(self, _: tk.Event) -> None:
        self._drag_idx = None

    def _refresh_list(self) -> None:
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
        self._update_estimate()

    # ------------------------------------------------------------------
    # Music playlist management
    # ------------------------------------------------------------------

    def _add_music(self) -> None:
        audio_ext = " ".join(f"*{e}" for e in sorted(AUDIO_EXTS))
        paths = filedialog.askopenfilenames(
            title="Select Music Files",
            filetypes=[("Audio files", audio_ext), ("All files", "*.*")],
        )
        added = 0
        for p in paths:
            if p not in self.music_files:
                self.music_files.append(p)
                added += 1
        if added:
            self._refresh_music_list()

    def _remove_music(self) -> None:
        for i in reversed(self._music_listbox.curselection()):
            del self.music_files[i]
        self._refresh_music_list()

    def _move_music_up(self) -> None:
        sel = list(self._music_listbox.curselection())
        if not sel or sel[0] == 0:
            return
        for i in sel:
            self.music_files[i - 1], self.music_files[i] = (
                self.music_files[i], self.music_files[i - 1])
        self._refresh_music_list()
        for i in sel:
            self._music_listbox.selection_set(i - 1)

    def _move_music_down(self) -> None:
        sel = list(self._music_listbox.curselection())
        if not sel or sel[-1] >= len(self.music_files) - 1:
            return
        for i in reversed(sel):
            self.music_files[i], self.music_files[i + 1] = (
                self.music_files[i + 1], self.music_files[i])
        self._refresh_music_list()
        for i in sel:
            self._music_listbox.selection_set(i + 1)

    def _refresh_music_list(self) -> None:
        self._music_listbox.delete(0, "end")
        for path in self.music_files:
            self._music_listbox.insert("end", f"  ♪  {Path(path).name}")
        n = len(self.music_files)
        self._music_count_lbl.config(
            text=f"{n} song{'s' if n != 1 else ''}" if n else "No songs added"
        )

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------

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
                                    creationflags=_NO_WINDOW)

            if result.returncode == 0 and os.path.exists(tmp):
                # Must create PhotoImage on main thread; schedule it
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

    # ------------------------------------------------------------------
    # Settings callbacks
    # ------------------------------------------------------------------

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

    def _update_estimate(self) -> None:
        # Reads only from the duration cache (populated off-thread during
        # validation) so it never blocks the UI with ffprobe. Videos whose
        # duration isn't known yet fall back to the photo duration.
        dur = max(0.5, self.photo_dur.get())
        total = 0.0
        for p in self.media_files:
            if Path(p).suffix.lower() in IMAGE_EXTS:
                total += dur
            else:
                total += self._durations.get(p) or dur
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

    # ------------------------------------------------------------------
    # ffmpeg check
    # ------------------------------------------------------------------

    def _check_ffmpeg(self) -> None:
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True,
                           timeout=10, creationflags=_NO_WINDOW)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            messagebox.showerror(
                "ffmpeg Not Found",
                "ffmpeg was not found in your system PATH.\n\n"
                "Windows:  winget install ffmpeg\n"
                "macOS:    brew install ffmpeg\n"
                "Linux:    sudo apt install ffmpeg",
            )

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def _start_render(self) -> None:
        if not self.media_files:
            messagebox.showerror("Nothing to Render", "Please add at least one photo or video.")
            return
        if not self.output_path.get():
            messagebox.showerror("No Output Path", "Please set an output file path.")
            return

        # Stop any background validation so it doesn't compete with rendering
        self._validation_stop.set()

        # Separate invalid files so we can warn and skip them
        invalid = [p for p in self.media_files if p in self._invalid_files]
        files_to_render = [p for p in self.media_files if p not in self._invalid_files]

        if invalid:
            names = "\n".join(f"  \u2022 {Path(p).name}" for p in invalid[:10])
            if len(invalid) > 10:
                names += f"\n  \u2026 and {len(invalid) - 10} more"
            if not files_to_render:
                messagebox.showerror(
                    "No Valid Files",
                    f"All {len(invalid)} file(s) failed validation and cannot be rendered:\n\n{names}",
                )
                return
            if not messagebox.askyesno(
                "Invalid Files Will Be Skipped",
                f"{len(invalid)} file(s) cannot be processed and will be skipped:\n\n"
                + names
                + f"\n\nProceed with the remaining {len(files_to_render)} file(s)?",
            ):
                return

        if os.path.exists(self.output_path.get()):
            if not messagebox.askyesno(
                "File Exists",
                f"'{Path(self.output_path.get()).name}' already exists.\nOverwrite?"
            ):
                return

        # Resolve title image (validate path if enabled)
        title_image: str | None = None
        title_dur = max(0.5, self.title_image_dur.get())
        if self.use_title_image.get():
            tp = self.title_image_path.get()
            if not tp:
                messagebox.showerror("No Title Image", "Enable title image is checked but no image is selected.")
                return
            if not os.path.exists(tp):
                messagebox.showerror("Title Image Not Found", f"Title image not found:\n{tp}")
                return
            title_image = tp

        self._rendering = True
        self._render_btn.config(state="disabled")
        self._cancel_btn.config(state="normal")
        self._prog_var.set(0)
        threading.Thread(
            target=self._render_thread,
            args=(files_to_render, title_image, title_dur),
            daemon=True,
        ).start()

    def _cancel_render(self) -> None:
        self._rendering = False
        # Terminate all parallel clip workers
        with self._procs_lock:
            for proc in self._ffmpeg_procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
            self._ffmpeg_procs.clear()
        # Terminate concat / audio phase process
        if self._ffmpeg_proc:
            try:
                self._ffmpeg_proc.terminate()
            except Exception:
                pass
        self._set_status("Cancelled.")
        self._render_btn.config(state="normal")
        self._cancel_btn.config(state="disabled")

    def _render_thread(self, files: list[str], title_image: str | None, title_dur: float) -> None:
        error: str | None = None
        try:
            self._do_render(files, title_image, title_dur)
        except Exception as exc:
            error = str(exc)
        self.after(0, lambda: self._on_render_complete(error))

    def _do_render(self, files: list[str], title_image: str | None = None, title_dur: float = 5.0) -> None:
        photo_dur  = max(0.5, self.photo_dur.get())
        output     = self.output_path.get()
        fps        = self.fps.get()
        res        = RES_VALUES.get(self.resolution.get(), "1920:1080")
        has_music  = bool(self.music_files)

        # Parallelism: run N ffmpeg workers simultaneously, each with T threads.
        # Target: fully occupy all logical processors without over-subscribing.
        cpu       = os.cpu_count() or 4
        workers   = max(2, cpu // 4)          # e.g. 4 workers on 16-core
        tpt       = max(1, cpu // workers)    # threads per worker (e.g. 4)

        tmpdir:              str | None = None
        clips_concat_path:  str | None = None
        tmp_video:           str | None = None
        audio_tmp_to_delete: str | None = None

        try:
            # Build ordered list of (path, explicit_dur) for every clip.
            # explicit_dur=None means "use photo_dur for images / video length for videos".
            all_inputs: list[tuple[str, float | None]] = []
            if title_image:
                all_inputs.append((title_image, title_dur))
            for p in files:
                all_inputs.append((p, None))

            # Reuse durations cached during validation; probe (on this worker
            # thread, where blocking is fine) only for any still-unknown video.
            total_dur = title_dur if title_image else 0.0
            for p in files:
                if Path(p).suffix.lower() in IMAGE_EXTS:
                    total_dur += photo_dur
                else:
                    cached = self._durations.get(p)
                    total_dur += cached or (ffprobe_duration(p) or photo_dur)

            vf = (
                f"scale={res}:force_original_aspect_ratio=decrease,"
                f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"fps={fps},format=yuv420p"
            )

            # ----------------------------------------------------------
            # Phase 1 — convert each file to a numbered temp clip in
            # parallel.  User paths go directly to ffmpeg as argv (no
            # concat-file quoting issues).  Clips get clean numeric names.
            # ----------------------------------------------------------
            tmpdir = tempfile.mkdtemp()
            n      = len(all_inputs)
            clips  = [None] * n          # pre-allocated; workers fill by index
            done   = [0]                 # shared counter (protected by lock below)
            lock   = threading.Lock()

            self.after(0, lambda: self._set_status(
                f"Encoding {n} clips with {workers} parallel workers…"
            ))

            def encode_clip(i: int, path: str, clip_dur: float | None) -> None:
                if not self._rendering:
                    return
                clip = os.path.join(tmpdir, f"clip_{i:05d}.mp4")
                ext  = Path(path).suffix.lower()
                name = Path(path).name
                dur  = clip_dur if clip_dur is not None else photo_dur

                if ext in IMAGE_EXTS:
                    cmd = [
                        "ffmpeg", "-y",
                        "-loop", "1", "-t", f"{dur:.3f}",
                        "-i", path,
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                        "-threads", str(tpt), "-an", clip,
                    ]
                else:
                    cmd = [
                        "ffmpeg", "-y",
                        "-i", path,
                        "-vf", vf,
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                        "-threads", str(tpt), "-an", clip,
                    ]

                proc = subprocess.Popen(
                    cmd,
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=_NO_WINDOW,
                )
                with self._procs_lock:
                    self._ffmpeg_procs.append(proc)
                _, stderr = proc.communicate()
                with self._procs_lock:
                    try:
                        self._ffmpeg_procs.remove(proc)
                    except ValueError:
                        pass

                if proc.returncode != 0 and self._rendering:
                    raise RuntimeError(
                        f"Failed to process '{name}'.\n\nffmpeg output:\n"
                        + stderr[-800:]
                    )

                clips[i] = clip
                with lock:
                    done[0] += 1
                    count = done[0]
                pct = count / n * (75 if has_music else 85)
                self.after(0, lambda p=pct: self._prog_var.set(p))
                self.after(0, lambda c=count, nm=name: self._set_status(
                    f"Encoded {c}/{n}: {nm}"
                ))

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(encode_clip, i, p, d) for i, (p, d) in enumerate(all_inputs)]
                for fut in concurrent.futures.as_completed(futs):
                    if not self._rendering:
                        break
                    fut.result()  # re-raises any exception from encode_clip

            if not self._rendering:
                return

            # ----------------------------------------------------------
            # Phase 2 — concatenate all clips with stream-copy (instant,
            # no re-encoding). Clip paths are safe numeric names.
            # ----------------------------------------------------------
            ready_clips = [c for c in clips if c is not None]
            self.after(0, lambda k=len(ready_clips): self._set_status(
                f"Concatenating {k} clips…"
            ))

            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False,
                encoding="utf-8", newline="\n",
            ) as f:
                clips_concat_path = f.name
                for clip in ready_clips:
                    safe = clip.replace("\\", "/")
                    f.write(f"file '{safe}'\n")

            tmp_video = output + ".tmp_video.mp4"
            concat_cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", clips_concat_path,
                "-c", "copy",
                tmp_video,
            ]
            self._ffmpeg_proc = subprocess.Popen(
                concat_cmd,
                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                creationflags=_NO_WINDOW,
            )
            _, stderr = self._ffmpeg_proc.communicate()
            if self._ffmpeg_proc.returncode != 0 and self._rendering:
                raise RuntimeError(
                    "Failed to concatenate clips.\n\nffmpeg output:\n" + stderr[-800:]
                )

            self.after(0, lambda: self._prog_var.set(85 if has_music else 95))

            # ----------------------------------------------------------
            # Phase 3 — mix in audio (only when music files are present)
            # ----------------------------------------------------------
            if has_music:
                audio_path, audio_tmp_to_delete = self._prepare_audio(self.music_files)
                self.after(0, lambda: self._set_status("Mixing audio…"))
                loop_args = ["-stream_loop", "-1"] if self.loop_music.get() else []
                pass2 = [
                    "ffmpeg", "-y",
                    *loop_args, "-vn", "-i", audio_path,
                    "-i", tmp_video,
                    "-map", "1:v:0",
                    "-map", "0:a:0",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k",
                    "-shortest",
                    output,
                ]
                self._run_ffmpeg(pass2, total_dur, prog_start=85, prog_end=100)
            else:
                if os.path.exists(output):
                    os.remove(output)
                os.rename(tmp_video, output)
                tmp_video = None

        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
            for p in (clips_concat_path, audio_tmp_to_delete, tmp_video):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def _prepare_audio(self, music_files: list[str]) -> tuple[str, str | None]:
        """
        Returns (audio_path, temp_file_to_delete).
        - Single file: returns (original_path, None)  — nothing to clean up.
        - Multiple files: concatenates into a temp file and returns
          (temp_path, temp_path) so the caller knows to delete it.
        """
        if len(music_files) == 1:
            return music_files[0], None

        self.after(0, lambda: self._set_status("Preparing audio playlist…"))

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False,
            encoding="utf-8", newline="\n",
        ) as f:
            alist_path = f.name
            for path in music_files:
                safe = path.replace("\\", "/").replace("'", "'\\''")
                f.write(f"file '{safe}'\n")

        with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as _f:
            audio_out = _f.name
        try:
            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", alist_path,
                "-vn", "-c:a", "aac", "-b:a", "192k",
                audio_out,
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=300,
                                    creationflags=_NO_WINDOW)
            if result.returncode != 0:
                raise RuntimeError(
                    "Failed to concatenate audio files.\n\n"
                    + result.stderr.decode("utf-8", errors="replace")[-1000:]
                )
        finally:
            if os.path.exists(alist_path):
                os.remove(alist_path)

        return audio_out, audio_out

    def _run_ffmpeg(
        self,
        cmd: list[str],
        total_dur: float,
        prog_start: float,
        prog_end: float,
    ) -> None:
        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=_NO_WINDOW,
        )
        stderr_lines: list[str] = []
        assert self._ffmpeg_proc.stderr is not None

        for line in self._ffmpeg_proc.stderr:
            stderr_lines.append(line)
            if not self._rendering:
                break
            if "time=" in line:
                try:
                    ts = line.split("time=")[1].split()[0]
                    h, m, s = ts.split(":")
                    cur = int(h) * 3600 + int(m) * 60 + float(s)
                    frac = min(1.0, cur / total_dur) if total_dur > 0 else 0
                    pct = prog_start + frac * (prog_end - prog_start)
                    self.after(0, lambda p=pct: self._prog_var.set(p))
                    self.after(0, lambda c=cur, t=total_dur: self._set_status(
                        f"Rendering… {c:.1f}s / {t:.1f}s  ({c/t*100:.0f}%)"
                        if t > 0 else "Rendering…"
                    ))
                except (ValueError, IndexError):
                    pass

        self._ffmpeg_proc.wait()
        rc = self._ffmpeg_proc.returncode
        if rc != 0 and self._rendering:
            tail = "".join(stderr_lines[-40:])
            raise RuntimeError(f"ffmpeg exited with code {rc}.\n\nffmpeg output:\n{tail}")

    def _on_render_complete(self, error: str | None) -> None:
        was_rendering = self._rendering
        self._rendering = False
        self._render_btn.config(state="normal")
        self._cancel_btn.config(state="disabled")

        if error and was_rendering:
            self._set_status("Render failed.")
            messagebox.showerror("Render Failed", error)
        elif was_rendering:
            self._prog_var.set(100)
            self._set_status(f"Done!  Saved to: {self.output_path.get()}")
            messagebox.showinfo("Slideshow Created!",
                                f"Saved to:\n\n{self.output_path.get()}")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _set_status(self, msg: str) -> None:
        self._status_var.set(msg)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    main()
