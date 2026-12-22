# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Drives the real GTK4 app headlessly. Run with the *system* Python (it owns PyGObject):

    xvfb-run -a env GSK_RENDERER=cairo /usr/bin/python3 tests/gtk_smoke.py OUTDIR

Prints one `PASS name` / `FAIL name: why` line per check and exits non-zero on any FAIL.
Screenshots of every page are written to OUTDIR.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
OUT.mkdir(parents=True, exist_ok=True)
TMP = Path(tempfile.mkdtemp(prefix="goffload-smoke-"))
os.environ.update(GOFFLOAD_CONFIG_DIR=str(TMP / "cfg"), GOFFLOAD_DATA_DIR=str(TMP / "data"),
                  GOFFLOAD_CACHE_DIR=str(TMP / "cache"), HOME=str(TMP / "home"))
(TMP / "home").mkdir()

# Fake pacman/pkexec/systemctl/rclone so the app's "install / enable / sign in" buttons can be exercised
STUB = TMP / "stubbin"
STUB.mkdir()
STATE = TMP / "stubstate"
STATE.mkdir()
LOG = TMP / "stub.log"


def stub(name, body):
    p = STUB / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


stub("pacman", f'[ "$1" = -Qq ] || exit 0\n[ -f {STATE}/installed ] && exit 0\n'
               'case "$2" in gst-libav|rclone) exit 1;; esac\nexit 0\n')
stub("pkexec", f'echo "pkexec $@" >> {LOG}\ntouch {STATE}/installed\nexit 0\n')
stub("systemctl", f'echo "systemctl $@" >> {LOG}\n[ -f {STATE}/fail-systemctl ] && {{ echo "no bus" >&2; exit 1; }}\n'
                  f'case "$2" in enable) touch {STATE}/enabled;; disable) rm -f {STATE}/enabled;; '
                  f'is-enabled) [ -f {STATE}/enabled ] && echo enabled || echo disabled;; esac\nexit 0\n')
stub("rclone", f'echo "rclone $@" >> {LOG}\n[ "$1" = config ] && touch {STATE}/gdrive\n'
               f'[ "$1" = listremotes ] && [ -f {STATE}/gdrive ] && echo "gdrive:"\nexit 0\n')
os.environ["PATH"] = f"{STUB}:{os.environ['PATH']}"

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

from goffload.config import Config  # noqa: E402

failures = []


def check(name, cond, why=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f": {why}"), flush=True)
    if not cond:
        failures.append(name)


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
    for _ in range(5):
        pump(timeout=0.3)
        w, h = widget.get_width(), widget.get_height()
        if not w or not h:
            continue
        p = Gtk.WidgetPaintable.new(widget)
        snap = Gtk.Snapshot()
        p.snapshot(snap, w, h)
        node = snap.to_node()
        if node is None:
            continue
        tex = widget.get_native().get_renderer().render_texture(node, None)
        tex.save_to_png(str(OUT / f"{name}.png"))
        return
    print(f"NOTE no screenshot for {name} size={widget.get_width()}x{widget.get_height()} mapped={widget.get_mapped()}", flush=True)


def is_real_window(w) -> bool:
    """An ordinary top-level window: no parent, not modal, and resizable (a tiling desktop tiles it)."""
    return w.get_transient_for() is None and not w.get_modal() and w.get_resizable() and not w.get_hide_on_close()


def tree(widget, cls, found=None):
    found = [] if found is None else found
    if isinstance(widget, cls):
        found.append(widget)
    c = widget.get_first_child()
    while c is not None:
        tree(c, cls, found)
        c = c.get_next_sibling()
    return found


def make_video(path, secs, color):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(secs), "-pix_fmt", "yuv420p",
                    "-shortest", str(path)], check=True)


# ---------------------------------------------------------------- fixtures
card = TMP / "run" / "media" / "GOPRO"
d = card / "DCIM" / "100GOPRO"
make_video(d / "GX010001.MP4", 3, "red")
make_video(d / "GX020001.MP4", 2, "orange")      # chapter 2 of recording 0001
make_video(d / "GX010002.MP4", 4, "blue")
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360", "-frames:v", "1",
                str(d / "GOPR0003.JPG")], check=True)
cfg = Config(library_root=str(TMP / "lib"), extra_roots=[str(card)], jobs=2, on_insert="nothing")
cfg.save()

# ---------------------------------------------------------------- app boots
from goffload.ui.app import App  # noqa: E402

