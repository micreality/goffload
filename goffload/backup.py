# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Copy the library (and, optionally, the catalog and settings) to somewhere else:
Google Drive or any other cloud through rclone, or a NAS / external drive as a
plain folder.

Backups only ever COPY. Nothing here deletes or overwrites-then-removes files at
the destination (no `rclone sync`, no `rsync --delete`)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .catalog import Catalog
from .config import Config
from .mounts import NotMounted, require_mounted

STATE_DIRNAME = "_goffload-state"
EXCLUDES = ["*.part", ".*"]


@dataclass
class BackupResult:
    target: str
    ok: bool
    message: str
    seconds: float = 0.0


def targets_of(cfg: Config) -> list[dict]:
    return [t for t in cfg.backup_targets if isinstance(t, dict) and t.get("name")]


def find_target(cfg: Config, name: str) -> dict:
    for t in targets_of(cfg):
        if t["name"] == name:
            return t
    raise KeyError(f"no backup target named {name!r}")


def snapshot_state(dest: Path, catalog: Catalog, cfg: Config) -> Path:
    """catalog.db + config.json: what you need (besides the footage) to restore."""
    dest.mkdir(parents=True, exist_ok=True)
    catalog.snapshot(dest / "catalog.db")
    (dest / "config.json").write_text(json.dumps(asdict(cfg), indent=2))
    return dest


def _keep_old(path: Path) -> None:
    if path.exists():
        shutil.copyfile(path, path.with_name(path.name + time.strftime(".bak-%Y%m%d-%H%M%S")))


def restore_state(src: Path, catalog_path: Path, config_path: Path, keep_old: bool = True) -> None:
    """Install a snapshot made by snapshot_state (use with the app closed).
    Whatever it replaces is kept next to it as `<name>.bak-<timestamp>`."""
    src = Path(src)
    if (src / "catalog.db").exists():
        catalog_path.parent.mkdir(parents=True, exist_ok=True)
        if keep_old:
            _keep_old(catalog_path)
        for ext in ("-wal", "-shm"):      # stale write-ahead files would corrupt the restored db
            catalog_path.with_name(catalog_path.name + ext).unlink(missing_ok=True)
        shutil.copyfile(src / "catalog.db", catalog_path)
    if (src / "config.json").exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        if keep_old:
            _keep_old(config_path)
        shutil.copyfile(src / "config.json", config_path)


def looks_like_state(folder: Path) -> bool:
    return (folder / "catalog.db").is_file() or (folder / "config.json").is_file()


def find_state_folder(chosen: Path) -> Path | None:
    """Accept either the `_goffload-state` folder itself or the backup folder that contains it."""
    for cand in (chosen, chosen / STATE_DIRNAME):
        if looks_like_state(cand):
            return cand
    return None


def _run(cmd: list[str], timeout: float | None = None) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


def _rclone(target: dict, library: Path, state: Path | None) -> tuple[bool, str]:
    exe = shutil.which("rclone")
    if not exe:
        return False, "rclone is not installed (sudo pacman -S rclone), then run: rclone config"
    remote = target["remote"].rstrip("/")
    name = remote.split(":", 1)[0]
    rc, out = _run([exe, "listremotes"], timeout=30)
    if rc != 0 or f"{name}:" not in out.split():
        return False, f"rclone has no remote called '{name}'. Create it with: rclone config"
    base = [exe, "copy", "--transfers", str(target.get("transfers", 4)), "--stats", "0", "-v"]
    for pat in EXCLUDES:
        base += ["--exclude", pat]
    rc, out = _run([*base, str(library), remote], timeout=None)
    if rc != 0:
        return False, f"rclone failed: {out[-400:]}"
    if state is not None:
        rc, out = _run([exe, "copy", str(state), f"{remote}/{STATE_DIRNAME}"], timeout=None)
        if rc != 0:
            return False, f"files copied, but the state upload failed: {out[-300:]}"
    return True, f"copied to {remote}"


def _same(a: Path, b: Path) -> bool:
    try:
        sa, sb = a.stat(), b.stat()
    except OSError:
        return False
    return sa.st_size == sb.st_size and abs(sa.st_mtime - sb.st_mtime) < 3   # FAT/SMB round mtimes


def _py_copy_tree(src: Path, dst: Path) -> int:
    n = 0
    for p in sorted(src.rglob("*")):
        if p.is_dir() or p.name.startswith(".") or p.name.endswith(".part"):
            continue
        out = dst / p.relative_to(src)
        if out.exists() and _same(p, out):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".part")
        shutil.copyfile(p, tmp)
        os.utime(tmp, (p.stat().st_atime, p.stat().st_mtime))
        os.replace(tmp, out)
        n += 1
    return n


def _path_target(target: dict, library: Path, state: Path | None) -> tuple[bool, str]:
    dest = Path(target["path"]).expanduser()
    try:
        require_mounted(dest, mountpoint=target.get("mountpoint") or None, what=f"backup target '{target['name']}'")
    except NotMounted as e:
        return False, str(e)
    dest.mkdir(parents=True, exist_ok=True)
    rsync = shutil.which("rsync")
    if rsync:
        # -rt, not -a: NAS shares usually refuse chown/chmod and -a would then fail
        cmd = [rsync, "-rt", "--partial", *[f"--exclude={p}" for p in EXCLUDES], "--", f"{library}/", f"{dest}/"]
        rc, out = _run(cmd)
        if rc != 0:
            return False, f"rsync failed: {out[-400:]}"
        msg = f"copied to {dest}"
    else:
        n = _py_copy_tree(library, dest)
        msg = f"copied {n} new file(s) to {dest}"
    if state is not None:
        shutil.copytree(state, dest / STATE_DIRNAME, dirs_exist_ok=True)
    return True, msg


def run_backup(target: dict, cfg: Config, catalog: Catalog | None = None, *,
               include_state: bool = True) -> BackupResult:
    t0 = time.monotonic()
    name = target["name"]
    library = cfg.library
    if not library.is_dir():
        return BackupResult(name, False, f"library folder {library} does not exist yet")
    try:
        require_mounted(library, mountpoint=cfg.library_mountpoint or None, what="library folder")
    except NotMounted as e:
        return BackupResult(name, False, str(e))
    kind = target.get("type")
    with tempfile.TemporaryDirectory(prefix="goffload-state-") as tmp:
        state = snapshot_state(Path(tmp) / STATE_DIRNAME, catalog, cfg) if (include_state and catalog) else None
        try:
            if kind == "rclone":
                ok, msg = _rclone(target, library, state)
            elif kind == "path":
                ok, msg = _path_target(target, library, state)
            else:
                ok, msg = False, f"unknown backup type {kind!r} (use 'rclone' or 'path')"
        except (OSError, subprocess.SubprocessError) as e:
            ok, msg = False, f"{type(e).__name__}: {e}"
    return BackupResult(name, ok, msg, time.monotonic() - t0)


def run_all(cfg: Config, catalog: Catalog | None = None) -> list[BackupResult]:
    return [run_backup(t, cfg, catalog) for t in targets_of(cfg)]
