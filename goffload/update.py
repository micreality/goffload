# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Update from GitHub: look for new versions, and install one when the user asks.

Nothing here runs on its own beyond a quiet *check*. Installing is always a button press, never while an
import is running, and only a fast-forward of the clone the app was installed from (it will not touch a clone
you have edited, and it never rewrites history).
"""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import cache_dir, data_dir

CHECK_EVERY = 6 * 3600       # at most one network check per six hours unless asked


@dataclass
class UpdateInfo:
    available: bool = False
    behind: int = 0
    changes: list = field(default_factory=list)    # newest first, one line each
    error: str = ""
    dirty: bool = False        # the clone has local edits, so it will not be updated for you


def source_file() -> Path:
    return data_dir() / "source-dir"


def source_dir() -> Path | None:
    """The git clone this copy of the app was installed from (the installer records it)."""
    try:
        p = Path(source_file().read_text().strip())
    except OSError:
        return None
    return p if (p / ".git").exists() and (p / "install.sh").exists() else None


def _git(src: Path, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")      # never sit waiting for a password
    return subprocess.run(["git", "-C", str(src), *args], capture_output=True, text=True, timeout=timeout, env=env)


def check(src: Path | None = None) -> UpdateInfo:
    src = src or source_dir()
    if src is None:
        return UpdateInfo(error="This copy was not installed from a GitHub clone, so it cannot update itself. "
                                "Install with: git clone <repo> ~/goffload && ~/goffload/install.sh")
    try:
        f = _git(src, "fetch", "--quiet", "origin")
        if f.returncode:
            return UpdateInfo(error=(f.stderr.strip().splitlines() or ["could not reach GitHub"])[-1])
        n = _git(src, "rev-list", "--count", "HEAD..@{u}")
        if n.returncode:
            return UpdateInfo(error="This clone is not tracking a branch on GitHub.")
        behind = int(n.stdout.strip() or 0)
        info = UpdateInfo(available=behind > 0, behind=behind)
        if behind:
            log = _git(src, "log", "--format=%s", "-n", "8", "HEAD..@{u}")
            info.changes = [ln for ln in log.stdout.splitlines() if ln.strip()]
        info.dirty = bool(_git(src, "status", "--porcelain", "--untracked-files=no").stdout.strip())
        return info
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return UpdateInfo(error=str(e))


def due(now: float | None = None) -> bool:
    try:
        last = float((cache_dir() / "update-checked").read_text())
    except (OSError, ValueError):
        return True
    return (now or time.time()) - last >= CHECK_EVERY


def mark_checked(now: float | None = None) -> None:
    try:
        cache_dir().mkdir(parents=True, exist_ok=True)
        (cache_dir() / "update-checked").write_text(str(now or time.time()))
    except OSError:
        pass


def apply(src: Path | None = None) -> tuple[bool, str]:
    """Fast-forward the clone, then re-run the installer (which also restarts the card watcher)."""
    src = src or source_dir()
    if src is None:
        return False, "No GitHub clone to update from."
    try:
        if _git(src, "status", "--porcelain", "--untracked-files=no").stdout.strip():
            return False, f"{src} has changes of its own, so it was left alone. Commit or undo them first."
        p = _git(src, "pull", "--ff-only", "--quiet", timeout=120)
        if p.returncode:
            return False, "Could not update: " + (p.stderr.strip().splitlines() or ["git pull failed"])[-1]
        i = subprocess.run(["bash", str(src / "install.sh"), "--no-launch", "--no-deps"],
                           capture_output=True, text=True, timeout=600, cwd=str(src))
        if i.returncode:
            return False, "Downloaded the update but installing it failed: " + \
                          (i.stderr.strip().splitlines() or i.stdout.strip().splitlines() or ["unknown error"])[-1]
        return True, "Updated."
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