app = App()
app.register(None)
app.activate()
pump(lambda: app.win is not None)
win = app.win
check("window opens", win is not None and win.get_title() == "GoPro Offload")
win.set_default_size(1100, 720)
win.present()
pump(timeout=0.6)

imp = win.importer
check("card detected on Import page", pump(lambda: len(imp.rows) == 1), f"rows={list(imp.rows)}")
row = next(iter(imp.rows.values()), None)
pump(lambda: row is not None and "4 files" in (row.get_subtitle() or ""), 5)
check("card row shows file count", row is not None and "4 files" in (row.get_subtitle() or ""),
      row.get_subtitle() if row else "no row")
shot(win, "1-import")


# ---------------------------------------------------------------- preview before import (nothing is copied until chosen)
from goffload.ui.browser import CardPreview  # noqa: E402

sid = next(iter(imp.rows))
src0 = imp.rows[sid]._source
win.open_card_browser(src0)
br = win._browsers.get(src0.id)
check("card browser opens", br is not None)
check("card browser is a real window, not a floating child", is_real_window(br))
check("browser lists the card's recordings", pump(lambda: len(br.tiles) == 3, 8), f"tiles={len(br.tiles)}")
check("opening the card copied NOTHING", not (TMP / "lib").exists() or not list((TMP / "lib").rglob("*.*")))
check("catalog still empty", win.catalog.stats()["clips"] == 0)
check("nothing is ticked by default", not br.selected() and not br.btn.get_sensitive() and br.summary.get_label() == "Nothing selected")
check("thumbnails read straight from the card", pump(lambda: len(list((TMP / "cache" / "card-thumbs").rglob("*.jpg"))) >= 3, 15),
      str(list((TMP / "cache").rglob("*.jpg"))[:3]))
pump(timeout=1.0)
shot(br, "9-card-browser")
check("still nothing copied after thumbnails", not (TMP / "lib").exists() or not list((TMP / "lib").rglob("*.*")))
two_part = next(t for t in br.tiles if len(t.group.media) == 2)
t_single = next(t for t in br.tiles if t.group.recording == "GX0002")
# ---- real mouse clicks (X events), not just method calls: a click must toggle exactly once, every time
import shutil as _sh  # noqa: E402
if _sh.which("xdotool"):
    wid = subprocess.run(["xdotool", "search", "--name", "GoPro card"], capture_output=True, text=True).stdout.split()
    if wid:
        wid = wid[-1]
        def click_tile(t):
            ok, pt = t.box.compute_point(br, Graphene.Point().init(40, 40))
            subprocess.run(["xdotool", "mousemove", "--window", wid, str(int(pt.x)), str(int(pt.y)), "click", "1"], check=True)
            pump(timeout=0.4)
        tgt = next(t for t in br.tiles if t.group.recording == "GX0002")
        results = []
        for want in (True, False, True, False, True, False):
            click_tile(tgt)
            results.append(tgt.check.get_active() == want)
        check("six real clicks toggle the recording exactly six times", all(results), str(results))
        other = next(t for t in br.tiles if t.group.recording != "GX0002" and not t.group.imported)
        click_tile(other)
        check("clicking a tile ticks only that tile", other.check.get_active() and not tgt.check.get_active())
        click_tile(other)
        br.select_none()
    else:
        print("NOTE xdotool could not find the browser window; skipped real-click test", flush=True)
pv = CardPreview(br, two_part.group, on_pick=lambda: two_part.check.set_active(True))
pv.present()
pump(timeout=1.0)
check("preview offers both chapters", pv.parts.get_visible() and pv.parts.get_selected() == 0)
pv._pick()
check("'Select for import' ticks that recording", two_part.check.get_active() and "1 selected" in br.summary.get_label())
two_part.check.set_active(False)
br.select_all()
check("Select all ticks every recording", len(br.selected()) == 3 and "3 selected" in br.summary.get_label())
br.select_none()
check("Select none clears", not br.selected())
t_single.check.set_active(True)
check("import button shows the choice", br.btn.get_sensitive() and "Import 1 selected" == br.btn.get_label())
br.start_import()
check("only the ticked recording is copied", pump(lambda: not win._browsers and win.catalog.stats()["clips"] == 1, 30),
      f"clips={win.catalog.stats()['clips']} browsers={list(win._browsers)}")
libfiles = sorted(p.name for p in (TMP / "lib").rglob("*") if p.is_file())
check("exactly that recording is in the library", libfiles == ["GX010002.MP4"], str(libfiles))
check("the card is untouched", len(list(d.iterdir())) == 4)
def review_windows():
    from goffload.ui.review import ReviewDialog as _RD
    return [w for w in app.get_windows() if isinstance(w, _RD)]


