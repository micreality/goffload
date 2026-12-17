# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Headless "card appeared -> import it" job used by the background service,
plus the watcher that notices cards being inserted."""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable

from .catalog import Catalog
from .config import Config
from .engine import (InsufficientSpace, NotMounted, Offloader, Report, build_plan,
                     delete_candidates_from_catalog, source_lock)
from .notify import Notifier
from .sources import detect_sources
from .sources.base import Source

log = logging.getLogger(__name__)


def _gb(n: float) -> str:
    return f"{n/1e9:.1f} GB"


def session_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """A systemd user service does not inherit WAYLAND_DISPLAY, and on Niri/iNiR it may start before the
    compositor does. Find the running session's sockets so the window can still be opened."""
    import glob
    import os
    e = dict(os.environ if env is None else env)
    rt = e.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    e.setdefault("XDG_RUNTIME_DIR", rt)
    if not e.get("WAYLAND_DISPLAY"):
        socks = sorted(p for p in glob.glob(os.path.join(rt, "wayland-*")) if not p.endswith(".lock"))
        if socks:
            e["WAYLAND_DISPLAY"] = os.path.basename(socks[0])
    if not e.get("DISPLAY") and glob.glob("/tmp/.X11-unix/X*"):
        e["DISPLAY"] = ":" + sorted(glob.glob("/tmp/.X11-unix/X*"))[0].rsplit("X", 1)[1]
    return e


