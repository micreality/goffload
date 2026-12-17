# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Library view: folders (all / days / shoots) on the left, thumbnail grid on the right."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .. import media  # noqa: E402
from .util import clip_summary, fit_tiles, fmt_size  # noqa: E402
from .player import PlayerWindow  # noqa: E402


TILE_W, TILE_H = 240, 135
GAP, MARGIN = 20, 24


def group_recordings(clips: list[dict]) -> list[list[dict]]:
    """Chapters of one recording become one tile. Order inside a tile is by name."""
    groups: dict[str, list[dict]] = {}
    order: list[str] = []
    for c in clips:
        key = c.get("recording") or c["id"]
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(c)
    return [sorted(groups[k], key=lambda c: c["name"]) for k in order]


class LibraryView(Gtk.Box):
    def __init__(self, window, catalog):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.window, self.catalog = window, catalog
        self.filter: dict = {}
        self.pool = ThreadPoolExecutor(max_workers=3)
        self._gen = 0
        self._lock = threading.Lock()

        # ---- sidebar
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        side.add_css_class("navigation-sidebar")
        self.folders = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, vexpand=True)
        self.folders.add_css_class("navigation-sidebar")
        self.folders.connect("row-selected", self._folder_selected)
        sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_child(self.folders)
        side.append(sw)
        add = Gtk.Button(label="New shoot…", margin_top=12, margin_bottom=14, margin_start=14, margin_end=14)
        add.connect("clicked", self._new_shoot)
        side.append(add)
        # sidebar + content; on a narrow window the sidebar slides over the content instead of squeezing it
        self.split = Adw.OverlaySplitView(vexpand=True, min_sidebar_width=210, max_sidebar_width=280,
                                          sidebar_width_fraction=0.24)
        self.split.set_sidebar(side)
        self.append(self.split)

        # ---- main
        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        tools = Gtk.Box(spacing=12, margin_top=14, margin_bottom=14, margin_start=MARGIN, margin_end=MARGIN)
        self.side_btn = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", tooltip_text="Show folders")
        self.side_btn.bind_property("active", self.split, "show-sidebar", 1 | 2)   # keep both in step
        self.split.bind_property("collapsed", self.side_btn, "visible", 1 | 2)
        tools.append(self.side_btn)
        self.search = Gtk.SearchEntry(placeholder_text="Search names and notes", hexpand=True)
        self.search.connect("search-changed", lambda *_: self.refresh())
        self.starred = Gtk.ToggleButton(label="★ Starred")
        self.starred.connect("toggled", lambda *_: self.refresh())
        self.kind = Gtk.DropDown.new_from_strings(["All", "Video", "Photo"])
        self.kind.connect("notify::selected", lambda *_: self.refresh())
        for w in (self.search, self.kind, self.starred):
            tools.append(w)
        main.append(tools)

        self.stack = Gtk.Stack()
        self.empty = Adw.StatusPage(icon_name="camera-video-symbolic", title="No clips here yet",
                                    description="Import a card on the Import tab and your footage will appear here.")
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=12,
                                min_children_per_line=1, column_spacing=GAP, row_spacing=GAP + 4, margin_top=8,
                                margin_bottom=MARGIN, margin_start=MARGIN, margin_end=MARGIN, valign=Gtk.Align.START)
        self.flow.connect("child-activated", self._open)
        gsw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        gsw.set_child(self.flow)
        fit_tiles(gsw, self.flow, self._fit_items, MARGIN, GAP, target=TILE_W)
        self.stack.add_named(gsw, "grid")
        self.stack.add_named(self.empty, "empty")
        main.append(self.stack)
        self.footer = Gtk.Label(xalign=0, margin_start=MARGIN, margin_bottom=12)
        self.footer.add_css_class("dim-label")
        main.append(self.footer)
        self.split.set_content(main)
        self.reload_folders()

    def _fit_items(self):
        out, c = [], self.flow.get_first_child()
        while c is not None:
            box = c.get_child() if hasattr(c, "get_child") else None
            fit = getattr(box, "_fit", None)
            if fit:
                out.append((box,) + fit)
            c = c.get_next_sibling()
        return out

    # ---------------------------------------------------------------- folders
    def reload_folders(self) -> None:
        sel = self.filter
        while (r := self.folders.get_first_child()) is not None:
            self.folders.remove(r)

        def row(label, flt, sub=""):
            r = Adw.ActionRow(title=label, subtitle=sub)
            r._flt = flt
            self.folders.append(r)
            return r
        first = row("All clips", {}, f"{self.catalog.stats()['clips']} items")
        hdr_added = False
        for s in self.catalog.shoots():
            if not hdr_added:
                self.folders.append(self._header("Shoots"))
                hdr_added = True
            row(s["name"], {"shoot_id": s["id"]}, f"{s['n']} clips")
        days = self.catalog.days()
        if days:
            self.folders.append(self._header("By day"))
        for d in days:
            if d["day"]:
                row(d["day"], {"day": d["day"]}, f"{d['n']} · {fmt_size(d['bytes'] or 0)}")
        target = first
        r = self.folders.get_first_child()
        while r is not None:
            if getattr(r, "_flt", None) == sel and sel:
                target = r
            r = r.get_next_sibling()
        self._suppress = True
        self.folders.select_row(target)
        self._suppress = False
        self.filter = getattr(target, "_flt", {})

    @staticmethod
    def _header(text: str) -> Gtk.ListBoxRow:
        r = Gtk.ListBoxRow(selectable=False, activatable=False)
        lbl = Gtk.Label(label=text, xalign=0, margin_top=16, margin_start=16, margin_bottom=4)
        lbl.add_css_class("caption-heading")
        r.set_child(lbl)
        return r

    def _folder_selected(self, _lb, row) -> None:
        if getattr(self, "_suppress", False) or row is None or not hasattr(row, "_flt"):
            return
        self.filter = row._flt
        self.refresh()

    def _new_shoot(self, *_a) -> None:
        dlg = Adw.AlertDialog.new("New shoot", "Name a trip or project to group clips into.")
        entry = Gtk.Entry(placeholder_text="e.g. Moab trip", activates_default=True)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("ok", "Create")
        dlg.set_response_appearance("ok", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("ok")

        def done(d, res):
            if d.choose_finish(res) == "ok" and entry.get_text().strip():
                self.catalog.create_shoot(entry.get_text())
                self.reload_folders()
                self.refresh()
        dlg.choose(self.window, None, done)

    # ---------------------------------------------------------------- grid
    def refresh(self) -> None:
        kind = ["", "video", "photo"][self.kind.get_selected()]
        clips = self.catalog.clips(**self.filter, kind=kind or None, min_rating=1 if self.starred.get_active() else 0,
                                   text=self.search.get_text().strip() or None)
        groups = group_recordings(clips)
        self._groups = groups
        with self._lock:
            self._gen += 1
            gen = self._gen
        while (c := self.flow.get_first_child()) is not None:
            self.flow.remove(c)
        self.stack.set_visible_child_name("grid" if groups else "empty")
        total = sum(c["size"] for c in clips)
        self.footer.set_label(f"{len(groups)} recording(s) · {fmt_size(total)}" if groups else "")
        for i, g in enumerate(groups):
            tile, pic, sub = self._tile(g)
            tile._index = i
            child = Gtk.FlowBoxChild()
            child.set_child(tile)
            child._index = i
            self.flow.append(child)
            self.pool.submit(self._prepare, g[0], pic, sub, gen)

    def _tile(self, group):
        c = group[0]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, halign=Gtk.Align.START, width_request=TILE_W)
        frame = Gtk.Frame(overflow=Gtk.Overflow.HIDDEN)
        pic = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
        # A Picture asks for the image's own size; clamp both axes so every tile is the same card size.
        vclamp = Adw.Clamp(orientation=Gtk.Orientation.VERTICAL, maximum_size=TILE_H, tightening_threshold=TILE_H)
        hclamp = Adw.Clamp(orientation=Gtk.Orientation.HORIZONTAL, maximum_size=TILE_W, tightening_threshold=TILE_W)
        vclamp.set_size_request(-1, TILE_H)
        vclamp.set_child(pic)
        hclamp.set_child(vclamp)
        frame.set_child(hclamp)
        box._fit = (hclamp, vclamp)
        box.append(frame)
        name = c["name"] if len(group) == 1 else f"{c['name']}  (+{len(group)-1} part{'s' if len(group) > 2 else ''})"
        t = Gtk.Label(label=name, xalign=0, ellipsize=3)
        t.add_css_class("heading")
        sub = Gtk.Label(label=clip_summary(c), xalign=0)
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        box.append(t)
        box.append(sub)
        if (c.get("rating") or 0) > 0:
            box.append(Gtk.Label(label="★" * c["rating"], xalign=0))
        return box, pic, sub

    def _prepare(self, clip, pic, sub, gen) -> None:
        """Worker thread: probe once, make the thumbnail, import camera HiLights."""
        try:
            media.fill_media_info(self.catalog, clip)
            clip = self.catalog.get_clip(clip["id"]) or clip
            media.import_hilights(self.catalog, clip)
            thumb = media.ensure_thumbnail(self.catalog, clip)
        except Exception:  # noqa: BLE001 - one bad file must not stop the rest
            return

        def apply():
            with self._lock:
                stale = gen != self._gen
            if stale:
                return False
            if thumb:
                pic.set_filename(str(thumb))
            sub.set_label(clip_summary(clip))
            return False
        GLib.idle_add(apply)

    def _open(self, _flow, child) -> None:
        group = self._groups[child._index]
        PlayerWindow(self.window, self.catalog, group, 0, on_change=self._player_changed).present()

    def _player_changed(self) -> None:
        # refresh sidebar counts and star badges without losing the current folder
        self.reload_folders()
        self.refresh()
