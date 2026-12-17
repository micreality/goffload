# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path

import pytest

from goffload import backup, mounts
from goffload.autopull import auto_pull
from goffload.backup import find_target, restore_state, run_all, run_backup, snapshot_state
from goffload.catalog import Catalog
from goffload.engine import NotMounted, Offloader, build_plan
from goffload.notify import RecordingNotifier
from goffload.sources.mounted import MountedCardSource


def put_exe(tmp_path, name, body):
    d = tmp_path / "bin"; d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return d


@pytest.fixture
def imported(card, cfg, catalog):
    src = MountedCardSource(card)
    Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    return cfg


# ---------------------------------------------------------------- mount guard
def test_mount_guard_rules(monkeypatch):
    mounted = {"/mnt/nas"}
    monkeypatch.setattr(os.path, "ismount", lambda p: str(p) in mounted)
    assert mounts.on_mounted_volume("/mnt/nas/GoPro/2026")                 # inside a mounted share
    assert not mounts.on_mounted_volume("/mnt/other/GoPro")                # not mounted
    assert not mounts.on_mounted_volume("/media/me/DISK/GoPro")
    assert mounts.on_mounted_volume("/home/me/Videos/GoPro")               # ordinary local path
    assert mounts.on_mounted_volume("/srv/anything", mountpoint="/mnt/nas")
    assert not mounts.on_mounted_volume("/mnt/nas/x", mountpoint="/mnt/missing")
    with pytest.raises(NotMounted):
        mounts.require_mounted("/mnt/other/GoPro", what="library folder")


def test_unmounted_nas_library_is_never_written_to(card, tmp_path, catalog, monkeypatch):
    from goffload.config import Config
    monkeypatch.setattr(os.path, "ismount", lambda p: False)
    cfg = Config(library_root=str(tmp_path / "nas-share-should-not-appear"), library_mountpoint="/mnt/gopro-nas")
    src = MountedCardSource(card)
    with pytest.raises(NotMounted):
        Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    assert not (tmp_path / "nas-share-should-not-appear").exists()         # nothing created locally
    n = RecordingNotifier()
    assert auto_pull(src, cfg, catalog, n) is None
    assert n.sent[-1]["title"] == "Library folder is not available" and n.sent[-1]["urgency"] == "critical"
    assert len(list((card / "DCIM/100GOPRO").iterdir())) == 6              # card untouched


def test_library_on_mounted_nas_works(card, tmp_path, catalog, monkeypatch):
    from goffload.config import Config
    monkeypatch.setattr(os.path, "ismount", lambda p: str(p) == str(tmp_path / "nas"))
    (tmp_path / "nas").mkdir()
    cfg = Config(library_root=str(tmp_path / "nas" / "GoPro"), library_mountpoint=str(tmp_path / "nas"))
    src = MountedCardSource(card)
    rep = Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    assert rep.success and (tmp_path / "nas" / "GoPro").is_dir()


# ---------------------------------------------------------------- state snapshot / restore
def test_state_snapshot_and_restore(imported, catalog, tmp_path):
    cid = catalog.clips()[0]["id"]
    catalog.set_field(cid, "rating", 5)
    snap = snapshot_state(tmp_path / "snap", catalog, imported)
    db = sqlite3.connect(snap / "catalog.db")
    assert db.execute("SELECT rating FROM clips WHERE id=?", (cid,)).fetchone()[0] == 5
    db.close()
    assert json.loads((snap / "config.json").read_text())["library_root"] == imported.library_root
    restore_state(snap, tmp_path / "new/catalog.db", tmp_path / "new/config.json")
    restored = Catalog(tmp_path / "new/catalog.db")
    assert restored.get_clip(cid)["rating"] == 5 and restored.stats()["clips"] == catalog.stats()["clips"]
    restored.close()


