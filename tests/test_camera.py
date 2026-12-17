# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""The camera-over-network source, against a fake camera that speaks the Open GoPro HTTP API."""
from __future__ import annotations

import os
import threading

import pytest

from goffload.catalog import Catalog
from goffload.config import Config
from goffload.engine import Offloader, build_plan, delete_candidates_from_catalog
from goffload.sources import detect_sources, gopro_net
from goffload.sources.base import Cap
from goffload.sources.gopro_net import GoProNetSource, parse_host, usb_candidates

from fakecam import FakeCamera

PAYLOAD = {"GX010001.MP4": os.urandom(3_000_000), "GX020001.MP4": os.urandom(900_000),
           "GOPR0002.JPG": os.urandom(400_000), "GX010009 copy.MP4": os.urandom(5_000)}


def source(cam: FakeCamera) -> GoProNetSource:
    return GoProNetSource("127.0.0.1", cam.port)


def test_parse_host():
    assert parse_host("10.5.5.9") == ("10.5.5.9", 8080)
    assert parse_host("192.168.1.50:9000") == ("192.168.1.50", 9000)
    assert parse_host("http://10.5.5.9:8080/") == ("10.5.5.9", 8080)
    with pytest.raises(ValueError):
        parse_host("   ")


def test_usb_candidates_from_the_computers_own_addresses():
    out = ("1: lo    inet 127.0.0.1/8 scope host lo\n"
           "2: wlan0    inet 192.168.1.20/24 brd 192.168.1.255 scope global wlan0\n"
           "5: enp0s20f0u2    inet 172.25.148.54/24 brd 172.25.148.255 scope global enp0s20f0u2\n")
    assert usb_candidates(out) == [("172.25.148.51", 8080)]
    assert usb_candidates("2: wlan0    inet 10.0.0.4/24 scope global\n") == []
    assert usb_candidates("") == []


def test_lists_media_with_string_numbers_and_skips_proxies():
    with FakeCamera(PAYLOAD) as cam:
        s = source(cam)
        files = s.list_files()
        names = sorted(f.name for f in files)
        assert names == sorted(PAYLOAD)                       # the .LRV is not offered
        f = next(f for f in files if f.name == "GX010001.MP4")
        assert f.size == 3_000_000 and f.kind == "video" and f.mtime == 1700000100.0 and f.path == "100GOPRO/GX010001.MP4"
        assert next(f for f in files if f.kind == "photo").name == "GOPR0002.JPG"
        assert s.is_present() and s.label == "GoPro camera (HERO13 Black)" or s.info()


def test_download_is_byte_exact_and_never_deletable():
    with FakeCamera(PAYLOAD) as cam:
        s = source(cam)
        f = next(f for f in s.list_files() if f.name == "GX010001.MP4")
        with s.open(f) as fh:
            got = b""
            while chunk := fh.read(1 << 20):
                got += chunk
        assert got == PAYLOAD["GX010001.MP4"]
        assert not s.caps & Cap.DELETE
        with pytest.raises(PermissionError):
            s.delete(f)
        assert not any("delete" in r for r in cam.requests)


def test_download_resumes_after_the_camera_drops_the_connection():
    with FakeCamera(PAYLOAD, drop_after=1_000_000) as cam:
        s = source(cam)
        f = next(f for f in s.list_files() if f.name == "GX010001.MP4")
        with s.open(f) as fh:
            got = b"".join(iter(lambda: fh.read(256 * 1024), b""))
        assert got == PAYLOAD["GX010001.MP4"]
        assert cam.drops_left == 0                            # it really did drop once


def test_resume_works_even_if_the_camera_ignores_range():
    with FakeCamera(PAYLOAD, drop_after=700_000, support_range=False) as cam:
        s = source(cam)
        f = next(f for f in s.list_files() if f.name == "GX010001.MP4")
        with s.open(f) as fh:
            got = b"".join(iter(lambda: fh.read(128 * 1024), b""))
        assert got == PAYLOAD["GX010001.MP4"]


def test_file_names_with_spaces_download():
    with FakeCamera(PAYLOAD) as cam:
        s = source(cam)
        f = next(f for f in s.list_files() if f.name == "GX010009 copy.MP4")
        with s.open(f) as fh:
            assert fh.read(10_000) == PAYLOAD["GX010009 copy.MP4"]


