"""Small pure helpers shared by the media, music and settings mixins."""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def ext_pattern(exts: Iterable[str]) -> str:
    """A tk file-dialog pattern ("*.jpg *.png") matching the given extensions."""
    return " ".join(f"*{e}" for e in sorted(exts))


def shift_items(items: list, selected: Sequence[int], step: int) -> list[int]:
    """Move the items at the `selected` indices one place earlier (step=-1) or
    later (step=1), in place, and return their new indices. Does nothing and
    returns [] when the selection is empty or already touches that end."""
    sel = sorted(selected)
    if not sel or sel[0] + step < 0 or sel[-1] + step >= len(items):
        return []
    # Start from the leading edge so a block of neighbours moves together.
    for i in (sel if step < 0 else reversed(sel)):
        items[i], items[i + step] = items[i + step], items[i]
    return [i + step for i in sel]
