# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

from goffload import autopull
from goffload.autopull import Watcher, auto_pull, try_automount
from goffload.engine import (Offloader, build_plan, delete_candidates_from_catalog, delete_from_source,
                             source_lock)
from goffload.notify import NotifySend, RecordingNotifier
from goffload.sources.mounted import MountedCardSource, detect_mounted_cards
from conftest import make_card


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- auto pull job
def test_auto_pull_imports_and_notifies_and_never_deletes(card, cfg, catalog):
    n = RecordingNotifier()
    rep = auto_pull(MountedCardSource(card), cfg, catalog, n, progress_every=0.05)
    assert rep and rep.success
    titles = [m["title"] for m in n.sent]
    assert titles[0] == "Importing GoPro footage" and titles[-1] == "GoPro import complete"
    assert "review and clear the card" in n.sent[-1]["body"]
    assert len(list((card / "DCIM/100GOPRO").iterdir())) == 6   # card untouched


def test_auto_pull_second_insert_says_nothing_new(card, cfg, catalog):
    n = RecordingNotifier()
    src = MountedCardSource(card)
    auto_pull(src, cfg, catalog, n)
    n2 = RecordingNotifier()
    assert auto_pull(src, cfg, catalog, n2) is None
    assert n2.sent[0]["body"] == "Nothing new to import." and n2.sent[0]["urgency"] == "low"


def test_auto_pull_failure_leaves_card_alone_and_warns(tmp_path, cfg, catalog, monkeypatch):
    card = make_card(tmp_path / "c", {"GX010001.MP4": 50_000})
    from goffload import engine
    monkeypatch.setattr(engine, "sha256_file", lambda p, c=None: "bad")
    n = RecordingNotifier()
    rep = auto_pull(MountedCardSource(card), cfg, catalog, n)
    assert rep.failed and n.sent[-1]["urgency"] == "critical"
    assert (card / "DCIM/100GOPRO/GX010001.MP4").exists()
    assert delete_candidates_from_catalog(MountedCardSource(card), catalog)[0].verified is False


def test_lock_prevents_two_processes_on_one_card(card, cfg, catalog, tmp_path):
    src = MountedCardSource(card)
    with source_lock(src) as a:
        assert a is True
        n = RecordingNotifier()
        assert auto_pull(src, cfg, catalog, n) is None   # lock held -> skipped silently
        assert n.sent == []
        # a real second process cannot take it either
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from goffload.engine import source_lock\n"
                "from goffload.sources.mounted import MountedCardSource\n"
                "with source_lock(MountedCardSource(%r)) as g: print(g)") % (
                    str(Path(__file__).resolve().parent.parent), str(card))
        out = subprocess.run(["python3", "-c", code], capture_output=True, text=True,
                             env={**os.environ}).stdout.strip()
        assert out == "False"
    with source_lock(src) as again:
        assert again is True   # released afterwards


def test_eject_after_message(card, cfg, catalog, monkeypatch):
    cfg.eject_after = True
    monkeypatch.setattr(MountedCardSource, "eject", lambda self: True)
    n = RecordingNotifier()
    auto_pull(MountedCardSource(card), cfg, catalog, n)
    assert "safe to remove" in n.sent[-1]["body"]


# ---------------------------------------------------------------- catalog-based delete review
def test_delete_review_works_later_from_catalog(card, cfg, catalog):
    src = MountedCardSource(card)
    auto_pull(src, cfg, catalog, RecordingNotifier())       # "background" import
    cands = delete_candidates_from_catalog(src, catalog)    # "later, in the app"
    assert cands and all(c.verified for c in cands)
    keep = [c for c in cands if c.recording != "GX0002"]
    deleted, errors = delete_from_source(src, [c for c in cands if c.recording == "GX0002"], confirmed=True)
    assert deleted == 1 and not errors
    assert (card / "DCIM/100GOPRO/GX010001.MP4").exists() and keep


