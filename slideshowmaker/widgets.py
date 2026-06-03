"""Small reusable tk widget helpers."""

import tkinter as tk

from .theme import BTN_BG, BTN_HOVER, TEXT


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
