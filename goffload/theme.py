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
    p = find_css()
    if not p:
        return None, None
    try:
        return normalize(p.read_text()), p
    except OSError:
        return None, p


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