def open_app() -> None:
    """Show (or raise) the app window. The app is single-instance, so this never opens a second window."""
    try:
        subprocess.Popen([sys.executable, "-m", "goffload", "gui"], start_new_session=True, env=session_env(),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        log.warning("could not open the app window", exc_info=True)


def announce(source: Source, cfg: Config, catalog: Catalog, notifier: Notifier,
             opener: Callable[[], None] = open_app):
    """Review mode: tell the user a card is here and open the app so they can look
    before anything is copied. Copies nothing and deletes nothing."""
    try:
        plan = build_plan(source, catalog, cfg)
    except Exception as e:  # noqa: BLE001
        notifier.send("GoPro: couldn't read the card", str(e), urgency="critical")
        return None
    if not plan.items:
        notifier.send("GoPro card connected", "Everything on it is already imported.", urgency="low")
        return plan
    notifier.send("GoPro card detected",
                  f"{len(plan.items)} new file(s), {_gb(plan.total_bytes)}. Nothing has been copied. "
                  "Open GoPro Offload to preview and choose what to import.")
    opener()
    return plan


def auto_pull(source: Source, cfg: Config, catalog: Catalog, notifier: Notifier,
              progress_every: float = 4.0) -> Report | None:
    """Import everything new from `source`, with notifications. Never deletes."""
    with source_lock(source) as got:
        if not got:
            log.info("%s is already being imported by another process", source.id)
            return None
        try:
            plan = build_plan(source, catalog, cfg)
        except Exception as e:  # noqa: BLE001
            notifier.send("GoPro: couldn't read the card", str(e), urgency="critical")
            return None
        if not plan.items:
            notifier.send("GoPro connected", "Nothing new to import.", urgency="low")
            return None

        notifier.send("Importing GoPro footage",
                      f"{len(plan.items)} files, {_gb(plan.total_bytes)} -> {cfg.library}", replace=True, progress=0)
        off = Offloader(source, catalog, cfg)
        stop = threading.Event()

        def ticker():
            while not stop.wait(progress_every):
                s = off.progress.snapshot()
                eta = f", about {int(s['eta']//60)}m {int(s['eta']%60):02d}s left" if s["eta"] else ""
                notifier.send("Importing GoPro footage",
                              f"{s['fraction']*100:.0f}% - {s['rate']/1e6:.0f} MB/s{eta}",
                              replace=True, progress=int(s["fraction"] * 100))
        threading.Thread(target=ticker, daemon=True).start()
        try:
            report = off.run(plan)
        except InsufficientSpace as e:
            stop.set()
            notifier.send("Not enough space to import", str(e), urgency="critical", replace=True)
            return None
        except NotMounted as e:
            stop.set()
            notifier.send("Library folder is not available", str(e), urgency="critical", replace=True)
            return None
        finally:
            stop.set()

        n = len(report.ok)
        if report.failed:
            names = ", ".join(r.item.file.name for r in report.failed[:3])
            notifier.send("GoPro import finished with errors",
                          f"{n} copied, {len(report.failed)} failed ({names}). The card was NOT touched.",
                          urgency="critical", replace=True)
        else:
            tail = "Open GoPro Offload to review and clear the card."
            if cfg.eject_after and source.eject():
                tail = "Card ejected - safe to remove."
            notifier.send("GoPro import complete",
                          f"{n} files, {_gb(report.total_bytes)} in {report.elapsed:.0f}s. {tail}",
                          replace=True, progress=100)
        return report


class Watcher:
    """Polls for GoPro cards appearing and disappearing. Polling /proc/mounts is
    cheap and needs no D-Bus, so it behaves the same on every Linux setup."""

    def __init__(self, cfg: Config, on_added: Callable[[Source], None],
                 on_removed: Callable[[str], None] | None = None, interval: float = 2.0,
                 detect: Callable[..., list[Source]] = detect_sources, automount: bool = True):
        self.cfg, self.on_added, self.on_removed = cfg, on_added, on_removed
        self.interval, self.detect, self.automount = interval, detect, automount
        self._known: dict[str, Source] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tried_mount: set[str] = set()

    def poll_once(self) -> None:
        if self.automount:
            try_automount(self._tried_mount)
        current = {s.id: s for s in self.detect(self.cfg.extra_roots)}
        for sid, s in current.items():
            if sid not in self._known:
                self._known[sid] = s
                try:
                    self.on_added(s)
                except Exception:  # noqa: BLE001
                    log.exception("on_added failed for %s", sid)
        for sid in list(self._known):
            if sid not in current:
                del self._known[sid]
                if self.on_removed:
                    try:
                        self.on_removed(sid)
                    except Exception:  # noqa: BLE001
                        log.exception("on_removed failed for %s", sid)

    def start(self) -> None:
        def loop():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception:  # noqa: BLE001
                    log.exception("watcher poll failed")
                self._stop.wait(self.interval)
        self._thread = threading.Thread(target=loop, daemon=True, name="goffload-watcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def run_forever(self) -> None:
        self.start()
        try:
            while self._thread and self._thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.stop()


def mount_now() -> list[str]:
    """Mount every unmounted removable FAT/exFAT partition right now and say what happened,
    including udisks's own error text (used by the 'Mount the card' button)."""
    import json
    if not shutil.which("udisksctl"):
        return ["udisks2 is not installed, so nothing can mount cards. Use Install in the app (or: sudo pacman -S udisks2)."]
    if not shutil.which("lsblk"):
        return ["lsblk is missing, so the app cannot see your drives."]
    try:
        out = subprocess.run(["lsblk", "-J", "-o", "PATH,TYPE,RM,HOTPLUG,MOUNTPOINT,FSTYPE"],
                             capture_output=True, text=True, timeout=5).stdout
        devs = json.loads(out).get("blockdevices", [])
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return [f"Could not list drives: {e}"]
    msgs: list[str] = []

    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n.get("children") or [])

    for d in walk(devs):
        path = d.get("path")
        removable = str(d.get("rm")).lower() in ("1", "true") or str(d.get("hotplug")).lower() in ("1", "true")
        if not path or d.get("type") not in ("part", "disk") or not removable:
            continue
        if d.get("fstype") not in ("vfat", "exfat") or d.get("mountpoint"):
            continue
        try:
            r = subprocess.run(["udisksctl", "mount", "-b", path, "--no-user-interaction"],
                               capture_output=True, text=True, timeout=30)
            text = (r.stdout + r.stderr).strip()
            if r.returncode != 0 and "not authorized" in text.lower():
                text += ("\n(The system refused because this login session is not treated as a local, active one. "
                         "Starting your desktop through a display manager or `niri-session` usually fixes that. "
                         "Meanwhile you can mount the card from any file manager.)")
            msgs.append(f"{path}: " + (text or ("mounted" if r.returncode == 0 else "failed")))
        except (OSError, subprocess.SubprocessError) as e:
            msgs.append(f"{path}: {e}")
    return msgs or ["No unmounted card found (it may already be mounted, or the computer does not see it at all)."]


def try_automount(tried: set[str]) -> None:
    """Hyprland does not mount removable drives by itself. If nothing else (udiskie,
    a file manager) has mounted a freshly inserted removable FAT/exFAT partition,
    ask udisks to do it. Each device is attempted once per insertion."""
    if not shutil.which("udisksctl") or not shutil.which("lsblk"):
        return
    try:
        import json
        out = subprocess.run(["lsblk", "-J", "-o", "PATH,TYPE,RM,HOTPLUG,MOUNTPOINT,FSTYPE"],
                             capture_output=True, text=True, timeout=5).stdout
        devs = json.loads(out).get("blockdevices", [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return

    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk(n.get("children") or [])

    present = set()   # every removable FAT/exFAT device that exists, mounted or not
    for d in walk(devs):
        path = d.get("path")
        if not path or d.get("type") not in ("part", "disk"):
            continue
        removable = str(d.get("rm")).lower() in ("1", "true") or str(d.get("hotplug")).lower() in ("1", "true")
        if not removable or d.get("fstype") not in ("vfat", "exfat"):
            continue
        present.add(path)
        if d.get("mountpoint") or path in tried:
            continue
        tried.add(path)
        try:
            subprocess.run(["udisksctl", "mount", "-b", path, "--no-user-interaction"],
                           capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            log.warning("automount of %s failed", path)
    # Forget a device only once it has physically gone, so a card you unmounted
    # on purpose is not remounted behind your back, but re-inserting it retries.
    tried.intersection_update(present)
