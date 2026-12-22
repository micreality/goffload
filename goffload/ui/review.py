# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Post-import "what do you want to delete from the card?" dialog.

Safety rules (enforced by the engine, mirrored in the UI):
  * only recordings whose every file was imported AND hash-verified can be ticked
  * nothing is ticked by default
  * the final prompt lists what will go and says it cannot be undone
  * then the system password prompt appears (Settings can turn that off; DELETE must be typed instead)
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .. import system  # noqa: E402
from ..engine import delete_candidates_from_catalog, delete_from_source  # noqa: E402
from .util import fmt_size, in_thread  # noqa: E402
from .windows import ToolWindow  # noqa: E402


CONFIRM_WORD = "DELETE"


def confirmation_ok(text: str) -> bool:
    """The authorization word, typed by hand. Case does not matter, stray spaces do not count."""
    return text.strip().upper() == CONFIRM_WORD


class ReviewDialog(ToolWindow):
    def __init__(self, window, source, catalog, on_done=None):
        super().__init__(window, "Clear the card", 600, 680)
        self.window, self.source, self.catalog, self.on_done = window, source, catalog, on_done
        self.rows: list[tuple[Gtk.CheckButton, object]] = []

        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        tv.add_top_bar(hb)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                       margin_top=20, margin_bottom=20, margin_start=20, margin_end=20)

        intro = Gtk.Label(wrap=True, xalign=0, label=(
            "Pick what to remove from the card. Only recordings that were copied and "
            "checked byte-for-byte are selectable. Deleting from a card cannot be undone."))
        intro.add_css_class("dim-label")
        body.append(intro)

        presets = Gtk.Box(spacing=10)
        for text, fn in (("Select all verified", self._all), ("Select none", self._none)):
            b = Gtk.Button(label=text)
            b.connect("clicked", lambda _b, f=fn: f())
            presets.append(b)
        body.append(presets)

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("boxed-list")
        sw = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sw.set_child(self.listbox)
        body.append(sw)

        self.summary = Gtk.Label(xalign=0)
        body.append(self.summary)
        self.btn = Gtk.Button(label="Delete selected from card")
        self.btn.add_css_class("destructive-action")
        self.btn.set_sensitive(False)
        self.btn.connect("clicked", self._confirm)
        body.append(self.btn)

        tv.set_content(body)
        self.set_content(tv)
        self.status = Adw.StatusPage(title="Reading the card…")
        in_thread(lambda: delete_candidates_from_catalog(source, catalog), self._loaded)

    # ---------------------------------------------------------------- list
    def _loaded(self, cands, err):
        if err or cands is None:
            self.summary.set_label(f"Could not read the card: {err}")
            return
        for c in cands:
            row = Adw.ActionRow(title=c.recording)
            names = ", ".join(f.name for f in c.files[:4]) + (" …" if len(c.files) > 4 else "")
            row.set_subtitle(f"{len(c.files)} file(s) · {fmt_size(c.bytes)} · {names}"
                             + ("" if c.verified else f"\nLocked: {c.reason or 'not verified'}"))
            chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            chk.set_sensitive(c.verified)
            chk.connect("toggled", lambda *_: self._refresh())
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            if not c.verified:
                row.add_suffix(Gtk.Image.new_from_icon_name("changes-prevent-symbolic"))
            self.listbox.append(row)
            self.rows.append((chk, c))
        if not cands:
            self.summary.set_label("The card has no files.")
        self._refresh()

    def selected(self):
        return [c for chk, c in self.rows if chk.get_active() and c.verified]

    def _all(self):
        for chk, c in self.rows:
            if c.verified:
                chk.set_active(True)

    def _none(self):
        for chk, _c in self.rows:
            chk.set_active(False)

    def _refresh(self):
        sel = self.selected()
        total = sum(c.bytes for c in sel)
        n = sum(len(c.files) for c in sel)
        self.summary.set_label(f"{n} file(s), {fmt_size(total)} selected" if sel else "Nothing selected")
        self.btn.set_sensitive(bool(sel))

    # ---------------------------------------------------------------- delete
    def _use_password(self) -> bool:
        return bool(getattr(self.window.cfg, "ask_password_to_delete", True))

    def _confirm(self, _btn):
        sel = self.selected()
        total = sum(c.bytes for c in sel)
        n = sum(len(c.files) for c in sel)
        names = [c.recording for c in sel]
        shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
        body = f"{shown}\n\nThis frees {fmt_size(total)} and cannot be undone. Your copies in the library are kept."
        dlg = Adw.AlertDialog.new(f"Delete {n} file(s) from the card?", body)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Continue" if self._use_password() else "Delete from card")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        if self._use_password():
            dlg.set_body(body + "\n\nYou will be asked for your password next.")
        else:
            dlg.set_body(body + f"\n\nTo go ahead, type {CONFIRM_WORD} below.")
            entry = Gtk.Entry(placeholder_text=CONFIRM_WORD, activates_default=False, halign=Gtk.Align.FILL)
            dlg.set_extra_child(entry)
            dlg.set_response_enabled("delete", False)           # locked until the word is typed
            entry.connect("changed", lambda e: dlg.set_response_enabled("delete", confirmation_ok(e.get_text())))
            dlg._confirm_entry = entry
        dlg.choose(self, None, self._answered, sel)

    def _answered(self, dlg, result, sel):
        if dlg.choose_finish(result) != "delete":
            return
        self.btn.set_sensitive(False)
        if not self._use_password():
            in_thread(lambda: delete_from_source(self.source, sel, confirmed=True), self._deleted)
            return
        self.summary.set_label("Waiting for your password...")

        def after_auth(res, err):
            status, msg = res if res else ("denied", str(err))
            if status != "ok":
                self._refresh()           # re-enables the button; then say why nothing happened
                self.summary.set_label(msg + (" You can turn this check off in Settings." if status in ("no_agent", "missing") else ""))
                return
            in_thread(lambda: delete_from_source(self.source, sel, confirmed=True), self._deleted)
        in_thread(system.authorize, after_auth)

    def _deleted(self, res, err):
        if err:
            self.summary.set_label(f"Delete failed: {err}")
            return
        deleted, errors = res
        msg = f"Deleted {deleted} file(s) from the card." + (f" {len(errors)} problem(s): {errors[0]}" if errors else "")
        if self.on_done:
            self.on_done(msg)
        self.close()
