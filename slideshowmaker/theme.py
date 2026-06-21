"""Dark color palette, font resolution, and ttk styling for the app.

The palette and typography mirror the "Slideshow Maker" design hand-off: a near
-black canvas (#0e0f13), a violet accent (#7c5cff / #8e72ff), IBM Plex Sans/Mono
where available, and otherwise Segoe UI / Consolas. rgba-on-dark colors from the
design are pre-blended to solid hex here so plain tk widgets can use them.
"""

from tkinter import ttk
import tkinter.font as tkfont

# ---- Palette ---------------------------------------------------------------
# Old names kept (DARK_BG, PANEL_BG, …) so the behavior mixins that import them
# don't need touching; new names add the extra surfaces the design introduces.

DARK_BG       = "#0e0f13"   # app canvas
PANEL_BG      = "#121319"   # header / footer / inspector strip
SETTINGS_BG   = "#101116"   # right settings column
CARD_BG       = "#15161c"   # media cards, music list, dashed boxes
INPUT_BG      = "#181922"   # text inputs, selects, segmented control
BTN_BG        = "#1c1d26"   # neutral (icon) buttons
BTN_HOVER     = "#262833"   # neutral button hover
GHOST_HOVER   = "#23252f"   # ghost button hover

BORDER        = "#23242b"   # hairline borders (white .07 over panel)
BORDER_SOFT   = "#1f2024"   # hairline over the darker canvas
DIVIDER       = "#1d1e25"   # 1px separators inside panels

ACCENT        = "#7c5cff"   # primary action / focus
ACCENT2       = "#8e72ff"   # section headings, logo, hover-lift
ACCENT_HOVER  = "#8e72ff"
ACCENT_SOFT       = "#211d39"  # rgba(124,92,255,.14) blended
ACCENT_SOFT_HOVER = "#29234b"  # rgba(124,92,255,.22)
ACCENT_SOFT_BORDER= "#342a63"  # rgba(124,92,255,.32)
ACCENT_SOFT_TEXT  = "#cdbfff"
ACCENT_SEL        = "#2d2f3b"  # neutral selected chip (view toggle, music sel)

TEXT       = "#e7e8ef"   # primary text
TEXT_MID   = "#c7c8d3"   # button labels
TEXT_BODY  = "#dcdce4"   # checkbox / row labels
TEXT_DIM   = "#9a9cab"   # secondary labels
TEXT_DIMMER= "#7a7c8a"   # meta / mono captions
TEXT_FAINT = "#6f7180"   # placeholders, units

GREEN      = "#6ee7a8"   # ready / estimate
RED        = "#e05050"
DANGER_TEXT   = "#e08b8b"  # "Clear" ghost
DANGER_BORDER = "#4a2c30"  # rgba(255,90,90,.28) blended
BADGE_VIDEO   = "#e0a86e"  # MOV badge

# Legacy aliases still referenced by un-rewritten modules.
LIST_BG = CARD_BG
SEL_BG  = ACCENT_SEL

# ---- Fonts -----------------------------------------------------------------
# Resolved once a Tk root exists (init_fonts). Default to the safe fallbacks so
# importing this module before the root is created still works.

SANS = "Segoe UI"
MONO = "Consolas"


def init_fonts(root) -> None:
    """Upgrade SANS/MONO to IBM Plex if those families are installed."""
    global SANS, MONO
    try:
        fams = set(tkfont.families(root))
    except Exception:
        return
    if "IBM Plex Sans" in fams:
        SANS = "IBM Plex Sans"
    if "IBM Plex Mono" in fams:
        MONO = "IBM Plex Mono"


def font(size, weight="normal", mono=False):
    """A font spec tuple in the app's families. `size` is in points."""
    return (MONO if mono else SANS, size, weight) if weight != "normal" \
        else (MONO if mono else SANS, size)


def apply_style(root) -> None:
    """Configure the ttk widgets (combobox, scale, scrollbar) to the palette."""
    s = ttk.Style(root)
    s.theme_use("clam")

    s.configure("TProgressbar", troughcolor=INPUT_BG, background=ACCENT,
                thickness=4, borderwidth=0)

    # Combobox: dark field, violet focus handled by the field background.
    s.configure("Dark.TCombobox",
                fieldbackground=INPUT_BG, background=INPUT_BG, foreground=TEXT,
                arrowcolor=TEXT_FAINT, bordercolor=BORDER, lightcolor=BORDER,
                darkcolor=BORDER, selectbackground=ACCENT_SOFT,
                selectforeground=TEXT, padding=6)
    s.map("Dark.TCombobox",
          fieldbackground=[("readonly", INPUT_BG)],
          bordercolor=[("focus", ACCENT)],
          lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)],
          selectbackground=[("readonly", ACCENT_SOFT)],
          selectforeground=[("readonly", TEXT)])

    # Dropdown list of every combobox (a plain Listbox the ttk style can't reach).
    root.option_add("*TCombobox*Listbox.background", INPUT_BG)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
    root.option_add("*TCombobox*Listbox.selectForeground", TEXT)

    # Horizontal slider: a violet handle on a dark trough.
    s.configure("Dark.Horizontal.TScale",
                background=ACCENT, troughcolor=INPUT_BG, bordercolor=INPUT_BG,
                lightcolor=ACCENT, darkcolor=ACCENT)
    s.map("Dark.Horizontal.TScale", background=[("active", ACCENT2)])

    # Thin, low-contrast scrollbars.
    s.configure("Dark.Vertical.TScrollbar",
                background="#2a2c36", troughcolor=DARK_BG, bordercolor=DARK_BG,
                arrowcolor=TEXT_FAINT, width=11)
    s.map("Dark.Vertical.TScrollbar", background=[("active", "#3b3e4c")])

    s.configure("TSeparator", background=DIVIDER)
    # Keep a plain default for any unstyled ttk widgets.
    s.configure("TCombobox", fieldbackground=INPUT_BG, background=INPUT_BG,
                foreground=TEXT, selectbackground=ACCENT_SOFT)