pump(lambda: bool(review_windows()), 10)
dlg = (review_windows() or [None])[0]
check("clear-card list opens after a chosen import", dlg is not None and "Clear the card" in dlg.get_title())
if dlg is not None:
    dlg.force_close()
pump(timeout=0.4)
win.open_card_browser(src0)
br2 = win._browsers[src0.id]
pump(lambda: len(br2.tiles) == 3, 8)
done_tile = next(t for t in br2.tiles if t.group.recording == "GX0002")
check("already-imported recording is marked and cannot be re-ticked", done_tile.group.imported and not done_tile.check.get_sensitive())
br2.select_all()
check("Select all skips what is already imported", len(br2.selected()) == 2 and done_tile not in br2.selected())
br2.close()
pump(timeout=0.4)
check("closing the browser forgets it", not win._browsers)

# ---------------------------------------------------------------- narrow windows stay comfortable
win.set_default_size(460, 720)
win.stack.set_visible_child_name("import")
check("narrow window moves the tabs to the bottom", pump(lambda: win.switcher_bar.get_reveal(), 5), f"width={win.get_width()}")
pump(timeout=0.8)
shot(win, "12-narrow-import")
win.stack.set_visible_child_name("library")
pump(timeout=0.8)
check("library sidebar collapses on a narrow window", win.library.split.get_collapsed())
sr = win.library.search
check("library search stays visible when narrow", sr.get_mapped() and sr.get_width() >= 120 and sr.get_height() > 0,
      f"mapped={sr.get_mapped()} size={sr.get_width()}x{sr.get_height()} side_btn={win.library.side_btn.get_visible()}")
shot(win, "13-narrow-library")
win.set_default_size(1100, 720)
check("wide window puts the tabs back in the header", pump(lambda: not win.switcher_bar.get_reveal(), 5), f"width={win.get_width()}")
win.stack.set_visible_child_name("import")

# ---------------------------------------------------------------- closing the window mid-import keeps copying
win.importer.active["fake"] = object()
sent = []
win.notifier.send = lambda *a, **k: sent.append(a)
check("closing the window while importing only hides it", win._close_requested() is True and not win.get_visible() and sent)
win.importer.active.pop("fake")
win.present()
check("with nothing running, closing really closes", win._close_requested() is False)

# ---------------------------------------------------------------- photos and sorting in the card browser
import os  # noqa: E402
from goffload.config import Config as _Cfg, SORT_CHOICES  # noqa: E402
from goffload.sources.mounted import MountedCardSource  # noqa: E402

c2 = TMP / "run" / "media" / "HERO2"
d2 = c2 / "DCIM" / "100GOPRO"
d2.mkdir(parents=True)
for i, (name, size) in enumerate((("GOPR0101.JPG", "5568x4176"), ("GOPR0102.JPG", "4000x3000"), ("GOPR0103.JPG", "2000x1500"))):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}", "-vf", "noise=alls=30:allf=t",
                    "-frames:v", "1", "-q:v", "2", str(d2 / name)], check=True)
    os.utime(d2 / name, (1_700_000_000 + i * 5000, 1_700_000_000 + i * 5000))
raw_preview = (d2 / "GOPR0101.JPG").read_bytes()
(d2 / "G0010104.GPR").write_bytes(b"II*\x00" + b"\x00" * 900 + raw_preview + b"\x07" * 400)   # RAW with an embedded preview
(d2 / "G0010105.GPR").write_bytes(b"II*\x00" + b"\x00" * 3000)                                    # RAW with nothing readable
make_video(d2 / "GX010106.MP4", 2, "green")
for i, nm in enumerate(("G0010104.GPR", "G0010105.GPR", "GX010106.MP4")):
    os.utime(d2 / nm, (1_700_020_000 + i * 5000, 1_700_020_000 + i * 5000))

src2 = MountedCardSource(c2)
win.open_card_browser(src2)
br3 = win._browsers[src2.id]
check("photo card lists every recording", pump(lambda: len(br3.tiles) == 6, 10), f"tiles={len(br3.tiles)}")


def order():
    out, i = [], 0
    while (c := br3.flow.get_child_at_index(i)) is not None:
        out.append(c.tile.group.media[0].name)
        i += 1
    return out


def by(name):
    return next(t for t in br3.tiles if t.group.media[0].name == name)


