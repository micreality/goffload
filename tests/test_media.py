# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import struct
import subprocess
from pathlib import Path

import pytest

from goffload import media, theme
from goffload.engine import Offloader, build_plan
from goffload.sources.mounted import MountedCardSource
from conftest import make_card

needs_ffmpeg = pytest.mark.skipif(not media.have_ffmpeg(), reason="ffmpeg not installed")


def make_video(path: Path, secs=2, fps=30, size="320x240", creation="2026-12-12T10:30:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={fps}",
                    "-t", str(secs), "-pix_fmt", "yuv420p", "-metadata", f"creation_time={creation}",
                    str(path)], check=True)
    return path


def box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


@needs_ffmpeg
def test_probe_reads_real_metadata(tmp_path):
    v = make_video(tmp_path / "a.mp4", secs=2, fps=30)
    info = media.probe(v)
    assert (info["width"], info["height"]) == (320, 240)
    assert info["fps"] == 30.0 and info["codec"] == "h264" and 1.9 < info["duration"] < 2.2
    assert "captured_at" in info


def test_probe_on_garbage_is_empty(tmp_path):
    p = tmp_path / "x.mp4"; p.write_bytes(b"not a video")
    assert media.probe(p) == {}


@needs_ffmpeg
def test_thumbnail_from_ffmpeg_and_from_thm(tmp_path, cfg, catalog):
    card = make_card(tmp_path / "card", {"GX010002.THM": 0})
    make_video(card / "DCIM/100GOPRO/GX010001.MP4", secs=2)
    make_video(card / "DCIM/100GOPRO/GX010005.MP4", secs=3)   # different bytes -> its own clip
    (card / "DCIM/100GOPRO/GX010002.THM").unlink()
    # a camera-made thumbnail for GX010005 that is easy to recognise
    (card / "DCIM/100GOPRO/GX010005.THM").write_bytes(b"\xff\xd8camera-thm\xff\xd9")
    src = MountedCardSource(card)
    Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    by_name = {c["name"]: c for c in catalog.clips()}
    t1 = media.ensure_thumbnail(catalog, by_name["GX010001.MP4"])
    assert t1.exists() and t1.read_bytes()[:2] == b"\xff\xd8" and t1.stat().st_size > 500   # ffmpeg frame
    t5 = media.ensure_thumbnail(catalog, by_name["GX010005.MP4"])
    assert t5.read_bytes() == b"\xff\xd8camera-thm\xff\xd9"                                # reused THM
    assert media.ensure_thumbnail(catalog, by_name["GX010001.MP4"]) == t1                  # cached


@needs_ffmpeg
def test_fill_media_info_once(tmp_path, cfg, catalog):
    card = tmp_path / "card"
    make_video(card / "DCIM/100GOPRO/GX010001.MP4", secs=1)
    src = MountedCardSource(card)
    Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    clip = catalog.clips()[0]
    assert media.fill_media_info(catalog, clip)["width"] == 320
    clip = catalog.clips()[0]
    assert clip["duration"] and clip["fps"] == 30.0
    assert media.fill_media_info(catalog, clip) == {}      # already known -> no second probe


# ---------------------------------------------------------------- HiLight parsing
def fake_mp4(tmp_path, tags_ms, count_override=None):
    payload = struct.pack(">I", len(tags_ms) if count_override is None else count_override)
    payload += b"".join(struct.pack(">I", t) for t in tags_ms)
    moov = box(b"moov", box(b"mvhd", b"\0" * 20) + box(b"udta", box(b"FIRM", b"HD13") + box(b"HMMT", payload)))
    p = tmp_path / "v.mp4"
    p.write_bytes(box(b"ftyp", b"isom\0\0\0\0isom") + box(b"mdat", b"\0" * 1000) + moov)
    return p


def test_read_hilights(tmp_path):
    assert media.read_hilights(fake_mp4(tmp_path, [12500, 3000, 47000])) == [3.0, 12.5, 47.0]


def test_read_hilights_none_and_corrupt(tmp_path):
    assert media.read_hilights(fake_mp4(tmp_path, [])) == []
    assert media.read_hilights(fake_mp4(tmp_path, [1000], count_override=999)) == [1.0]  # truncated, no crash
    p = tmp_path / "junk.mp4"; p.write_bytes(b"\x00\x00\x00\x08moovjunkjunk")
    assert media.read_hilights(p) == []
    assert media.read_hilights(tmp_path / "missing.mp4") == []


def test_import_hilights_creates_camera_bookmarks_once(tmp_path, cfg, catalog):
    card = make_card(tmp_path / "card", {})
    fake = fake_mp4(tmp_path, [5000, 9000])
    (card / "DCIM/100GOPRO").mkdir(parents=True, exist_ok=True)
    (card / "DCIM/100GOPRO/GX010001.MP4").write_bytes(fake.read_bytes())
    src = MountedCardSource(card)
    Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    clip = catalog.clips()[0]
    assert media.import_hilights(catalog, clip) == 2
    assert media.import_hilights(catalog, clip) == 0
    bms = catalog.bookmarks(clip["id"])
    assert [(b["t_start"], b["origin"], b["label"]) for b in bms] == [(5.0, "camera", "HiLight"), (9.0, "camera", "HiLight")]


# ---------------------------------------------------------------- theme
def test_theme_normalize():
    assert theme.normalize("@define-color a ##aabbcc;") == "@define-color a #aabbcc;"
    assert theme.normalize("@define-color a #aabbcc;") == "@define-color a #aabbcc;"
    assert theme.normalize("@define-color a #{{ primary.hex }};") is None      # template never rendered


