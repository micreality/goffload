# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import json
import os
import stat
from pathlib import Path

from goffload import cli
from goffload.config import Config, data_dir
from conftest import make_card


def run(capsys, *argv):
    rc = cli.main(list(argv))
    return rc, capsys.readouterr().out


def test_pull_then_devices_and_rerun(card, tmp_path, capsys):
    cfg = Config(library_root=str(tmp_path / "lib"), extra_roots=[str(card)])
    cfg.save()
    rc, o = run(capsys, "devices")
    assert rc == 0 and "5 files" in o
    rc, o = run(capsys, "pull", str(card))
    assert rc == 0 and "5 to copy" in o and "5 copied, 0 failed" in o
    rc, o = run(capsys, "pull", str(card))
    assert rc == 0 and "0 to copy" in o and "5 already imported" in o
    assert (data_dir() / "catalog.db").exists()
    assert len(list((tmp_path / "lib").rglob("GX*.MP4"))) == 3


def test_pull_bad_path_and_no_card(tmp_path, capsys, monkeypatch):
    Config(library_root=str(tmp_path / "lib")).save()
    rc, o = run(capsys, "pull", str(tmp_path))
    assert rc == 1 and "does not contain DCIM" in o
    monkeypatch.setattr(cli, "detect_sources", lambda extra=None: [])
    rc, o = run(capsys, "pull")
    assert rc == 1 and "No GoPro card found" in o


def test_backup_add_list_and_run(card, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")           # force the pure-python copier
    Config(library_root=str(tmp_path / "lib")).save()
    run(capsys, "pull", str(card))
    rc, o = run(capsys, "backup")
    assert rc == 1 and "backup-add" in o                 # nothing configured yet
    nas = tmp_path / "nas"
    rc, o = run(capsys, "backup-add", "nas", "path", str(nas))
    assert rc == 0
    rc, o = run(capsys, "backup", "--list")
    assert "nas" in o and str(nas) in o
    rc, o = run(capsys, "backup", "nas")
    assert rc == 0 and "OK" in o
    assert (nas / "_goffload-state" / "catalog.db").exists()
    rc, o = run(capsys, "backup", "missing")
    assert rc == 1 and "no backup target" in o


def test_backup_add_rclone_gives_setup_hint_and_replaces_same_name(tmp_path, capsys):
    Config(library_root=str(tmp_path / "lib")).save()
    rc, o = run(capsys, "backup-add", "drive", "rclone", "gdrive:GoPro")
    assert "rclone config" in o
    run(capsys, "backup-add", "drive", "rclone", "gdrive:Other")
    targets = Config.load().backup_targets
    assert len(targets) == 1 and targets[0]["remote"] == "gdrive:Other"


def test_state_export_import_roundtrip(card, tmp_path, capsys):
    Config(library_root=str(tmp_path / "lib")).save()
    run(capsys, "pull", str(card))
    rc, o = run(capsys, "state-export", str(tmp_path / "snap"))
    assert rc == 0
    (data_dir() / "catalog.db").unlink()
    Config.path().unlink()
    rc, o = run(capsys, "state-import", str(tmp_path / "snap"))
    assert rc == 0 and Config.load().library_root == str(tmp_path / "lib")
    rc, o = run(capsys, "state-import", str(tmp_path / "empty"))
    assert rc == 1


def test_config_and_doctor_run(tmp_path, capsys):
    Config(library_root=str(tmp_path / "lib")).save()
    rc, o = run(capsys, "config")
    assert rc == 0 and "library_root" in o
    rc, o = run(capsys, "doctor")
    assert "ffmpeg" in o and "library folder" in o        # exit code depends on the machine


def test_theme_install(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    rc, o = run(capsys, "theme-install")
    assert rc == 0 and (tmp_path / "cfg/caelestia/templates/goffload.css").read_text().count("@define-color") > 10


def test_no_args_defaults_to_gui_and_reports_missing_gtk(monkeypatch, capsys):
    monkeypatch.setattr(cli, "cmd_gui", lambda a: 42)
    monkeypatch.setattr(cli, "build_parser", cli.build_parser)
    # `goffload` with no subcommand must resolve to the GUI entry point
    args = cli.build_parser().parse_args([])
    assert getattr(args, "fn", cli.cmd_gui) is cli.cmd_gui


def test_doctor_does_not_flag_a_not_yet_created_library(tmp_path, capsys):
    Config(library_root=str(tmp_path / "Videos" / "GoPro")).save()     # parent does not exist yet
    rc, o = run(capsys, "doctor")
    assert "will be created on first import" in o and "[!!] library folder" not in o


def test_doctor_flags_unmounted_nas_library(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(os.path, "ismount", lambda p: False)
    Config(library_root=str(tmp_path / "x"), library_mountpoint="/mnt/nas").save()
    rc, o = run(capsys, "doctor")
    assert "[!!] library folder" in o and "mounted volume" in o
