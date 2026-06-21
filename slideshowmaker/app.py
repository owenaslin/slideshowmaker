"""The main application window: state, UI construction, and base helpers.

Behavior is split across focused mixins (media, music, preview, settings,
ffmpeg setup, rendering); this class wires them together and builds the UI.
The look follows the "Slideshow Maker" design hand-off: a violet-accented dark
shell with a header bar, a media browser beside a tabbed settings panel, an
inspector strip, and an action footer.
"""

import subprocess
import threading
import tkinter as tk
from tkinter import ttk

from . import theme
from .theme import (
    DARK_BG, PANEL_BG, SETTINGS_BG, CARD_BG, INPUT_BG, BTN_BG, BORDER, DIVIDER,
    ACCENT, ACCENT2, ACCENT_SOFT, ACCENT_SOFT_BORDER, ACCENT_SOFT_TEXT,
    ACCENT_SEL, TEXT, TEXT_MID, TEXT_BODY, TEXT_DIM, TEXT_DIMMER, TEXT_FAINT,
    GREEN, RED,
)
from .constants import RESOLUTIONS, RES_VALUES
from .ffmpeg_utils import QUALITY_TIERS
from .widgets import button, set_button_state, Checkbox, round_rect, add_tooltip
from .mediaview import MediaView
from .media import MediaMixin
from .music import MusicMixin
from .preview import PreviewMixin
from .settings import SettingsMixin
from .ffmpeg_setup import FfmpegSetupMixin
from .rendering import RenderMixin
from .project import ProjectMixin

_TABS = ("Timing", "Video", "Transitions", "Audio", "Output")


