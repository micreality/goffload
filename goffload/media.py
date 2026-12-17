# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Media facts and thumbnails: ffprobe metadata, cached thumbnails (the camera's
own .THM when present, an FFmpeg frame otherwise) and the camera's HiLight tags."""
from __future__ import annotations

import hashlib
import json
import shutil
import struct
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .catalog import Catalog
from .config import cache_dir

THUMB_W = 320


def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


# ---------------------------------------------------------------- probing
def _fps(rate: str) -> float | None:
    try:
        n, _, d = rate.partition("/")
        return round(float(n) / float(d or 1), 3) if float(d or 1) else None
    except (ValueError, ZeroDivisionError):
        return None


def probe(path: Path | str) -> dict:
    """duration (s), width, height, fps, codec, captured_at (epoch) - whatever is available."""
    if not shutil.which("ffprobe"):
        return {}
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=30).stdout
        data = json.loads(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    info: dict = {}
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if video:
        info.update(width=video.get("width"), height=video.get("height"), codec=video.get("codec_name"))
        fps = _fps(video.get("avg_frame_rate", "") or video.get("r_frame_rate", ""))
        if fps:
            info["fps"] = fps
    fmt = data.get("format", {})
    try:
        info["duration"] = float(fmt.get("duration") or (video or {}).get("duration"))
    except (TypeError, ValueError):
        pass
    ct = (fmt.get("tags") or {}).get("creation_time")
    if ct:
        try:
            # GoPro writes the camera's local clock with a trailing Z; treat the wall
            # time as local, which matches the file's mtime-based day folders.
            info["captured_at"] = datetime.strptime(ct[:19], "%Y-%m-%dT%H:%M:%S").timestamp()
        except ValueError:
            pass
    return {k: v for k, v in info.items() if v is not None}


# ---------------------------------------------------------------- thumbnails
def thumb_path(clip_id: str) -> Path:
    return cache_dir() / "thumbs" / clip_id[:2] / f"{clip_id}.jpg"


def make_thumbnail(src: Path | str, out: Path, at: float | None = None, width: int = THUMB_W) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp.jpg")
    seek = ["-ss", f"{at:.2f}"] if at else []
    cmd = ["ffmpeg", "-v", "error", "-y", *seek, "-i", str(src), "-frames:v", "1",
           "-vf", f"scale={width}:-2", "-q:v", "4", str(tmp)]
    try:
        subprocess.run(cmd, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        tmp.unlink(missing_ok=True)
        return False
    if tmp.exists() and tmp.stat().st_size > 0:
        tmp.replace(out)
        return True
    tmp.unlink(missing_ok=True)
    return False


def embedded_jpegs(data: bytes, min_size: int = 20_000) -> list[bytes]:
    """JPEG images stored inside a RAW file (GoPro .GPR is a DNG, which carries a full-size preview).
    Returned largest first. Pure byte scanning, so it works for any container. A JPEG that holds its
    own thumbnail in EXIF is read to its real end (start and end markers must balance)."""
    out, pos = [], 0
    soi, eoi = b"\xff\xd8\xff", b"\xff\xd9"
    while True:
        a = data.find(soi, pos)
        if a < 0:
            break
        b = data.find(eoi, a + 2)
        while b >= 0 and data.count(soi, a, b) != data.count(eoi, a, b + 2):
            b = data.find(eoi, b + 2)
        if b < 0:
            pos = a + 3
            continue
        if b + 2 - a >= min_size:
            out.append(data[a:b + 2])
        pos = b + 2
    return sorted(out, key=len, reverse=True)


RAW_EXT = {".gpr", ".dng"}


def load_photo_pixbuf(src: Path, maxdim: int):
    """A GdkPixbuf of the photo scaled to fit maxdim, upright (EXIF honoured). RAW files use their
    embedded preview. Returns None if it cannot be read or GdkPixbuf is unavailable."""
    try:
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf, GLib
    except (ImportError, ValueError):
        return None
    try:
        if src.suffix.lower() in RAW_EXT:
            with open(src, "rb") as fh:
                blob = fh.read(64_000_000)
            pb = None
            for jpg in embedded_jpegs(blob)[:3]:
                ld = GdkPixbuf.PixbufLoader()
                try:
                    ld.write(jpg)
                    ld.close()
                    pb = ld.get_pixbuf()
                except GLib.Error:
                    pb = None
                if pb:
                    break
            if not pb:
                return None
            w, h = pb.get_width(), pb.get_height()
            k = min(1.0, maxdim / max(w, h))
            if k < 1:
                pb = pb.scale_simple(max(1, int(w * k)), max(1, int(h * k)), GdkPixbuf.InterpType.BILINEAR)
        else:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(src), maxdim, maxdim, True)
        return (pb.apply_embedded_orientation() or pb) if pb else None
    except (GLib.Error, OSError, ValueError, MemoryError):
        return None


def photo_thumbnail(src: Path, out: Path, width: int = THUMB_W) -> bool:
    """Thumbnail for a still photo (EXIF rotation honoured, RAW via its embedded preview).
    Falls back to FFmpeg for ordinary image files when GdkPixbuf is unavailable."""
    out.parent.mkdir(parents=True, exist_ok=True)
    pb = load_photo_pixbuf(src, width)
    if pb is not None:
        tmp = out.with_name(out.name + ".tmp.jpg")
        try:
            pb.savev(str(tmp), "jpeg", ["quality"], ["85"])
            tmp.replace(out)
            return True
        except Exception:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
    if src.suffix.lower() in RAW_EXT:
        return False
    return make_thumbnail(src, out, None)


def photo_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of a still photo without decoding it."""
    try:
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        info = GdkPixbuf.Pixbuf.get_file_info(str(path))
        if info and info[0]:
            return info[1], info[2]
    except (ImportError, ValueError, Exception):  # noqa: BLE001
        pass
    r = probe(path)
    if r.get("width") and r.get("height"):
        return r["width"], r["height"]
    return None


def ensure_thumbnail(catalog: Catalog, clip: dict) -> Path | None:
    """Return a cached thumbnail path, creating it if needed."""
    out = thumb_path(clip["id"])
    if out.exists():
        return out
    src = catalog.local_path(clip["id"])
    if not src or clip["kind"] == "audio":
        return None
    thm = src.with_suffix(".THM")
    if clip["kind"] == "video":
        if not thm.exists():
            thm = src.with_suffix(".thm")
        if thm.exists() and thm.stat().st_size > 0:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(thm, out)
            return out
    at = None
    if clip["kind"] == "video" and clip.get("duration"):
        at = min(1.0, clip["duration"] / 2)
    return out if make_thumbnail(src, out, at) else None


def fill_media_info(catalog: Catalog, clip: dict) -> dict:
    """Probe a clip once and store the result. Returns the updated fields."""
    if clip.get("duration") is not None or clip["kind"] not in ("video", "audio"):
        return {}
    src = catalog.local_path(clip["id"])
    if not src:
        return {}
    info = probe(src)
    if info:
        catalog.set_media_info(clip["id"], **info)
    return info


# ---------------------------------------------------------------- camera HiLight tags
def _boxes(buf: bytes, start: int, end: int):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[pos:pos + 8])
        hdr = 8
        if size == 1 and pos + 16 <= end:
            size = struct.unpack(">Q", buf[pos + 8:pos + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def read_hilights(path: Path) -> list[float]:
    """HiLight tags (seconds) the camera stored in the MP4's moov/udta/HMMT box.

    Layout assumed: uint32 count followed by `count` uint32 millisecond offsets,
    big-endian. This follows community documentation of GoPro files; it is
    covered by a synthetic-file test but should be confirmed on real HERO13
    footage. Any parse problem returns an empty list rather than guessing."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            f.seek(0, 2)
            size = f.tell()
            if len(head) < 8:
                return []
            # find the moov box without loading mdat
            pos, moov = 0, None
            while pos + 8 <= size:
                f.seek(pos)
                h = f.read(16)
                bsize, typ = struct.unpack(">I4s", h[:8])
                hdr = 8
                if bsize == 1:
                    bsize = struct.unpack(">Q", h[8:16])[0]
                    hdr = 16
                elif bsize == 0:
                    bsize = size - pos
                if bsize < hdr:
                    return []
                if typ == b"moov":
                    moov = (pos + hdr, pos + bsize)
                    break
                pos += bsize
            if not moov or moov[1] - moov[0] > 64 * 1024 * 1024:
                return []
            f.seek(moov[0])
            buf = f.read(moov[1] - moov[0])
    except OSError:
        return []
    for typ, s, e in _boxes(buf, 0, len(buf)):
        if typ != b"udta":
            continue
        for t2, s2, e2 in _boxes(buf, s, e):
            if t2 == b"HMMT" and e2 - s2 >= 4:
                (count,) = struct.unpack(">I", buf[s2:s2 + 4])
                avail = (e2 - s2 - 4) // 4
                n = min(count, avail)
                ms = struct.unpack(f">{n}I", buf[s2 + 4:s2 + 4 + 4 * n])
                return sorted(m / 1000.0 for m in ms)
    return []


def import_hilights(catalog: Catalog, clip: dict) -> int:
    """Turn camera HiLight tags into bookmarks (once; skips ones already present)."""
    src = catalog.local_path(clip["id"])
    if not src or clip["kind"] != "video":
        return 0
    have = {round(b["t_start"], 2) for b in catalog.bookmarks(clip["id"]) if b["origin"] == "camera"}
    n = 0
    for t in read_hilights(src):
        if round(t, 2) in have:
            continue
        catalog.add_bookmark(clip["id"], t, label="HiLight", color="yellow", origin="camera")
        n += 1
    return n


# ---------------------------------------------------------------- range export
def export_range(src: Path, start: float, end: float, out: Path) -> tuple[bool, str]:
    """Cut [start, end] seconds into a new file without re-encoding.

    Stream copy can only start on a keyframe, so the cut may begin slightly
    before `start`. That is the price of a lossless, instant export."""
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg is not installed"
    if end <= start:
        return False, "end must be after start"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part" + out.suffix)
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as e:
        tmp.unlink(missing_ok=True)
        return False, str(e)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False, (r.stderr or "ffmpeg failed").strip()[-300:]
    tmp.replace(out)
    return True, str(out)


# ---------------------------------------------------------------- previews straight from a card
def card_thumb_path(key: str) -> Path:
    h = hashlib.sha1(key.encode()).hexdigest()
    return cache_dir() / "card-thumbs" / h[:2] / f"{h}.jpg"


def ensure_card_thumbnail(source, files: list) -> Path | None:
    """Thumbnail for one recording while it is still only on the card.

    Uses the camera's own .THM when it has one (tiny, instant), otherwise grabs one
    frame with FFmpeg. Nothing is copied into the library."""
    medias = sorted((f for f in files if f.kind in ("video", "photo")), key=lambda f: f.name)
    if not medias:
        return None
    main = medias[0]
    out = card_thumb_path(main.key)
    if out.exists():
        return out
    jpg = source.thumbnail(main)                 # a camera supplies its own thumbnail over the network
    if jpg:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(jpg)
        return out
    if main.kind == "video":
        thm = next((f for f in files if f.kind == "thumb" and f.stem == main.stem), None)
        if thm and thm.size > 0:
            try:
                with source.open(thm) as fi:
                    data = fi.read(2_000_000)
                if data[:2] == b"\xff\xd8":
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(data)
                    return out
            except OSError:
                pass
    p = source.local_path(main)
    if p is not None:
        if main.kind == "photo":
            return out if p.exists() and photo_thumbnail(p, out) else None
        return out if p.exists() and make_thumbnail(p, out, 1.0) else None
    url = source.url(main)
    if url and main.kind == "video" and make_thumbnail(url, out, 1.0):
        return out
    return None
