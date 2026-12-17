# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""In-app player with bookmarks, ratings, tags, notes and lossless range export.

Playback uses GTK's built-in media widget (GStreamer). It is the dependable
choice for a first version; embedding libmpv for smoother 5.3K HEVC is a
planned upgrade, and this window is the only place that would change."""
from __future__ import annotations

import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import media  # noqa: E402
from .util import clip_summary, fmt_time, in_thread  # noqa: E402

COLORS = ["yellow", "red", "green", "blue", "purple"]


class PlayerWindow(Adw.Window):
    def __init__(self, parent, catalog, clips: list[dict], index: int = 0, on_change=None):
        super().__init__(application=parent.get_application())
        self.set_size_request(480, 360)
        self.catalog, self.clips, self.index, self.on_change = catalog, clips, index, on_change
        self.set_default_size(1180, 720)
        self.clip: dict = clips[index]
        self.range_start: float | None = None
        self.media_file = None

        tv = Adw.ToolbarView()
        self.hb = Adw.HeaderBar()
        tv.add_top_bar(self.hb)
        self.set_content(tv)
        self.toasts = Adw.ToastOverlay()
        tv.set_content(self.toasts)

        split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, position=800, wide_handle=False)
        self.toasts.set_child(split)

        # ---- left: video
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.video = Gtk.Video(hexpand=True, vexpand=True, autoplay=False)
        left.append(self.video)
        bar = Gtk.Box(spacing=6, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
        self.prev_btn = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous part")
        self.next_btn = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next part")
        self.prev_btn.connect("clicked", lambda *_: self.step_clip(-1))
        self.next_btn.connect("clicked", lambda *_: self.step_clip(+1))
        self.part_label = Gtk.Label(hexpand=True, xalign=0.5)
        bm = Gtk.Button(label="Bookmark (B)", tooltip_text="Add a bookmark at the current time")
        bm.add_css_class("suggested-action")
        bm.connect("clicked", lambda *_: self.add_bookmark())
        self.range_btn = Gtk.Button(label="Mark range (R)", tooltip_text="Press once for the start, again for the end")
        self.range_btn.connect("clicked", lambda *_: self.mark_range())
        for w in (self.prev_btn, self.part_label, self.next_btn, bm, self.range_btn):
            bar.append(w)
        left.append(bar)
        split.set_start_child(left)

        # ---- right: details
        right = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_width=320)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        right.set_child(side)
        split.set_end_child(right)

        self.title_lbl = Gtk.Label(xalign=0, wrap=True)
        self.title_lbl.add_css_class("title-3")
        self.info_lbl = Gtk.Label(xalign=0, wrap=True)
        self.info_lbl.add_css_class("dim-label")
        side.append(self.title_lbl)
        side.append(self.info_lbl)

        self.stars = Gtk.Box(spacing=2)
        self.star_btns = []
        for i in range(1, 6):
            b = Gtk.Button(label="☆", has_frame=False)
            b.connect("clicked", lambda _b, n=i: self.set_rating(n))
            self.star_btns.append(b)
            self.stars.append(b)
        side.append(self.stars)

        grp = Adw.PreferencesGroup(title="Organise")
        self.shoot_row = Adw.ComboRow(title="Shoot / trip")
        self.shoot_row.connect("notify::selected", self._shoot_changed)
        self.tag_row = Adw.EntryRow(title="Tags (comma separated)")
        self.tag_row.connect("entry-activated", self._tags_changed)
        self.tag_row.set_show_apply_button(True)
        self.tag_row.connect("apply", self._tags_changed)
        self.notes_row = Adw.EntryRow(title="Notes")
        self.notes_row.set_show_apply_button(True)
        self.notes_row.connect("apply", self._notes_changed)
        for r in (self.shoot_row, self.tag_row, self.notes_row):
            grp.add(r)
        side.append(grp)

        side.append(Gtk.Label(label="Bookmarks", xalign=0, css_classes=["heading"]))
        self.bm_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
        side.append(self.bm_list)

        acts = Gtk.Box(spacing=6)
        folder = Gtk.Button(label="Show in folder")
        folder.connect("clicked", self.show_folder)
        edit = Gtk.Button(label="Open in editor…")
        edit.connect("clicked", self.open_editor)
        acts.append(folder)
        acts.append(edit)
        side.append(acts)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        self.connect("close-request", self._closing)
        self.load(index)

    # ---------------------------------------------------------------- loading
    @property
    def stream(self):
        return self.video.get_media_stream()

    def load(self, index: int) -> None:
        self.index = index
        self.clip = self.catalog.get_clip(self.clips[index]["id"]) or self.clips[index]
        path = self.catalog.local_path(self.clip["id"])
        self.set_title(self.clip["name"])
        self.title_lbl.set_label(self.clip["name"])
        self.info_lbl.set_label(clip_summary(self.clip))
        n = len(self.clips)
        self.part_label.set_label(f"Part {index+1} of {n}" if n > 1 else "")
        self.prev_btn.set_sensitive(index > 0)
        self.next_btn.set_sensitive(index < n - 1)
        self.prev_btn.set_visible(n > 1)
        self.next_btn.set_visible(n > 1)
        self.range_start = None
        self.range_btn.set_label("Mark range (R)")
        if path:
            self.video.set_filename(str(path))
        else:
            self.video.set_file(None)
            self.toast("This clip's file is not on this computer.")
        self._fill_shoots()
        self._refresh_meta()

    def _fill_shoots(self) -> None:
        self._shoots = [None] + [s["id"] for s in self.catalog.shoots()]
        model = Gtk.StringList.new(["(none)"] + [s["name"] for s in self.catalog.shoots()])
        self._loading = True
        self.shoot_row.set_model(model)
        cur = self.clip.get("shoot_id")
        self.shoot_row.set_selected(self._shoots.index(cur) if cur in self._shoots else 0)
        self._loading = False

    def _refresh_meta(self) -> None:
        r = self.clip.get("rating") or 0
        for i, b in enumerate(self.star_btns, 1):
            b.set_label("★" if i <= r else "☆")
        self._loading = True
        self.tag_row.set_text(", ".join(self.catalog.tags(self.clip["id"])))
        self.notes_row.set_text(self.clip.get("notes") or "")
        self._loading = False
        self._refresh_bookmarks()

    def _refresh_bookmarks(self) -> None:
        while (child := self.bm_list.get_first_child()) is not None:
            self.bm_list.remove(child)
        bms = self.catalog.bookmarks(self.clip["id"])
        if not bms:
            self.bm_list.append(Adw.ActionRow(title="No bookmarks yet", subtitle="Press B while playing"))
        for b in bms:
            when = fmt_time(b["t_start"]) + (f" – {fmt_time(b['t_end'])}" if b["t_end"] else "")
            row = Adw.ActionRow(title=b["label"] or "Bookmark", subtitle=when + (f" · {b['note']}" if b["note"] else ""))
            if b["origin"] == "camera":
                row.add_prefix(Gtk.Image.new_from_icon_name("camera-video-symbolic"))
            else:
                row.add_prefix(Gtk.Image.new_from_icon_name("bookmark-new-symbolic"))
            row.set_activatable(True)
            row.connect("activated", lambda _r, t=b["t_start"]: self.seek(t))
            if b["t_end"]:
                ex = Gtk.Button(icon_name="document-save-symbolic", valign=Gtk.Align.CENTER, has_frame=False,
                                tooltip_text="Export this range (lossless)")
                ex.connect("clicked", lambda _b, bm=b: self.export(bm))
                row.add_suffix(ex)
            rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, has_frame=False,
                            tooltip_text="Delete bookmark")
            rm.connect("clicked", lambda _b, bid=b["id"]: self._del_bm(bid))
            row.add_suffix(rm)
            self.bm_list.append(row)

    # ---------------------------------------------------------------- actions
    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast.new(text))

    def position(self) -> float:
        s = self.stream
        return (s.get_timestamp() / 1_000_000) if s else 0.0

    def seek(self, t: float) -> None:
        s = self.stream
        if s:
            s.seek(int(t * 1_000_000))
            s.play()

    def add_bookmark(self) -> None:
        t = self.position()
        self.catalog.add_bookmark(self.clip["id"], t, label=f"Bookmark {fmt_time(t)}")
        self._refresh_bookmarks()
        self.toast(f"Bookmarked {fmt_time(t)}")
        self._changed()

    def mark_range(self) -> None:
        t = self.position()
        if self.range_start is None:
            self.range_start = t
            self.range_btn.set_label(f"Start {fmt_time(t)} – press R for end")
            return
        a, b = sorted((self.range_start, t))
        self.range_start = None
        self.range_btn.set_label("Mark range (R)")
        if b - a < 0.5:
            self.toast("Range too short")
            return
        self.catalog.add_bookmark(self.clip["id"], a, t_end=b, label=f"Range {fmt_time(a)}–{fmt_time(b)}", color="blue")
        self._refresh_bookmarks()
        self._changed()

    def _del_bm(self, bid: str) -> None:
        self.catalog.delete_bookmark(bid)
        self._refresh_bookmarks()
        self._changed()

    def set_rating(self, n: int) -> None:
        n = 0 if (self.clip.get("rating") or 0) == n else n   # click the same star again to clear
        self.catalog.set_field(self.clip["id"], "rating", n)
        self.clip["rating"] = n
        self._refresh_meta()
        self._changed()

    def _tags_changed(self, *_a) -> None:
        if getattr(self, "_loading", False):
            return
        want = {t.strip().lower() for t in self.tag_row.get_text().split(",") if t.strip()}
        have = set(self.catalog.tags(self.clip["id"]))
        for t in want - have:
            self.catalog.add_tag(self.clip["id"], t)
        for t in have - want:
            self.catalog.remove_tag(self.clip["id"], t)
        self._changed()

    def _notes_changed(self, *_a) -> None:
        if getattr(self, "_loading", False):
            return
        self.catalog.set_field(self.clip["id"], "notes", self.notes_row.get_text())
        self._changed()

    def _shoot_changed(self, *_a) -> None:
        if getattr(self, "_loading", False):
            return
        sid = self._shoots[self.shoot_row.get_selected()]
        self.catalog.set_field(self.clip["id"], "shoot_id", sid)
        self.clip["shoot_id"] = sid
        self._changed()

    def step_clip(self, delta: int) -> None:
        j = self.index + delta
        if 0 <= j < len(self.clips):
            self.load(j)

    def export(self, bm: dict) -> None:
        src = self.catalog.local_path(self.clip["id"])
        if not src:
            return
        out = src.parent / "clips" / f"{src.stem}_{int(bm['t_start'])}-{int(bm['t_end'])}{src.suffix}"
        self.toast("Exporting…")
        in_thread(lambda: media.export_range(src, bm["t_start"], bm["t_end"], out),
                  lambda res, err: self.toast(f"Saved {Path(res[1]).name}" if res and res[0] else f"Export failed: {err or res[1]}"))

    def show_folder(self, *_a) -> None:
        p = self.catalog.local_path(self.clip["id"])
        if p:
            Gio.AppInfo.launch_default_for_uri(p.parent.as_uri(), None)

    def open_editor(self, *_a) -> None:
        p = self.catalog.local_path(self.clip["id"])
        if not p:
            return
        for exe in ("kdenlive", "shotcut", "davinci-resolve", "xdg-open"):
            try:
                subprocess.Popen([exe, str(p)], start_new_session=True)
                self.toast(f"Opened in {exe}")
                return
            except OSError:
                continue
        self.toast("No editor found")

    def _key(self, _c, keyval, _code, state) -> bool:
        if isinstance(self.get_focus(), (Gtk.Text, Gtk.Editable)):
            return False   # typing in a text field
        s = self.stream
        if keyval == Gdk.KEY_b:
            self.add_bookmark()
        elif keyval == Gdk.KEY_r:
            self.mark_range()
        elif keyval == Gdk.KEY_space and s:
            s.pause() if s.get_playing() else s.play()
        elif keyval == Gdk.KEY_Left:
            self.seek(max(0, self.position() - 5))
        elif keyval == Gdk.KEY_Right:
            self.seek(self.position() + 5)
        elif keyval == Gdk.KEY_comma:
            self.seek(max(0, self.position() - 1 / 30))
        elif keyval == Gdk.KEY_period:
            self.seek(self.position() + 1 / 30)
        else:
            return False
        return True

    def _changed(self) -> None:
        if self.on_change:
            self.on_change()

    def _closing(self, *_a) -> bool:
        s = self.stream
        if s:
            s.pause()
        self.video.set_file(None)
        return False