class SlideshowMaker(
    MediaMixin, MusicMixin, PreviewMixin, SettingsMixin,
    FfmpegSetupMixin, RenderMixin, ProjectMixin, tk.Tk,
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
        self._media_clipboard: list[str] = []   # files held by Cut, awaiting Paste
        self.output_path  = tk.StringVar()
        self.photo_dur    = tk.DoubleVar(value=4.0)
        self.resolution   = tk.StringVar(value=RESOLUTIONS[0])
        self.fps          = tk.StringVar(value="30")
        self.video_encoder = tk.StringVar(value="Auto")  # Auto | Hardware | Software
        self.video_quality = tk.StringVar(value="Balanced")  # Fast | Balanced | High quality
        self.loop_music   = tk.BooleanVar(value=True)
        self.fade_music_out = tk.BooleanVar(value=True)   # fade music at the end
        self.fade_music_dur = tk.DoubleVar(value=3.0)     # fade length, seconds
        self.crossfade_songs = tk.BooleanVar(value=True)  # blend between songs
        self.crossfade_songs_dur = tk.DoubleVar(value=2.0)
        self.mute_videos  = tk.BooleanVar(value=False)
        self.transition_type = tk.StringVar(value="Crossfade")
        self.transition_dur  = tk.DoubleVar(value=1.0)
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
        self._invalid_files: set[str] = set()             # files ffprobe can't open
        self._validation_stop = threading.Event()         # set this to abort validation

        # Title image
        self.use_title_image  = tk.BooleanVar(value=False)
        self.title_image_path = tk.StringVar(value="")
        self.title_image_dur  = tk.DoubleVar(value=5.0)

        theme.init_fonts(self)
        theme.apply_style(self)
        self._build_ui()
        self._bind_shortcuts()
        self._size_and_center()
        self.after(200, self._check_ffmpeg)

    def _bind_shortcuts(self) -> None:
        """Wire the media-list keyboard shortcuts the toolbar tooltips advertise
        (Ctrl+X / Ctrl+V). Bound app-wide, but skipped while focus is in a text
        field so Ctrl+X / Ctrl+V there still cut/paste *text* as usual."""
        self.bind_all("<Control-x>", lambda e: self._media_shortcut(e, self._cut_selected))
        self.bind_all("<Control-X>", lambda e: self._media_shortcut(e, self._cut_selected))
        self.bind_all("<Control-v>", lambda e: self._media_shortcut(e, self._paste_clipboard))
        self.bind_all("<Control-V>", lambda e: self._media_shortcut(e, self._paste_clipboard))

    def _media_shortcut(self, event, action):
        # In an editable text widget, let the widget's own cut/paste win.
        if isinstance(event.widget, (tk.Entry, tk.Text)):
            return
        action()
        return "break"

    def _size_and_center(self) -> None:
        """Pick a window size proportional to the actual screen (capped at the
        comfortable max, DPI-scaled) and center it so it fits a 13" laptop."""
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(int(sw * 0.92), int(1200 * self._scale))
        h = min(int(sh * 0.90), int(780 * self._scale))   # 0.90 leaves room for taskbar
        x = (sw - w) // 2
        y = max(0, (sh - h) // 2 - int(20 * self._scale))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.minsize(int(900 * self._scale), int(560 * self._scale))

    def _px(self, v):
        return int(round(v * self._scale))

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        self._edit_buttons: list = []     # buttons locked while rendering
        self._build_header()

        body = tk.Frame(self, bg=DARK_BG)
        body.pack(fill="both", expand=True)
        self._build_media_panel(body)
        self._build_settings_panel(body)

        self._build_footer()

    # ---- Header ----------------------------------------------------------

    def _build_header(self) -> None:
        hdr = tk.Frame(self, bg=PANEL_BG, height=self._px(54))
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")

        left = tk.Frame(hdr, bg=PANEL_BG)
        left.pack(side="left", padx=self._px(18))

        logo = tk.Canvas(left, width=self._px(30), height=self._px(30),
                         bg=PANEL_BG, highlightthickness=0)
        logo.pack(side="left", pady=self._px(12))
        s = self._scale
        round_rect(logo, 1, 1, self._px(30) - 1, self._px(30) - 1, self._px(8),
                   fill=ACCENT2, outline="")
        cx, cy = self._px(15), self._px(15)
        tri = self._px(6)
        logo.create_polygon(cx - tri + self._px(2), cy - tri,
                            cx - tri + self._px(2), cy + tri,
                            cx + self._px(7), cy, fill="white", outline="")

        tk.Label(left, text="Video Slideshow Maker", bg=PANEL_BG, fg=TEXT,
                 font=theme.font(13, "bold")).pack(side="left", padx=(self._px(11), self._px(11)))
        self._chip(left, "ffmpeg")

        right = tk.Frame(hdr, bg=PANEL_BG)
        right.pack(side="right", padx=self._px(18))
        self._edit_buttons.append(
            button(right, "Load Layout", self._load_project, "icon", side="right",
                   font_size=10, tooltip="Open a saved slideshow project (.ssproj)"))
        self._edit_buttons.append(
            button(right, "Save Layout", self._save_project, "icon", side="right",
                   font_size=10, tooltip="Save the media order, captions, music and settings"))
        self._build_output_pill(right)

    def _chip(self, parent, text):
        wrap = tk.Frame(parent, bg=BORDER)
        wrap.pack(side="left")
        tk.Label(wrap, text=text, bg=INPUT_BG, fg=TEXT_FAINT,
                 font=theme.font(8, mono=True), padx=self._px(8),
                 pady=self._px(3)).pack(padx=1, pady=1)

    def _build_output_pill(self, parent):
        wrap = tk.Frame(parent, bg=BORDER)
        wrap.pack(side="right", padx=(0, self._px(10)))
        pill = tk.Frame(wrap, bg=INPUT_BG)
        pill.pack(padx=1, pady=1)
        self._out_dot = tk.Canvas(pill, width=self._px(8), height=self._px(8),
                                  bg=INPUT_BG, highlightthickness=0)
        self._out_dot.pack(side="left", padx=(self._px(11), self._px(7)), pady=self._px(6))
        self._out_dot.create_oval(0, self._px(1), self._px(7), self._px(8),
                                  fill="#5a5d6b", outline="")
        self._out_pill = tk.Label(pill, text="No output path set", bg=INPUT_BG,
                                  fg=TEXT_DIMMER, font=theme.font(9, mono=True))
        self._out_pill.pack(side="left", padx=(0, self._px(11)))

    def _set_output_label(self, path: str | None) -> None:
        """Reflect the chosen output path in both the header pill and the
        Output-tab box. Called by the settings picker and project load."""
        from pathlib import Path
        if path:
            name = Path(path).name
            self._out_pill.config(text=name, fg=TEXT_MID)
            self._out_dot.delete("all")
            self._out_dot.create_oval(0, self._px(1), self._px(7), self._px(8),
                                      fill=GREEN, outline="")
            self._out_lbl.config(text=name, fg=GREEN)
        else:
            self._out_pill.config(text="No output path set", fg=TEXT_DIMMER)
            self._out_dot.delete("all")
            self._out_dot.create_oval(0, self._px(1), self._px(7), self._px(8),
                                      fill="#5a5d6b", outline="")
            self._out_lbl.config(text="No output path set", fg=TEXT_DIMMER)

    # ---- Media panel -----------------------------------------------------

    def _build_media_panel(self, parent) -> None:
        panel = tk.Frame(parent, bg=DARK_BG)
        panel.pack(side="left", fill="both", expand=True)
        tk.Frame(parent, bg=BORDER, width=1).pack(side="left", fill="y")

        self._build_media_toolbar(panel)

        self._media_view = MediaView(panel, self)
        self._media_view.pack(fill="both", expand=True)
        self._listbox = self._media_view      # alias: mixins call _listbox.curselection()

        self._build_inspector(panel)

    def _build_media_toolbar(self, parent) -> None:
        bar = tk.Frame(parent, bg=DARK_BG)
        bar.pack(fill="x", padx=self._px(18), pady=(self._px(13), self._px(12)))

        title = tk.Frame(bar, bg=DARK_BG)
        title.pack(side="left", padx=(0, self._px(6)))
        tk.Label(title, text="Media", bg=DARK_BG, fg=TEXT,
                 font=theme.font(12, "bold")).pack(side="left")
        self._count_lbl = tk.Label(title, text="0 files", bg=DARK_BG, fg=TEXT_DIMMER,
                                   font=theme.font(10, mono=True))
        self._count_lbl.pack(side="left", padx=self._px(9))

        self._edit_buttons += [
            button(bar, "+ Add Files", self._add_files, "accent", side="left",
                   tooltip="Add photos and videos"),
            button(bar, "+ Folder", self._add_folder, "accent", side="left",
                   tooltip="Add every supported file in a folder"),
        ]
        tk.Frame(bar, bg=BORDER, width=1, height=self._px(22)).pack(side="left", padx=self._px(10))
        self._edit_buttons += [
            button(bar, "↑ Up", self._move_up, "icon", side="left",
                   tooltip="Move selected earlier in the slideshow"),
            button(bar, "↓ Down", self._move_down, "icon", side="left",
                   tooltip="Move selected later in the slideshow"),
            button(bar, "Cut", self._cut_selected, "icon", side="left",
                   tooltip="Cut selected to move them elsewhere (Ctrl+X)"),
            button(bar, "Paste", self._paste_clipboard, "icon", side="left",
                   tooltip="Paste cut files before the selection (Ctrl+V)"),
            button(bar, "Remove", self._remove_selected, "icon", side="left",
                   tooltip="Remove selected from the slideshow"),
            button(bar, "Clear", self._clear_all, "danger", side="left",
                   tooltip="Remove all media"),
        ]

        # Right side: filter + grid/list toggle.
        toggle = tk.Frame(bar, bg=BORDER)
        toggle.pack(side="right")
        seg = tk.Frame(toggle, bg=INPUT_BG)
        seg.pack(padx=1, pady=1)
        self._grid_btn = tk.Label(seg, text="▦", bg=INPUT_BG, fg=TEXT_DIMMER,
                                  font=theme.font(11), cursor="hand2",
                                  padx=self._px(8), pady=self._px(3))
        self._grid_btn.pack(side="left", padx=1, pady=1)
        self._list_btn = tk.Label(seg, text="≡", bg=ACCENT_SEL, fg=ACCENT_SOFT_TEXT,
                                  font=theme.font(11), cursor="hand2",
                                  padx=self._px(8), pady=self._px(3))
        self._list_btn.pack(side="left", padx=1, pady=1)
        self._grid_btn.bind("<Button-1>", lambda _: self._set_media_view("grid"))
        self._list_btn.bind("<Button-1>", lambda _: self._set_media_view("list"))
        add_tooltip(self._grid_btn, "Gallery (thumbnail grid) view")
        add_tooltip(self._list_btn, "List (detail) view")

        fwrap = tk.Frame(bar, bg=BORDER)
        fwrap.pack(side="right", padx=self._px(8))
        self._filter_var = tk.StringVar()
        fe = tk.Entry(fwrap, textvariable=self._filter_var, bg=INPUT_BG, fg=TEXT,
                      insertbackground=TEXT, relief="flat", width=16,
                      font=theme.font(10, mono=True))
        fe.pack(padx=1, pady=1, ipady=self._px(4))
        self._add_placeholder(fe, self._filter_var, "Filter…")
        add_tooltip(fe, "Filter media by file name")
        self._filter_var.trace_add("write",
                                   lambda *_: self._media_view.set_filter(self._filter_var.get()))

    def _set_media_view(self, view):
        self._media_view.set_view(view)
        on, off = (self._grid_btn, self._list_btn) if view == "grid" \
            else (self._list_btn, self._grid_btn)
        on.config(bg=ACCENT_SEL, fg=ACCENT_SOFT_TEXT)
        off.config(bg=INPUT_BG, fg=TEXT_DIMMER)

    def _build_inspector(self, parent) -> None:
        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x")
        strip = tk.Frame(parent, bg=PANEL_BG)
        strip.pack(fill="x")
        inner = tk.Frame(strip, bg=PANEL_BG)
        inner.pack(fill="x", padx=self._px(18), pady=self._px(12))

        tw, th = self._px(68), self._px(48)
        thumb = tk.Frame(inner, bg="#22242e", width=tw, height=th)
        thumb.pack(side="left")
        thumb.pack_propagate(False)
        self._preview_lbl = tk.Label(thumb, bg="#22242e", fg=TEXT_FAINT,
                                     font=theme.font(8), text="")
        self._preview_lbl.place(relx=0.5, rely=0.5, anchor="center")

        info = tk.Frame(inner, bg=PANEL_BG, width=self._px(200))
        info.pack(side="left", fill="y", padx=self._px(14))
        info.pack_propagate(False)
        self._preview_name = tk.Label(info, text="No file selected", bg=PANEL_BG,
                                      fg=TEXT, font=theme.font(11, "bold"), anchor="w")
        self._preview_name.pack(fill="x")
        self._preview_info = tk.Label(info, text="", bg=PANEL_BG, fg=TEXT_DIMMER,
                                      font=theme.font(9, mono=True), anchor="w")
        self._preview_info.pack(fill="x", pady=(self._px(3), 0))

        cap = tk.Frame(inner, bg=PANEL_BG)
        cap.pack(side="left", fill="x", expand=True)
        tk.Label(cap, text="SLIDE CAPTION", bg=PANEL_BG, fg=TEXT_FAINT,
                 font=theme.font(8, "bold"), anchor="w").pack(fill="x")
        cwrap = tk.Frame(cap, bg=BORDER)
        cwrap.pack(fill="x", pady=(self._px(5), 0))
        self._caption_var = tk.StringVar()
        self._caption_entry = tk.Entry(cwrap, textvariable=self._caption_var,
                                       bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                                       relief="flat", font=theme.font(11))
        self._caption_entry.pack(fill="x", padx=1, pady=1, ipady=self._px(6))
        self._add_placeholder(self._caption_entry, self._caption_var,
                              "Add a text caption for this slide…")
        self._caption_var.trace_add("write", self._on_caption_change)

    # ---- Settings panel (tabbed) ----------------------------------------

    def _build_settings_panel(self, parent) -> None:
        aside = tk.Frame(parent, bg=SETTINGS_BG, width=self._px(372))
        aside.pack(side="right", fill="y")
        aside.pack_propagate(False)

        tabbar = tk.Frame(aside, bg=SETTINGS_BG)
        tabbar.pack(fill="x", padx=self._px(14), pady=(self._px(12), 0))
        self._tab_btns = {}
        for name in _TABS:
            b = tk.Label(tabbar, text=name, bg=SETTINGS_BG, fg=TEXT_DIM,
                         font=theme.font(10), cursor="hand2",
                         padx=self._px(11), pady=self._px(9))
            b.pack(side="left")
            b.bind("<Button-1>", lambda _, n=name: self._show_tab(n))
            self._tab_btns[name] = b
        tk.Frame(aside, bg=BORDER, height=1).pack(fill="x")

        # Scroll host shared by all tab bodies.
        body = tk.Frame(aside, bg=SETTINGS_BG)
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, bg=SETTINGS_BG, highlightthickness=0)
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview,
                           style="Dark.Vertical.TScrollbar")
        self._settings_host = tk.Frame(canvas, bg=SETTINGS_BG)
        self._settings_host.bind(
            "<Configure>", lambda *_: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self._settings_host, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        canvas.bind("<MouseWheel>", lambda e: canvas.yview_scroll(-1 * (e.delta // 120), "units"))

        self._tab_frames = {}
        for name, builder in (
            ("Timing", self._tab_timing), ("Video", self._tab_video),
            ("Transitions", self._tab_transitions), ("Audio", self._tab_audio),
            ("Output", self._tab_output),
        ):
            f = tk.Frame(self._settings_host, bg=SETTINGS_BG)
            builder(f)
            self._tab_frames[name] = f
        self._show_tab("Timing")

        # Wheel scrolls the panel from anywhere over its content (Windows doesn't
        # bubble <MouseWheel> to ancestors). The music listbox is skipped so it
        # keeps scrolling its own rows.
        self._bind_wheel_tree(self._settings_host, canvas,
                              skip={self._music_listbox})

    def _bind_wheel_tree(self, widget, canvas, skip=()):
        def on_wheel(e):
            canvas.yview_scroll(-1 * (e.delta // 120), "units")
            return "break"
        def walk(w):
            if w not in skip:
                w.bind("<MouseWheel>", on_wheel)
            for child in w.winfo_children():
                walk(child)
        walk(widget)

    def _show_tab(self, name):
        for f in self._tab_frames.values():
            f.pack_forget()
        self._tab_frames[name].pack(fill="both", expand=True,
                                    padx=self._px(18), pady=self._px(20))
        for n, b in self._tab_btns.items():
            active = n == name
            b.config(fg=ACCENT_SOFT_TEXT if active else TEXT_DIM,
                     bg=ACCENT_SOFT if active else SETTINGS_BG,
                     font=theme.font(10, "bold" if active else "normal"))

    # -- shared settings helpers --
    def _heading(self, parent, text):
        tk.Label(parent, text=text.upper(), bg=SETTINGS_BG, fg=ACCENT2,
                 font=theme.font(9, "bold"), anchor="w").pack(fill="x", pady=(0, self._px(14)))

    def _field_label(self, parent, text):
        tk.Label(parent, text=text, bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(9), anchor="w").pack(fill="x", pady=(0, self._px(7)))

    def _divider(self, parent, pad=22):
        tk.Frame(parent, bg=DIVIDER, height=1).pack(fill="x", pady=self._px(pad))

    def _combo(self, parent, var, values, cmd=None):
        wrap = tk.Frame(parent, bg=BORDER)
        wrap.pack(fill="x")
        cb = ttk.Combobox(wrap, textvariable=var, values=values, state="readonly",
                          style="Dark.TCombobox", font=theme.font(10))
        cb.pack(fill="x", padx=1, pady=1)
        if cmd:
            cb.bind("<<ComboboxSelected>>", lambda _: cmd())
        return cb

    def _slider_readout(self, parent, var_str_fn):
        row = tk.Frame(parent, bg=SETTINGS_BG)
        row.pack(fill="x", pady=(0, self._px(9)))
        lbl = tk.Label(row, text=var_str_fn, bg=SETTINGS_BG, fg=TEXT,
                       font=theme.font(17, "bold", mono=True))
        lbl.pack(side="right")
        return row, lbl

    def _num_entry(self, parent, var, width=6):
        wrap = tk.Frame(parent, bg=BORDER)
        e = tk.Entry(wrap, textvariable=var, width=width, bg=INPUT_BG, fg=TEXT,
                     insertbackground=TEXT, relief="flat", justify="center",
                     font=theme.font(11, mono=True))
        e.pack(padx=1, pady=1, ipady=self._px(5))
        return wrap, e

    # -- Timing tab --
    def _tab_timing(self, parent):
        self._heading(parent, "Photo Duration")
        row = tk.Frame(parent, bg=SETTINGS_BG)
        row.pack(fill="x", pady=(0, self._px(9)))
        tk.Label(row, text="Seconds per photo", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left")
        self._dur_val_lbl = tk.Label(row, text="4.0 s", bg=SETTINGS_BG, fg=TEXT,
                                     font=theme.font(17, "bold", mono=True))
        self._dur_val_lbl.pack(side="right")
        self._dur_scale = ttk.Scale(parent, from_=0.5, to=30.0, variable=self.photo_dur,
                                    orient="horizontal", command=self._on_dur_change,
                                    style="Dark.Horizontal.TScale")
        self._dur_scale.pack(fill="x", pady=(self._px(4), self._px(14)))

        erow = tk.Frame(parent, bg=SETTINGS_BG)
        erow.pack(fill="x")
        tk.Label(erow, text="Or type exactly", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left", padx=(0, self._px(10)))
        wrap, self._dur_entry = self._num_entry(erow, self.photo_dur)
        wrap.pack(side="left")
        self._dur_entry.bind("<Return>", self._on_dur_entry)
        self._dur_entry.bind("<FocusOut>", self._on_dur_entry)
        tk.Label(erow, text="seconds", bg=SETTINGS_BG, fg=TEXT_FAINT,
                 font=theme.font(10)).pack(side="left", padx=self._px(10))

        self._divider(parent, 24)

        self._heading(parent, "Title Image")
        Checkbox(parent, self.use_title_image, "Include a title image at the start",
                 SETTINGS_BG, command=self._update_estimate, font_size=11).pack(
            anchor="w", pady=(0, self._px(14)))
        prow = tk.Frame(parent, bg=SETTINGS_BG)
        prow.pack(fill="x", pady=(0, self._px(14)))
        self._edit_buttons.append(
            button(prow, "Select Image…", self._browse_title_image, "icon",
                   side="left", font_size=10))
        self._title_file_lbl = tk.Label(prow, text="No image selected", bg=SETTINGS_BG,
                                        fg=TEXT_FAINT, font=theme.font(9, mono=True),
                                        anchor="w")
        self._title_file_lbl.pack(side="left", padx=self._px(10))
        drow = tk.Frame(parent, bg=SETTINGS_BG)
        drow.pack(fill="x")
        tk.Label(drow, text="Duration", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left", padx=(0, self._px(10)))
        wrap, e = self._num_entry(drow, self.title_image_dur)
        wrap.pack(side="left")
        e.bind("<Return>", self._on_title_dur_entry)
        e.bind("<FocusOut>", self._on_title_dur_entry)
        tk.Label(drow, text="seconds", bg=SETTINGS_BG, fg=TEXT_FAINT,
                 font=theme.font(10)).pack(side="left", padx=self._px(10))

    # -- Video tab --
    def _tab_video(self, parent):
        self._heading(parent, "Output Video")
        self._field_label(parent, "Resolution")
        self._combo(parent, self.resolution, RESOLUTIONS, self._update_estimate)
        tk.Frame(parent, bg=SETTINGS_BG, height=self._px(16)).pack()

        two = tk.Frame(parent, bg=SETTINGS_BG)
        two.pack(fill="x")
        c1 = tk.Frame(two, bg=SETTINGS_BG)
        c1.pack(side="left", fill="x", expand=True, padx=(0, self._px(6)))
        self._field_label(c1, "Frame rate")
        self._combo(c1, self.fps, ["24", "25", "30", "50", "60"], self._update_estimate)
        c2 = tk.Frame(two, bg=SETTINGS_BG)
        c2.pack(side="left", fill="x", expand=True, padx=(self._px(6), 0))
        self._field_label(c2, "Encoder")
        self._combo(c2, self.video_encoder, ["Auto", "Hardware", "Software"])
        tk.Frame(parent, bg=SETTINGS_BG, height=self._px(16)).pack()

        self._field_label(parent, "Quality")
        self._combo(parent, self.video_quality, list(QUALITY_TIERS))
        tk.Label(parent, text="Higher quality looks better and makes smaller files, "
                              "but renders slower.",
                 bg=SETTINGS_BG, fg=TEXT_FAINT, font=theme.font(9),
                 wraplength=self._px(260), justify="left", anchor="w").pack(
            fill="x", pady=(self._px(4), 0))
        tk.Frame(parent, bg=SETTINGS_BG, height=self._px(16)).pack()

        Checkbox(parent, self.mute_videos, "Mute original video audio",
                 SETTINGS_BG, font_size=11).pack(anchor="w", pady=(self._px(6), 0))

    # -- Transitions tab --
    def _tab_transitions(self, parent):
        self._heading(parent, "Transitions & Effects")
        self._field_label(parent, "Transition type")
        self._combo(parent, self.transition_type,
                    ["None (Cut)", "Crossfade", "Dip to Black"], self._update_estimate)
        tk.Frame(parent, bg=SETTINGS_BG, height=self._px(18)).pack()

        row = tk.Frame(parent, bg=SETTINGS_BG)
        row.pack(fill="x", pady=(0, self._px(9)))
        tk.Label(row, text="Transition duration", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left")
        self._trans_dur_lbl = tk.Label(row, text="1.0 s", bg=SETTINGS_BG, fg=TEXT,
                                       font=theme.font(17, "bold", mono=True))
        self._trans_dur_lbl.pack(side="right")
        ttk.Scale(parent, from_=0.1, to=3.0, variable=self.transition_dur,
                  orient="horizontal", command=self._on_trans_dur_change,
                  style="Dark.Horizontal.TScale").pack(fill="x", pady=(self._px(4), self._px(22)))

        Checkbox(parent, self.use_blur_bg, "Blurry background fit",
                 SETTINGS_BG, font_size=11).pack(anchor="w")
        tk.Label(parent,
                 text="Fills letterbox bars with a blurred copy of the photo\ninstead of solid black.",
                 bg=SETTINGS_BG, fg=TEXT_FAINT, font=theme.font(9), justify="left",
                 anchor="w").pack(fill="x", padx=(self._px(28), 0), pady=(self._px(6), 0))

    # -- Audio tab --
    def _tab_audio(self, parent):
        head = tk.Frame(parent, bg=SETTINGS_BG)
        head.pack(fill="x", pady=(0, self._px(12)))
        tk.Label(head, text="MUSIC PLAYLIST", bg=SETTINGS_BG, fg=ACCENT2,
                 font=theme.font(9, "bold")).pack(side="left")
        btns = tk.Frame(head, bg=SETTINGS_BG)
        btns.pack(side="right")
        button(btns, "+ Add", self._add_music, "accent", side="left", font_size=9)
        button(btns, "↑", self._move_music_up, "icon", side="left", font_size=9)
        button(btns, "↓", self._move_music_down, "icon", side="left", font_size=9)
        button(btns, "✕", self._remove_music, "icon", side="left", font_size=9)

        box = tk.Frame(parent, bg=BORDER)
        box.pack(fill="x", pady=(0, self._px(18)))
        inner = tk.Frame(box, bg=CARD_BG)
        inner.pack(fill="x", padx=1, pady=1)
        self._music_listbox = tk.Listbox(
            inner, bg=CARD_BG, fg=TEXT_BODY, selectbackground=ACCENT_SOFT,
            selectforeground=TEXT, font=theme.font(10, mono=True), relief="flat",
            borderwidth=0, height=5, highlightthickness=0, activestyle="none")
        self._music_listbox.pack(fill="x", padx=self._px(6), pady=self._px(6))
        self._music_count_lbl = tk.Label(parent, text="No songs added", bg=SETTINGS_BG,
                                         fg=TEXT_FAINT, font=theme.font(9, mono=True),
                                         anchor="w")
        self._music_count_lbl.pack(fill="x", pady=(0, self._px(14)))

        for var, text, cmd in (
            (self.loop_music, "Loop playlist to fill slideshow", None),
            (self.use_ducking, "Auto-duck music during videos", None),
            (self.fit_to_music, "Fit photo durations to music length",
             self._on_fit_to_music_toggle),
            (self.sync_to_beat, "Sync photo transitions to music beat",
             self._on_sync_to_beat_toggle),
        ):
            Checkbox(parent, var, text, SETTINGS_BG, command=cmd, font_size=11).pack(
                anchor="w", pady=(0, self._px(13)))

        # Fade music out at the end, with an adjustable length.
        Checkbox(parent, self.fade_music_out, "Fade music out at the end",
                 SETTINGS_BG, command=self._on_fade_toggle, font_size=11).pack(
            anchor="w", pady=(0, self._px(8)))
        self._fade_row = tk.Frame(parent, bg=SETTINGS_BG)
        self._fade_row.pack(fill="x", padx=(self._px(28), 0), pady=(0, self._px(13)))
        tk.Label(self._fade_row, text="Fade over", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left", padx=(0, self._px(10)))
        wrap, self._fade_entry = self._num_entry(self._fade_row, self.fade_music_dur)
        wrap.pack(side="left")
        self._fade_entry.bind("<Return>", self._on_fade_dur_entry)
        self._fade_entry.bind("<FocusOut>", self._on_fade_dur_entry)
        tk.Label(self._fade_row, text="seconds", bg=SETTINGS_BG, fg=TEXT_FAINT,
                 font=theme.font(10)).pack(side="left", padx=self._px(10))
        self._sync_fade_controls()

        # Crossfade between consecutive songs (blends multi-song playlists).
        Checkbox(parent, self.crossfade_songs, "Crossfade between songs",
                 SETTINGS_BG, command=self._on_crossfade_toggle, font_size=11).pack(
            anchor="w", pady=(0, self._px(8)))
        self._xfade_row = tk.Frame(parent, bg=SETTINGS_BG)
        self._xfade_row.pack(fill="x", padx=(self._px(28), 0), pady=(0, self._px(13)))
        tk.Label(self._xfade_row, text="Blend over", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left", padx=(0, self._px(10)))
        wrap, self._xfade_entry = self._num_entry(self._xfade_row, self.crossfade_songs_dur)
        wrap.pack(side="left")
        self._xfade_entry.bind("<Return>", self._on_crossfade_dur_entry)
        self._xfade_entry.bind("<FocusOut>", self._on_crossfade_dur_entry)
        tk.Label(self._xfade_row, text="seconds", bg=SETTINGS_BG, fg=TEXT_FAINT,
                 font=theme.font(10)).pack(side="left", padx=self._px(10))
        self._sync_crossfade_controls()

        # Live readout of how long each photo ends up on screen — updates as
        # songs are added when "Fit photo durations to music length" is on.
        self._divider(parent, 16)
        durrow = tk.Frame(parent, bg=SETTINGS_BG)
        durrow.pack(fill="x")
        tk.Label(durrow, text="Each photo is shown for", bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left")
        self._music_dur_lbl = tk.Label(durrow, text="4.0 s", bg=SETTINGS_BG, fg=GREEN,
                                       font=theme.font(17, "bold", mono=True))
        self._music_dur_lbl.pack(side="right")
        self._music_dur_hint = tk.Label(
            parent, text="", bg=SETTINGS_BG, fg=TEXT_FAINT, font=theme.font(9),
            anchor="w", justify="left", wraplength=self._px(320))
        self._music_dur_hint.pack(fill="x", pady=(self._px(5), 0))

    # -- Output tab --
    def _tab_output(self, parent):
        self._heading(parent, "Output File")
        box = tk.Frame(parent, bg=CARD_BG, highlightbackground=BORDER,
                       highlightthickness=1)
        box.pack(fill="x", pady=(0, self._px(14)))
        self._out_lbl = tk.Label(box, text="No output path set", bg=CARD_BG,
                                 fg=TEXT_FAINT, font=theme.font(10, mono=True),
                                 wraplength=self._px(300))
        self._out_lbl.pack(pady=(self._px(18), self._px(12)))
        self._edit_buttons.append(
            button(box, "Set Output Path…", self._browse_output, "icon",
                   font_size=10, bold=True))
        # center the button row
        box.winfo_children()[-1].pack(pady=(0, self._px(18)))

        self._divider(parent, 20)
        self._heading(parent, "Summary")
        self._sum_count = self._summary_row(parent, "Media items", "0 photos · 0 videos")
        self._sum_res = self._summary_row(parent, "Resolution", "1920×1080")
        self._sum_fps = self._summary_row(parent, "Frame rate", "30 fps")
        self._sum_trans = self._summary_row(parent, "Transition", "Crossfade")
        self._sum_est = self._summary_row(parent, "Estimated length", "0:00",
                                          value_fg=GREEN, last=True)

    def _summary_row(self, parent, label, value, value_fg=TEXT, last=False):
        row = tk.Frame(parent, bg=SETTINGS_BG)
        row.pack(fill="x")
        tk.Label(row, text=label, bg=SETTINGS_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left", pady=self._px(9))
        val = tk.Label(row, text=value, bg=SETTINGS_BG, fg=value_fg,
                       font=theme.font(10, "bold" if last else "normal", mono=True))
        val.pack(side="right", pady=self._px(9))
        if not last:
            tk.Frame(parent, bg="#17181f", height=1).pack(fill="x")
        return val

    # ---- Footer ----------------------------------------------------------

    def _build_footer(self) -> None:
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")
        self._prog_var = tk.DoubleVar(value=0)
        self._progress = ttk.Progressbar(self, variable=self._prog_var, maximum=100,
                                         style="TProgressbar")
        self._progress.pack(fill="x")
        self._busy = False

        foot = tk.Frame(self, bg=PANEL_BG, height=self._px(72))
        foot.pack(fill="x")
        foot.pack_propagate(False)
        inner = tk.Frame(foot, bg=PANEL_BG)
        inner.pack(fill="both", expand=True, padx=self._px(18))

        self._render_btn = tk.Button(
            inner, text="▶   Create Slideshow", command=self._start_render,
            bg=ACCENT, fg="white", relief="flat", bd=0,
            padx=self._px(26), pady=self._px(12),
            font=theme.font(13, "bold"), cursor="hand2",
            activebackground=ACCENT2, activeforeground="white")
        self._render_btn.pack(side="left")
        self._render_btn.bind("<Enter>", lambda _: self._render_btn.config(bg=ACCENT2))
        self._render_btn.bind("<Leave>", lambda _: self._render_btn.config(bg=ACCENT))

        self._cancel_btn = tk.Button(
            inner, text="Cancel", command=self._cancel_render,
            bg=PANEL_BG, fg=TEXT_DIMMER, relief="flat", bd=0,
            padx=self._px(20), pady=self._px(11), font=theme.font(11),
            cursor="hand2", state="disabled",
            activebackground=PANEL_BG, activeforeground=RED)
        self._cancel_btn.pack(side="left", padx=self._px(12))

        status = tk.Frame(inner, bg=PANEL_BG)
        status.pack(side="left", padx=self._px(6))
        self._status_dot = tk.Canvas(status, width=self._px(8), height=self._px(8),
                                     bg=PANEL_BG, highlightthickness=0)
        self._status_dot.pack(side="left", padx=(0, self._px(9)))
        self._status_dot.create_oval(0, 0, self._px(7), self._px(7),
                                     fill=GREEN, outline="")
        self._status_var = tk.StringVar(value="Ready — add media files to get started.")
        tk.Label(status, textvariable=self._status_var, bg=PANEL_BG, fg=TEXT_DIM,
                 font=theme.font(10)).pack(side="left")

        est = tk.Frame(inner, bg=PANEL_BG)
        est.pack(side="right")
        tk.Label(est, text="EST. DURATION", bg=PANEL_BG, fg=TEXT_FAINT,
                 font=theme.font(8, "bold"), anchor="e").pack(fill="x")
        self._est_lbl = tk.Label(est, text="0:00", bg=PANEL_BG, fg=GREEN,
                                 font=theme.font(16, "bold", mono=True), anchor="e")
        self._est_lbl.pack(fill="x")

    # ------------------------------------------------------------------
    # Small UI utilities
    # ------------------------------------------------------------------

    def _add_placeholder(self, entry, var, text):
        """Grey placeholder shown over an empty, unfocused field. Implemented as
        an overlay label so the bound variable is never polluted with the hint."""
        ph = tk.Label(entry, text=text, bg=INPUT_BG, fg=TEXT_FAINT,
                      font=entry.cget("font"), anchor="w")
        ph.bind("<Button-1>", lambda _: entry.focus_set())

        def update(*_):
            if var.get() or entry.focus_get() is entry:
                ph.place_forget()
            else:
                ph.place(x=self._px(4), rely=0.5, anchor="w")

        var.trace_add("write", update)
        entry.bind("<FocusIn>", lambda _: update())
        entry.bind("<FocusOut>", lambda _: update())
        self.after(0, update)

    # ------------------------------------------------------------------
    # Base helpers shared by the mixins
    # ------------------------------------------------------------------

    def _set_status(self, msg: str) -> None:
        self._status_var.set(msg)

    def _set_editing_enabled(self, on: bool) -> None:
        """Enable/disable the media-list and project buttons. Called to lock
        them while a render is running so the list can't change mid-render."""
        state = "normal" if on else "disabled"
        for wrap in getattr(self, "_edit_buttons", ()):
            set_button_state(wrap, state)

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