def test_a_dead_camera_gives_a_clear_error_not_a_hang():
    s = GoProNetSource("127.0.0.1", 9)                        # nothing listens here
    assert s.is_present() is False
    with pytest.raises(OSError):
        s.list_files()


def test_thumbnail_comes_from_the_camera_only_if_it_is_a_jpeg():
    jpg = b"\xff\xd8\xff\xe0" + os.urandom(100)
    with FakeCamera(PAYLOAD, thumb=jpg) as cam:
        s = source(cam)
        f = s.list_files()[0]
        assert s.thumbnail(f) == jpg
    with FakeCamera(PAYLOAD) as cam:
        assert source(cam).thumbnail(source(cam).list_files()[0]) is None


def test_import_from_a_camera_is_verified_and_catalogued(tmp_path):
    cfg = Config(library_root=str(tmp_path / "lib"), jobs=3)
    cat = Catalog(tmp_path / "cat.db")
    with FakeCamera(PAYLOAD, drop_after=500_000) as cam:
        s = source(cam)
        plan = build_plan(s, cat, cfg)
        assert len(plan.items) == 4
        rep = Offloader(s, cat, cfg).run(plan)
        assert rep.success and len(rep.ok) == 4 and all(r.verified for r in rep.ok)
        for r in rep.ok:
            assert r.item.dst.read_bytes() == PAYLOAD[r.item.file.name]
        # a second pass finds nothing left to copy
        assert build_plan(s, cat, cfg).items == []
        # and the app offers nothing to delete from a camera
        assert delete_candidates_from_catalog(s, cat) == []


def test_selected_recordings_only(tmp_path):
    cfg = Config(library_root=str(tmp_path / "lib"))
    cat = Catalog(tmp_path / "cat.db")
    with FakeCamera(PAYLOAD) as cam:
        s = source(cam)
        plan = build_plan(s, cat, cfg, only_recordings={"GX0001"})
        assert sorted(i.file.name for i in plan.items) == ["GX010001.MP4", "GX020001.MP4"]      # both chapters, nothing else


def test_provider_finds_a_camera_at_a_configured_address(tmp_path, monkeypatch):
    with FakeCamera(PAYLOAD) as cam:
        Config(camera_hosts=[f"127.0.0.1:{cam.port}"]).save()
        monkeypatch.setattr(gopro_net, "usb_candidates", lambda *a, **k: [])
        gopro_net._last_ok.clear()
        found = [s for s in detect_sources() if s.kind == "camera"]
        assert [s.id for s in found] == [f"camera:127.0.0.1:{cam.port}"]
        assert found[0].label == "GoPro camera (HERO13 Black)"


def test_a_busy_camera_is_not_reported_as_unplugged(tmp_path, monkeypatch):
    with FakeCamera(PAYLOAD) as cam:
        Config(camera_hosts=[f"127.0.0.1:{cam.port}"]).save()
        monkeypatch.setattr(gopro_net, "usb_candidates", lambda *a, **k: [])
        gopro_net._last_ok.clear()
        assert len(gopro_net.detect_net_cameras()) == 1
    # camera stops answering (busy sending a big file): still reported for a grace period
    assert len(gopro_net.detect_net_cameras()) == 1
    gopro_net._last_ok.clear()
    assert gopro_net.detect_net_cameras() == []


def test_diagnose_cameras_explains_the_empty_case(monkeypatch):
    monkeypatch.setattr(gopro_net, "usb_candidates", lambda *a, **k: [])
    text = " ".join(gopro_net.diagnose_cameras())
    assert "USB-C cable" in text and "awake" in text


def test_usb_candidates_from_proc_route(tmp_path):
    from goffload.sources import gopro_net as g
    f = tmp_path / "route"
    # 172.21.123.0/24 -> little-endian hex 007B15AC ; 192.168.2.0/24 -> 000200C0 ; default route ignored
    f.write_text("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                 "eth0\t00000000\t010200C0\t0003\t0\t0\t0\t00000000\n"
                 "usb0\t007B15AC\t00000000\t0001\t0\t0\t0\t00FFFFFF\n"
                 "eth0\t000200C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\n")
    text = g._proc_route_text(str(f))
    assert g.usb_candidates(text) == [("172.21.123.51", g.DEFAULT_PORT)]
    assert g._proc_route_text(str(tmp_path / "nope")) is None
