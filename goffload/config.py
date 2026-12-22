# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Paths and user settings. Every location can be redirected with environment
variables so tests never touch the real home directory."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def _xdg(env: str, fallback: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / fallback)


def config_dir() -> Path:
    return Path(os.environ.get("GOFFLOAD_CONFIG_DIR") or _xdg("XDG_CONFIG_HOME", ".config") / "goffload")


def data_dir() -> Path:
    return Path(os.environ.get("GOFFLOAD_DATA_DIR") or _xdg("XDG_DATA_HOME", ".local/share") / "goffload")


def cache_dir() -> Path:
    return Path(os.environ.get("GOFFLOAD_CACHE_DIR") or _xdg("XDG_CACHE_HOME", ".cache") / "goffload")


def user_dir(kind: str, fallback: str) -> Path:
    """XDG user folder (DESKTOP, VIDEOS, DOCUMENTS) from the environment or ~/.config/user-dirs.dirs."""
    env = os.environ.get(f"XDG_{kind}_DIR")
    if env:
        return Path(env)
    try:
        for line in (_xdg("XDG_CONFIG_HOME", ".config") / "user-dirs.dirs").read_text().splitlines():
            if line.startswith(f"XDG_{kind}_DIR="):
                val = line.split("=", 1)[1].strip().strip('"').replace("$HOME", str(Path.home()))
                if val:
                    return Path(val)
    except OSError:
        pass
    return Path.home() / fallback


def default_library() -> Path:
    """New installs keep footage on the Desktop, where it is easy to find. Change it in Settings."""
    return user_dir("DESKTOP", "Desktop") / "GoPro Footage"


ON_INSERT_CHOICES = ("review", "import", "nothing")
SORT_CHOICES = ("date_old", "date_new", "name", "size_big", "size_small", "type", "new_first")


@dataclass
class Config:
    library_root: str = field(default_factory=lambda: str(default_library()))
    verify: bool = True            # re-read each copy and compare hashes
    jobs: int = 3                  # parallel file copies
    date_folders: bool = True      # library/2026-12-13/GX010001.MP4
    include_proxies: bool = False  # .LRV low-res files
    # What happens when a card is plugged in:
    #   "review"  show what is on the card and let me choose (default; nothing is copied)
    #   "import"  copy everything new automatically
    #   "nothing" do nothing
    on_insert: str = "review"
    notify: bool = True
    eject_after: bool = False
    extra_roots: list = field(default_factory=list)  # extra places to look for cards
    # Where `goffload backup` copies the library. Each entry is a dict:
    #   {"name": "gdrive", "type": "rclone", "remote": "gdrive:GoPro"}
    #   {"name": "nas",    "type": "path",   "path": "/mnt/nas/GoPro", "mountpoint": "/mnt/nas"}
    backup_targets: list = field(default_factory=list)
    backup_after_import: bool = False   # run configured backups when an import finishes
    library_mountpoint: str = ""        # set when the library itself lives on a NAS mount
    card_sort: str = "date_old"         # how the card browser orders recordings
    ask_password_to_delete: bool = True   # system password prompt before anything is deleted from a card
    check_updates: bool = True          # look for a new version on GitHub when the app opens (never installs by itself)
    camera_hosts: list = field(default_factory=list)  # extra camera addresses, e.g. "10.5.5.9" or "192.168.1.50:8080"

    @classmethod
    def path(cls) -> Path:
        return config_dir() / "config.json"

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        try:
            raw = json.loads(cls.path().read_text())
        except (OSError, ValueError):
            return cfg
        known = {f.name for f in fields(cls)}
        for k, v in raw.items():
            if k in known:
                setattr(cfg, k, v)
        cfg.jobs = min(8, max(1, int(cfg.jobs)))
        if cfg.on_insert not in ON_INSERT_CHOICES:
            cfg.on_insert = "review"
        if cfg.card_sort not in SORT_CHOICES:
            cfg.card_sort = "date_old"
        return cfg

    def save(self) -> None:
        p = self.path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2))
        os.replace(tmp, p)

    @property
    def library(self) -> Path:
        return Path(self.library_root).expanduser()
