# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Small helpers shared by the GTK views (no widgets here)."""
from __future__ import annotations

import threading
from typing import Callable

from gi.repository import GLib


def fmt_time(seconds: float | None) -> str:
    if seconds is None:
        return "--:--"
    s = int(max(0, seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return f"{n:.1f} TB"


def in_thread(work: Callable[[], object], done: Callable[[object, BaseException | None], None]) -> None:
    """Run `work` off the UI thread; call `done(result, error)` back on it."""
    def run():
        try:
            res, err = work(), None
        except BaseException as e:  # noqa: BLE001 - surfaced to the UI instead
            res, err = None, e
        GLib.idle_add(lambda: (done(res, err), False)[1])
    threading.Thread(target=run, daemon=True).start()


def clip_summary(clip: dict) -> str:
    bits = []
    if clip.get("width") and clip.get("height"):
        bits.append(f"{clip['height']}p" if clip["height"] < 2160 else f"{clip['width']}x{clip['height']}")
    if clip.get("fps"):
        bits.append(f"{clip['fps']:.0f}fps")
    if clip.get("duration"):
        bits.append(fmt_time(clip["duration"]))
    if not bits:
        bits.append(fmt_size(clip["size"]))
    return " · ".join(bits)


def fit_tiles(scrolled, flow, tiles, margin: int, gap: int, target: int = 240, lo: int = 170, hi: int = 380,
              aspect: float = 9 / 16) -> None:
    """Make a tile grid fill its window evenly. Every resize recomputes how many columns fit and how wide each tile
    is, so tiles grow and shrink with the window and never leave a ragged gap on the right.
    `tiles()` returns (box, horizontal_clamp, vertical_clamp) for each tile."""
    state = {"w": -1, "n": -1}

    def tick(_widget, _clock):
        w = scrolled.get_width()
        items = tiles()
        if w > 0 and (w != state["w"] or len(items) != state["n"]):
            state["w"], state["n"] = w, len(items)
            avail = max(lo, w - 2 * margin)
            cols = max(1, round((avail + gap) / (target + gap)))
            width = max(lo, min(hi, (avail - gap * (cols - 1)) // cols - 8))   # each FlowBox cell adds ~6px of its own padding
            flow.set_min_children_per_line(1)           # never force a minimum width: the window must stay shrinkable
            flow.set_max_children_per_line(cols)
            for box, hc, vc in items:
                box.set_size_request(width, -1)
                hc.set_maximum_size(width)
                hc.set_tightening_threshold(width)
                vc.set_maximum_size(int(width * aspect))
                vc.set_tightening_threshold(int(width * aspect))
                vc.set_size_request(-1, int(width * aspect))      # a thumbnail never collapses to a thin strip
        return GLib.SOURCE_CONTINUE
    scrolled.add_tick_callback(tick)


def wrap_row(spacing: int = 10):
    """A row of buttons that wraps onto more lines when the window is narrow (instead of squeezing the text)."""
    from gi.repository import Adw, Gtk
    if hasattr(Adw, "WrapBox"):
        box = Adw.WrapBox(child_spacing=spacing, line_spacing=spacing)
        return box, box.append
    fb = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, column_spacing=spacing, row_spacing=spacing,
                     homogeneous=False, min_children_per_line=1, max_children_per_line=6, hexpand=True)

    def add(w):
        fb.append(w)
        c = w.get_parent()
        if c is not None:
            c.set_focusable(False)
    return fb, add
