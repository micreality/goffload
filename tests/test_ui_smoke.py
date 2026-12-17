# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Runs tests/gtk_smoke.py (the real GTK4 app, headless). Skipped where GTK4/Xvfb are missing."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SYS_PY = next((p for p in ("/usr/bin/python3.12", "/usr/bin/python3") if Path(p).exists()), None)


def _has_gtk():
    if not SYS_PY:
        return False
    r = subprocess.run([SYS_PY, "-c", "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1');"
                        "from gi.repository import Adw; assert Adw.get_minor_version() >= 5"], capture_output=True)
    return r.returncode == 0


@pytest.mark.skipif(not (shutil.which("xvfb-run") and shutil.which("dbus-run-session") and shutil.which("ffmpeg")),
                    reason="needs xvfb-run, dbus-run-session and ffmpeg")
@pytest.mark.skipif(not _has_gtk(), reason="needs PyGObject with GTK4 and libadwaita >= 1.5")
def test_gtk_app_end_to_end(tmp_path):
    r = subprocess.run(
        ["dbus-run-session", "--", "xvfb-run", "-a", "-s", "-screen 0 1280x800x24",
         "env", "GSK_RENDERER=cairo", "GDK_BACKEND=x11", "NO_AT_BRIDGE=1", f"PYTHONPATH={ROOT}",
         SYS_PY, str(ROOT / "tests/gtk_smoke.py"), str(tmp_path / "shots")],
        capture_output=True, text=True, timeout=240)
    fails = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
    assert r.returncode == 0 and not fails, "\n".join(fails) + "\n" + r.stderr[-1500:]
    assert "ALL PASSED" in r.stdout