# ---------------------------------------------------------------- rclone (Google Drive)
def test_rclone_copies_never_syncs_and_uploads_state(imported, catalog, tmp_path, monkeypatch):
    log = tmp_path / "rclone.log"
    d = put_exe(tmp_path, "rclone",
                f'echo "$@" >> {log}\n[ "$1" = listremotes ] && echo "gdrive:"\nexit 0\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    res = run_backup({"name": "drive", "type": "rclone", "remote": "gdrive:GoPro"}, imported, catalog)
    assert res.ok, res.message
    lines = log.read_text().splitlines()
    copies = [l for l in lines if l.startswith("copy")]
    assert len(copies) == 2 and f"{imported.library} gdrive:GoPro" in copies[0]
    assert "gdrive:GoPro/_goffload-state" in copies[1]
    assert all("sync" not in l.split() and "--delete" not in l and "move" not in l.split() for l in lines)
    assert "--exclude *.part" in copies[0]


def test_rclone_unknown_remote_gives_actionable_message(imported, catalog, tmp_path, monkeypatch):
    d = put_exe(tmp_path, "rclone", '[ "$1" = listremotes ] && echo "other:"\nexit 0\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    res = run_backup({"name": "drive", "type": "rclone", "remote": "gdrive:GoPro"}, imported, catalog)
    assert not res.ok and "rclone config" in res.message and "gdrive" in res.message


def test_rclone_not_installed(imported, catalog, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    res = run_backup({"name": "drive", "type": "rclone", "remote": "gdrive:GoPro"}, imported, catalog)
    assert not res.ok and "not installed" in res.message


def test_rclone_failure_is_reported(imported, catalog, tmp_path, monkeypatch):
    d = put_exe(tmp_path, "rclone", '[ "$1" = listremotes ] && { echo "gdrive:"; exit 0; }\n'
                                    'echo "quota exceeded" >&2; exit 7\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    res = run_backup({"name": "drive", "type": "rclone", "remote": "gdrive:GoPro"}, imported, catalog)
    assert not res.ok and "quota exceeded" in res.message


# ---------------------------------------------------------------- NAS / path targets
@pytest.mark.skipif(not shutil.which("rsync"), reason="rsync not installed")
def test_rsync_target_is_incremental_and_never_deletes(imported, catalog, tmp_path):
    nas = tmp_path / "nas" / "GoPro"
    nas.mkdir(parents=True)
    (nas / "keep-me.txt").write_text("not from this library")
    t = {"name": "nas", "type": "path", "path": str(nas)}
    assert run_backup(t, imported, catalog).ok
    copied = sorted(p.name for p in nas.rglob("*") if p.is_file())
    assert "keep-me.txt" in copied and "GX010001.MP4" in copied and "catalog.db" in copied
    assert not any(n.endswith(".part") for n in copied)
    # source file removed from the library later -> backup still keeps it
    next(imported.library.rglob("GX010002.MP4")).unlink()
    assert run_backup(t, imported, catalog).ok
    assert any(p.name == "GX010002.MP4" for p in nas.rglob("*"))


def test_python_fallback_when_rsync_missing(imported, catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    nas = tmp_path / "nas2"
    t = {"name": "nas", "type": "path", "path": str(nas)}
    r1 = run_backup(t, imported, catalog)
    assert r1.ok and "5 new file" in r1.message
    for p in imported.library.rglob("*"):
        if p.is_file():
            assert (nas / p.relative_to(imported.library)).read_bytes() == p.read_bytes()
    r2 = run_backup(t, imported, catalog)
    assert r2.ok and "0 new file" in r2.message                  # second run copies nothing


def test_nas_backup_refuses_when_unmounted(imported, catalog, tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "ismount", lambda p: False)
    target = tmp_path / "mnt-nas" / "GoPro"
    t = {"name": "nas", "type": "path", "path": str(target), "mountpoint": str(tmp_path / "mnt-nas")}
    res = run_backup(t, imported, catalog)
    assert not res.ok and "not mounted" in res.message
    assert not target.exists()


def test_unknown_type_and_missing_library(cfg, catalog):
    assert not run_backup({"name": "x", "type": "ftp"}, cfg, catalog).ok       # library not created yet
    cfg.library.mkdir(parents=True)
    r = run_backup({"name": "x", "type": "ftp"}, cfg, catalog)
    assert not r.ok and "unknown backup type" in r.message


def test_run_all_and_find_target(imported, catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    imported.backup_targets = [
        {"name": "a", "type": "path", "path": str(tmp_path / "A")},
        {"name": "b", "type": "path", "path": str(tmp_path / "B")}, {"oops": "no name"}]
    assert [r.target for r in run_all(imported, catalog)] == ["a", "b"]
    assert find_target(imported, "b")["path"].endswith("B")
    with pytest.raises(KeyError):
        find_target(imported, "zzz")
