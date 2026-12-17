# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Theme integration, kept free of GTK imports so it can be unit tested.

The app is built only from libadwaita style classes and named colours, so it
follows whatever your GTK4 theme provides (including a generated
~/.config/gtk-4.0/gtk.css). On top of that it can load a stylesheet generated
by Caelestia from the template in data/goffload.css, and reloads it live."""
from __future__ import annotations

import os
import re
from pathlib import Path

# Where a rendered Caelestia template may land (first existing wins).
def candidates() -> list[Path]:
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [
        Path(os.environ["GOFFLOAD_THEME_CSS"]) if os.environ.get("GOFFLOAD_THEME_CSS") else Path("/nonexistent"),
        state / "caelestia" / "theme" / "goffload.css",
        cfg / "goffload" / "theme.css",
    ]


def find_css() -> Path | None:
    for p in candidates():
        if p.is_file():
            return p
    return None


_DOUBLE_HASH = re.compile(r"#+(?=[0-9a-fA-F]{3,8}\b)")
_UNRENDERED = re.compile(r"\{\{[^}]*\}\}")


def normalize(css: str) -> str | None:
    """Make a rendered template safe to hand to GTK.

    The template writes '#{{ colour.hex }}'; depending on whether Caelestia's
    hex format already includes the '#', that can render as '##aabbcc'. Collapse
    that. Returns None if placeholders were never substituted."""
    if _UNRENDERED.search(css):
        return None
    return _DOUBLE_HASH.sub("#", css)


def load_css() -> tuple[str | None, Path | None]:
    """Your own stylesheet / Caelestia's wins; otherwise the palette iNiR generated from your wallpaper."""
    p = find_css()
    if p:
        try:
            return normalize(p.read_text()), p
        except OSError:
            return None, p
    pal = palette_path()
    if pal:
        css = palette_css(read_palette(pal))
        if css:
            return css, pal
    return None, None


# ---------------------------------------------------------------- iNiR / matugen palette
def palette_candidates() -> list[Path]:
    """colors.json is what iNiR (and the end-4 style shells it grew from) write after every wallpaper change."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return [
        Path(os.environ["GOFFLOAD_PALETTE"]) if os.environ.get("GOFFLOAD_PALETTE") else Path("/nonexistent"),
        state / "quickshell" / "user" / "generated" / "colors.json",
    ]


def palette_path() -> Path | None:
    for p in palette_candidates():
        if p.is_file():
            return p
    return None


_HEX = re.compile(r"^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$")


def _hex(value) -> str | None:
    if isinstance(value, dict):                       # some matugen templates nest {"color": "#..."}
        value = value.get("color") or value.get("hex") or value.get("value")
    if not isinstance(value, str):
        return None
    m = _HEX.match(value.strip())
    return "#" + m.group(1).lower() if m else None


def read_palette(path: Path, prefer_dark: bool | None = None) -> dict[str, str]:
    """Material You roles -> '#rrggbb'. Flat files are used as they are; a file holding both
    {"dark": {...}, "light": {...}} gives the one that matches prefer_dark (dark when unknown)."""
    import json
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for key in ("colors", "palette"):
        if isinstance(data.get(key), dict):
            data = data[key]
    if isinstance(data.get("dark"), dict) or isinstance(data.get("light"), dict):
        pick = "light" if prefer_dark is False else "dark"
        data = data.get(pick) or data.get("dark") or data.get("light") or {}
    out = {}
    for k, v in data.items():
        h = _hex(v)
        if h:
            out[str(k).lower().replace("-", "_")] = h
    return out


def palette_css(p: dict[str, str]) -> str | None:
    """libadwaita named colours from a Material palette. None when it lacks the essentials."""
    def pick(*names):
        for n in names:
            if n in p:
                return p[n]
        return None
    surface = pick("surface", "background")
    fg = pick("on_surface", "on_background")
    accent = pick("primary")
    if not (surface and fg and accent):
        return None
    on_accent = pick("on_primary") or surface
    low = pick("surface_container_low", "surface_container", "surface_variant") or surface
    mid = pick("surface_container", "surface_variant") or surface
    high = pick("surface_container_high", "surface_container", "surface_variant") or surface
    err = pick("error") or "#e5534b"
    on_err = pick("on_error") or "#ffffff"
    rows = [
        ("accent_bg_color", accent), ("accent_color", accent), ("accent_fg_color", on_accent),
        ("window_bg_color", surface), ("window_fg_color", fg),
        ("view_bg_color", low), ("view_fg_color", fg),
        ("headerbar_bg_color", mid), ("headerbar_fg_color", fg),
        ("sidebar_bg_color", mid), ("sidebar_fg_color", fg),
        ("card_bg_color", high), ("card_fg_color", fg),
        ("popover_bg_color", high), ("popover_fg_color", fg),
        ("dialog_bg_color", high), ("dialog_fg_color", fg),
        ("error_bg_color", err), ("error_color", err), ("error_fg_color", on_err),
        ("destructive_bg_color", err), ("destructive_color", err), ("destructive_fg_color", on_err),
    ]
    return "".join(f"@define-color {n} {v};\n" for n, v in rows)


def palette_is_dark(p: dict[str, str]) -> bool | None:
    bg = p.get("surface") or p.get("background")
    lum = _luminance(bg) if bg else None
    return None if lum is None else lum < 0.5


# ---------------------------------------------------------------- light or dark when the desktop does not say
_BG = re.compile(r"@define-color\s+(?:window_bg_color|theme_bg_color|bg_color)\s+(#[0-9a-fA-F]{3,8}|rgba?\([^)]*\))\s*;")


def _luminance(colour: str) -> float | None:
    try:
        if colour.startswith("#"):
            h = colour[1:]
            if len(h) in (3, 4):
                h = "".join(c * 2 for c in h)
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        else:
            r, g, b = (float(x.strip().rstrip("%")) for x in colour[colour.index("(") + 1:colour.index(")")].split(",")[:3])
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
    except (ValueError, IndexError):
        return None


def gtk_wants_dark(css: str | None = None, ini: str | None = None) -> bool | None:
    """True/False when the user's GTK setup (e.g. the gtk.css that iNiR generates from your wallpaper) makes the
    window background clearly dark or light; None when it says nothing. Used only when the desktop does not
    tell apps its light/dark preference, so apps do not end up dark-themed colours on light widgets."""
    cfg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gtk-4.0"
    try:
        if css is None:
            css = (cfg / "gtk.css").read_text()
        if ini is None:
            ini = (cfg / "settings.ini").read_text() if (cfg / "settings.ini").exists() else ""
    except OSError:
        css, ini = css or "", ini or ""
    m = _BG.search(css or "")
    if m:
        lum = _luminance(m.group(1))
        if lum is not None:
            return lum < 0.5
    m2 = re.search(r"gtk-application-prefer-dark-theme\s*=\s*(\w+)", ini or "")
    if m2:
        return m2.group(1).lower() in ("1", "true")
    return None
