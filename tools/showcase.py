# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Take the README screenshots: runs the real app headlessly against a fake card of generated test footage.

    xvfb-run -a -s "-screen 0 1400x900x24" env GSK_RENDERER=cairo GDK_BACKEND=x11 NO_AT_BRIDGE=1 \
        /usr/bin/python3 tools/showcase.py docs/screenshots

The colours are a *sample* iNiR/matugen palette (colors.json), standing in for the wallpaper colours on a real desktop.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/screenshots").resolve()
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="goffload-shots-"))
(TMP / "home").mkdir()
PALETTE = TMP / "colors.json"
PALETTE.write_text(json.dumps({
    "primary": "#8bd0e0", "on_primary": "#00363e", "surface": "#0e1415", "on_surface": "#dde3e5",
    "surface_container_low": "#161d1e", "surface_container": "#1a2122", "surface_container_high": "#252b2d",
    "error": "#ffb4ab", "on_error": "#690005", "outline": "#899295"}))
os.environ.update(GOFFLOAD_CONFIG_DIR=str(TMP / "cfg"), GOFFLOAD_DATA_DIR=str(TMP / "data"),
                  GOFFLOAD_CACHE_DIR=str(TMP / "cache"), HOME=str(TMP / "home"), GOFFLOAD_PALETTE=str(PALETTE),
                  XDG_CONFIG_HOME=str(TMP / "home" / ".config"), XDG_STATE_HOME=str(TMP / "home" / ".state"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

import make_test_media  # noqa: E402
from goffload.config import Config  # noqa: E402

card = TMP / "run" / "media" / "GOPRO"
make_test_media.build(card)
Config(library_root=str(TMP / "GoPro Footage"), extra_roots=[str(card)], jobs=2, on_insert="nothing",
       backup_targets=[{"name": "nas", "type": "path", "path": str(TMP / "nas")}]).save()


def pump(cond=lambda: False, timeout=10.0):
    end = time.time() + timeout
    ctx = GLib.MainContext.default()
    while time.time() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def shot(widget, name):
    for _ in range(8):
        pump(timeout=0.3)
        w, h = widget.get_width(), widget.get_height()
        if not w or not h:
            continue
        snap = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(widget).snapshot(snap, w, h)
        node = snap.to_node()
        if node is None:
            continue
        widget.get_native().get_renderer().render_texture(node, None).save_to_png(str(OUT / f"{name}.png"))
        print("shot", name, f"{w}x{h}", flush=True)
        return
    print("NO SHOT", name, flush=True)


from goffload.ui.app import App  # noqa: E402
from goffload.ui.browser import CardPreview  # noqa: E402
from goffload.ui.player import PlayerWindow  # noqa: E402

app = App()
app.register(None)
app.activate()
pump(lambda: app.win is not None)
win = app.win
win.set_default_size(1180, 760)
win.present()
pump(timeout=1.0)

imp = win.importer
pump(lambda: len(imp.rows) == 1, 10)
row = next(iter(imp.rows.values()))
pump(lambda: "files" in (row.get_subtitle() or ""), 5)
shot(win, "01-import")

# ---- look inside the card before copying anything
win.open_card_browser(row._source)
br = win._browsers[row._source.id]
br.set_default_size(1180, 760)
pump(lambda: len(br.tiles) == 8, 10)
pump(lambda: len(list((TMP / "cache" / "card-thumbs").rglob("*.jpg"))) >= 8, 30)
pump(timeout=1.5)
for t in br.tiles[:4]:
    t.check.set_active(True)
shot(br, "02-card-browser")
photo = next(t for t in br.tiles if t.group.media[0].name.endswith(".JPG"))
pv = CardPreview(br, photo.group, on_pick=lambda: None)
pv.set_default_size(1000, 640)
pv.present()
pump(timeout=2.5)
shot(pv, "03-photo-preview")
pv.close()
br.select_all()
br.start_import()
pump(lambda: win.catalog.stats()["clips"] == 9, 60)
from goffload.ui.review import ReviewDialog  # noqa: E402
pump(lambda: any(isinstance(w, ReviewDialog) for w in app.get_windows()), 15)
rv = next((w for w in app.get_windows() if isinstance(w, ReviewDialog)), None)
if rv:
    rv.set_default_size(720, 700)
    pump(timeout=1.5)
    shot(rv, "04-clear-card")
    for chk, c in rv.rows[:2]:
        chk.set_active(True)
    rv._confirm(None)
    pump(timeout=1.5)
    shot(rv, "04b-delete-prompt")
    rv.force_close()
pump(timeout=0.5)

# ---- library
cat = win.catalog
clips = cat.clips()
vids = sorted((c for c in clips if c["kind"] == "video"), key=lambda c: c["name"])
a, b = cat.create_shoot("Desert trip"), cat.create_shoot("City walk")
for c in vids[:3]:
    cat.set_field(c["id"], "shoot_id", a)
for c in vids[3:]:
    cat.set_field(c["id"], "shoot_id", b)
cat.set_field(vids[0]["id"], "rating", 5)
cat.add_tag(vids[0]["id"], "sunrise")
cat.add_tag(vids[0]["id"], "favourite")
cat.add_bookmark(vids[0]["id"], 2.5, label="Great moment")
cat.add_bookmark(vids[0]["id"], 5.0, label="HiLight", origin="camera")
win.stack.set_visible_child_name("library")
win.library.reload_folders()
win.library.refresh()
pump(lambda: len(list((TMP / "cache" / "thumbs").rglob("*.jpg"))) >= 9, 30)
pump(timeout=2.0)
shot(win, "05-library")

group = next(g for g in win.library._groups if len(g) == 2)
pw = PlayerWindow(win, cat, group, 0, on_change=lambda: None)
pw.set_default_size(1100, 760)
pw.present()
pump(timeout=3.0)
pw.add_bookmark()
pump(timeout=1.0)
shot(pw, "06-player")
pw.close()

win.backup_page.refresh()
win.stack.set_visible_child_name("backup")
pump(timeout=1.0)
shot(win, "07-backup")
win.stack.set_visible_child_name("settings")
pump(timeout=1.0)
shot(win, "08-settings")

# ---- narrow window
win.set_default_size(460, 760)
win.stack.set_visible_child_name("import")
pump(lambda: win.switcher_bar.get_reveal(), 5)
pump(timeout=1.0)
shot(win, "09-narrow-import")
win.stack.set_visible_child_name("library")
pump(timeout=1.5)
shot(win, "10-narrow-library")
print("done")