def test_review_locks_file_whose_library_copy_vanished(card, cfg, catalog):
    src = MountedCardSource(card)
    auto_pull(src, cfg, catalog, RecordingNotifier())
    next(cfg.library.rglob("GX010002.MP4")).unlink()          # library copy lost!
    c = {x.recording: x for x in delete_candidates_from_catalog(src, catalog)}
    assert c["GX0002"].verified is False and "not verified" in c["GX0002"].reason
    assert c["GX0001"].verified is True


def test_review_locks_unverified_import(card, cfg, catalog):
    cfg.verify = False
    src = MountedCardSource(card)
    auto_pull(src, cfg, catalog, RecordingNotifier())
    assert not any(c.verified for c in delete_candidates_from_catalog(src, catalog))


# ---------------------------------------------------------------- watcher
def test_watcher_sees_insert_remove_reinsert(tmp_path, cfg):
    root = tmp_path / "card"
    added, removed = [], []
    w = Watcher(cfg, added.append, removed.append, interval=0.02, automount=False,
                detect=lambda extra: detect_mounted_cards([str(root)]))
    w.poll_once()
    assert added == []
    make_card(root, {"GX010001.MP4": 1000})
    w.poll_once(); w.poll_once()
    assert len(added) == 1                       # reported once, not every poll
    shutil.rmtree(root)
    w.poll_once()
    assert removed == [added[0].id]
    make_card(root, {"GX010001.MP4": 1000})
    w.poll_once()
    assert len(added) == 2


def test_watcher_thread_end_to_end(tmp_path, cfg, catalog):
    root = tmp_path / "card"
    n = RecordingNotifier()
    done = threading.Event()
    def on_added(src):
        auto_pull(src, cfg, catalog, n)
        done.set()
    w = Watcher(cfg, on_added, interval=0.02, automount=False,
                detect=lambda extra: detect_mounted_cards([str(root)]))
    w.start()
    try:
        time.sleep(0.1)
        make_card(root, {"GX010001.MP4": 400_000, "GX010002.MP4": 100_000})
        assert done.wait(5)
    finally:
        w.stop()
    assert catalog.stats()["clips"] == 2 and n.sent[-1]["title"] == "GoPro import complete"


def test_watcher_survives_callback_exceptions(tmp_path, cfg):
    root = tmp_path / "card"
    make_card(root, {"GX010001.MP4": 10})
    calls = []
    def boom(src):
        calls.append(src); raise RuntimeError("callback bug")
    w = Watcher(cfg, boom, interval=0.02, automount=False,
                detect=lambda extra: detect_mounted_cards([str(root)]))
    w.poll_once(); w.poll_once()
    assert len(calls) == 1   # exception swallowed, and not retried in a tight loop


# ---------------------------------------------------------------- automount + notify-send
def fake_bin(tmp_path, name, body):
    d = tmp_path / "bin"; d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return d


