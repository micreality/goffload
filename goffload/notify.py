# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Desktop notifications through notify-send (works with mako, dunst, swaync and
the Quickshell notification server, since they all speak the freedesktop
notification protocol). Missing notify-send never breaks an offload."""
from __future__ import annotations

import logging
import shutil
import subprocess

log = logging.getLogger(__name__)
SYNC_ID = "goffload-progress"


class Notifier:
    def send(self, title: str, body: str = "", *, urgency: str = "normal", progress: int | None = None,
             replace: bool = False, icon: str = "camera-video") -> None:
        raise NotImplementedError


class NullNotifier(Notifier):
    def send(self, *a, **k) -> None:
        pass


class RecordingNotifier(Notifier):
    """For tests."""
    def __init__(self):
        self.sent: list[dict] = []

    def send(self, title, body="", **k) -> None:
        self.sent.append({"title": title, "body": body, **k})


class NotifySend(Notifier):
    def __init__(self, app_name: str = "GoPro Offload"):
        self.app_name = app_name
        self.exe = shutil.which("notify-send")

    @property
    def available(self) -> bool:
        return self.exe is not None

    def send(self, title, body="", *, urgency="normal", progress=None, replace=False,
             icon="camera-video") -> None:
        if not self.exe:
            log.info("notify (no notify-send): %s - %s", title, body)
            return
        cmd = [self.exe, "-a", self.app_name, "-u", urgency, "-i", icon]
        if replace:
            cmd += ["-h", f"string:x-canonical-private-synchronous:{SYNC_ID}"]
        if progress is not None:
            cmd += ["-h", f"int:value:{max(0, min(100, int(progress)))}"]
        cmd += [title, body]
        try:
            subprocess.run(cmd, timeout=5, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            log.warning("notify-send failed", exc_info=True)


def default_notifier(enabled: bool = True) -> Notifier:
    return NotifySend() if enabled else NullNotifier()
