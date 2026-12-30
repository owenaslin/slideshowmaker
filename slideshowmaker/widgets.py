"""Reusable tk widgets styled to the design: buttons, checkbox, logo."""

import tkinter as tk

from . import theme
from .theme import (
    BTN_BG, BTN_HOVER, GHOST_HOVER, TEXT_MID, TEXT_BODY, BORDER,
    ACCENT, ACCENT2, ACCENT_SOFT, ACCENT_SOFT_HOVER, ACCENT_SOFT_BORDER,
    ACCENT_SOFT_TEXT, DANGER_TEXT, DANGER_BORDER, INPUT_BG,
)


def make_hover(btn, normal, hover, fg=None, fg_hover=None):
    def on_enter(_):
        btn.config(bg=hover)
        if fg_hover:
            btn.config(fg=fg_hover)
    def on_leave(_):
        btn.config(bg=normal)
        if fg:
            btn.config(fg=fg)
    btn.bind("<Enter>", on_enter)
    btn.bind("<Leave>", on_leave)


# Per-variant (normal bg, hover bg, fg, border) styling.
_VARIANTS = {
    "icon":    (BTN_BG, BTN_HOVER, TEXT_MID, BORDER),
    "accent":  (ACCENT_SOFT, ACCENT_SOFT_HOVER, ACCENT_SOFT_TEXT, ACCENT_SOFT_BORDER),
    "ghost":   ("#15161c", GHOST_HOVER, "#7a7c8a", BORDER),
    "danger":  ("#101116", "#23252f", DANGER_TEXT, DANGER_BORDER),
    "create":  (ACCENT, ACCENT2, "white", ACCENT),
}


def button(parent, text, cmd, variant="icon", side=None, padx=(6, 6), pady=4,
           font_size=10, bold=False, tooltip=None):
    """A flat, bordered button matching one of the design's button styles.

    The 1px border the tk.Button can't draw itself is faked with a thin Frame
    wrapper. Pass `tooltip` to attach a hover hint."""
    normal, hover, fg, border = _VARIANTS.get(variant, _VARIANTS["icon"])
    weight = "bold" if bold else ("normal" if variant != "accent" else "bold")

    wrap = tk.Frame(parent, bg=border)
    b = tk.Button(
        wrap, text=text, command=cmd,
        bg=normal, fg=fg, relief="flat", bd=0,
        padx=padx if isinstance(padx, int) else 11, pady=pady,
        font=theme.font(font_size, weight),
        cursor="hand2", activebackground=hover, activeforeground=fg,
    )
    b.pack(padx=1, pady=1)
    make_hover(b, normal, hover, fg=fg, fg_hover=fg)
    if tooltip:
        add_tooltip(b, tooltip)
    if side is not None:
        wrap.pack(side=side, padx=3)
    wrap._btn = b  # expose inner button for state toggling
    return wrap


class Tooltip:
    """A small dark hover hint shown below a widget after a short delay."""

    def __init__(self, widget, text, delay=450):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _=None):
        self._cancel()
        self._after = self.widget.after(self.delay, self._show)

    def _show(self):
        if self._tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx()
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
            # Flip above the widget when it sits low on the screen.
            if y + 40 > self.widget.winfo_screenheight():
                y = self.widget.winfo_rooty() - 34
        except tk.TclError:
            return
        self._tip = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        try:
            tw.attributes("-topmost", True)
        except tk.TclError:
            pass
        tk.Label(tw, text=self.text, bg="#1c1d26", fg="#e7e8ef",
                 font=theme.font(9), padx=8, pady=4, bd=1, relief="solid",
                 highlightbackground=BORDER).pack()

    def _hide(self, _=None):
        self._cancel()
        if self._tip:
            self._tip.destroy()
            self._tip = None

    def _cancel(self):
        if self._after:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None


def add_tooltip(widget, text):
    return Tooltip(widget, text)


def set_button_state(wrap, state):
    """Enable/disable a button created by button() (which returns the wrapper)."""
    try:
        wrap._btn.config(state=state)
    except (AttributeError, tk.TclError):
        pass


def round_rect(canvas, x1, y1, x2, y2, r, **kw):
    """Draw a rounded rectangle on a Canvas and return the item id."""
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kw)


class Checkbox(tk.Frame):
    """A 16px (DPI-scaled) rounded checkbox + label bound to a tk.BooleanVar, drawn
    to match the violet accent in the design (plain ttk.Checkbutton can't be themed
    to it)."""

    def __init__(self, parent, variable, text, bg, command=None,
                 font_size=10, fg=TEXT_BODY):
        super().__init__(parent, bg=bg)
        self._var = variable
        self._cmd = command
        self._bg = bg

        # The app window owns the monitor's DPI scale (1.0 at 100%).
        self._scale = getattr(self.winfo_toplevel(), "_scale", 1.0)

        side = self._px(18)
        self._box = tk.Canvas(self, width=side, height=side, bg=bg,
                              highlightthickness=0, cursor="hand2")
        self._box.pack(side="left")
        self._lbl = tk.Label(self, text=text, bg=bg, fg=fg,
                             font=theme.font(font_size), cursor="hand2",
                             anchor="w", justify="left")
        self._lbl.pack(side="left", padx=(self._px(10), 0))

        for w in (self._box, self._lbl):
            w.bind("<Button-1>", self._toggle)
        self.bind("<Button-1>", self._toggle)
        self._draw()
        # Redraw if the variable is changed programmatically (load layout, etc.).
        try:
            variable.trace_add("write", lambda *_: self._draw())
        except Exception:
            pass

    def _px(self, v):
        return int(round(v * self._scale))

    def _toggle(self, _=None):
        self._var.set(not self._var.get())
        self._draw()
        if self._cmd:
            self._cmd()

    def _draw(self):
        c = self._box
        c.delete("all")
        on = bool(self._var.get())
        fill = ACCENT if on else INPUT_BG
        outline = ACCENT if on else "#3a3c46"
        px = self._px
        round_rect(c, 1, 1, px(18) - 1, px(18) - 1, px(4),
                   fill=fill, outline=outline, width=1)
        if on:
            c.create_line(px(5), px(9), px(8), px(12), fill="white", width=px(2),
                          capstyle="round")
            c.create_line(px(8), px(12), px(13), px(5), fill="white", width=px(2),
                          capstyle="round")
