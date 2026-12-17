# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Every pop-up in the app is an ordinary top-level window, never an overlay or a child of the main window.

A tiling compositor (Niri, Hyprland, Sway) tiles an ordinary window like any other app window. A window that
declares a parent ("transient") or a dialog is treated as a floating pop-up and drawn on top of whatever you were
doing, which is what we want to avoid."""
from __future__ import annotations

import gi

gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402


class ToolWindow(Adw.Window):
    def __init__(self, parent, title: str, width: int, height: int, min_width: int = 360, min_height: int = 360):
        # application=, not transient_for=: no parent, no modal, resizable
        super().__init__(application=parent.get_application(), title=title)
        self.win = parent
        self.set_default_size(width, height)
        self.set_size_request(min_width, min_height)

    def present(self, _parent=None) -> None:      # same call shape as the dialogs this replaces
        super().present()

    def force_close(self) -> None:
        self.destroy()
