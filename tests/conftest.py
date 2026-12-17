# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from goffload.catalog import Catalog  # noqa: E402
from goffload.config import Config  # noqa: E402


def make_card(root: Path, files: dict[str, int], mtime: float | None = None) -> Path:
    """files: {'GX010001.MP4': size_bytes}. Content is deterministic per name."""
    d = root / "DCIM" / "100GOPRO"
    d.mkdir(parents=True, exist_ok=True)
    t = mtime or time.time() - 3600
    for name, size in files.items():
        seed = name.encode()
        data = (seed * (size // len(seed) + 1))[:size]
        p = d / name
        p.write_bytes(data)
        os.utime(p, (t, t))
    return root


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Never let a test touch the real config, data or cache directories."""
    monkeypatch.setenv("GOFFLOAD_CONFIG_DIR", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("GOFFLOAD_DATA_DIR", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("GOFFLOAD_CACHE_DIR", str(tmp_path / "xdg-cache"))


@pytest.fixture
def card(tmp_path):
    return make_card(tmp_path / "card", {
        "GX010001.MP4": 3_000_000, "GX020001.MP4": 1_000_000,   # two chapters of one recording
        "GX010001.LRV": 5_000, "GX010001.THM": 2_000,
        "GX010002.MP4": 2_000_000, "GOPR0003.JPG": 500_000,
    })


@pytest.fixture
def cfg(tmp_path):
    return Config(library_root=str(tmp_path / "lib"), verify=True, jobs=3)


@pytest.fixture
def catalog(tmp_path):
    c = Catalog(tmp_path / "catalog.db")
    yield c
    c.close()
