#!/usr/bin/env python3
"""
Video Slideshow Maker
Creates a video slideshow from photos, videos, and a music playlist.

Requirements:
  - Python 3.8+  (standard library only)
  - ffmpeg installed and available in PATH
    Windows: winget install ffmpeg
    macOS:   brew install ffmpeg
    Linux:   sudo apt install ffmpeg
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import ctypes
import subprocess
import os
import shutil
import threading
import tempfile
import glob as _glob
import concurrent.futures
from pathlib import Path


def _find_and_patch_ffmpeg_path() -> None:
    """Add ffmpeg to PATH if installed via winget but not yet on PATH."""
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, timeout=5)
        return
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        pass

    winget_base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    for match in _glob.glob(os.path.join(winget_base, "**", "bin", "ffmpeg.exe"), recursive=True):
        os.environ["PATH"] = os.path.dirname(match) + os.pathsep + os.environ.get("PATH", "")
        return

    for d in [
        os.path.join(os.path.expanduser("~"), ".slideshow_maker_bin"),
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

# Above this many clips, crossfade transitions are built with a two-level
# chunked xfade instead of one giant filter graph (which hangs at scale).
TRANSITION_CHUNK = 30


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def ffprobe_duration(path: str) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=15,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def ffprobe_has_audio(path: str) -> bool:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet",
             "-show_entries", "stream=codec_type",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=15,
        )
        return "audio" in r.stdout
    except Exception:
        return False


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

        # HiDPI: sync Tk's font scaling to this monitor so point-sized fonts
        # render crisply and at the right physical size (awareness is enabled in
        # the entry point, before this window exists).
        dpi = self.winfo_fpixels("1i")          # px per inch on this monitor
        self._scale = dpi / 96.0                # 1.0 @100%, 1.5 @150%
        self.tk.call("tk", "scaling", dpi / 72.0)

        self.title("Video Slideshow Maker")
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
        self.transition_type = tk.StringVar(value="Crossfade")
        self.transition_dur  = tk.DoubleVar(value=1.0)
        self.use_ken_burns   = tk.BooleanVar(value=True)
        self.use_blur_bg     = tk.BooleanVar(value=True)
        self.captions: dict[str, str] = {}
        self.use_ducking     = tk.BooleanVar(value=True)
        self.sync_to_beat    = tk.BooleanVar(value=False)
        self.cached_bpm      = 120.0

        self._ffmpeg_proc:  subprocess.Popen | None = None
        self._ffmpeg_procs: list[subprocess.Popen] = []   # parallel clip workers
        self._procs_lock    = threading.Lock()
        self._rendering     = False
        self._preview_photo: tk.PhotoImage | None = None  # keep ref alive
        self._preview_job:  str | None = None             # pending after() id
        self._drag_idx:     int | None = None
        self._invalid_files: set[str] = set()             # files ffprobe can't open
        self._validation_stop = threading.Event()         # set this to abort validation

        # Title image
        self.use_title_image  = tk.BooleanVar(value=False)
        self.title_image_path = tk.StringVar(value="")
        self.title_image_dur  = tk.DoubleVar(value=5.0)

        self._apply_style()
        self._build_ui()
        self._size_and_center()
        self.after(200, self._check_ffmpeg)

    def _size_and_center(self) -> None:
        """Pick a window size proportional to the actual screen (capped at the
        comfortable max, DPI-scaled) and center it so it fits a 13" laptop."""
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(int(sw * 0.92), int(1150 * self._scale))
        h = min(int(sh * 0.90), int(760 * self._scale))   # 0.90 leaves room for taskbar
        x = (sw - w) // 2
        y = max(0, (sh - h) // 2 - int(20 * self._scale))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(int(820 * self._scale), int(540 * self._scale))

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
        hdr = tk.Frame(self, bg=PANEL_BG, pady=6, padx=16)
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
        frame = tk.Frame(parent, bg=PANEL_BG, height=int((PREVIEW_H + 20) * self._scale))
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

        # Caption Entry UI
        tk.Label(info_frame, text="Slide Text Caption:", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(anchor="w", pady=(6, 0))
        self._caption_var = tk.StringVar()
        self._caption_entry = tk.Entry(
            info_frame, textvariable=self._caption_var,
            bg=BTN_BG, fg=TEXT, insertbackground=TEXT,
            relief="flat", font=("Segoe UI", 9),
        )
        self._caption_entry.pack(fill="x", padx=(0, 14), pady=(2, 0))
        self._caption_var.trace_add("write", self._on_caption_change)

    # ---- Right panel: settings + music playlist --------------------------

    def _build_right_panel(self, parent: tk.Frame) -> None:
        right = tk.Frame(parent, bg=PANEL_BG, width=int(300 * self._scale))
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

        # ---- Transitions & Effects ----
        section("Transitions & Effects")
        lbl("Transition type:")
        trans_cb = ttk.Combobox(parent, textvariable=self.transition_type,
                                values=["None (Cut)", "Crossfade", "Dip to Black"], state="readonly", width=28)
        trans_cb.pack(padx=14, anchor="w", pady=(2, 0))
        trans_cb.bind("<<ComboboxSelected>>", lambda _: self._update_estimate())

        lbl("Transition duration:")
        trans_dur_row = tk.Frame(parent, bg=PANEL_BG)
        trans_dur_row.pack(fill="x", padx=14, pady=(2, 0))

        self._trans_dur_lbl = tk.Label(trans_dur_row, text="1.0 s", width=6,
                                       font=("Segoe UI", 11, "bold"), bg=PANEL_BG, fg=TEXT)
        self._trans_dur_lbl.pack(side="right")

        ttk.Scale(trans_dur_row, from_=0.1, to=3.0, variable=self.transition_dur,
                  orient="horizontal", command=self._on_trans_dur_change,
                  ).pack(side="left", fill="x", expand=True)

        ttk.Checkbutton(parent, text="Enable Ken Burns (pan & zoom)",
                        variable=self.use_ken_burns).pack(padx=14, anchor="w", pady=(8, 0))

        ttk.Checkbutton(parent, text="Blurry background fit",
                        variable=self.use_blur_bg).pack(padx=14, anchor="w", pady=(8, 0))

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

        ttk.Checkbutton(parent, text="Auto-duck music during videos",
                        variable=self.use_ducking).pack(padx=14, anchor="w", pady=(6, 0))

        ttk.Checkbutton(parent, text="Sync photo transitions to music beat",
                        variable=self.sync_to_beat,
                        command=lambda: self._update_estimate()).pack(padx=14, anchor="w", pady=(6, 0))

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

        tk.Frame(parent, bg=PANEL_BG, height=10).pack()  # bottom padding

    # ---- Bottom bar ------------------------------------------------------

    def _build_bottom(self) -> None:
        bottom = tk.Frame(self, bg=DARK_BG)
        bottom.pack(fill="x", padx=10, pady=(0, 10))

        self._prog_var = tk.DoubleVar(value=0)
        self._progress = ttk.Progressbar(bottom, variable=self._prog_var, maximum=100)
        self._progress.pack(fill="x")
        self._busy = False

        self._status_var = tk.StringVar(value="Ready — add media files to get started.")
        tk.Label(bottom, textvariable=self._status_var,
                 font=("Segoe UI", 9), bg=DARK_BG, fg=TEXT_DIM, anchor="w",
                 ).pack(fill="x", pady=(2, 6))

        btn_row = tk.Frame(bottom, bg=DARK_BG)
        btn_row.pack(fill="x")

        self._render_btn = tk.Button(
            btn_row, text="▶   Create Slideshow", command=self._start_render,
            bg=ACCENT, fg="white", relief="flat", padx=24, pady=8,
            font=("Segoe UI", 12, "bold"), cursor="hand2",
            activebackground="#8a80ff", activeforeground="white",
        )
        self._render_btn.pack(side="left")
        make_hover(self._render_btn, ACCENT, "#8a80ff")

        self._cancel_btn = tk.Button(
            btn_row, text="Cancel", command=self._cancel_render,
            bg="#6a2020", fg="white", relief="flat", padx=16, pady=8,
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
                capture_output=True, timeout=5,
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
        self._update_cached_bpm_async()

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
            result = subprocess.run(cmd, capture_output=True, timeout=20)

            if result.returncode == 0 and os.path.exists(tmp):
                # Must create PhotoImage on main thread; schedule it
                self.after(0, lambda t=tmp, p=path: self._apply_preview(t, p))
            else:
                self.after(0, lambda: self._preview_lbl.config(
                    image="", text="No preview\navailable"))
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

    # ------------------------------------------------------------------
    # ffmpeg check
    # ------------------------------------------------------------------

    def _check_ffmpeg(self) -> None:
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, timeout=10)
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
            if not self._probe_file(tp):
                messagebox.showerror("Invalid Title Image", f"The title image file could not be parsed as a valid image:\n{tp}")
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
        self._set_busy(False)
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
        filter_script_path: str | None = None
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

            total_dur = (title_dur if title_image else 0.0) + sum(
                photo_dur if Path(p).suffix.lower() in IMAGE_EXTS
                else (ffprobe_duration(p) or photo_dur)
                for p in files
            )

            # If transitions are enabled, reduce total_dur accordingly
            if self.transition_type.get() != "None (Cut)":
                num_clips = len(all_inputs)
                num_trans = max(0, num_clips - 1)
                
                durs = []
                if title_image:
                    durs.append(title_dur)
                for p in files:
                    if Path(p).suffix.lower() in IMAGE_EXTS:
                        # Use beat synced duration if checked
                        dur_val = photo_dur
                        if self.sync_to_beat.get() and self.music_files:
                            beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                            multiples = round(dur_val / beat_len)
                            dur_val = max(1, multiples) * beat_len
                        durs.append(dur_val)
                    else:
                        durs.append(ffprobe_duration(p) or photo_dur)
                        
                t_dur = self.transition_dur.get()
                if durs:
                    min_dur = min(durs)
                    t_dur = min(t_dur, min_dur / 2.0)
                total_dur = sum(durs) - num_trans * t_dur

            # ----------------------------------------------------------
            # Phase 1 — convert each file to a numbered temp clip in
            # parallel.  User paths go directly to ffmpeg as argv.
            # Every clip is generated with video and audio streams.
            # ----------------------------------------------------------
            tmpdir = tempfile.mkdtemp()
            n      = len(all_inputs)
            clips  = [None] * n          # pre-allocated; workers fill by index
            done   = [0]                 # shared counter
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
                dur = clip_dur if clip_dur is not None else photo_dur
                # Sync photo duration to music BPM if checked (skip for title image which has explicit clip_dur)
                if ext in IMAGE_EXTS and clip_dur is None and self.sync_to_beat.get() and self.music_files:
                    beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                    multiples = round(dur / beat_len)
                    dur = max(1, multiples) * beat_len

                d_frames = int(dur * float(fps))
                rw, rh = res.split(":")

                # Build the video filter pipeline dynamically for this clip
                if ext in IMAGE_EXTS:
                    if self.use_ken_burns.get():
                        # Ken Burns Zoom/Pan requires zoompan filter.
                        # Scale/pad first to target size to maintain aspect ratio, then zoompan
                        if self.use_blur_bg.get():
                            vf_prefix = (
                                f"split[s0][s1];"
                                f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                                f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                                f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2[composite];"
                                f"[composite]zoompan=z='min(zoom+0.001,1.3)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={d_frames}:s={rw}x{rh}:fps={fps}"
                            )
                        else:
                            vf_prefix = (
                                f"scale={rw}:{rh}:force_original_aspect_ratio=decrease,"
                                f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black,"
                                f"zoompan=z='min(zoom+0.001,1.3)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={d_frames}:s={rw}x{rh}:fps={fps}"
                            )
                    else:
                        # Plain image (No Ken Burns)
                        if self.use_blur_bg.get():
                            vf_prefix = (
                                f"split[s0][s1];"
                                f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                                f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                                f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2"
                            )
                        else:
                            vf_prefix = (
                                f"scale={res}:force_original_aspect_ratio=decrease,"
                                f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black"
                            )
                else:
                    # Video clip
                    if self.use_blur_bg.get():
                        vf_prefix = (
                            f"split[s0][s1];"
                            f"[s0]scale={rw}:{rh}:force_original_aspect_ratio=increase,crop={rw}:{rh},boxblur=20[bg];"
                            f"[s1]scale={rw}:{rh}:force_original_aspect_ratio=decrease[fg];"
                            f"[bg][fg]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2"
                        )
                    else:
                        vf_prefix = (
                            f"scale={res}:force_original_aspect_ratio=decrease,"
                            f"pad={res}:(ow-iw)/2:(oh-ih)/2:color=black"
                        )

                # Add caption overlay if present
                caption = self.captions.get(path, "")
                if caption:
                    arial_font = "C:/Windows/Fonts/arial.ttf"
                    font_arg = f":fontfile='{arial_font}'" if os.path.exists(arial_font) else ""
                    caption_esc = caption.replace("'", "'\\''").replace(":", "\\:")
                    drawtext_filter = f"drawtext=text='{caption_esc}':x=(w-text_w)/2:y=h-100:fontsize=36:fontcolor=white{font_arg}:box=1:boxcolor=black@0.4:boxborderw=10"
                    vf = f"{vf_prefix},{drawtext_filter},fps={fps},format=yuv420p"
                else:
                    vf = f"{vf_prefix},fps={fps},format=yuv420p"

                # Set command inputs and mapping (adding silent audio where necessary)
                has_audio = (ext not in IMAGE_EXTS) and (not self.mute_videos.get()) and ffprobe_has_audio(path)

                if ext in IMAGE_EXTS:
                    if self.use_ken_burns.get():
                        # For Ken Burns zoompan to function, pass a single frame input and let zoompan generate the frames
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k",
                            "-preset", "ultrafast", "-crf", "23",
                            "-threads", str(tpt), clip,
                        ]
                    else:
                        cmd = [
                            "ffmpeg", "-y",
                            "-loop", "1", "-t", f"{dur:.3f}",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k",
                            "-preset", "ultrafast", "-crf", "23",
                            "-threads", str(tpt), clip,
                        ]
                else:
                    # Video clip
                    if has_audio:
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "0:a:0",
                            "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k",
                            "-preset", "ultrafast", "-crf", "23",
                            "-threads", str(tpt), clip,
                        ]
                    else:
                        cmd = [
                            "ffmpeg", "-y",
                            "-i", path,
                            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                            "-vf", vf,
                            "-map", "0:v:0", "-map", "1:a:0",
                            "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k",
                            "-preset", "ultrafast", "-crf", "23",
                            "-threads", str(tpt), clip,
                        ]

                proc = subprocess.Popen(
                    cmd,
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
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
            # Phase 2 — concatenate all clips. 
            # If transition_type is None, stream-copy (instant, no re-encoding).
            # Otherwise, use xfade filter script and re-encode.
            # ----------------------------------------------------------
            ready_clips = [c for c in clips if c is not None]
            tmp_video = output + ".tmp_video.mp4"

            if self.transition_type.get() == "None (Cut)":
                self.after(0, lambda k=len(ready_clips): self._set_status(
                    f"Concatenating {k} clips…"
                ))
                self.after(0, lambda: self._set_busy(True))

                with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False,
                    encoding="utf-8", newline="\n",
                ) as f:
                    clips_concat_path = f.name
                    for clip in ready_clips:
                        safe = clip.replace("\\", "/")
                        f.write(f"file '{safe}'\n")

                concat_cmd = [
                    "ffmpeg", "-y",
                    "-f", "concat", "-safe", "0", "-i", clips_concat_path,
                    "-map", "0",
                    "-c", "copy",
                    tmp_video,
                ]
                self._ffmpeg_proc = subprocess.Popen(
                    concat_cmd,
                    stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace",
                )
                _, stderr = self._ffmpeg_proc.communicate()
                self.after(0, lambda: self._set_busy(False))
                if self._ffmpeg_proc.returncode != 0 and self._rendering:
                    raise RuntimeError(
                        "Failed to concatenate clips.\n\nffmpeg output:\n" + stderr[-800:]
                    )
            else:
                # With transitions (Crossfade or Dip to Black)
                trans_name = "fade" if self.transition_type.get() == "Crossfade" else "fadeblack"
                
                # Get list of durations for all ready clips to compute offsets
                durs = []
                if title_image:
                    durs.append(title_dur)
                for p in files:
                    if Path(p).suffix.lower() in IMAGE_EXTS:
                        dur_val = photo_dur
                        if self.sync_to_beat.get() and self.music_files:
                            beat_len = 60.0 / getattr(self, "cached_bpm", 120.0)
                            multiples = round(dur_val / beat_len)
                            dur_val = max(1, multiples) * beat_len
                        durs.append(dur_val)
                    else:
                        durs.append(ffprobe_duration(p) or photo_dur)
                
                # Cap transition duration to at most half of the duration of the shortest clip
                t_dur = self.transition_dur.get()
                if durs:
                    min_dur = min(durs)
                    t_dur = min(t_dur, min_dur / 2.0)

                n = len(ready_clips)
                ps = 75 if has_music else 85
                pe = 85 if has_music else 95

                if n <= 1:
                    # Only one clip — nothing to crossfade; pass it through.
                    self.after(0, lambda: self._set_status("Finalizing video…"))
                    self._encode_xfade_segment(
                        ["clip_00000.mp4"], durs[:1], t_dur, trans_name,
                        tmp_video.replace("\\", "/"), tmpdir,
                        threads=os.cpu_count() or 4,
                    )
                elif n <= TRANSITION_CHUNK:
                    # Small enough for a single xfade graph (smooth progress).
                    self.after(0, lambda k=n: self._set_status(
                        f"Concatenating {k} clips with transitions…"
                    ))
                    filt, out_v, out_a = self._build_xfade_filter(n, durs, t_dur, trans_name)
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", delete=False,
                        encoding="utf-8", newline="\n",
                    ) as sf:
                        filter_script_path = sf.name
                        sf.write(filt)
                    inputs = []
                    for i in range(n):
                        inputs.extend(["-i", f"clip_{i:05d}.mp4"])
                    concat_cmd = [
                        "ffmpeg", "-y", *inputs,
                        "-filter_complex_script", filter_script_path.replace("\\", "/"),
                        "-map", out_v, "-map", out_a,
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                        "-c:a", "aac", "-b:a", "192k",
                        tmp_video.replace("\\", "/"),
                    ]
                    self._run_ffmpeg(concat_cmd, total_dur=total_dur,
                                     prog_start=ps, prog_end=pe, cwd=tmpdir)
                else:
                    # Two-level crossfade for large slideshows: a single xfade
                    # graph over hundreds of clips is impractically slow/heavy, so
                    # crossfade within evenly-sized chunks (in parallel), then
                    # crossfade the chunk-segments together. Every boundary stays
                    # a crossfade and no graph is deeper than ~chunk size.
                    # Balance the two levels so neither xfade graph is deep:
                    # ~sqrt(n) segments of ~sqrt(n) clips each. A deep xfade chain
                    # buffers many decoded inputs in RAM, so we also build the
                    # segments sequentially (not in parallel) to cap memory use —
                    # parallel deep chains can exhaust system RAM.
                    J = max(2, round(n ** 0.5))
                    base, rem = divmod(n, J)
                    sizes = [base + 1] * rem + [base] * (J - rem)
                    bounds, start = [], 0
                    for s in sizes:
                        bounds.append((start, start + s))
                        start += s

                    seg_files = [f"seg_{j:03d}.mp4" for j in range(J)]

                    # ---- Level 1: encode each chunk-segment (sequentially) ----
                    # Each segment encode is opaque (no per-frame progress), so
                    # animate a 'working' bar and show a discrete N/J counter.
                    # Probe each segment's ACTUAL duration afterward — the level-2
                    # crossfades are placed from these offsets, and even sub-frame
                    # drift from the computed estimate makes the seams stutter.
                    pmid = ps + 0.5 * (pe - ps)
                    cpu_threads = os.cpu_count() or 4
                    seg_durs: list[float] = []
                    self.after(0, lambda: self._set_busy(True))
                    for j in range(J):
                        if not self._rendering:
                            self.after(0, lambda: self._set_busy(False))
                            return
                        a, b = bounds[j]
                        self.after(0, lambda c=j + 1, jj=J: self._set_status(
                            f"Building transition segment {c}/{jj}…"
                        ))
                        self._encode_xfade_segment(
                            [f"clip_{i:05d}.mp4" for i in range(a, b)],
                            durs[a:b], t_dur, trans_name,
                            seg_files[j], tmpdir, threads=cpu_threads,
                        )
                        actual = ffprobe_duration(os.path.join(tmpdir, seg_files[j]))
                        seg_durs.append(actual or (sum(durs[a:b]) - (b - a - 1) * t_dur))
                    self.after(0, lambda: self._set_busy(False))

                    if not self._rendering:
                        return

                    # ---- Level 2: crossfade the segments together ----
                    self.after(0, lambda jj=J: self._set_status(
                        f"Joining {jj} segments with transitions…"
                    ))
                    filt, out_v, out_a = self._build_xfade_filter(J, seg_durs, t_dur, trans_name)
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".txt", delete=False,
                        encoding="utf-8", newline="\n",
                    ) as sf:
                        filter_script_path = sf.name
                        sf.write(filt)
                    inputs = []
                    for seg in seg_files:
                        inputs.extend(["-i", seg])
                    concat_cmd = [
                        "ffmpeg", "-y", *inputs,
                        "-filter_complex_script", filter_script_path.replace("\\", "/"),
                        "-map", out_v, "-map", out_a,
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                        "-c:a", "aac", "-b:a", "192k",
                        tmp_video.replace("\\", "/"),
                    ]
                    self._run_ffmpeg(concat_cmd, total_dur=total_dur,
                                     prog_start=pmid, prog_end=pe, cwd=tmpdir)

            self.after(0, lambda: self._prog_var.set(85 if has_music else 95))

            # ----------------------------------------------------------
            # Phase 3 — mix in audio (only when music files are present)
            # ----------------------------------------------------------
            if has_music:
                audio_path, audio_tmp_to_delete = self._prepare_audio(self.music_files)
                self.after(0, lambda: self._set_status("Mixing audio…"))
                loop_args = ["-stream_loop", "-1"] if self.loop_music.get() else []
                
                # Check if we should apply ducking
                if self.use_ducking.get() and not self.mute_videos.get():
                    # Duck music [0:a] when video audio [1:a] has sound, then mix them
                    filter_str = "[0:a][1:a]sidechaincompress=threshold=0.05:ratio=20:attack=15:release=1000[music_ducked]; [music_ducked][1:a]amix=inputs=2:duration=first:dropout_transition=2[a]"
                else:
                    # Plain mix
                    filter_str = "[0:a][1:a]amix=inputs=2:duration=first:dropout_transition=2[a]"

                pass2 = [
                    "ffmpeg", "-y",
                    *loop_args, "-vn", "-i", audio_path,
                    "-i", tmp_video,
                    "-filter_complex", filter_str,
                    "-map", "1:v:0",
                    "-map", "[a]",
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
            for p in (clips_concat_path, filter_script_path, audio_tmp_to_delete, tmp_video):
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
            self.after(0, lambda: self._set_busy(True))
            result = subprocess.run(cmd, capture_output=True, timeout=300)
            if result.returncode != 0:
                raise RuntimeError(
                    "Failed to concatenate audio files.\n\n"
                    + result.stderr.decode("utf-8", errors="replace")[-1000:]
                )
        finally:
            self.after(0, lambda: self._set_busy(False))
            if os.path.exists(alist_path):
                os.remove(alist_path)

        return audio_out, audio_out

    def _run_ffmpeg(
        self,
        cmd: list[str],
        total_dur: float,
        prog_start: float,
        prog_end: float,
        cwd: str | None = None,
    ) -> None:
        self._ffmpeg_proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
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

    def _build_xfade_filter(self, n: int, durs: list[float], t_dur: float,
                            trans_name: str) -> tuple[str, str, str]:
        """Build an n-input xfade + acrossfade chain. Returns
        (filter_text, out_video_label, out_audio_label). Input i is referenced as
        [i:v]/[i:a]; offsets accumulate from the per-input durations."""
        lines: list[str] = []
        last_v, last_a = "[0:v]", "[0:a]"
        offset = durs[0] - t_dur
        for i in range(1, n):
            nv, na = f"[v{i-1}]", f"[a{i-1}]"
            lines.append(
                f"{last_v}[{i}:v]xfade=transition={trans_name}:"
                f"duration={t_dur:.3f}:offset={offset:.3f}{nv};"
            )
            lines.append(f"{last_a}[{i}:a]acrossfade=duration={t_dur:.3f}{na};")
            last_v, last_a = nv, na
            offset += durs[i] - t_dur
        return "\n".join(lines), last_v, last_a

    def _encode_xfade_segment(self, input_files: list[str], durs: list[float],
                              t_dur: float, trans_name: str, out_file: str,
                              cwd: str, threads: int) -> None:
        """Crossfade input_files (relative to cwd) into out_file with one bounded
        xfade graph. Runs synchronously, tracks the process for cancellation, and
        raises RuntimeError on ffmpeg failure. A lone input is copied through."""
        n = len(input_files)
        script_path: str | None = None
        if n <= 1:
            cmd = ["ffmpeg", "-y", "-i", input_files[0], "-c", "copy", out_file]
        else:
            filt, out_v, out_a = self._build_xfade_filter(n, durs, t_dur, trans_name)
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False,
                encoding="utf-8", newline="\n",
            ) as sf:
                script_path = sf.name
                sf.write(filt)
            inputs: list[str] = []
            for f in input_files:
                inputs.extend(["-i", f])
            cmd = [
                "ffmpeg", "-y", *inputs,
                "-filter_complex_script", script_path.replace("\\", "/"),
                "-map", out_v, "-map", out_a,
                # Near-lossless intermediate: these segments are re-encoded again
                # at the level-2 join, so keep this generation visually lossless
                # to avoid softening the final picture.
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
                "-c:a", "aac", "-b:a", "192k",
                "-threads", str(threads), out_file,
            ]
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd,
                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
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
                    "Failed to build transition segment.\n\nffmpeg output:\n"
                    + (stderr or "")[-800:]
                )
        finally:
            if script_path and os.path.exists(script_path):
                try:
                    os.remove(script_path)
                except OSError:
                    pass

    def _on_render_complete(self, error: str | None) -> None:
        was_rendering = self._rendering
        self._rendering = False
        self._set_busy(False)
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

    def _set_busy(self, on: bool) -> None:
        """Toggle the progress bar between an animated 'working' marquee
        (indeterminate — for phases with no measurable progress) and normal
        determinate progress. Must be called on the main thread."""
        if on == self._busy:
            return
        self._busy = on
        try:
            if on:
                self._progress.config(mode="indeterminate")
                self._progress.start(12)
            else:
                self._progress.stop()
                self._progress.config(mode="determinate")
        except tk.TclError:
            pass

    def _on_caption_change(self, *_) -> None:
        sel = self._listbox.curselection()
        if not sel:
            return
        path = self.media_files[sel[0]]
        self.captions[path] = self._caption_var.get()

    def _estimate_bpm(self, audio_path: str) -> float:
        try:
            cmd = [
                "ffmpeg", "-y",
                "-ss", "20", "-t", "30",
                "-i", audio_path,
                "-ac", "1", "-ar", "8000",
                "-f", "s16le", "-",
            ]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                stdout, _ = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, _ = proc.communicate()
                
            if proc.returncode != 0 or not stdout:
                return 120.0
            
            import struct
            data = stdout
            samples = [struct.unpack("<h", data[i:i+2])[0] for i in range(0, len(data), 2)]
            
            if not samples:
                return 120.0
                
            window_size = 400
            envelope = []
            for i in range(0, len(samples), window_size):
                chunk = samples[i:i+window_size]
                if not chunk:
                    break
                energy = sum(abs(x) for x in chunk) / len(chunk)
                envelope.append(energy)
                
            n = len(envelope)
            if n < 10:
                return 120.0
                
            min_lag = 6   # ~200 BPM
            max_lag = 24  # ~50 BPM
            
            best_lag = 12
            max_corr = -1.0
            
            mean_env = sum(envelope) / n
            centered = [x - mean_env for x in envelope]
            
            for lag in range(min_lag, max_lag + 1):
                corr = 0.0
                count = 0
                for i in range(n - lag):
                    corr += centered[i] * centered[i + lag]
                    count += 1
                if count > 0:
                    corr /= count
                if corr > max_corr:
                    max_corr = corr
                    best_lag = lag
            
            beat_duration = best_lag * 0.05
            bpm = 60.0 / beat_duration
            
            while bpm < 80:
                bpm *= 2
            while bpm > 160:
                bpm /= 2
                
            return bpm
        except Exception:
            return 120.0

    def _update_cached_bpm_async(self) -> None:
        if not self.music_files:
            self.cached_bpm = 120.0
            self.after(0, self._update_estimate)
            return
            
        def _run():
            try:
                bpm = self._estimate_bpm(self.music_files[0])
                self.cached_bpm = bpm
            except Exception:
                self.cached_bpm = 120.0
            self.after(0, self._update_estimate)
            
        threading.Thread(target=_run, daemon=True).start()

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


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _enable_dpi_awareness() -> None:
    """Tell Windows this process is DPI-aware so the UI isn't bitmap-stretched
    (blurry) on a scaled HiDPI display. Must run before any Tk window exists.
    No-op / harmless on non-Windows platforms."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor v2
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()     # legacy fallback
        except (AttributeError, OSError):
            pass


if __name__ == "__main__":
    _enable_dpi_awareness()
    app = SlideshowMaker()
    app.mainloop()
