# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Command line: `goffload` opens the app; the other subcommands are the
background service, one-off pulls, backups and diagnostics."""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .autopull import Watcher, announce, auto_pull
from .backup import find_target, restore_state, run_all, run_backup, snapshot_state, targets_of
from .catalog import Catalog
from .config import Config, config_dir, data_dir
from .engine import NotMounted, Offloader, build_plan, source_lock
from .notify import default_notifier
from .sources import detect_sources
from .sources.mounted import MountedCardSource, has_gopro_media


def open_catalog() -> Catalog:
    return Catalog(data_dir() / "catalog.db")


def out(msg: str = "") -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- commands
def cmd_gui(args) -> int:
    try:
        from .ui.app import run
    except ImportError as e:
        out(f"The GTK4 interface needs PyGObject, GTK4 and libadwaita ({e}).")
        out("Arch:  sudo pacman -S python-gobject gtk4 libadwaita")
        return 1
    return run(sys.argv[:1])


def cmd_watch(args) -> int:
    cfg = Config.load()
    catalog = open_catalog()
    notifier = default_notifier(cfg.notify)
    log = logging.getLogger("goffload.watch")

    def on_added(src):
        cfg_now = Config.load()          # pick up settings changes without a restart
        mode = cfg_now.on_insert
        if mode == "nothing":
            log.info("card %s seen, on_insert=nothing", src.id)
            return
        import threading
        if mode == "review":
            log.info("card %s inserted, announcing (nothing is copied until you choose)", src.id)
            threading.Thread(target=announce, args=(src, cfg_now, catalog, notifier), daemon=True).start()
            return
        log.info("card %s inserted, importing everything (on_insert=import)", src.id)

        def job():
            rep = auto_pull(src, cfg_now, catalog, notifier)
            if rep and rep.success and cfg_now.backup_after_import and targets_of(cfg_now):
                for r in run_all(cfg_now, catalog):
                    notifier.send(f"Backup to {r.target}: {'done' if r.ok else 'FAILED'}", r.message,
                                  urgency="normal" if r.ok else "critical")
        threading.Thread(target=job, daemon=True).start()

    log.info("watching for GoPro cards (library: %s)", cfg.library)
    Watcher(cfg, on_added, on_removed=lambda sid: log.info("removed %s", sid)).run_forever()
    return 0


def cmd_devices(args) -> int:
    cfg = Config.load()
    srcs = detect_sources(cfg.extra_roots)
    if not srcs:
        out("No GoPro card or camera found.")
        return 1
    for s in srcs:
        n = len(s.list_files())
        out(f"{s.label}  [{s.kind}]  {n} files  {s.id}")
    return 0


def cmd_pull(args) -> int:
    cfg = Config.load()
    if args.no_verify:
        cfg.verify = False
    if args.eject:
        cfg.eject_after = True
    if args.path:
        p = Path(args.path).expanduser()
        if not has_gopro_media(p):
            out(f"{p} does not contain DCIM/100GOPRO (or similar).")
            return 1
        sources = [MountedCardSource(p)]
    else:
        sources = detect_sources(cfg.extra_roots)
        if not sources:
            out("No GoPro card found. Insert it, or pass its path: goffload pull /run/media/you/GOPRO")
            return 1
    catalog = open_catalog()
    status = 0
    for src in sources:
        with source_lock(src) as got:
            if not got:
                out(f"{src.label}: already being imported by the background service.")
                continue
            plan = build_plan(src, catalog, cfg)
            out(f"{src.label}: {len(plan.items)} to copy ({plan.total_bytes/1e9:.2f} GB), "
                f"{len(plan.skipped)} already imported -> {cfg.library}")
            if not plan.items:
                continue
            off = Offloader(src, catalog, cfg)
            import threading
            done = threading.Event()
            def ticker():
                while not done.wait(1.0):
                    s = off.progress.snapshot()
                    eta = f"  ETA {int(s['eta']//60)}:{int(s['eta']%60):02d}" if s["eta"] else ""
                    print(f"\r  {s['fraction']*100:5.1f}%  {s['rate']/1e6:6.1f} MB/s{eta}   ", end="", flush=True)
            threading.Thread(target=ticker, daemon=True).start()
            try:
                rep = off.run(plan)
            except NotMounted as e:
                done.set()
                out(f"\n{e}")
                return 2
            finally:
                done.set()
            out(f"\r  done: {len(rep.ok)} copied, {len(rep.failed)} failed in {rep.elapsed:.0f}s" + " " * 20)
            for r in rep.failed:
                out(f"  FAILED {r.item.file.name}: {r.error}")
            if rep.failed:
                status = 1
            elif cfg.eject_after:
                out("  card ejected." if src.eject() else "  could not eject automatically.")
    return status


def cmd_backup(args) -> int:
    cfg = Config.load()
    if args.list or not targets_of(cfg):
        if not targets_of(cfg):
            out("No backup targets yet. Add one:")
            out("  goffload backup-add gdrive rclone gdrive:GoPro")
            out("  goffload backup-add nas path /mnt/nas/GoPro --mountpoint /mnt/nas")
            return 0 if args.list else 1
        for t in targets_of(cfg):
            where = t.get("remote") or t.get("path")
            out(f"{t['name']:12} {t['type']:7} {where}")
        return 0
    catalog = open_catalog()
    try:
        targets = [find_target(cfg, args.name)] if args.name else targets_of(cfg)
    except KeyError as e:
        out(str(e).strip("\""))
        return 1
    rc = 0
    for t in targets:
        out(f"Backing up to {t['name']} ...")
        r = run_backup(t, cfg, catalog, include_state=not args.no_state)
        out(f"  {'OK' if r.ok else 'FAILED'}: {r.message}  ({r.seconds:.0f}s)")
        rc |= 0 if r.ok else 1
    return rc


def cmd_backup_add(args) -> int:
    cfg = Config.load()
    t = {"name": args.name, "type": args.type}
    if args.type == "rclone":
        t["remote"] = args.where
    elif args.type == "path":
        t["path"] = args.where
        if args.mountpoint:
            t["mountpoint"] = args.mountpoint
    cfg.backup_targets = [x for x in cfg.backup_targets if x.get("name") != args.name] + [t]
    cfg.save()
    out(f"Saved backup target '{args.name}'. Run: goffload backup {args.name}")
    if args.type == "rclone":
        out("First time with Google Drive? Run `rclone config`, choose 'n' (new remote), "
            f"name it '{args.where.split(':')[0]}', storage type 'drive'.")
    return 0


def cmd_state_export(args) -> int:
    cfg = Config.load()
    d = snapshot_state(Path(args.dir).expanduser(), open_catalog(), cfg)
    out(f"Wrote catalog.db and config.json to {d}")
    return 0


def cmd_state_import(args) -> int:
    src = Path(args.dir).expanduser()
    if not (src / "catalog.db").exists() and not (src / "config.json").exists():
        out(f"{src} has no catalog.db or config.json.")
        return 1
    restore_state(src, data_dir() / "catalog.db", Config.path())
    out("Restored. Library paths inside the catalog point to where files were on the old install; "
        "keep the same library folder (or run the app's missing-files check).")
    return 0


def cmd_config(args) -> int:
    cfg = Config.load()
    out(f"Config file: {Config.path()}")
    for k, v in vars(cfg).items():
        out(f"  {k} = {v}")
    return 0


def cmd_theme_install(args) -> int:
    from .system import install_theme
    ok, msg = install_theme()
    out(msg)
    return 0 if ok else 1


def _check(label: str, ok: bool, hint: str = "") -> bool:
    out(f"  [{'ok' if ok else '!!'}] {label}" + (f"  - {hint}" if hint and not ok else ""))
    return ok


def cmd_update(args) -> int:
    from . import update
    info = update.check()
    if info.error:
        print(info.error)
        return 1
    if not info.available:
        print("Up to date.")
        return 0
    print(f"{info.behind} new change(s):")
    for ln in info.changes:
        print("  -", ln)
    if args.check:
        return 0
    ok, msg = update.apply()
    print(msg)
    return 0 if ok else 1


def cmd_doctor(args) -> int:
    cfg = Config.load()
    out(f"goffload {__version__}  python {sys.version.split()[0]}")
    allok = True
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk
        ok = _check(f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()} + libadwaita {Adw.get_minor_version()}"
                    if Adw.get_minor_version() >= 5 else "libadwaita is older than 1.5", Adw.get_minor_version() >= 5,
                    "need libadwaita >= 1.5")
    except (ImportError, ValueError) as e:
        ok = _check("PyGObject / GTK4 / libadwaita", False, "sudo pacman -S python-gobject gtk4 libadwaita")
    allok &= ok
    allok &= _check("ffmpeg + ffprobe (thumbnails, metadata)", bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
                    "sudo pacman -S ffmpeg")
    gst = shutil.which("gst-inspect-1.0")
    if gst:
        have = subprocess.run([gst, "libav"], capture_output=True).returncode == 0
        _check("GStreamer libav (plays HEVC/H.264 in the player)", have,
               "sudo pacman -S gst-libav gst-plugins-good gst-plugins-bad")
    else:
        _check("GStreamer (video playback)", False, "sudo pacman -S gstreamer gst-libav gst-plugins-good gst-plugins-bad")
    _check("notify-send (notifications)", bool(shutil.which("notify-send")), "sudo pacman -S libnotify")
    has_ud = bool(shutil.which("udisksctl"))
    _check("udisksctl (mount/eject)", has_ud, "sudo pacman -S udisks2")
    udiskie = subprocess.run(["pgrep", "-x", "udiskie"], capture_output=True).returncode == 0
    out(f"  [..] udiskie running: {'yes' if udiskie else 'no'} (fine - goffload mounts cards itself)")
    _check("rsync (NAS backups)", bool(shutil.which("rsync")), "sudo pacman -S rsync (optional)")
    rc = shutil.which("rclone")
    _check("rclone (Google Drive backups)", bool(rc), "sudo pacman -S rclone (optional)")
    if rc:
        remotes = subprocess.run([rc, "listremotes"], capture_output=True, text=True).stdout.split()
        out(f"  [..] rclone remotes: {', '.join(remotes) or 'none - run: rclone config'}")
    from .sources.gopro_net import diagnose_cameras
    from .sources.mounted import diagnose
    out("  Card and camera detection:")
    for line in diagnose(cfg.extra_roots) + diagnose_cameras():
        out(f"    - {line}")
    from .theme import find_css
    css = find_css()
    if css:
        out(f"  [ok] colour stylesheet: {css}")
    else:
        out("  [..] colour stylesheet: none (the app uses your GTK theme, which is fine)")
    from . import theme as _th
    pal = _th.palette_path()
    if pal:
        pp = _th.read_palette(pal)
        out(f"  [ok] iNiR colours: {pal} ({'dark' if _th.palette_is_dark(pp) else 'light'}, accent {pp.get('primary', '?')})")
    else:
        out("  [..] iNiR colours: colors.json not found (using your GTK theme)")
    from . import update as _u
    out(f"  [{'ok' if _u.source_dir() else '..'}] updates: "
        + (f"from {_u.source_dir()}" if _u.source_dir() else "not installed from a GitHub clone (no self-update)"))
    from . import theme as _t
    gcss = Path.home() / ".config" / "gtk-4.0" / "gtk.css"
    dk = _t.gtk_wants_dark()
    out(f"  [{'ok' if gcss.exists() else '..'}] GTK colours: {gcss if gcss.exists() else 'no gtk.css yet (default theme)'}"
        + ("" if dk is None else f" ({'dark' if dk else 'light'})"))
    lib = cfg.library
    from .mounts import on_mounted_volume
    mounted = on_mounted_volume(lib, mountpoint=cfg.library_mountpoint or None)
    if not mounted:
        _check(f"library folder {lib} is on a mounted volume", False, "mount your NAS/drive first, or change the library folder")
    elif lib.exists():
        _check(f"library folder {lib}", True)
    else:
        out(f"  [..] library folder {lib} will be created on first import")
    for t in targets_of(cfg):
        from .mounts import on_mounted_volume
        if t.get("type") == "path":
            _check(f"backup target '{t['name']}' mounted", on_mounted_volume(t["path"], mountpoint=t.get("mountpoint") or None),
                   "mount it first")
    return 0 if allok else 1


# ---------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="goffload", description="GoPro offload, library and backup")
    p.add_argument("--version", action="version", version=f"goffload {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("gui", help="open the app (default)").set_defaults(fn=cmd_gui)
    sub.add_parser("watch", help="background service: import cards when inserted").set_defaults(fn=cmd_watch)
    sub.add_parser("devices", help="list detected cards/cameras").set_defaults(fn=cmd_devices)
    sp = sub.add_parser("pull", help="import now (no window)")
    sp.add_argument("path", nargs="?")
    sp.add_argument("--no-verify", action="store_true")
    sp.add_argument("--eject", action="store_true")
    sp.set_defaults(fn=cmd_pull)
    sb = sub.add_parser("backup", help="copy the library to Google Drive / NAS targets")
    sb.add_argument("name", nargs="?", help="target name (default: all)")
    sb.add_argument("--list", action="store_true")
    sb.add_argument("--no-state", action="store_true", help="skip catalog/config snapshot")
    sb.set_defaults(fn=cmd_backup)
    sa = sub.add_parser("backup-add", help="add a backup target")
    sa.add_argument("name")
    sa.add_argument("type", choices=["rclone", "path"])
    sa.add_argument("where", help="rclone remote like gdrive:GoPro, or a folder path")
    sa.add_argument("--mountpoint", help="NAS mount point that must be mounted before writing")
    sa.set_defaults(fn=cmd_backup_add)
    se = sub.add_parser("state-export", help="save catalog + settings to a folder")
    se.add_argument("dir")
    se.set_defaults(fn=cmd_state_export)
    si = sub.add_parser("state-import", help="restore catalog + settings from a folder")
    si.add_argument("dir")
    si.set_defaults(fn=cmd_state_import)
    sub.add_parser("config", help="show settings").set_defaults(fn=cmd_config)
    sub.add_parser("theme-install", help="install the Caelestia colour template").set_defaults(fn=cmd_theme_install)
    su = sub.add_parser("update", help="get the newest version from GitHub")
    su.add_argument("--check", action="store_true", help="only look, do not install")
    su.set_defaults(fn=cmd_update)
    sub.add_parser("doctor", help="check dependencies").set_defaults(fn=cmd_doctor)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    fn = getattr(args, "fn", cmd_gui)
    return fn(args)


if __name__ == "__main__":
    sys.exit(main())
