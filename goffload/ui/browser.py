# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Look before you import: browse what is on the card, play it from the card,
tick what you want, and only then copy. Nothing is copied or changed until you
press Import."""
from __future__ import annotations

import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import media  # noqa: E402
from ..config import SORT_CHOICES  # noqa: E402
from ..sources.base import MEDIA_KINDS  # noqa: E402
from .util import fit_tiles, clip_summary, fmt_size, fmt_time, in_thread  # noqa: E402

TILE_W, TILE_H = 240, 135
GAP, MARGIN = 20, 24


def group_card_files(files, is_imported) -> list[SimpleNamespace]:
    """One entry per recording (chapters together). `is_imported(file)` says whether a media file is already in the library."""
    groups: dict[str, list] = {}
    for f in files:
        groups.setdefault(f.recording, []).append(f)
    out = []
    for rec, fs in sorted(groups.items()):
        fs.sort(key=lambda f: f.name)
        medias = [f for f in fs if f.kind in MEDIA_KINDS]
        if not medias:
            continue
        out.append(SimpleNamespace(
            recording=rec, files=fs, media=medias, size=sum(f.size for f in medias),
            imported=all(is_imported(f) for f in medias), date=max(f.mtime for f in medias)))
    out.sort(key=lambda g: g.date)
    return out


SORT_LABELS = {
    "date_old": "Date, oldest first",
    "date_new": "Date, newest first",
    "name": "Name",
    "size_big": "Size, largest first",
    "size_small": "Size, smallest first",
    "type": "Type (videos, then photos)",
    "new_first": "Not imported yet first",
}


def sort_key(choice: str, g):
    """Sort key for one recording group under the chosen option. Ties always fall back to date, then name."""
    first = g.media[0]
    base = (g.date, first.name.lower())
    if choice == "date_new":
        return (-g.date, first.name.lower())
    if choice == "name":
        return (first.name.lower(), g.date)
    if choice == "size_big":
        return (-g.size,) + base
    if choice == "size_small":
        return (g.size,) + base
    if choice == "type":
        return ({"video": 0, "photo": 1}.get(first.kind, 2),) + base
    if choice == "new_first":
        return (g.imported,) + base
    return base


def _cache_remote(src, f):
    """A photo that lives on a camera: fetch it once into the preview cache (never the library) so it can be shown."""
    import hashlib
    from ..config import cache_dir
    out = cache_dir() / "preview" / (hashlib.sha1(f.key.encode()).hexdigest() + Path(f.name).suffix.lower())
    if out.exists() and out.stat().st_size == f.size:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    with src.open(f) as fi, open(tmp, "wb") as fo:
        while chunk := fi.read(1 << 20):
            fo.write(chunk)
    tmp.replace(out)
    return out


def _when(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%b %d, %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


class CardPreview(Adw.Window):
    """Play (or show) a recording straight from the card."""

    def __init__(self, parent, group, on_pick):
        super().__init__(application=parent.get_application())
        self.group, self.on_pick = group, on_pick
        self.source = getattr(parent, "source", None)
        self.set_default_size(960, 600)
        self.set_size_request(360, 360)
        self.set_title(group.media[0].name)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        tv.add_top_bar(hb)
        self.set_content(tv)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack = Gtk.Stack(vexpand=True, hexpand=True)
        self.video = Gtk.Video(autoplay=False)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True)
        self.spinner = Gtk.Spinner(spinning=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                   width_request=48, height_request=48)
        self.stack.add_named(self.video, "video")
        self.stack.add_named(self.picture, "photo")
        self.stack.add_named(self.spinner, "loading")
        self._want = None
        box.append(self.stack)
        bar = Gtk.Box(spacing=12, margin_top=14, margin_bottom=14, margin_start=18, margin_end=18)
        self.parts = Gtk.DropDown.new_from_strings([f.name for f in group.media])
        self.parts.connect("notify::selected", lambda *_: self._load())
        self.parts.set_visible(len(group.media) > 1)
        self.info = Gtk.Label(hexpand=True, xalign=0, ellipsize=3)
        self.info.add_css_class("dim-label")
        pick = Gtk.Button(label="Select for import")
        pick.add_css_class("suggested-action")
        pick.add_css_class("pill")
        pick.connect("clicked", self._pick)
        for w in (self.parts, self.info, pick):
            bar.append(w)
        box.append(bar)
        tv.set_content(box)
        self.connect("close-request", self._closing)
        self._load()

    def _load(self) -> None:
        f = self.group.media[self.parts.get_selected()]
        self.set_title(f.name)
        self.info.set_label(f"{f.name} · {fmt_size(f.size)} · " +
                            ("shown" if f.kind == "photo" else "playing") + " from the source, nothing is imported")
        self.spinner.set_spinning(True)
        s = self.video.get_media_stream()
        if s:
            s.pause()
        self._want = f.path
        src = self.source
        local = src.local_path(f) if src else Path(f.path)
        if f.kind == "photo":
            # decode off the main thread and at screen size: a 20+ MP photo would freeze the window otherwise
            self.stack.set_visible_child_name("loading")
            path = f.path

            def work():
                p = local if local is not None else _cache_remote(src, f)
                pb = media.load_photo_pixbuf(Path(p), 2600) if p else None
                return Gdk.Texture.new_for_pixbuf(pb) if pb else None
            in_thread(work, lambda tex, err, p=path: self._photo_ready(p, tex, err))
        else:
            if local is not None:
                self.video.set_filename(str(local))
            else:
                self.video.set_file(Gio.File.new_for_uri(src.url(f)))
            self.stack.set_visible_child_name("video")

    def _photo_ready(self, path, tex, err) -> None:
        if path != self._want:
            return                       # the user already moved on to another part
        if err or tex is None:
            self.info.set_label(f"{Path(path).name} could not be shown (unsupported or damaged photo). "
                                "You can still import it.")
            self.stack.set_visible_child_name("loading")
            self.spinner.set_spinning(False)
            return
        self.picture.set_paintable(tex)
        self.stack.set_visible_child_name("photo")

    def _pick(self, *_a) -> None:
        self.on_pick()
        self.close()

    def _closing(self, *_a) -> bool:
        s = self.video.get_media_stream()
        if s:
            s.pause()
        self.video.set_file(None)
        return False


class CardBrowser(Adw.Window):
    def __init__(self, win, source):
        # A normal top-level window, not a pop-up attached to the main window: a tiling desktop lays it out
        # like any other app window instead of floating it over what you were doing.
        super().__init__(application=win.get_application())
        self.win, self.source = win, source
        self.catalog, self.cfg = win.catalog, win.cfg
        self.tiles: list[SimpleNamespace] = []
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.importing = False                # kept for the checks below; copying itself is owned by the app
        self._closed = False
        self.set_title(source.label)
        self.set_default_size(1040, 720)
        self.set_size_request(360, 420)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.title_w = Adw.WindowTitle(title=source.label, subtitle="Reading the card…")
        hb.set_title_widget(self.title_w)
        self.sort = Gtk.DropDown.new_from_strings([SORT_LABELS[c] for c in SORT_CHOICES])
        self.sort.set_tooltip_text("Sort recordings")
        self.sort.set_selected(SORT_CHOICES.index(self.cfg.card_sort if self.cfg.card_sort in SORT_CHOICES else "date_old"))
        self.sort.connect("notify::selected", self._sort_changed)
        tv.add_top_bar(hb)
        tools = Gtk.Box(spacing=12, margin_top=14, margin_bottom=14, margin_start=MARGIN, margin_end=MARGIN)
        for text, fn in (("Select all", self.select_all), ("Select none", self.select_none)):
            b = Gtk.Button(label=text)
            b.connect("clicked", lambda _b, f=fn: f())
            tools.append(b)
        tools.append(Gtk.Box(hexpand=True))
        tools.append(Gtk.Label(label="Sort by"))
        tools.append(self.sort)
        tv.add_top_bar(tools)
        self.set_content(tv)

        self.toasts = Adw.ToastOverlay()
        tv.set_content(self.toasts)
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.toasts.set_child(main)
        hint = Gtk.Label(xalign=0, margin_start=MARGIN, margin_end=MARGIN, margin_bottom=6, wrap=True,
                         label="Click a recording to tick it, or press ▶ / the eye to preview it. Nothing is copied until you press Import.")
        hint.add_css_class("dim-label")
        main.append(hint)
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, column_spacing=GAP,
                                activate_on_single_click=True,
                                row_spacing=GAP + 4, min_children_per_line=1, max_children_per_line=10,
                                margin_top=8, margin_bottom=MARGIN, margin_start=MARGIN, margin_end=MARGIN,
                                valign=Gtk.Align.START)
        self.flow.set_sort_func(self._flow_sort)
        self.flow.connect("child-activated", self._tile_activated)
        sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_child(self.flow)
        main.append(sw)
        fit_tiles(sw, self.flow, lambda: [t.fit for t in self.tiles], MARGIN, GAP, target=TILE_W)

        main.append(Gtk.Separator())
        bar = Gtk.Box(spacing=16, margin_top=14, margin_bottom=14, margin_start=MARGIN, margin_end=MARGIN)
        self.summary = Gtk.Label(label="Nothing selected", xalign=0, hexpand=True, ellipsize=3)
        self.btn = Gtk.Button(label="Import selected")
        self.btn.add_css_class("suggested-action")
        self.btn.add_css_class("pill")
        self.btn.set_sensitive(False)
        self.btn.connect("clicked", self.start_import)
        bar.append(self.summary)
        bar.append(self.btn)
        main.append(bar)

        self.connect("close-request", self._closing)
        in_thread(lambda: self.source.list_files(include_proxies=True), self._listed)

    # ---------------------------------------------------------------- sorting
    @property
    def sort_choice(self) -> str:
        return SORT_CHOICES[self.sort.get_selected()]

    def _flow_sort(self, a, b) -> int:
        ta, tb = getattr(a, "tile", None), getattr(b, "tile", None)
        if ta is None or tb is None:
            return 0
        ka, kb = sort_key(self.sort_choice, ta.group), sort_key(self.sort_choice, tb.group)
        return (ka > kb) - (ka < kb)

    def _tile_activated(self, _flow, child) -> None:
        """A click, Enter or Space on a recording ticks or unticks it. This is the only way tiles are toggled,
        so a click can never be counted twice (which looked like 'it did not click')."""
        t = getattr(child, "tile", None)
        if t is not None and not t.group.imported and not self.importing:
            t.check.set_active(not t.check.get_active())

    def _sort_changed(self, *_a) -> None:
        self.flow.invalidate_sort()
        if self.cfg.card_sort != self.sort_choice:
            self.cfg.card_sort = self.sort_choice
            try:
                self.cfg.save()
            except OSError:
                pass

    # ---------------------------------------------------------------- loading
    def _listed(self, files, err) -> None:
        if err or files is None:
            self.title_w.set_subtitle(f"Could not read the card: {err}")
            return

        def imported(f) -> bool:
            imp = self.catalog.find_import(f.key)
            return bool(imp and Path(imp["path"]).exists())
        groups = group_card_files(files, imported)
        total = sum(g.size for g in groups)
        new = [g for g in groups if not g.imported]
        self.title_w.set_subtitle(f"{len(groups)} recording(s) · {fmt_size(total)} · {len(new)} not imported yet")
        for g in groups:
            self.tiles.append(self._make_tile(g))
        self._refresh()

    def _make_tile(self, g) -> SimpleNamespace:
        first = g.media[0]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.START, width_request=TILE_W)
        frame = Gtk.Frame(overflow=Gtk.Overflow.HIDDEN)
        frame.add_css_class("goffload-tile")
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        vc = Adw.Clamp(orientation=Gtk.Orientation.VERTICAL, maximum_size=TILE_H, tightening_threshold=TILE_H)
        hc = Adw.Clamp(orientation=Gtk.Orientation.HORIZONTAL, maximum_size=TILE_W, tightening_threshold=TILE_W)
        vc.set_size_request(-1, TILE_H)
        vc.set_child(pic)
        hc.set_child(vc)
        frame.set_child(hc)
        ov = Gtk.Overlay()
        ov.set_child(frame)
        check = Gtk.CheckButton(halign=Gtk.Align.START, valign=Gtk.Align.START, margin_top=6, margin_start=6,
                                can_target=False, can_focus=False)
        check.add_css_class("selection-mode")
        check.add_css_class("goffload-check")
        is_photo = first.kind == "photo"
        ph = Gtk.Image(icon_name="image-x-generic-symbolic" if is_photo else "video-x-generic-symbolic",
                       pixel_size=40, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, opacity=0.35)
        play = Gtk.Button(icon_name="view-reveal-symbolic" if is_photo else "media-playback-start-symbolic",
                          halign=Gtk.Align.END, valign=Gtk.Align.END, margin_end=6, margin_bottom=6,
                          tooltip_text="View from the card" if is_photo else "Play from the card")
        play.add_css_class("circular")
        play.add_css_class("osd")
        ov.add_overlay(ph)
        ov.add_overlay(check)
        ov.add_overlay(play)
        if is_photo:
            kind = Gtk.Label(label="PHOTO", halign=Gtk.Align.START, valign=Gtk.Align.END, margin_start=6, margin_bottom=6)
            kind.add_css_class("osd")
            kind.add_css_class("caption")
            ov.add_overlay(kind)
        if g.imported:
            badge = Gtk.Label(label="✓ Imported", halign=Gtk.Align.END, valign=Gtk.Align.START, margin_top=6, margin_end=6)
            badge.add_css_class("osd")
            badge.add_css_class("caption")
            ov.add_overlay(badge)
            check.set_sensitive(False)
        name = first.name if len(g.media) == 1 else f"{first.name}  (+{len(g.media)-1} part{'s' if len(g.media) > 2 else ''})"
        title = Gtk.Label(label=name, xalign=0, ellipsize=3)
        title.add_css_class("heading")
        sub = Gtk.Label(label=fmt_size(g.size), xalign=0, ellipsize=3, max_width_chars=28)
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        when = Gtk.Label(label=_when(g.date), xalign=0)
        when.add_css_class("caption")
        when.add_css_class("dim-label")
        box.append(ov)
        box.append(title)
        box.append(sub)
        box.append(when)
        t = SimpleNamespace(group=g, check=check, pic=pic, sub=sub, box=box, ph=ph, fit=(box, hc, vc))
        def toggled(*_):
            (frame.add_css_class if check.get_active() else frame.remove_css_class)("goffload-picked")
            self._refresh()
        check.connect("toggled", toggled)
        play.connect("clicked", lambda *_: self.preview(t))
        child = Gtk.FlowBoxChild()
        child.set_child(box)
        child.tile = t
        self.flow.append(child)
        self.pool.submit(self._prepare, t)
        return t

    def _prepare(self, t) -> None:
        """Worker: one thumbnail and basic facts per recording, read from the card.
        A clip that cannot be read keeps its placeholder tile instead of leaving the tile blank."""
        g = t.group
        first = g.media[0]
        thumb, facts = None, fmt_size(g.size)
        try:
            thumb = media.ensure_card_thumbnail(self.source, g.files)
        except Exception:  # noqa: BLE001
            pass
        try:
            where = self.source.local_path(first)
            where = str(where) if where is not None else self.source.url(first)
            if first.kind == "video" and where:
                info = media.probe(where)
                if info:
                    facts = clip_summary({**info, "size": g.size})
            elif first.kind == "photo" and self.source.local_path(first) is not None:
                wh = media.photo_size(self.source.local_path(first))
                facts = (f"{wh[0]}×{wh[1]} · " if wh else "") + fmt_size(g.size)
        except Exception:  # noqa: BLE001
            pass
        if len(g.media) > 1:
            facts += f" · {len(g.media)} parts · {fmt_size(g.size)}"

        def apply():
            if self._closed:
                return False
            if thumb:
                t.pic.set_filename(str(thumb))
                t.ph.set_visible(False)
            else:
                t.sub.set_label(facts + " · no preview")
                return False
            t.sub.set_label(facts)
            return False
        GLib.idle_add(apply)

    # ---------------------------------------------------------------- selection
    def selected(self) -> list[SimpleNamespace]:
        return [t for t in self.tiles if t.check.get_active() and not t.group.imported]

    def select_all(self) -> None:
        for t in self.tiles:
            if not t.group.imported:
                t.check.set_active(True)

    def select_none(self) -> None:
        for t in self.tiles:
            t.check.set_active(False)

    def _refresh(self) -> None:
        sel = self.selected()
        size = sum(t.group.size for t in sel)
        self.summary.set_label(f"{len(sel)} selected · {fmt_size(size)}" if sel else "Nothing selected")
        self.btn.set_label(f"Import {len(sel)} selected" if sel else "Import selected")
        self.btn.set_sensitive(bool(sel) and not self.importing)

    def preview(self, t) -> None:
        CardPreview(self, t.group, on_pick=lambda: t.check.set_active(True) if not t.group.imported else None).present()

    # ---------------------------------------------------------------- import
    def start_import(self, *_a) -> None:
        """Hand the chosen recordings to the app and close this window. The copy runs in the background for as
        long as the app is running; progress shows on the Import tab."""
        sel = self.selected()
        if not sel:
            return
        if not self.source.is_present():
            self.toast("The card was removed." if self.source.kind == "card" else "The camera is not reachable.")
            return
        recs = {t.group.recording for t in sel}
        win, src = self.win, self.source
        self.close()
        win.present()
        win.importer.start(src, recs)

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast.new(text))

    def _closing(self, *_a) -> bool:
        self._closed = True
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.win.browser_closed(self.source.id)
        return False
