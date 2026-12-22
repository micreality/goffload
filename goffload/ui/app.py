# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""GTK4 + libadwaita application window."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .. import theme  # noqa: E402
from .. import __version__  # noqa: E402
from .. import system  # noqa: E402
from .. import update  # noqa: E402
from ..autopull import mount_now  # noqa: E402
from ..backup import find_state_folder, restore_state, run_backup, targets_of  # noqa: E402
from ..catalog import Catalog  # noqa: E402
from ..config import Config, ON_INSERT_CHOICES, data_dir, user_dir  # noqa: E402
from ..engine import NotMounted, InsufficientSpace, Offloader, build_plan, source_lock  # noqa: E402
from ..mounts import find_mountpoint  # noqa: E402
from ..notify import default_notifier  # noqa: E402
from ..sources import detect_sources  # noqa: E402
from ..sources.base import Cap  # noqa: E402
from ..sources.gopro_net import diagnose_cameras, parse_host  # noqa: E402
from ..sources.mounted import diagnose  # noqa: E402
from .browser import CardBrowser  # noqa: E402
from .library import LibraryView  # noqa: E402
from .review import ReviewDialog  # noqa: E402
from .windows import ToolWindow  # noqa: E402
from .util import wrap_row, fmt_size, in_thread  # noqa: E402

APP_ID = "dev.goffload.GoPro"


BASE_CSS = """
.goffload-check { background: alpha(black, 0.55); border-radius: 999px; padding: 3px; min-width: 22px; min-height: 22px; }
.goffload-check check { background: alpha(white, 0.15); border-color: white; }
.goffload-check check:checked { background: @accent_bg_color; border-color: @accent_bg_color; color: @accent_fg_color; }
.goffload-source { padding: 20px; }
.goffload-tile { border-radius: 12px; }
.goffload-tile.goffload-picked { outline: 3px solid @accent_bg_color; outline-offset: 2px; }
flowboxchild:focus-visible .goffload-tile { outline: 2px solid @accent_color; outline-offset: 2px; }
"""