check("photo thumbnails appear (large JPEG, RAW with preview)",
      pump(lambda: all(not by(n).ph.get_visible() for n in ("GOPR0101.JPG", "GOPR0102.JPG", "GOPR0103.JPG", "G0010104.GPR", "GX010106.MP4")), 25),
      str([(t.group.media[0].name, t.ph.get_visible(), t.sub.get_label()) for t in br3.tiles]))
bad = by("G0010105.GPR")
check("an unreadable RAW keeps a placeholder and says so instead of a blank tile",
      pump(lambda: "no preview" in bad.sub.get_label(), 10) and bad.ph.get_visible(), bad.sub.get_label())
check("photo tiles show their resolution", "5568×4176" in by("GOPR0101.JPG").sub.get_label(), by("GOPR0101.JPG").sub.get_label())
pump(timeout=0.8)
shot(br3, "10-photo-browser")
check("nothing copied while browsing photos", not any(p.is_file() for p in (TMP / "lib").rglob("GOPR01*")))

expect = {
    "date_old": ["GOPR0101.JPG", "GOPR0102.JPG", "GOPR0103.JPG", "G0010104.GPR", "G0010105.GPR", "GX010106.MP4"],
    "date_new": ["GX010106.MP4", "G0010105.GPR", "G0010104.GPR", "GOPR0103.JPG", "GOPR0102.JPG", "GOPR0101.JPG"],
    "name": sorted(["GOPR0101.JPG", "GOPR0102.JPG", "GOPR0103.JPG", "G0010104.GPR", "G0010105.GPR", "GX010106.MP4"], key=str.lower),
}
for key, want in expect.items():
    br3.sort.set_selected(SORT_CHOICES.index(key))
    check(f"sort: {key}", order() == want, str(order()))
br3.sort.set_selected(SORT_CHOICES.index("size_big"))
sizes = [by(n).group.size for n in order()]
check("sort: size, largest first", sizes == sorted(sizes, reverse=True), str(sizes))
br3.sort.set_selected(SORT_CHOICES.index("size_small"))
sizes = [by(n).group.size for n in order()]
check("sort: size, smallest first", sizes == sorted(sizes), str(sizes))
br3.sort.set_selected(SORT_CHOICES.index("type"))
kinds = [by(n).group.media[0].kind for n in order()]
check("sort: type puts videos before photos", kinds[0] == "video" and kinds[1:] == ["photo"] * 5, str(kinds))
br3.sort.set_selected(SORT_CHOICES.index("date_new"))
check("the chosen sort is remembered", _Cfg.load().card_sort == "date_new")
br3.close()
win.open_card_browser(src2)
br3 = win._browsers[src2.id]
pump(lambda: len(br3.tiles) == 6, 10)
check("a new browser opens with the remembered sort", br3.sort_choice == "date_new" and order()[0] == "GX010106.MP4", str(order()))

pvp = CardPreview(br3, by("GOPR0101.JPG").group, on_pick=lambda: None)
pvp.present()
check("photo preview is a real window", is_real_window(pvp))
check("a 23 MP photo previews (decoded off the main thread, shown at screen size)",
      pump(lambda: pvp.stack.get_visible_child_name() == "photo", 15) and pvp.picture.get_paintable().get_intrinsic_width() <= 2600,
      pvp.stack.get_visible_child_name())
shot(pvp, "11-photo-preview")
pvp.close()
pvr = CardPreview(br3, by("G0010104.GPR").group, on_pick=lambda: None)
pvr.present()
check("a RAW photo previews through its embedded image", pump(lambda: pvr.stack.get_visible_child_name() == "photo", 15))
pvr.close()
pvb = CardPreview(br3, bad.group, on_pick=lambda: None)
pvb.present()
check("an unreadable photo explains itself instead of hanging",
      pump(lambda: "could not be shown" in pvb.info.get_label(), 15), pvb.info.get_label())
pvb.close()
br3.close()
pump(timeout=0.4)
check("photo browser closed cleanly", not win._browsers)

# ---------------------------------------------------------------- import
sid = next(iter(imp.rows))
btn = imp.buttons[sid]
btn.emit("clicked")
check("button turns into Cancel while importing", btn.get_label() == "Cancel")
check("import finishes", pump(lambda: sid not in imp.active and win.catalog.stats()["clips"] == 4, 30),
      f"clips={win.catalog.stats()['clips']} active={list(imp.active)}")
