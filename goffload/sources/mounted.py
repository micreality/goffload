# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""A GoPro card (or any folder holding DCIM/1xxGOPRO) that is mounted as a
normal directory - the SD reader, microSD expansion card or USB dongle case."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import BinaryIO

from . import register_provider
from .base import Cap, RemoteFile, Source, classify

_GOPRO_DIR = re.compile(r"^\d{3}GOPRO$", re.I)


def _unescape(s: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)


def read_mounts(proc_mounts: str = "/proc/mounts") -> list[tuple[str, str, str]]:
    """(device, mountpoint, fstype) for every mount."""
    out = []
    try:
        with open(proc_mounts) as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3:
                    out.append((_unescape(parts[0]), _unescape(parts[1]), parts[2]))
    except OSError:
        pass
    return out


def has_gopro_media(root: Path) -> bool:
    try:
        dcim = root / "DCIM"
        return dcim.is_dir() and any(d.is_dir() and _GOPRO_DIR.match(d.name) for d in dcim.iterdir())
    except OSError:
        return False


# Filesystems a camera card can have. Anything else (proc, tmpfs, ext4 system disks...) is never a card.
CARD_FS = {"vfat", "exfat", "fuse.exfat", "msdos", "ntfs", "ntfs3", "fuseblk"}
SYSTEM_MOUNTS = {"/", "/boot", "/efi", "/boot/efi", "/home", "/var", "/usr", "/tmp"}


def candidate_roots(extra: list[str] | None = None) -> list[Path]:
    """Every place a card could be mounted: the usual removable-media folders, plus any
    mounted FAT/exFAT/NTFS volume wherever the desktop chose to put it."""
    user = os.environ.get("USER", "")
    prefixes = [f"/run/media/{user}/", f"/media/{user}/", "/media/", "/mnt/", "/run/media/"]
    roots = []
    for _dev, mp, fs in read_mounts():
        if mp in SYSTEM_MOUNTS:
            continue
        if any(mp.startswith(p) for p in prefixes) or fs in CARD_FS:
            roots.append(Path(mp))
    for e in extra or []:
        roots.append(Path(e).expanduser())
    seen, uniq = set(), []
    for r in roots:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def diagnose(extra: list[str] | None = None, lsblk_json: str | None = None,
             mounts: list[tuple[str, str, str]] | None = None) -> list[str]:
    """A plain-language report on why a card might not be showing up."""
    import json
    lines: list[str] = []
    # 1. block devices the kernel sees
    if lsblk_json is None:
        try:
            lsblk_json = subprocess.run(
                ["lsblk", "-J", "-o", "PATH,TYPE,SIZE,RM,HOTPLUG,FSTYPE,LABEL,MOUNTPOINT"],
                capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            lsblk_json = ""
    devices = []
    try:
        def walk(nodes):
            for n in nodes:
                yield n
                yield from walk(n.get("children") or [])
        devices = [d for d in walk(json.loads(lsblk_json).get("blockdevices", []))] if lsblk_json else []
    except ValueError:
        pass
    removable = [d for d in devices if str(d.get("rm")).lower() in ("1", "true")
                 or str(d.get("hotplug")).lower() in ("1", "true")]
    if not lsblk_json:
        lines.append("Could not run `lsblk`, so the drives the computer sees are unknown.")
    elif not removable and not (mounts is None and any(has_gopro_media(r) for r in candidate_roots(extra))):
        lines.append("The computer sees NO removable drive at all. The card or reader is not being detected by the "
                     "system itself. Try another USB port, re-seat the card, try another reader, and check the "
                     "card is fully inserted.")
    for d in removable:
        what = f"{d.get('path')}  {d.get('size') or ''}  {d.get('type')}"
        if d.get("type") == "disk" and not d.get("fstype"):
            lines.append(f"Seen: {what} (the reader itself)")
            continue
        fs, mp = d.get("fstype"), d.get("mountpoint")
        if not fs:
            lines.append(f"Seen: {what} has no recognisable filesystem, so it cannot be opened. "
                         "A card the camera formatted should be exFAT or FAT32.")
        elif not mp:
            lines.append(f"Seen: {what} [{fs}] is NOT MOUNTED. Nothing has mounted it; the app tries to "
                         "mount it itself, but your desktop may block that. Press \"Mount the card\" below; if that "
                         "fails it shows the system's reason.")
        else:
            ok = has_gopro_media(Path(mp))
            lines.append(f"Seen: {what} [{fs}] mounted at {mp} - "
                         + ("contains a GoPro DCIM folder: OK." if ok else
                            "but it has no DCIM/100GOPRO folder, so it does not look like a GoPro card "
                            "(take at least one photo/video with the camera, or this is the wrong card)."))
    # 2. what the app scans
    roots = candidate_roots(extra) if mounts is None else []
    found = [r for r in roots if has_gopro_media(r)]
    if mounts is None:
        lines.append((f"OK: found {len(found)} GoPro card(s): " + ", ".join(str(r) for r in found) + "."
                      if found else "No GoPro card found") +
                     f" The app is looking at {len(roots)} mounted location(s).")
    return [l for l in lines if l]


class MountedCardSource(Source):
    kind = "card"
    caps = Cap.DELETE | Cap.REMOVABLE | Cap.FAST

    def __init__(self, root: Path | str):
        self.root = Path(root)

    @property
    def id(self) -> str:
        return f"card:{self.root}"

    @property
    def label(self) -> str:
        return f"GoPro card ({self.root.name or self.root})"

    def is_present(self) -> bool:
        return has_gopro_media(self.root)

    def list_files(self, include_proxies: bool = False) -> list[RemoteFile]:
        files: list[RemoteFile] = []
        dcim = self.root / "DCIM"
        base = dcim if dcim.is_dir() else self.root
        try:
            dirs = sorted(d for d in base.iterdir() if d.is_dir() and _GOPRO_DIR.match(d.name))
        except OSError:
            return files
        for d in dirs:
            try:
                entries = sorted(d.iterdir())
            except OSError:
                continue
            for p in entries:
                if p.name.startswith(".") or not p.is_file():
                    continue
                kind = classify(p.name)
                if kind == "other" or (kind == "proxy" and not include_proxies):
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                files.append(RemoteFile(self.id, str(p), p.name, st.st_size, st.st_mtime, kind))
        return files

    def open(self, f: RemoteFile) -> BinaryIO:
        return open(f.path, "rb")

    def local_path(self, f: RemoteFile):
        return Path(f.path)

    def delete(self, f: RemoteFile) -> None:
        p = Path(f.path)
        # never delete anything that is not inside this card's DCIM tree
        if self.root not in p.parents:
            raise PermissionError(f"refusing to delete outside the card: {p}")
        p.unlink()

    def eject(self) -> bool:
        dev = next((d for d, mp, _ in read_mounts() if Path(mp) == self.root), None)
        if not dev:
            return False
        try:
            subprocess.run(["udisksctl", "unmount", "-b", dev], check=True, capture_output=True, timeout=30)
            parent = re.sub(r"p?\d+$", "", dev)
            subprocess.run(["udisksctl", "power-off", "-b", parent], capture_output=True, timeout=30)
            return True
        except (OSError, subprocess.SubprocessError):
            return False


@register_provider
def detect_mounted_cards(extra_roots: list[str] | None = None) -> list[Source]:
    return [MountedCardSource(r) for r in candidate_roots(extra_roots) if has_gopro_media(r)]
