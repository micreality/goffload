# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Make a fake GoPro card full of original test footage, using only ffmpeg's built-in generators.

Nothing is downloaded and nothing is copyrighted: every picture is computed. Used for screenshots and demos.

    python3 tools/make_test_media.py /tmp/fake-card
"""
import os
import subprocess
import sys
import time
from pathlib import Path

DAY = 86400
# name, filter, seconds, days ago, hour of day
VIDEOS = [
    ("GX010001.MP4", "mandelbrot=s=960x540:rate=30:maxiter=400", 8, 3, 9),
    ("GX020001.MP4", "mandelbrot=s=960x540:rate=30:maxiter=700:start_scale=0.01", 5, 3, 9),
    ("GX010002.MP4", "gradients=s=960x540:rate=30:speed=0.03:nb_colors=5", 7, 3, 14),
    ("GX010003.MP4", "life=s=960x540:rate=30:mold=12:ratio=0.08:life_color=#47e0c0:death_color=#203a5c,scale=960:540:flags=neighbor", 6, 2, 11),
    ("GX010004.MP4", "testsrc2=s=960x540:rate=30", 5, 1, 16),
    ("GX010005.MP4", "cellauto=s=960x540:rate=30:rule=110:full=1:random_fill_ratio=0.15,scale=960:540:flags=neighbor", 6, 1, 17),
]
PHOTOS = [
    ("GOPR0006.JPG", "mandelbrot=s=1920x1080:rate=1:maxiter=900:start_scale=0.02", 3, 10),
    ("GOPR0007.JPG", "gradients=s=1920x1080:rate=1:nb_colors=6:seed=7", 2, 12),
    ("GOPR0008.JPG", "sierpinski=s=1920x1080:rate=1:seed=3:type=carpet", 1, 15),
]


def _stamp(path: Path, days_ago: int, hour: int) -> None:
    t = time.time() - days_ago * DAY
    lt = time.localtime(t)
    ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 12, 0, 0, 0, -1))
    os.utime(path, (ts, ts))


def _ff(*args) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def build(card: Path) -> Path:
    d = card / "DCIM" / "100GOPRO"
    d.mkdir(parents=True, exist_ok=True)
    for i, (name, flt, secs, ago, hour) in enumerate(VIDEOS):
        out = d / name
        _ff("-f", "lavfi", "-i", flt, "-f", "lavfi", "-i", f"sine=frequency={220 + 55 * i}:sample_rate=48000",
            "-t", str(secs), "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
            "-c:a", "aac", "-b:a", "96k", "-shortest", str(out))
        _stamp(out, ago, hour)
    for name, flt, ago, hour in PHOTOS:
        out = d / name
        _ff("-f", "lavfi", "-i", flt, "-frames:v", "1", "-q:v", "3", str(out))
        _stamp(out, ago, hour)
    return d


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "fake-card")
    print(build(target))