class ThemeLoader:
    """Loads the Caelestia-generated stylesheet and reloads it when it changes."""

    def __init__(self):
        self.provider = Gtk.CssProvider()
        self.base = Gtk.CssProvider()
        self.monitors: list[Gio.FileMonitor] = []
        self.display = Gdk.Display.get_default()
        if self.display is not None:
            self.base.load_from_string(BASE_CSS)
            Gtk.StyleContext.add_provider_for_display(self.display, self.base, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            Gtk.StyleContext.add_provider_for_display(self.display, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.reload()
        for cand in theme.candidates() + theme.palette_candidates():
            self._watch(cand)

    def _watch(self, path) -> None:
        try:
            m = Gio.File.new_for_path(str(path.parent)).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            m.connect("changed", lambda *_: GLib.timeout_add(300, self._debounced))
            self.monitors.append(m)
        except GLib.Error:
            pass

    def _debounced(self) -> bool:
        self.reload()
        return False

    def reload(self) -> None:
        css, path = theme.load_css()
        if css and path is not None and path.suffix == ".json":
            # the colours came from iNiR's palette: make light/dark match it so default widgets stay readable
            dark = theme.palette_is_dark(theme.read_palette(path))
            if dark is not None:
                Adw.StyleManager.get_default().set_color_scheme(
                    Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        try:
            self.provider.load_from_string(css or "")
        except Exception:  # noqa: BLE001 - a bad stylesheet must never break the app
            self.provider.load_from_string("")


class DiagnoseDialog(ToolWindow):
    """Plain-language explanation of what the computer and the app can see."""

    def __init__(self, win: "MainWindow"):
        super().__init__(win, "Card or camera not showing up?", 660, 520)
        self.win = win
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=20, margin_bottom=20,
                      margin_start=20, margin_end=20)
        self.label = Gtk.Label(label="Checking…", xalign=0, yalign=0, wrap=True, selectable=True, vexpand=True)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.set_child(self.label)
        box.append(sw)
        row = Gtk.Box(spacing=12)
        again = Gtk.Button(label="Check again")
        again.connect("clicked", lambda *_: self.run())
        mnt = Gtk.Button(label="Mount the card")
        mnt.add_css_class("suggested-action")
        mnt.connect("clicked", self._mount)
        self.mnt = mnt
        row.append(mnt)
        copy = Gtk.Button(label="Copy this report")
        copy.connect("clicked", self._copy)
        row.append(again)
        row.append(copy)
        box.append(row)
        tv.set_content(box)
        self.set_content(tv)
        self.run()

    def run(self) -> None:
        self.label.set_label("Checking…")
        extra = self.win.cfg.extra_roots
        in_thread(lambda: diagnose(extra) + diagnose_cameras(), self._show)

    def _show(self, lines, err) -> None:
        self._text = ("Something went wrong while checking: " + str(err)) if err else \
            "\n\n".join("• " + l for l in lines) or "No information available."
        self.label.set_label(self._text)
        self.label.select_region(0, 0)       # do not open with the whole report highlighted

    def _mount(self, *_a) -> None:
        self.mnt.set_sensitive(False)
        self.label.set_label("Trying to mount…")
        in_thread(mount_now, self._mounted)

    def _mounted(self, msgs, err) -> None:
        self.mnt.set_sensitive(True)
        self.mount_result = ("Mount failed: " + str(err)) if err else "\n".join(msgs)
        self.win.toast(self.mount_result.splitlines()[0][:120])
        self.run()
        self.win.importer.scan()

    def _copy(self, *_a) -> None:
        self.get_clipboard().set(getattr(self, "mount_result", "") + "\n\n" + getattr(self, "_text", ""))
        self.win.toast("Report copied. Paste it to whoever is helping you.")


class SourceRow(Gtk.Box):
    """One card or camera: a roomy card with the name on top, progress when copying, and buttons that wrap when
    the window is narrow. Behaves like a list row for the rest of the app (title and subtitle)."""

    def __init__(self, s):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.add_css_class("card")
        self.add_css_class("goffload-source")
        head = Gtk.Box(spacing=16)
        icon = Gtk.Image.new_from_icon_name("camera-video-symbolic" if s.kind == "camera" else "drive-harddisk-symbolic")
        icon.set_pixel_size(32)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        self.title = Gtk.Label(label=s.label, xalign=0, wrap=True)
        self.title.add_css_class("title-4")
        self.sub = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.sub.add_css_class("dim-label")
        self.sub.add_css_class("caption")
        text.append(self.title)
        text.append(self.sub)
        head.append(icon)
        head.append(text)
        self.append(head)
        self.bar = Gtk.ProgressBar(show_text=True, visible=False)
        self.append(self.bar)
        self.actions, self.add_action = wrap_row(12)
        self.append(self.actions)

    def get_title(self) -> str:
        return self.title.get_label()

    def set_subtitle(self, text: str) -> None:
        self.sub.set_label(text)

    def get_subtitle(self) -> str:
        return self.sub.get_label()


class ImportPage(Gtk.ScrolledWindow):
    def __init__(self, win: "MainWindow"):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=32, margin_bottom=32,
                      margin_start=24, margin_end=24)
        clamp = Adw.Clamp(maximum_size=860, tightening_threshold=640, valign=Gtk.Align.START)
        clamp.set_child(col)
        self.set_child(clamp)
        self.win = win
        self.active: dict[str, Offloader] = {}
        self.rows: dict[str, SourceRow] = {}
        self.bars: dict[str, Gtk.ProgressBar] = {}
        self.buttons: dict[str, Gtk.Button] = {}
        self.prompted: set[str] = set()      # cards already offered for preview in this run

        self.group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        h = Gtk.Label(label="Cards and cameras", xalign=0)
        h.add_css_class("title-2")
        d = Gtk.Label(xalign=0, wrap=True,
                      label="Plug in a GoPro card (or connect the camera by USB-C). Look through it first; "
                            "nothing is copied until you choose.")
        d.add_css_class("dim-label")
        head.append(h)
        head.append(d)
        self.group.append(head)
        self.group.set_visible(False)
        col.append(self.group)
        self.none = Adw.StatusPage(icon_name="media-removable-symbolic", title="No GoPro card detected",
                                   description="Insert the microSD card or reader, or connect the camera with a USB-C cable "
                                               "and switch it on. Detection runs every couple of seconds.")
        col.append(self.none)
        help_btn = Gtk.Button(label="Card or camera not showing up?", halign=Gtk.Align.CENTER)
        help_btn.add_css_class("flat")
        help_btn.connect("clicked", lambda *_: DiagnoseDialog(win).present(win))
        col.append(help_btn)
        GLib.timeout_add_seconds(2, self.scan)
        GLib.timeout_add(500, self.tick)
        self.scan()

    # ---------------------------------------------------------------- scanning
    def scan(self) -> bool:
        extra = self.win.cfg.extra_roots
        in_thread(lambda: detect_sources(extra), self._scanned)
        return True

    def _scanned(self, sources, err) -> None:
        if err or sources is None:
            return
        ids = {s.id for s in sources}
        for sid in list(self.rows):
            if sid not in ids and sid not in self.active:
                self.group.remove(self.rows.pop(sid))
                self.bars.pop(sid, None)
                self.buttons.pop(sid, None)
        self.prompted &= ids | set(self.active)      # a re-inserted card is offered again
        for s in sources:
            if s.id in self.rows:
                continue
            self._add_row(s)
            if self.win.cfg.on_insert == "review" and s.id not in self.prompted:
                self.prompted.add(s.id)
                self.win.open_card_browser(s)
        self.none.set_visible(not self.rows)
        self.group.set_visible(bool(self.rows))

    def _add_row(self, s) -> None:
        row = SourceRow(s)
        look = Gtk.Button(label="Preview & choose…")
        look.add_css_class("suggested-action")
        look.add_css_class("pill")
        look.connect("clicked", lambda _b, src=s: self.win.open_card_browser(src))
        everything = Gtk.Button(label="Import everything")
        everything.add_css_class("pill")
        everything.connect("clicked", lambda _b, src=s: self.start(src))
        row.add_action(look)
        row.add_action(everything)
        if s.caps & Cap.DELETE:
            review = Gtk.Button(label="Clear card…")
            review.add_css_class("pill")
            review.connect("clicked", lambda _b, src=s: self.review(src))
            row.add_action(review)
        self.group.append(row)
        self.rows[s.id], self.bars[s.id], self.buttons[s.id] = row, row.bar, everything
        row._source = s
        row.set_subtitle(s.id.split(":", 1)[-1])
        in_thread(lambda src=s: len(src.list_files()),
                  lambda n, e, r=row, src=s: r.set_subtitle(f"{n} files · {src.id.split(':', 1)[-1]}") if n is not None else None)
        self.none.set_visible(False)
        self.group.set_visible(True)

    # ---------------------------------------------------------------- import (everything, or the recordings you ticked)
    def start(self, src, recordings: set[str] | None = None) -> None:
        """Copy in the background. The job belongs to the app, not to any window: it keeps going when the
        card browser is closed, and for as long as the app is running."""
        if src.id in self.active:
            self.active[src.id].cancel()
            return
        if src.id not in self.rows:
            self._add_row(src)
        self.win.stack.set_visible_child_name("import")
        cfg = self.win.cfg
        btn = self.buttons[src.id]
        bar = self.bars[src.id]
        btn.set_label("Cancel")
        bar.set_visible(True)
        bar.set_fraction(0)
        off = Offloader(src, self.win.catalog, cfg)
        self.active[src.id] = off

        def work():
            with source_lock(src) as got:
                if not got:
                    raise RuntimeError("this card is already being imported by the background service")
                plan = build_plan(src, self.win.catalog, cfg, only_recordings=recordings)
                if not plan.items:
                    return "Nothing new to copy.", None
                return None, off.run(plan)

        def done(res, err):
            self.active.pop(src.id, None)
            btn.set_label("Import everything")
            bar.set_visible(False)
            if err:
                msg = str(err) if isinstance(err, (NotMounted, InsufficientSpace, RuntimeError)) else f"Import failed: {err}"
                self.win.toast(msg)
                return
            note, rep = res
            if note:
                self.win.toast(note)
                return
            self.win.finish_import(src, rep)
        in_thread(work, done)

    def tick(self) -> bool:
        for sid, off in self.active.items():
            s = off.progress.snapshot()
            bar = self.bars.get(sid)
            if bar:
                bar.set_fraction(min(1.0, s["fraction"]))
                eta = f" · {int(s['eta']//60)}:{int(s['eta']%60):02d} left" if s["eta"] else ""
                bar.set_text(f"{s['fraction']*100:.0f}% · {s['rate']/1e6:.0f} MB/s{eta}")
        return True

    def review(self, src) -> None:
        ReviewDialog(self.win, src, self.win.catalog, on_done=self.win.toast).present(self.win)


def confirm(parent, heading: str, body: str, ok_label: str, on_ok, destructive: bool = False) -> None:
    dlg = Adw.AlertDialog.new(heading, body)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("ok", ok_label)
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                else Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("cancel" if destructive else "ok")
    dlg.set_close_response("cancel")

    def answered(d, res):
        if d.choose_finish(res) == "ok":
            on_ok()
    dlg.choose(parent, None, answered)


def pick_folder(parent, title: str, callback) -> None:
    dlg = Gtk.FileDialog(title=title)

    def done(d, res):
        try:
            f = d.select_folder_finish(res)
        except GLib.Error:
            return                      # cancelled
        if f is not None and f.get_path():
            callback(Path(f.get_path()))
    dlg.select_folder(parent, None, done)


class BackupPage(Adw.PreferencesPage):
    def __init__(self, win: "MainWindow"):
        super().__init__(title="Backup", icon_name="folder-download-symbolic")
        self.win = win
        self.targets_group = Adw.PreferencesGroup(
            title="Where your footage is backed up",
            description="Backups only copy files. Nothing is ever deleted at the destination.")
        self.add(self.targets_group)

        add = Adw.PreferencesGroup(title="Add a place")
        self.add(add)
        r = Adw.ActionRow(title="Folder on a NAS or external drive",
                          subtitle="Pick the folder. If it is a network share, backups wait until it is connected.")
        b = Gtk.Button(label="Choose folder…", valign=Gtk.Align.CENTER)
        b.connect("clicked", lambda *_: pick_folder(self.win, "Choose the backup folder", self.add_path_target))
        r.add_suffix(b)
        add.add(r)
        self.drive_row = Adw.ActionRow(title="Google Drive",
                                       subtitle="Opens your browser to sign in. The app can only see files it uploads itself.")
        self.drive_btn = Gtk.Button(label="Sign in…", valign=Gtk.Align.CENTER)
        self.drive_btn.connect("clicked", self.sign_in_drive)
        self.drive_row.add_suffix(self.drive_btn)
        add.add(self.drive_row)

        rest = Adw.PreferencesGroup(title="Reinstalled your system?")
        self.add(rest)
        rr = Adw.ActionRow(title="Restore ratings, tags, bookmarks and settings",
                           subtitle="Choose the backup folder (it contains _goffload-state). Your footage files are separate.")
        rb = Gtk.Button(label="Choose backup…", valign=Gtk.Align.CENTER)
        rb.connect("clicked", lambda *_: pick_folder(self.win, "Choose the backup folder", self.restore_chosen))
        rr.add_suffix(rb)
        rest.add(rr)
        self.rows: list[Adw.ActionRow] = []
        self.refresh()

    # ---------------------------------------------------------------- targets
    def refresh(self) -> None:
        for r in self.rows:
            self.targets_group.remove(r)
        self.rows.clear()
        targets = targets_of(self.win.cfg)
        if not targets:
            r = Adw.ActionRow(title="No backups set up yet", subtitle="Add a folder or Google Drive below.")
            self.targets_group.add(r)
            self.rows.append(r)
            return
        for t in targets:
            where = t.get("remote") or t.get("path")
            r = Adw.ActionRow(title=t["name"], subtitle=f"{where}")
            go = Gtk.Button(label="Back up now", valign=Gtk.Align.CENTER)
            go.add_css_class("suggested-action")
            go.connect("clicked", lambda _b, tt=t: self.win.run_backups([tt]))
            rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, has_frame=False,
                            tooltip_text="Stop backing up here (files already there are kept)")
            rm.connect("clicked", lambda _b, tt=t: self.remove_target(tt["name"]))
            r.add_suffix(rm)
            r.add_suffix(go)
            self.targets_group.add(r)
            self.rows.append(r)

    def _unique_name(self, base: str) -> str:
        names = {t["name"] for t in targets_of(self.win.cfg)}
        name, n = base, 2
        while name in names:
            name, n = f"{base} {n}", n + 1
        return name

    def add_path_target(self, path: Path) -> dict:
        t = {"name": self._unique_name(path.name or "Backup folder"), "type": "path", "path": str(path)}
        mp = find_mountpoint(path)
        if mp:
            t["mountpoint"] = mp
        self.win.cfg.backup_targets.append(t)
        self.win.cfg.save()
        self.refresh()
        self.win.toast(f"Added {t['name']}." + (f" Backups wait until {mp} is connected." if mp else ""))
        return t

    def remove_target(self, name: str) -> None:
        self.win.cfg.backup_targets = [t for t in self.win.cfg.backup_targets if t.get("name") != name]
        self.win.cfg.save()
        self.refresh()
        self.win.toast(f"Removed {name}. Files already backed up there were not touched.")

    # ---------------------------------------------------------------- Google Drive
    def sign_in_drive(self, *_a) -> None:
        if not shutil.which("rclone"):
            confirm(self.win, "Install a small helper?",
                    "Google Drive backups use a tool called rclone. Install it now? You will be asked for your password.",
                    "Install", self._install_rclone)
            return
        self._drive_signin()

    def _install_rclone(self) -> None:
        self.win.toast("Installing rclone…")

        def done(res, err):
            ok, msg = res if res else (False, str(err))
            if ok:
                self._drive_signin()
            else:
                self.win.toast(msg)
        in_thread(lambda: system.install_packages(["rclone"]), done)

    def _drive_signin(self) -> None:
        self.drive_btn.set_sensitive(False)
        self.win.toast("A browser window will open. Sign in to Google there, then come back.")

        def done(res, err):
            self.drive_btn.set_sensitive(True)
            ok, msg = res if res else (False, str(err))
            if ok and not any(t.get("type") == "rclone" and t.get("remote", "").startswith("gdrive:")
                              for t in targets_of(self.win.cfg)):
                self.win.cfg.backup_targets.append({"name": "Google Drive", "type": "rclone", "remote": "gdrive:GoPro"})
                self.win.cfg.save()
                self.refresh()
            self.win.toast(msg)
        in_thread(system.setup_google_drive, done)

    # ---------------------------------------------------------------- restore
    def restore_chosen(self, folder: Path) -> None:
        state = find_state_folder(folder)
        if state is None:
            self.win.toast("That folder has no GoPro Offload backup in it (no catalog.db or config.json).")
            return
        confirm(self.win, "Restore from this backup?",
                "Your current ratings, tags, bookmarks and settings are replaced (a copy of the old ones is kept). "
                "The app will close; open it again afterwards. Footage files are not touched, so copy them back "
                "into your library folder first if they are not there.",
                "Restore and close", lambda: self.apply_restore(state, quit_app=True), destructive=True)

    def apply_restore(self, state: Path, quit_app: bool = True) -> tuple[bool, str]:
        try:
            self.win.catalog.close()           # flush and release the database before replacing it
            restore_state(state, data_dir() / "catalog.db", Config.path())
        except Exception as e:  # noqa: BLE001
            self.win.toast(f"Restore failed: {e}")
            return False, str(e)
        if quit_app:
            self.win.get_application().quit()
        return True, "restored"


