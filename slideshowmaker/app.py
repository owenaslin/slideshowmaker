"""The main application window: state, UI construction, and base helpers.

Behavior is split across focused mixins (media, music, preview, settings,
ffmpeg setup, rendering); this class wires them together and builds the UI.
"""

import subprocess
import threading
import tkinter as tk
from tkinter import ttk

from . import theme
from .theme import (
    DARK_BG, PANEL_BG, BTN_BG, BTN_HOVER, ACCENT,
    TEXT, TEXT_DIM, GREEN, RED, LIST_BG, SEL_BG,
)
from .constants import RESOLUTIONS, PREVIEW_W, PREVIEW_H
from .widgets import make_hover, small_btn
from .media import MediaMixin
from .music import MusicMixin
from .preview import PreviewMixin
from .settings import SettingsMixin
from .ffmpeg_setup import FfmpegSetupMixin
from .rendering import RenderMixin


class SlideshowMaker(
    MediaMixin, MusicMixin, PreviewMixin, SettingsMixin,
    FfmpegSetupMixin, RenderMixin, tk.Tk,
):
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
        self.video_encoder = tk.StringVar(value="Auto")  # Auto | Hardware | Software
        self.loop_music   = tk.BooleanVar(value=True)
        self.mute_videos  = tk.BooleanVar(value=False)
        self.transition_type = tk.StringVar(value="Crossfade")
        self.transition_dur  = tk.DoubleVar(value=1.0)
        self.use_ken_burns   = tk.BooleanVar(value=True)
        self.use_blur_bg     = tk.BooleanVar(value=True)
        self.captions: dict[str, str] = {}
        self.use_ducking     = tk.BooleanVar(value=True)
        self.sync_to_beat    = tk.BooleanVar(value=False)
        self.fit_to_music    = tk.BooleanVar(value=False)
        self.cached_bpm      = 120.0

        self._ffmpeg_proc:  subprocess.Popen | None = None
        self._ffmpeg_procs: list[subprocess.Popen] = []   # parallel clip workers
        self._procs_lock    = threading.Lock()
        self._rendering     = False
        self._preview_photo: tk.PhotoImage | None = None  # keep ref alive
        self._preview_job:  str | None = None             # pending after() id
        self._drag_idx:     int | None = None             # row under the pointer mid-drag
        self._drag_start_y: int = 0                       # press Y, for click/drag threshold
        self._dragging:     bool = False                  # gesture promoted to a drag yet?
        self._drag_pending_click: int | None = None       # deferred collapse-to-one click
        self._invalid_files: set[str] = set()             # files ffprobe can't open
        self._validation_stop = threading.Event()         # set this to abort validation

        # Title image
        self.use_title_image  = tk.BooleanVar(value=False)
        self.title_image_path = tk.StringVar(value="")
        self.title_image_dur  = tk.DoubleVar(value=5.0)

        theme.apply_style(self)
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

        self._dur_scale = ttk.Scale(dur_row, from_=0.5, to=30.0, variable=self.photo_dur,
                                    orient="horizontal", command=self._on_dur_change)
        self._dur_scale.pack(side="left", fill="x", expand=True)

        entry_row = tk.Frame(parent, bg=PANEL_BG)
        entry_row.pack(fill="x", padx=14, pady=(4, 0))
        tk.Label(entry_row, text="Or type:", font=("Segoe UI", 8),
                 bg=PANEL_BG, fg=TEXT_DIM).pack(side="left")
        self._dur_entry = tk.Entry(entry_row, textvariable=self.photo_dur, width=6,
                                   bg=BTN_BG, fg=TEXT, insertbackground=TEXT,
                                   relief="flat", font=("Segoe UI", 9))
        self._dur_entry.pack(side="left", padx=4)
        self._dur_entry.bind("<Return>", self._on_dur_entry)
        self._dur_entry.bind("<FocusOut>", self._on_dur_entry)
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

        lbl("Encoder:")
        ttk.Combobox(parent, textvariable=self.video_encoder,
                     values=["Auto", "Hardware", "Software"], state="readonly", width=12,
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
                        command=self._update_estimate,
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
        title_dur_entry = tk.Entry(title_dur_row, textvariable=self.title_image_dur, width=5,
                                   bg=BTN_BG, fg=TEXT, insertbackground=TEXT,
                                   relief="flat", font=("Segoe UI", 9))
        title_dur_entry.pack(side="left", padx=4)
        title_dur_entry.bind("<Return>", self._on_title_dur_entry)
        title_dur_entry.bind("<FocusOut>", self._on_title_dur_entry)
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

        ttk.Checkbutton(parent, text="Fit photo durations to music length",
                        variable=self.fit_to_music,
                        command=self._on_fit_to_music_toggle,
                        ).pack(padx=14, anchor="w", pady=(6, 0))

        ttk.Checkbutton(parent, text="Sync photo transitions to music beat",
                        variable=self.sync_to_beat,
                        command=self._on_sync_to_beat_toggle,
                        ).pack(padx=14, anchor="w", pady=(6, 0))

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
    # Base helpers shared by the mixins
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