check("library files exist", len(list((TMP / "lib").rglob("*.MP4"))) == 3 and len(list((TMP / "lib").rglob("*.JPG"))) == 1)
check("no .part files", not list((TMP / "lib").rglob("*.part")))
check("card untouched after import", len(list(d.iterdir())) == 4)
pump(timeout=1.0)
auto = (review_windows() or [None])[0]
check("review dialog opens by itself after a clean import", auto is not None and "Clear the card" in auto.get_title())
shot(win, "2a-review-auto")
if auto is not None:
    auto.force_close()
pump(timeout=0.4)

# ---------------------------------------------------------------- delete review dialog
dialogs = []
orig_choose = Adw.AlertDialog.choose
Adw.AlertDialog.choose = lambda self, parent, cancel, cb, *a: (dialogs.append(self), cb(self, None, *a))[1]
RESP = ["delete"]
Adw.AlertDialog.choose_finish = lambda self, res: RESP[0]
from goffload.sources.mounted import MountedCardSource  # noqa: E402
from goffload.ui.review import ReviewDialog  # noqa: E402

done_msgs = []
rv = ReviewDialog(win, MountedCardSource(card), win.catalog, on_done=done_msgs.append)
rv.present(win)
check("clear-card list is a real window, not an overlay", is_real_window(rv) and not isinstance(rv, Adw.Dialog))
check("review lists 3 recordings", pump(lambda: len(rv.rows) == 3, 5), f"rows={len(rv.rows)}")
check("nothing preselected", not rv.selected() and not rv.btn.get_sensitive())
check("all verified (unlocked)", all(c.verified for _, c in rv.rows))
shot(win, "2-review")
chosen = [(chk, c) for chk, c in rv.rows if c.recording == "GX0002"][0]
chosen[0].set_active(True)
check("delete button enables on selection", rv.btn.get_sensitive() and len(rv.selected()) == 1)
# ---- password mode (the default): the system prompt is the lock
from goffload import system  # noqa: E402
auth_calls = []
def fake_auth(status):
    def f(timeout=300):
        auth_calls.append(status)
        return status, {"ok": "", "denied": "The password was cancelled or wrong, so nothing was deleted.",
                        "no_agent": "Your desktop has no password prompt running (a polkit agent), so nothing was deleted."}[status]
    return f
check("password check is on by default", win.cfg.ask_password_to_delete is True)
system.authorize = fake_auth("denied")      # never call the real prompt (as root it would just succeed)
RESP[0] = "cancel"
rv._confirm(None)
RESP[0] = "delete"
check("first dialog says a password comes next", "password" in dialogs[-1].get_body().lower() and "cannot be undone" in dialogs[-1].get_body())
for status in ("denied", "no_agent"):
    system.authorize = fake_auth(status)
    rv._confirm(None)
    pump(lambda: len(auth_calls) >= (1 if status == "denied" else 2), 5)
    pump(timeout=0.5)
    check(f"password {status}: nothing deleted", (d / "GX010002.MP4").exists() and not done_msgs,
          f"left={sorted(p.name for p in d.iterdir())}")
    check(f"password {status}: tells you why", "nothing was deleted" in rv.summary.get_label(), rv.summary.get_label())
    chosen[0].set_active(False); chosen[0].set_active(True)

# ---- typed mode (for desktops without a password prompt)
win.cfg.ask_password_to_delete = False
n_before = len(dialogs)
rv2c = None
dialogs_before = len(dialogs)
RESP[0] = "cancel"
rv._confirm(None)
dd = dialogs[-1]
check("typed mode: confirmation dialog shown", len(dialogs) == dialogs_before + 1 and "cannot be undone" in dd.get_body())
check("delete is locked until DELETE is typed", not dd.get_response_enabled("delete"))
dd._confirm_entry.set_text("delet")
check("a partial word does not unlock it", not dd.get_response_enabled("delete"))
dd._confirm_entry.set_text(" delete ")
check("typing DELETE unlocks it", dd.get_response_enabled("delete"))
dd._confirm_entry.set_text("")
check("clearing the box locks it again", not dd.get_response_enabled("delete"))
check("cancelling deletes nothing", (d / "GX010002.MP4").exists() and not done_msgs)
RESP[0] = "delete"
win.cfg.ask_password_to_delete = True
system.authorize = fake_auth("ok")
rv._confirm(None)
check("approved password: deleted only the chosen recording", pump(lambda: bool(done_msgs), 8) and not (d / "GX010002.MP4").exists()
      and (d / "GX010001.MP4").exists() and (d / "GX020001.MP4").exists() and (d / "GOPR0003.JPG").exists(),
      f"msgs={done_msgs} left={sorted(p.name for p in d.iterdir())}")
check("library copy of deleted clip kept", any(TMP.glob("lib/**/GX010002.MP4")))