def test_theme_template_matches_normalize_pipeline(tmp_path):
    tpl = (Path(__file__).resolve().parent.parent / "data/goffload.css").read_text()
    rendered = tpl
    import re
    rendered = re.sub(r"\{\{\s*\w+\.hex\s*\}\}", "1a2b3c", rendered)
    out = theme.normalize(rendered)
    lines = [l for l in out.splitlines() if l.startswith("@define-color")]
    assert len(lines) >= 15 and all("##" not in l for l in lines)
    assert "@define-color accent_bg_color #1a2b3c;" in lines
    # the same template rendered by a Caelestia whose hex already includes '#'
    out2 = theme.normalize(re.sub(r"\{\{\s*\w+\.hex\s*\}\}", "#1a2b3c", tpl))
    assert "@define-color accent_bg_color #1a2b3c;" in out2.splitlines()


def test_theme_find_css_env_override(tmp_path, monkeypatch):
    p = tmp_path / "t.css"; p.write_text("@define-color accent_bg_color #123456;")
    monkeypatch.setenv("GOFFLOAD_THEME_CSS", str(p))
    css, path = theme.load_css()
    assert path == p and "#123456" in css


# ---------------------------------------------------------------- range export
@needs_ffmpeg
def test_export_range_stream_copy(tmp_path):
    v = make_video(tmp_path / "a.mp4", secs=6)
    ok, msg = media.export_range(v, 1.0, 3.0, tmp_path / "cut" / "clip.mp4")
    assert ok, msg
    d = media.probe(tmp_path / "cut" / "clip.mp4")["duration"]
    assert 1.5 < d < 3.5 and not list((tmp_path / "cut").glob("*.part*"))


def test_export_range_rejects_bad_ranges(tmp_path):
    assert media.export_range(tmp_path / "x.mp4", 5, 2, tmp_path / "o.mp4")[0] is False


@needs_ffmpeg
def test_export_range_failure_leaves_nothing(tmp_path):
    bad = tmp_path / "junk.mp4"; bad.write_bytes(b"nope")
    ok, msg = media.export_range(bad, 0, 1, tmp_path / "o" / "x.mp4")
    assert not ok and not list((tmp_path / "o").glob("*"))


# ---------------------------------------------------------------- card previews
def _card_files(src, names):
    return [f for f in src.list_files(include_proxies=True) if f.name in names]


@needs_ffmpeg
def test_card_thumbnail_prefers_camera_thm_then_ffmpeg_and_copies_nothing(tmp_path, cfg):
    card = tmp_path / "card"
    make_video(card / "DCIM/100GOPRO/GX010001.MP4", secs=2)
    make_video(card / "DCIM/100GOPRO/GX010002.MP4", secs=3)
    (card / "DCIM/100GOPRO/GX010002.THM").write_bytes(b"\xff\xd8camera-thm\xff\xd9")
    src = MountedCardSource(card)
    t1 = media.ensure_card_thumbnail(src, _card_files(src, {"GX010001.MP4"}))
    assert t1.stat().st_size > 500 and t1.read_bytes()[:2] == b"\xff\xd8"
    t2 = media.ensure_card_thumbnail(src, _card_files(src, {"GX010002.MP4", "GX010002.THM"}))
    assert t2.read_bytes() == b"\xff\xd8camera-thm\xff\xd9"
    assert media.ensure_card_thumbnail(src, _card_files(src, {"GX010001.MP4"})) == t1       # cached
    assert not cfg.library.exists()                                                      # nothing imported
    assert media.ensure_card_thumbnail(src, []) is None


def test_card_thumbnail_ignores_a_corrupt_thm(tmp_path):
    card = make_card(tmp_path / "card", {"GX010001.MP4": 2000, "GX010001.THM": 500})    # random-ish, not a JPEG
    src = MountedCardSource(card)
    # not a real video either, so ffmpeg fails too: the answer is simply "no thumbnail", never an exception
    assert media.ensure_card_thumbnail(src, _card_files(src, {"GX010001.MP4", "GX010001.THM"})) is None


def test_embedded_jpegs_finds_raw_preview(tmp_path):
    import subprocess
    from goffload import media
    big, small = tmp_path / "big.jpg", tmp_path / "small.jpg"
    for f, size in ((big, "1600x1200"), (small, "64x48")):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}",
                        "-vf", "noise=alls=40:allf=t", "-frames:v", "1", "-q:v", "2", str(f)], check=True)
    blob = b"II*\x00" + b"\x00" * 500 + small.read_bytes() + b"\x01" * 900 + big.read_bytes() + b"\x02" * 700
    found = media.embedded_jpegs(blob)
    assert found and found[0] == big.read_bytes()
    assert media.embedded_jpegs(b"no images here" * 5000) == []


def test_photo_thumbnail_makes_small_jpeg_and_gives_up_on_unreadable_raw(tmp_path):
    import subprocess
    from goffload import media
    src = tmp_path / "GOPR0001.JPG"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=4000x3000",
                    "-frames:v", "1", str(src)], check=True)
    out = tmp_path / "t.jpg"
    assert media.photo_thumbnail(src, out) and 0 < out.stat().st_size < 100_000
    bad = tmp_path / "GOPR0002.GPR"
    bad.write_bytes(b"not a real raw" * 100)
    assert media.photo_thumbnail(bad, tmp_path / "t2.jpg") is False