def test_automount_mounts_removable_fat_once(tmp_path, monkeypatch):
    log = tmp_path / "log"
    lsblk = '{"blockdevices":[{"path":"/dev/nvme0n1","type":"disk","rm":false,"hotplug":false,"mountpoint":null,"fstype":null,' \
            '"children":[{"path":"/dev/nvme0n1p2","type":"part","rm":false,"hotplug":false,"mountpoint":"/","fstype":"ext4"}]},' \
            '{"path":"/dev/sda","type":"disk","rm":true,"hotplug":true,"mountpoint":null,"fstype":null,' \
            '"children":[{"path":"/dev/sda1","type":"part","rm":true,"hotplug":true,"mountpoint":null,"fstype":"exfat"}]}]}'
    d = fake_bin(tmp_path, "lsblk", f"cat <<'EOF'\n{lsblk}\nEOF\n")
    fake_bin(tmp_path, "udisksctl", f'echo "$@" >> {log}\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    tried: set[str] = set()
    try_automount(tried); try_automount(tried)
    assert log.read_text().strip().splitlines() == ["mount -b /dev/sda1 --no-user-interaction"]  # once, only the USB part


def test_automount_does_not_remount_after_user_unmounts(tmp_path, monkeypatch):
    log = tmp_path / "log"
    mounted = '{"blockdevices":[{"path":"/dev/sda1","type":"part","rm":true,"hotplug":true,"mountpoint":"/run/media/u/X","fstype":"exfat"}]}'
    d = fake_bin(tmp_path, "lsblk", f"cat <<'EOF'\n{mounted}\nEOF\n")
    fake_bin(tmp_path, "udisksctl", f'echo "$@" >> {log}\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    tried = {"/dev/sda1"}
    try_automount(tried)
    assert "/dev/sda1" in tried and not log.exists()
    unmounted = mounted.replace('"/run/media/u/X"', "null")
    (tmp_path / "bin" / "lsblk").write_text(f"#!/bin/sh\ncat <<'EOF'\n{unmounted}\nEOF\n")
    try_automount(tried)
    assert not log.exists()           # still not remounted: user unmounted on purpose


def test_notify_send_command_line(tmp_path, monkeypatch):
    log = tmp_path / "args"
    d = fake_bin(tmp_path, "notify-send", f'printf "%s\\n" "$@" > {log}\n')
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    NotifySend().send("Title", "Body", urgency="critical", progress=150, replace=True)
    args = log.read_text().splitlines()
    assert args[-2:] == ["Title", "Body"] and "critical" in args and "int:value:100" in args
    assert any("synchronous" in a for a in args)


def test_notify_send_missing_is_harmless(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    NotifySend().send("x", "y")   # must not raise


# ---------------------------------------------------------------- review mode (preview before import)
def test_announce_copies_nothing_and_opens_app(card, cfg, catalog):
    from goffload.autopull import announce
    n, opened = RecordingNotifier(), []
    plan = announce(MountedCardSource(card), cfg, catalog, n, opener=lambda: opened.append(1))
    assert len(plan.items) == 5 and opened == [1]
    assert n.sent[0]["title"] == "GoPro card detected" and "Nothing has been copied" in n.sent[0]["body"]
    assert not cfg.library.exists() or not list(cfg.library.rglob("*.MP4"))
    assert catalog.stats()["clips"] == 0
    assert len(list((card / "DCIM/100GOPRO").iterdir())) == 6


def test_announce_when_everything_already_imported(card, cfg, catalog):
    from goffload.autopull import announce
    src = MountedCardSource(card)
    auto_pull(src, cfg, catalog, RecordingNotifier())
    n, opened = RecordingNotifier(), []
    announce(src, cfg, catalog, n, opener=lambda: opened.append(1))
    assert "already imported" in n.sent[0]["body"] and opened == []


def test_default_is_review_and_old_auto_pull_key_is_ignored(tmp_path):
    from goffload.config import Config
    assert Config().on_insert == "review"
    Config.path().parent.mkdir(parents=True, exist_ok=True)
    Config.path().write_text('{"auto_pull": true, "on_insert": "bogus"}')
    assert Config.load().on_insert == "review"          # an old file can never switch on auto-import
    Config.path().write_text('{"on_insert": "import"}')
    assert Config.load().on_insert == "import"


def test_selective_plan_takes_whole_recordings_only(card, cfg, catalog):
    from goffload.engine import build_plan, Offloader
    src = MountedCardSource(card)
    plan = build_plan(src, catalog, cfg, only_recordings={"GX0001"})
    assert sorted(i.file.name for i in plan.items) == ["GX010001.MP4", "GX010001.THM", "GX020001.MP4"]
    rep = Offloader(src, catalog, cfg).run(plan)
    assert rep.success and catalog.stats()["clips"] == 2
    assert build_plan(src, catalog, cfg, only_recordings=set()).items == []        # nothing chosen -> nothing copied
    rest = build_plan(src, catalog, cfg)
    assert sorted(i.file.name for i in rest.items) == ["GOPR0003.JPG", "GX010002.MP4"]


def test_cards_are_found_wherever_they_are_mounted(tmp_path, monkeypatch):
    from goffload.sources import mounted
    odd = tmp_path / "somewhere" / "odd"                    # not under /run/media, /media or /mnt
    make_card(odd, {"GX010001.MP4": 100})
    plain = tmp_path / "data"; plain.mkdir()
    monkeypatch.setattr(mounted, "read_mounts", lambda: [
        ("/dev/nvme0n1p2", "/", "ext4"), ("/dev/nvme0n1p1", "/boot", "vfat"),
        ("/dev/sda1", str(odd), "exfat"), ("/dev/sdb1", str(plain), "ext4"),
        ("tmpfs", "/run/user/1000", "tmpfs")])
    found = [s.root for s in mounted.detect_mounted_cards()]
    assert found == [odd]


def test_diagnose_explains_each_failure_mode():
    from goffload.sources.mounted import diagnose
    import json
    none = json.dumps({"blockdevices": [{"path": "/dev/nvme0n1", "type": "disk", "rm": False, "hotplug": False}]})
    assert "NO removable drive" in " ".join(diagnose(lsblk_json=none, mounts=[]))
    unmounted = json.dumps({"blockdevices": [{"path": "/dev/sda", "type": "disk", "rm": True, "hotplug": True,
        "children": [{"path": "/dev/sda1", "type": "part", "rm": True, "hotplug": True, "fstype": "exfat", "size": "64G"}]}]})
    assert "NOT MOUNTED" in " ".join(diagnose(lsblk_json=unmounted, mounts=[]))
    nofs = unmounted.replace('"fstype": "exfat"', '"fstype": null')
    assert "no recognisable filesystem" in " ".join(diagnose(lsblk_json=nofs, mounts=[]))


def test_mount_now_reports_missing_udisks(monkeypatch):
    from goffload import autopull
    monkeypatch.setattr(autopull.shutil, "which", lambda n: None)
    assert "udisks2" in autopull.mount_now()[0]


def test_session_env_finds_wayland_socket(tmp_path, monkeypatch):
    from goffload import autopull
    (tmp_path / "wayland-1").write_text("")
    (tmp_path / "wayland-1.lock").write_text("")
    env = autopull.session_env({"XDG_RUNTIME_DIR": str(tmp_path)})
    assert env["WAYLAND_DISPLAY"] == "wayland-1"
    # an existing value is never overridden
    assert autopull.session_env({"XDG_RUNTIME_DIR": str(tmp_path), "WAYLAND_DISPLAY": "wayland-9"})["WAYLAND_DISPLAY"] == "wayland-9"


def test_mount_now_explains_authorisation_failure(monkeypatch):
    import json
    from types import SimpleNamespace
    from goffload import autopull
    monkeypatch.setattr(autopull.shutil, "which", lambda n: "/usr/bin/" + n)
    lsblk = json.dumps({"blockdevices": [{"path": "/dev/sda1", "type": "part", "rm": True, "fstype": "exfat", "mountpoint": None}]})

    def fake_run(cmd, **kw):
        if cmd[0] == "lsblk":
            return SimpleNamespace(stdout=lsblk, stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="Error mounting: Not authorized to perform operation", returncode=1)
    monkeypatch.setattr(autopull.subprocess, "run", fake_run)
    msg = "\n".join(autopull.mount_now())
    assert "/dev/sda1" in msg and "Not authorized" in msg and "active one" in msg


def test_unit_file_starts_with_the_user_manager(tmp_path, monkeypatch):
    from goffload import system
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    text = system.ensure_unit_file().read_text()
    assert "WantedBy=default.target" in text and "graphical-session" not in text
    from pathlib import Path
    shipped = (Path(__file__).parent.parent / "packaging" / "goffload-watch.service").read_text()
    assert "WantedBy=default.target" in shipped and "graphical-session" not in shipped


def test_diagnose_does_not_claim_no_drive_when_card_is_found(tmp_path, monkeypatch):
    from goffload.sources import mounted
    card = tmp_path / "card"
    (card / "DCIM" / "100GOPRO").mkdir(parents=True)
    (card / "DCIM" / "100GOPRO" / "GX010001.MP4").write_bytes(b"x")
    monkeypatch.setattr(mounted, "candidate_roots", lambda extra=None: [card])
    text = "\n".join(mounted.diagnose([], lsblk_json='{"blockdevices": []}'))
    assert "NO removable drive" not in text and "found 1 GoPro card" in text