# a file recorded after the import must be locked
make_video(d / "GX010009.MP4", 1, "green")
rv2 = ReviewDialog(win, MountedCardSource(card), win.catalog)
rv2.present(win)
pump(lambda: len(rv2.rows) == 3, 5)
locked = [c for _, c in rv2.rows if c.recording == "GX0009"]
check("new un-imported recording is locked", locked and not locked[0].verified and "not imported" in locked[0].reason,
      str([(c.recording, c.verified, c.reason) for _, c in rv2.rows]))
rv2.close()
rv.close()

# ---------------------------------------------------------------- library
lib = win.library
win.stack.set_visible_child_name("library")
lib.reload_folders()
lib.refresh()
tiles = lambda: len([1 for _ in iter(lambda c=[lib.flow.get_first_child()]: c.__setitem__(0, c[0].get_next_sibling()) or c[0], None)]) + 1 if lib.flow.get_first_child() else 0
check("chapters grouped into one tile (3 tiles for 4 clips)", len(lib._groups) == 3,
      f"groups={[[c['name'] for c in g] for g in lib._groups]}")
check("a tile has two parts", any(len(g) == 2 for g in lib._groups))
pump(lambda: len(list((TMP / "cache" / "thumbs").rglob("*.jpg"))) >= 3, 15)
n_thumbs = len(list((TMP / "cache" / "thumbs").rglob("*.jpg")))
check("thumbnails generated", n_thumbs >= 3, f"{n_thumbs}")
pump(timeout=1.0)
clip0 = next(c for g in lib._groups for c in g if c["name"] == "GX010001.MP4")
info = win.catalog.get_clip(clip0["id"])
check("metadata probed", info["width"] == 640 and info["height"] == 360 and abs(info["duration"] - 3) < 0.3 and info["fps"] == 30.0,
      str({k: info[k] for k in ("width", "height", "duration", "fps")}))
shot(win, "3-library")

# folder sidebar + filters
rows = [r for r in tree(lib.folders, Adw.ActionRow)]
check("sidebar lists All + a day", len(rows) >= 2 and rows[0].get_title() == "All clips")
sid_shoot = win.catalog.create_shoot("Moab trip")
win.catalog.set_field(clip0["id"], "shoot_id", sid_shoot)
lib.reload_folders()
shoot_row = next((r for r in tree(lib.folders, Adw.ActionRow) if r.get_title() == "Moab trip"), None)
check("shoot appears as a folder", shoot_row is not None)
lib.folders.select_row(shoot_row)
pump(timeout=0.3)
check("selecting a folder filters the grid", len(lib._groups) == 1 and lib._groups[0][0]["id"] == clip0["id"],
      str(len(lib._groups)))
lib.folders.select_row(tree(lib.folders, Adw.ActionRow)[0])
pump(timeout=0.3)
lib.search.set_text("GX0100")
pump(timeout=0.6)
check("search filters", all("GX0100" in c["name"] for g in lib._groups for c in g) and lib._groups, str(lib._groups and [c["name"] for g in lib._groups for c in g]))
lib.search.set_text("")
lib.kind.set_selected(2)
pump(timeout=0.5)
check("photo filter", len(lib._groups) == 1 and lib._groups[0][0]["kind"] == "photo")
lib.kind.set_selected(0)
pump(timeout=0.5)

# ---------------------------------------------------------------- player
from goffload.ui.player import PlayerWindow  # noqa: E402

group = next(g for g in lib._groups if len(g) == 2)
changes = []
pw = PlayerWindow(win, win.catalog, group, 0, on_change=lambda: changes.append(1))
pw.present()
check("player is a real window", is_real_window(pw))
pump(timeout=1.5)
check("player opens with part navigation", pw.part_label.get_label() == "Part 1 of 2" and pw.next_btn.get_sensitive() and not pw.prev_btn.get_sensitive())
pw.add_bookmark()
check("bookmark saved", len(win.catalog.bookmarks(group[0]["id"])) == 1 and changes)
pw.range_start = 0.5
pw.seek = lambda t: None
pw.position = lambda: 2.0
pw.mark_range()
bms = win.catalog.bookmarks(group[0]["id"])
check("range saved", len(bms) == 2 and any(b["t_end"] == 2.0 and b["t_start"] == 0.5 for b in bms), str(bms))
pw.set_rating(4)
check("rating saved", win.catalog.get_clip(group[0]["id"])["rating"] == 4)
pw.set_rating(4)
check("clicking the same star clears it", win.catalog.get_clip(group[0]["id"])["rating"] == 0)
pw.tag_row.set_text("surf, sunset")
pw._tags_changed()
check("tags saved", win.catalog.tags(group[0]["id"]) == ["sunset", "surf"])
pw.notes_row.set_text("great light")
pw._notes_changed()
check("notes saved", win.catalog.get_clip(group[0]["id"])["notes"] == "great light")
rng = next(b for b in bms if b["t_end"])
pw.export(rng)
exp_dir = Path(win.catalog.local_path(group[0]["id"])).parent / "clips"
check("range export produced a playable file", pump(lambda: any(exp_dir.glob("*.MP4")), 15), str(list(exp_dir.glob("*"))))
pw.step_clip(+1)
check("next part loads", pw.part_label.get_label() == "Part 2 of 2" and pw.clip["name"] == "GX020001.MP4")
shot(pw, "4-player")
pw.close()

