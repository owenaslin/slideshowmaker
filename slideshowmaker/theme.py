"""Dark color palette and ttk styling for the app."""

from tkinter import ttk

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


def apply_style(root) -> None:
    """Configure ttk widgets to match the dark palette."""
    s = ttk.Style(root)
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