class SettingsPage(Adw.PreferencesPage):
    def __init__(self, win: "MainWindow"):
        super().__init__(title="Settings", icon_name="emblem-system-symbolic")
        self.win = win
        cfg = win.cfg

        # ---- system check
        sg = Adw.PreferencesGroup(title="System check")
        self.add(sg)
        self.sys_row = Adw.ActionRow(title="Checking…")
        self.sys_btn = Gtk.Button(label="Install", valign=Gtk.Align.CENTER, visible=False)
        self.sys_btn.add_css_class("suggested-action")
        self.sys_btn.connect("clicked", lambda *_: win.install_missing())
        self.sys_row.add_suffix(self.sys_btn)
        sg.add(self.sys_row)

        # ---- import
        g = Adw.PreferencesGroup(title="Import")
        self.add(g)
        self.lib = Adw.EntryRow(title="Library folder")
        self.lib.set_text(cfg.library_root)
        self.lib.set_show_apply_button(True)
        self.lib.connect("apply", lambda r: self.set_library(r.get_text().strip()))
        choose = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, has_frame=False,
                            tooltip_text="Choose a folder")
        choose.connect("clicked", lambda *_: pick_folder(win, "Choose the library folder", lambda p: self.set_library(str(p), True)))
        self.lib.add_suffix(choose)
        opn = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER, has_frame=False,
                         tooltip_text="Open this folder in your file manager")
        opn.connect("clicked", lambda *_: win.open_library_folder())
        self.lib.add_suffix(opn)
        g.add(self.lib)
        quick = Adw.ActionRow(title="Quick locations", subtitle="Applies to new imports; footage already imported stays where it is.")
        for label, kind, fb in (("Desktop", "DESKTOP", "Desktop"), ("Videos", "VIDEOS", "Videos"), ("Documents", "DOCUMENTS", "Documents")):
            b = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            b.connect("clicked", lambda _b, k=kind, f=fb: self.set_library(str(user_dir(k, f) / "GoPro Footage"), True))
            quick.add_suffix(b)
        g.add(quick)

        def sw(title, key, sub=""):
            r = Adw.SwitchRow(title=title, subtitle=sub, active=bool(getattr(cfg, key)))
            r.connect("notify::active", lambda row, _p: self._set(key, row.get_active()))
            g.add(r)
        sw("Verify every copy", "verify", "Re-read each file and compare checksums. Required to unlock card clearing.")
        sw("Sort into date folders", "date_folders")
        sw("Include low-res proxy files (.LRV)", "include_proxies")
        sw("Eject card after importing", "eject_after")
        jobs = Adw.SpinRow.new_with_range(1, 8, 1)
        jobs.set_title("Parallel copies")
        jobs.set_value(cfg.jobs)
        jobs.connect("notify::value", lambda r, _p: self._set("jobs", int(r.get_value())))
        g.add(jobs)

        # ---- when a card is inserted
        g2 = Adw.PreferencesGroup(title="When a card is plugged in")
        self.add(g2)
        self.mode = Adw.ComboRow(title="What should happen",
                                 subtitle="Nothing is copied without your say-so unless you pick “Import everything”.")
        self.mode.set_model(Gtk.StringList.new(["Show me what is on it and let me choose",
                                                "Import everything automatically", "Do nothing"]))
        self.mode.set_selected(ON_INSERT_CHOICES.index(cfg.on_insert))
        self.mode.connect("notify::selected", lambda r, _p: self._set("on_insert", ON_INSERT_CHOICES[r.get_selected()]))
        g2.add(self.mode)
        self._svc_guard = True
        self.svc = Adw.SwitchRow(title="Watch for cards in the background",
                                 subtitle="Needed for the pop-up when this window is closed. It never deletes anything from the card.")
        self.svc.connect("notify::active", self._svc_toggled)
        g2.add(self.svc)
        in_thread(system.service_enabled, lambda on, _e: self._svc_set(bool(on)))
        r2 = Adw.SwitchRow(title="Desktop notifications", active=cfg.notify)
        r2.connect("notify::active", lambda row, _p: self._set("notify", row.get_active()))
        g2.add(r2)
        r3 = Adw.SwitchRow(title="Run backups after each import", active=cfg.backup_after_import)
        r3.connect("notify::active", lambda row, _p: self._set("backup_after_import", row.get_active()))
        g2.add(r3)

        # ---- appearance
        gc = Adw.PreferencesGroup(
            title="Cameras",
            description="Plug the camera in with a USB-C cable and switch it on: it is found automatically and appears on the "
                        "Import tab, and your Wi-Fi stays connected to the internet. Only fill this in for a camera "
                        "that has its own address.")
        self.add(gc)
        self.cam = Adw.EntryRow(title="Extra camera address (optional, e.g. 10.5.5.9)")
        self.cam.set_text(", ".join(cfg.camera_hosts))
        self.cam.set_show_apply_button(True)
        self.cam.connect("apply", self._cameras_apply)
        gc.add(self.cam)

        gs = Adw.PreferencesGroup(title="Safety")
        self.add(gs)
        pw = Adw.SwitchRow(title="Ask for my password before deleting from a card",
                           subtitle="Uses the system password prompt. If your desktop has none running, switch this off "
                                    "and you will type DELETE instead.",
                           active=cfg.ask_password_to_delete)
        pw.connect("notify::active", lambda r, _p: self._set("ask_password_to_delete", r.get_active()))
        gs.add(pw)

        gu = Adw.PreferencesGroup(title="Updates",
                                  description=f"Version {__version__}. Updates come from GitHub. The app only looks when it opens and asks before installing.")
        self.add(gu)
        ur = Adw.SwitchRow(title="Check for updates when the app opens", active=cfg.check_updates)
        ur.connect("notify::active", lambda r, _p: self._set("check_updates", r.get_active()))
        gu.add(ur)
        self.upd_row = Adw.ActionRow(title="Check now",
                                     subtitle="" if update.source_dir() else
                                     "Not installed from a GitHub clone, so there is nothing to update from.")
        self.upd_btn = Gtk.Button(label="Check", valign=Gtk.Align.CENTER, sensitive=update.source_dir() is not None)
        self.upd_btn.connect("clicked", lambda *_: self.win.check_for_updates(True))
        self.upd_row.add_suffix(self.upd_btn)
        gu.add(self.upd_row)

        g3 = Adw.PreferencesGroup(title="Appearance")
        self.add(g3)
        cfg_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        g3.set_visible((cfg_home / "caelestia").is_dir())     # only relevant on a Caelestia setup
        self.colors = Adw.ActionRow(title="Caelestia colours")
        self.colors_btn = Gtk.Button(label="Set up", valign=Gtk.Align.CENTER)
        self.colors_btn.connect("clicked", self._setup_colors)
        self.colors.add_suffix(self.colors_btn)
        g3.add(self.colors)
        self._colors_status()
        self.recheck()

    def update_status(self, info) -> None:
        if info.error:
            self.upd_row.set_subtitle(info.error)
        elif info.available:
            self.upd_row.set_subtitle(f"{info.behind} new change(s) available.")
        else:
            self.upd_row.set_subtitle("Up to date.")

    # ---------------------------------------------------------------- helpers
    def _set(self, key, value) -> None:
        setattr(self.win.cfg, key, value)
        self.win.cfg.save()

    def _cameras_apply(self, row) -> None:
        hosts, bad = [], []
        for part in row.get_text().replace(";", ",").split(","):
            if not part.strip():
                continue
            try:
                host, port = parse_host(part)
                hosts.append(host if port == 8080 else f"{host}:{port}")
            except ValueError:
                bad.append(part.strip())
        self.win.cfg.camera_hosts = hosts
        self.win.cfg.save()
        self.win.toast("Camera addresses saved." if not bad else f"Saved, but these are not addresses: {', '.join(bad)}")

    def set_library(self, path: str, update_entry: bool = False) -> None:
        if not path:
            return
        mp = find_mountpoint(path)
        self.win.cfg.library_root, self.win.cfg.library_mountpoint = path, mp
        self.win.cfg.save()
        if update_entry:
            self.lib.set_text(path)
        self.win.toast("Library folder saved." + (f" It is on {mp}, so imports wait until that is connected." if mp else "")
                       + " Existing footage is not moved.")

    def _svc_set(self, on: bool) -> None:
        self._svc_guard = True
        self.svc.set_active(on)
        self._svc_guard = False

    def _svc_toggled(self, row, _p) -> None:
        if self._svc_guard:
            return
        want = row.get_active()

        def done(res, err):
            ok, msg = res if res else (False, str(err))
            if not ok:
                self._svc_set(not want)
            self.win.toast(msg)
        in_thread(lambda: system.set_service(want), done)

    def _colors_status(self) -> None:
        css, path = theme.load_css()
        if css:
            self.colors.set_subtitle("Using your Caelestia colours. They update live when you change your scheme.")
            self.colors_btn.set_label("Reinstall")
        else:
            self.colors.set_subtitle("Not set up yet. This lets the app match your Caelestia scheme.")
            self.colors_btn.set_label("Set up")

    def _setup_colors(self, *_a) -> None:
        ok, msg = system.install_theme()
        self.win.toast(msg)
        self._colors_status()

    def recheck(self) -> None:
        in_thread(system.missing_packages, self._checked)

    def _checked(self, missing, err) -> None:
        missing = missing or []
        if not missing:
            self.sys_row.set_title("Everything the app needs is installed")
            self.sys_row.set_subtitle("")
            self.sys_btn.set_visible(False)
        else:
            self.sys_row.set_title(f"{len(missing)} package(s) missing")
            self.sys_row.set_subtitle("; ".join(f"{p} ({why})" for p, why in missing))
            self.sys_btn.set_visible(True)
        self.win.update_banner(missing)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app, cfg: Config, catalog: Catalog):
        super().__init__(application=app, title="GoPro Offload")
        self.cfg, self.catalog = cfg, catalog
        self.set_default_size(1100, 720)
        self.set_size_request(380, 480)
        self.notifier = default_notifier(cfg.notify)

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        sw = Adw.ViewSwitcher(policy=Adw.ViewSwitcherPolicy.WIDE, stack=self.stack)
        hb.set_title_widget(sw)
        tv.add_top_bar(hb)
        # on a narrow window the tabs move from the header to the bottom, so nothing is squeezed
        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.stack)
        tv.add_bottom_bar(self.switcher_bar)
        self._narrow = None

        def fit_header(_w, _clock):
            narrow = self.get_width() < 640
            if narrow != self._narrow:
                self._narrow = narrow
                sw.set_visible(not narrow)
                self.switcher_bar.set_reveal(narrow)
                if narrow:
                    hb.set_title_widget(Gtk.Label(label="GoPro Offload", css_classes=["heading"]))
                else:
                    hb.set_title_widget(sw)
            lib = getattr(self, "library", None)
            if lib is not None:
                lib.split.set_collapsed(self.get_width() < 780)      # folders slide over the clips instead of squeezing them
            return GLib.SOURCE_CONTINUE
        self.add_tick_callback(fit_header)
        self.banner = Adw.Banner(title="Some features need extra packages (video playback, notifications…)",
                                 button_label="Install", revealed=False)
        self.banner.connect("button-clicked", lambda *_: self.install_missing())
        tv.add_top_bar(self.banner)
        self.update_bar = Adw.Banner(title="", button_label="Update now", revealed=False)
        self.update_bar.connect("button-clicked", lambda *_: self.install_update())
        tv.add_top_bar(self.update_bar)
        self._update_info = None
        self._missing: list[tuple[str, str]] = []
        self._browsers: dict[str, CardBrowser] = {}
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.stack)
        tv.set_content(self.toasts)
        self.set_content(tv)

        self.library = LibraryView(self, catalog)
        self.importer = ImportPage(self)
        self.backup_page = BackupPage(self)
        self.stack.add_titled_with_icon(self.importer, "import", "Import", "drive-harddisk-symbolic")
        self.stack.add_titled_with_icon(self.library, "library", "Library", "folder-videos-symbolic")
        self.stack.add_titled_with_icon(self.backup_page, "backup", "Backup", "folder-download-symbolic")
        self.settings_page = SettingsPage(self)
        self.stack.add_titled_with_icon(self.settings_page, "settings", "Settings", "emblem-system-symbolic")
        if catalog.stats()["clips"]:
            self.stack.set_visible_child_name("library")
        self.library.refresh()
        self.connect("close-request", self._close_requested)
        if cfg.check_updates and update.source_dir() is not None and update.due():
            GLib.timeout_add_seconds(4, lambda: (self.check_for_updates(False), False)[1])   # after the window is up

    # ---------------------------------------------------------------- updates (a check never installs anything)
    def check_for_updates(self, manual: bool = True) -> None:
        def done(info, err):
            if err or info is None:
                info = update.UpdateInfo(error=str(err or "check failed"))
            if not info.error:
                update.mark_checked()
            self._update_info = info
            if info.available and not info.dirty:
                n = info.behind
                self.update_bar.set_title(f"A new version is ready ({n} change{'s' if n != 1 else ''}): "
                                             + (info.changes[0] if info.changes else ""))
                self.update_bar.set_revealed(True)
            elif manual:
                self.toast(info.error or ("Update available, but this folder has edits of its own, so it was not touched."
                                          if info.available else "You are up to date."))
            self.settings_page.update_status(info)
        in_thread(update.check, done)

    def install_update(self) -> None:
        if self.importer.active:
            self.toast("An import is running. Update after it finishes.")
            return
        self.update_bar.set_revealed(False)
        self.toast("Updating… the app will restart.")

        def done(res, err):
            ok, msg = res if res else (False, str(err))
            if not ok:
                self.toast(msg)
                self.update_bar.set_revealed(True)
                return
            exe = Path.home() / ".local" / "bin" / "goffload"
            subprocess.Popen(["sh", "-c", f'sleep 1; exec "{exe}" gui'], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.get_application().quit()
        in_thread(update.apply, done)

    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast.new(text))

    def open_library_folder(self) -> None:
        """Show the footage folder in the file manager (created first so the button never does nothing)."""
        folder = Path(self.cfg.library_root).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder))).launch(self, None, lambda *_: None)
        except (OSError, GLib.Error) as e:
            self.toast(f"Could not open {folder}: {e}")

    def open_card_browser(self, src) -> None:
        existing = self._browsers.get(src.id)
        if existing is not None:
            existing.present()
            return
        b = CardBrowser(self, src)
        self._browsers[src.id] = b
        b.present()

    def browser_closed(self, sid: str) -> None:
        self._browsers.pop(sid, None)

    def finish_import(self, src, rep) -> None:
        """Everything that happens after files were copied, whichever screen started the import."""
        hidden = not self.get_visible()
        if rep.cancelled:
            msg = f"Cancelled. {len(rep.ok)} file(s) kept; import again to finish the rest."
        elif rep.failed:
            msg = f"{len(rep.ok)} copied, {len(rep.failed)} FAILED ({rep.failed[0].error}). The source was not touched."
        else:
            msg = f"Imported {len(rep.ok)} file(s), {fmt_size(rep.total_bytes)} in {rep.elapsed:.0f}s."
        if hidden:                                   # the window was closed while copying: tell the user another way
            self.notifier.send("GoPro import finished", msg)
            if not self.importer.active:
                self.get_application().quit()
            return
        self.present()
        if rep.cancelled or rep.failed:
            self.toast(msg)
        else:
            t = Adw.Toast.new(msg)
            t.set_button_label("Open folder")
            t.connect("button-clicked", lambda *_: self.open_library_folder())
            self.toasts.add_toast(t)
            if self.cfg.backup_after_import and targets_of(self.cfg):
                self.run_backups()
            if self.cfg.eject_after and src.eject():
                self.toast("Card ejected - safe to remove.")
            elif src.caps & Cap.DELETE:
                ReviewDialog(self, src, self.catalog, on_done=self.toast).present(self)
        self.library.reload_folders()
        self.library.refresh()

    def _close_requested(self, *_a) -> bool:
        """Closing the window while files are still being copied only hides it: the copy carries on, and
        you get a notification when it is done."""
        if self.importer.active:
            self.set_visible(False)
            self.notifier.send("GoPro Offload is still importing",
                               "The window is closed but copying continues. You will be told when it is done.",
                               urgency="low")
            return True
        return False

    def update_banner(self, missing) -> None:
        self._missing = list(missing)
        self.banner.set_revealed(bool(missing) and system.pacman_available())

    def install_missing(self) -> None:
        pkgs = [p for p, _why in self._missing]
        if not pkgs:
            return
        confirm(self, "Install missing packages?",
                "These will be installed with pacman: " + ", ".join(pkgs) +
                ". You will be asked for your password.", "Install", lambda: self._do_install(pkgs))

    def _do_install(self, pkgs) -> None:
        self.toast("Installing… this can take a minute.")

        def done(res, err):
            ok, msg = res if res else (False, str(err))
            self.toast(msg if not ok else "Installed. Restart the app so video playback and notifications pick it up.")
            self.settings_page.recheck()
        in_thread(lambda: system.install_packages(pkgs), done)

    def run_backups(self, targets=None) -> None:
        targets = targets or targets_of(self.cfg)
        if not targets:
            self.toast("No backup targets configured.")
            return
        self.toast(f"Backing up to {', '.join(t['name'] for t in targets)}…")

        def work():
            return [run_backup(t, self.cfg, self.catalog) for t in targets]

        def done(results, err):
            if err:
                self.toast(f"Backup error: {err}")
                return
            for r in results:
                self.toast(f"Backup to {r.target}: {'done' if r.ok else 'FAILED - ' + r.message}")
        in_thread(work, done)


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.win = None
        self.theme = None

    def do_activate(self):
        if self.win is None:
            if self.theme is None:
                self.theme = ThemeLoader()
                sm = Adw.StyleManager.get_default()
                if not sm.get_system_supports_color_schemes():       # no desktop portal: read your GTK colours instead
                    dark = theme.gtk_wants_dark()
                    if dark is not None:
                        sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
            self.win = MainWindow(self, Config.load(), Catalog(data_dir() / "catalog.db"))
        self.win.present()


def run(argv=None) -> int:
    return App().run(argv or sys.argv)