# ---------------------------------------------------------------- backup / settings pages
cfg2 = win.cfg
cfg2.backup_targets = [{"name": "nas", "type": "path", "path": str(TMP / "nas")}]
win.backup_page.refresh()
win.stack.set_visible_child_name("backup")
pump(timeout=0.5)
shot(win, "5-backup")
win.run_backups()
check("backup from the UI copies files", pump(lambda: (TMP / "nas" / "_goffload-state" / "catalog.db").exists(), 20),
      str(list((TMP / "nas").rglob("*"))[:5]))
win.stack.set_visible_child_name("settings")
pump(timeout=0.5)
shot(win, "6-settings")
win.settings = [c for c in tree(win.stack, Adw.SwitchRow)]
sw = next(r for r in win.settings if r.get_title() == "Eject card after importing")
sw.set_active(True)
check("settings persist to disk", Config.load().eject_after is True)


# ---------------------------------------------------------------- command-free setup flows
from goffload import system as _system  # noqa: E402

RESP[0] = "ok"
check("banner offers to install missing packages", pump(lambda: win.banner.get_revealed(), 8),
      f"missing={win._missing}")
check("settings page lists what is missing", "gst-libav" in win.settings_page.sys_row.get_subtitle()
      and win.settings_page.sys_btn.get_visible())
n_dialogs = len(dialogs)
win.install_missing()
check("install asks for confirmation first", len(dialogs) == n_dialogs + 1 and "pacman" in dialogs[-1].get_body())
check("install runs through pkexec and the banner goes away",
      pump(lambda: not win.banner.get_revealed() and LOG.exists() and "pkexec pacman -S --needed --noconfirm" in LOG.read_text(), 10),
      LOG.read_text() if LOG.exists() else "no log")
check("system check turns green", pump(lambda: "installed" in win.settings_page.sys_row.get_title(), 8),
      win.settings_page.sys_row.get_title())
shot(win, "8-settings-ok")

# backup targets: folder picker result -> saved; remove -> gone
bp = win.backup_page
nas = TMP / "nasdir"
nas.mkdir()
t = bp.add_path_target(nas)
check("backup folder target saved to settings", any(x["path"] == str(nas) for x in Config.load().backup_targets), str(Config.load().backup_targets))
check("a local folder gets no mount guard", "mountpoint" not in t)
t2 = bp.add_path_target(nas)
names = [x["name"] for x in Config.load().backup_targets]
check("duplicate names are made unique", t2["name"] != t["name"] and t["name"] in names and t2["name"] in names
      and len(set(names)) == len(names), str(names))
bp.remove_target(t2["name"])
names = [x["name"] for x in Config.load().backup_targets]
check("target removed, others kept", t2["name"] not in names and t["name"] in names, str(names))
win.stack.set_visible_child_name("backup")
shot(win, "5-backup")

# Google Drive sign-in through the (stub) rclone
bp._drive_signin()
check("Google Drive sign-in adds a target", pump(lambda: any(x.get("remote") == "gdrive:GoPro" for x in Config.load().backup_targets), 8),
      str(Config.load().backup_targets))
check("sign-in used the narrow scope", "rclone config create gdrive drive scope drive.file" in LOG.read_text())
check("sign-in button re-enabled", bp.drive_btn.get_sensitive())
bp._drive_signin()
pump(timeout=1)
check("signing in twice does not add a duplicate", sum(1 for x in Config.load().backup_targets if x.get("remote") == "gdrive:GoPro") == 1)

