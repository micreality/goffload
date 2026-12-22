# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import os
import stat
import sys
from pathlib import Path

import pytest

from goffload import system
from goffload.backup import find_state_folder, restore_state, snapshot_state
from goffload.catalog import Catalog
from goffload.mounts import find_mountpoint


def exe(tmp_path, name, body):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return d


def with_path(monkeypatch, d):
    monkeypatch.setenv("PATH", f"{d}:/usr/bin:/bin")


# ---------------------------------------------------------------- packages
def test_missing_packages_lists_only_what_pacman_lacks(tmp_path, monkeypatch):
    d = exe(tmp_path, "pacman", 'case "$2" in ffmpeg|rclone|gst-libav) exit 1;; esac\nexit 0\n')
    with_path(monkeypatch, d)
    assert sorted(p for p, _ in system.missing_packages()) == ["ffmpeg", "gst-libav", "rclone"]
    assert sorted(p for p, _ in system.missing_packages(include_recommended=False)) == ["ffmpeg", "gst-libav"]


def test_no_pacman_means_no_nagging(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert system.missing_packages() == []


def test_install_packages_uses_pkexec_pacman_needed(tmp_path, monkeypatch):
    log = tmp_path / "log"
    d = exe(tmp_path, "pkexec", f'echo "$@" >> {log}\nexit 0\n')
    exe(tmp_path, "pacman", "exit 0\n")
    with_path(monkeypatch, d)
    ok, msg = system.install_packages(["rclone", "ffmpeg"])
    assert ok and log.read_text().strip() == "pacman -S --needed --noconfirm rclone ffmpeg"


@pytest.mark.parametrize("code,needle", [(126, "cancelled"), (127, "cancelled"), (1, "pacman failed")])
def test_install_failures_give_next_step(tmp_path, monkeypatch, code, needle):
    d = exe(tmp_path, "pkexec", f'echo "error: target not found: x" >&2\nexit {code}\n')
    exe(tmp_path, "pacman", "exit 0\n")
    with_path(monkeypatch, d)
    ok, msg = system.install_packages(["x"])
    assert not ok and needle in msg
    assert "sudo pacman -S --needed x" in msg or "sudo pacman -Syu" in msg


def test_install_without_pkexec_prints_exact_command(tmp_path, monkeypatch):
    d = exe(tmp_path, "pacman", "exit 0\n")
    monkeypatch.setenv("PATH", str(d))
    ok, msg = system.install_packages(["rclone"])
    assert not ok and "sudo pacman -S --needed rclone" in msg


# ---------------------------------------------------------------- service
def test_service_enable_disable_and_unit_file(tmp_path, monkeypatch):
    log = tmp_path / "ctl"
    d = exe(tmp_path, "systemctl",
            f'echo "$@" >> {log}\n[ "$2" = is-enabled ] && echo enabled\nexit 0\n')
    with_path(monkeypatch, d)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert not system.unit_path().exists()
    ok, msg = system.set_service(True)
    assert ok and "watcher is on" in msg
    unit = system.unit_path().read_text()
    assert f"ExecStart={sys.executable} -m goffload watch" in unit and "default.target" in unit
    calls = log.read_text().splitlines()
    assert "--user enable --now goffload-watch.service" in calls
    assert system.service_enabled() is True
    ok, msg = system.set_service(False)
    assert ok and "--user disable --now goffload-watch.service" in log.read_text()


def test_existing_unit_file_is_not_overwritten(tmp_path, monkeypatch):
    d = exe(tmp_path, "systemctl", "exit 0\n")
    with_path(monkeypatch, d)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    system.unit_path().parent.mkdir(parents=True)
    system.unit_path().write_text("custom")
    system.set_service(True)
    assert system.unit_path().read_text() == "custom"


def test_service_failure_is_reported(tmp_path, monkeypatch):
    d = exe(tmp_path, "systemctl", 'echo "Failed to connect to bus" >&2\nexit 1\n')
    with_path(monkeypatch, d)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    ok, msg = system.set_service(True)
    assert not ok and "Failed to connect to bus" in msg


# ---------------------------------------------------------------- Google Drive
def test_google_drive_setup_uses_least_privilege_scope(tmp_path, monkeypatch):
    log, state = tmp_path / "rc", tmp_path / "created"
    d = exe(tmp_path, "rclone",
            f'echo "$@" >> {log}\n'
            f'if [ "$1" = config ]; then touch {state}; exit 0; fi\n'
            f'if [ "$1" = listremotes ]; then [ -f {state} ] && echo "gdrive:"; exit 0; fi\n')
    with_path(monkeypatch, d)
    ok, msg = system.setup_google_drive()
    assert ok and "Signed in" in msg
    assert "config create gdrive drive scope drive.file" in log.read_text()
    ok, msg = system.setup_google_drive()          # second time: nothing to do
    assert ok and "already" in msg
    assert log.read_text().count("config create") == 1


def test_google_drive_failed_signin_is_not_saved(tmp_path, monkeypatch):
    d = exe(tmp_path, "rclone", '[ "$1" = config ] && { echo "access denied" >&2; exit 1; }\nexit 0\n')
    with_path(monkeypatch, d)
    ok, msg = system.setup_google_drive()
    assert not ok and "did not complete" in msg and "access denied" in msg


def test_google_drive_without_rclone(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert system.setup_google_drive() == (False, "rclone is not installed yet.")


# ---------------------------------------------------------------- colours
def test_install_theme_copies_template(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    ok, msg = system.install_theme()
    f = tmp_path / "cfg/caelestia/templates/goffload.css"
    assert ok and f.read_text().count("@define-color") > 10


# ---------------------------------------------------------------- mount point detection
MOUNTS = [("/dev/nvme0n1p2", "/", "ext4"), ("/dev/nvme0n1p1", "/boot", "vfat"),
          ("//nas/video", "/mnt/nas", "cifs"), ("nas:/export", "/home/me/nas", "nfs4"),
          ("/dev/sda1", "/run/media/me/BACKUP", "exfat")]


@pytest.mark.parametrize("path,expected", [
    ("/mnt/nas/GoPro", "/mnt/nas"),
    ("/home/me/nas/GoPro/2026", "/home/me/nas"),        # network share mounted inside $HOME
    ("/run/media/me/BACKUP/footage", "/run/media/me/BACKUP"),
    ("/home/me/Videos/GoPro", ""),                      # ordinary local folder -> no guard needed
    ("/boot/stuff", ""),                                # local partition that is not removable/network
])
def test_find_mountpoint(path, expected):
    assert find_mountpoint(path, MOUNTS) == expected


# ---------------------------------------------------------------- restore
def test_restore_keeps_old_files_and_survives_stale_wal(tmp_path):
    live = Catalog(tmp_path / "data/catalog.db")
    live.record_import(key="k", name="a.mp4", size=1, mtime=1, kind="video", recording="R",
                       sha256="a" * 64, dest=tmp_path / "a.mp4", source="s", verified=True)
    live.set_field("a" * 64, "rating", 5)
    from goffload.config import Config
    cfg = Config(library_root="/old/library")
    snapshot_state(tmp_path / "bk" / "_goffload-state", live, cfg)
    live.set_field("a" * 64, "rating", 1)               # changes after the backup
    live.close()
    cat_path, cfg_path = tmp_path / "data/catalog.db", tmp_path / "cfg/config.json"
    cfg_path.parent.mkdir()
    cfg_path.write_text('{"library_root": "/current"}')
    found = find_state_folder(tmp_path / "bk")            # user picked the parent folder
    assert found == tmp_path / "bk" / "_goffload-state"
    assert find_state_folder(tmp_path / "bk" / "_goffload-state") == found
    assert find_state_folder(tmp_path) is None
    restore_state(found, cat_path, cfg_path)
    restored = Catalog(cat_path)
    assert restored.get_clip("a" * 64)["rating"] == 5
    assert restored._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    restored.close()
    assert "old/library" in cfg_path.read_text()
    assert len(list(cat_path.parent.glob("catalog.db.bak-*"))) == 1       # old catalog kept
    assert '"/current"' in next(cfg_path.parent.glob("config.json.bak-*")).read_text()


def test_light_or_dark_is_read_from_the_generated_gtk_colours():
    from goffload import theme
    dark = "@define-color window_bg_color #1a1c1e;\n@define-color accent_bg_color #8ab4f8;"
    light = "@define-color window_bg_color rgba(250, 250, 252, 1.0);"
    assert theme.gtk_wants_dark(dark, "") is True
    assert theme.gtk_wants_dark(light, "") is False
    assert theme.gtk_wants_dark("", "[Settings]\ngtk-application-prefer-dark-theme=1\n") is True
    assert theme.gtk_wants_dark("", "") is None
    assert theme.gtk_wants_dark("@define-color window_bg_color nonsense;", "") is None


def test_inir_palette_becomes_libadwaita_colours(tmp_path, monkeypatch):
    import json
    from goffload import theme
    f = tmp_path / "colors.json"
    f.write_text(json.dumps({"primary": "#a8c7fa", "on_primary": "#062e6f", "surface": "#111318",
                             "on_surface": "#e2e2e9", "surface_container_low": "#191c20",
                             "surface_container": "#1d2024", "surface_container_high": "#282a2f",
                             "error": "#ffb4ab", "outline": "#8e9099"}))
    p = theme.read_palette(f)
    css = theme.palette_css(p)
    assert "@define-color accent_bg_color #a8c7fa;" in css
    assert "@define-color window_bg_color #111318;" in css
    assert "@define-color card_bg_color #282a2f;" in css
    assert theme.palette_is_dark(p) is True
    monkeypatch.setenv("GOFFLOAD_PALETTE", str(f))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "nocfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "nostate"))
    monkeypatch.delenv("GOFFLOAD_THEME_CSS", raising=False)
    css2, path = theme.load_css()
    assert path == f and "window_bg_color" in css2
    # your own stylesheet still wins over the generated palette
    own = tmp_path / "own.css"
    own.write_text("@define-color accent_bg_color #ff0000;")
    monkeypatch.setenv("GOFFLOAD_THEME_CSS", str(own))
    assert theme.load_css()[1] == own


def test_palette_edge_cases(tmp_path):
    import json
    from goffload import theme
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"dark": {"primary": "#112233", "on_primary": "#ffffff", "surface": "#101010",
                                     "on_surface": "#eeeeee"},
                             "light": {"primary": "#445566", "on_primary": "#ffffff", "surface": "#fafafa",
                                       "on_surface": "#111111"}}))
    assert theme.read_palette(f)["surface"] == "#101010"
    assert theme.read_palette(f, prefer_dark=False)["surface"] == "#fafafa"
    assert theme.palette_is_dark(theme.read_palette(f, prefer_dark=False)) is False
    f.write_text("not json")
    assert theme.read_palette(f) == {}
    assert theme.palette_css({}) is None
    assert theme.palette_css({"primary": "#ffffff"}) is None
    f.write_text(json.dumps({"primary": "nope", "surface": "#000000", "on_surface": "#ffffff"}))
    assert theme.palette_css(theme.read_palette(f)) is None


def _stub_pkexec(tmp_path, monkeypatch, code, err=""):
    b = tmp_path / "bin"
    b.mkdir(exist_ok=True)
    f = b / "pkexec"
    f.write_text(f"#!/bin/sh\necho '{err}' >&2\nexit {code}\n")
    f.chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}:/usr/bin:/bin")


@pytest.mark.parametrize("code,err,status", [
    (0, "", "ok"),
    (126, "Error executing command as another user: Not authorized", "denied"),
    (127, "Error getting authority: No authentication agent found", "no_agent"),
])
def test_authorize_reports_what_the_password_prompt_did(tmp_path, monkeypatch, code, err, status):
    from goffload import system
    _stub_pkexec(tmp_path, monkeypatch, code, err)
    got, msg = system.authorize(timeout=10)
    assert got == status
    assert (msg == "") == (status == "ok")


def test_authorize_without_pkexec(tmp_path, monkeypatch):
    from goffload import system
    monkeypatch.setenv("PATH", str(tmp_path))
    assert system.authorize()[0] == "missing"