# automatic-import switch drives the systemd service
sp = win.settings_page
pump(lambda: not sp._svc_guard, 5)
sp.svc.set_active(True)
check("background-watch switch enables the service", pump(lambda: "systemctl --user enable --now goffload-watch.service" in LOG.read_text(), 8))
sp.svc.set_active(False)
check("switching it off disables the service", pump(lambda: "systemctl --user disable --now goffload-watch.service" in LOG.read_text(), 8))
(STATE / "fail-systemctl").write_text("")
sp.svc.set_active(True)
check("a failing service change flips the switch back", pump(lambda: sp.svc.get_active() is False and not sp._svc_guard, 8))
(STATE / "fail-systemctl").unlink()

# colours button, library folder
sp._setup_colors()
check("colours button installs the template", (TMP / "home/.config/caelestia/templates/goffload.css").exists())
sp.set_library(str(TMP / "lib2"))
check("library folder change is saved", Config.load().library_root == str(TMP / "lib2") and Config.load().library_mountpoint == "")
sp.set_library(str(TMP / "lib"))


# ---------------------------------------------------------------- settings combo, auto-open on insert, diagnostics
sp = win.settings_page
sp.mode.set_selected(1)
check("'when a card is plugged in' saves", Config.load().on_insert == "import")
sp.mode.set_selected(0)
check("default choice is 'show me what is on it'", Config.load().on_insert == "review")
for sid_ in list(imp.rows):
    imp.group.remove(imp.rows.pop(sid_)); imp.bars.pop(sid_, None); imp.buttons.pop(sid_, None)
imp.prompted.clear()
win.cfg.on_insert = "review"
imp.scan()
check("review mode opens the card browser by itself when a card appears", pump(lambda: bool(win._browsers), 8))
for b_ in list(win._browsers.values()):
    b_.close()
pump(timeout=0.5)
imp.scan()
pump(timeout=1.5)
check("it does not pop up again for the same card", not win._browsers)
win.cfg.on_insert = "nothing"

from goffload.ui.app import DiagnoseDialog  # noqa: E402
dd = DiagnoseDialog(win)
dd.present(win)
check("diagnostics is a real window", is_real_window(dd))
check("'Card not showing up?' produces a report", pump(lambda: dd.label.get_label() != "Checking…", 8)
      and "mounted location" in dd.label.get_label(), dd.label.get_label())
shot(win, "10-diagnose")
dd.force_close()

# ---------------------------------------------------------------- theming
from goffload.ui.app import ThemeLoader  # noqa: E402

css = TMP / "theme.css"
css.write_text("@define-color accent_bg_color ##ff0000;\n@define-color window_bg_color #101820;\n")
os.environ["GOFFLOAD_THEME_CSS"] = str(css)
errors = []
app.theme.provider.connect("parsing-error", lambda p, sec, err: errors.append(err.message))
app.theme.reload()
pump(timeout=0.4)
check("themed stylesheet loads without parse errors", not errors, str(errors))
win.stack.set_visible_child_name("import")
pump(timeout=0.5)
shot(win, "7-themed")
css.write_text("this is not css {{{")
app.theme.reload()
check("a broken stylesheet does not crash the app", win.get_visible())


# ---------------------------------------------------------------- restore after a reinstall (closes the catalog, so last)
import types  # noqa: E402
from goffload.backup import snapshot_state  # noqa: E402
from goffload.catalog import Catalog  # noqa: E402
from goffload.config import data_dir  # noqa: E402

cid = win.catalog.clips()[0]["id"]
win.catalog.set_field(cid, "rating", 5)
snapshot_state(TMP / "bk" / "_goffload-state", win.catalog, win.cfg)
win.catalog.set_field(cid, "rating", 2)                       # edited after the backup
quits = []
win.get_application = lambda: types.SimpleNamespace(quit=lambda: quits.append(1))
before = len(dialogs)
bp.restore_chosen(TMP / "nasdir")                             # a folder with no backup in it
check("restoring from a wrong folder is refused without a prompt", len(dialogs) == before)
bp.restore_chosen(TMP / "bk")                                 # parent of _goffload-state is accepted
check("restore asks first and then closes the app", len(dialogs) == before + 1 and "replaced" in dialogs[-1].get_body() and quits == [1], f"quits={quits}")
back = Catalog(data_dir() / "catalog.db")
check("restored catalog has the backed-up rating and is intact",
      back.get_clip(cid)["rating"] == 5 and back._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
back.close()
check("old catalog kept as a .bak file", len(list(data_dir().glob("catalog.db.bak-*"))) == 1)

print(f"\n{len(failures)} failure(s)" if failures else "\nALL PASSED", flush=True)
sys.exit(1 if failures else 0)
