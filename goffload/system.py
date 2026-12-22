# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Everything the app does to the system on your behalf, so you never have to
open a terminal: install missing packages, switch the background service,
sign in to Google Drive, install the Caelestia colour template.

Every function returns (ok, message) and never raises, so the UI can show the
message as-is. Privileged work goes through pkexec (a graphical password prompt);
if that is unavailable the message contains the exact command to run instead."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

UNIT = "goffload-watch.service"

# (package, what it is for)
REQUIRED = [
    ("python-gobject", "the app window"),
    ("gtk4", "the app window"),
    ("libadwaita", "the app window"),
    ("ffmpeg", "thumbnails, clip info and exporting"),
    ("libnotify", "desktop notifications"),
    ("udisks2", "mounting and ejecting cards"),
    ("gst-libav", "playing HEVC/H.264 video"),
    ("gst-plugins-good", "playing video"),
    ("gst-plugins-bad", "playing video and hardware decoding"),
]
RECOMMENDED = [
    ("rsync", "fast backups to a NAS or external drive"),
    ("rclone", "backups to Google Drive"),
]


def _run(cmd: list[str], timeout: float = 60, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


# ---------------------------------------------------------------- packages
def pacman_available() -> bool:
    return shutil.which("pacman") is not None


def is_installed(pkg: str) -> bool:
    try:
        return _run(["pacman", "-Qq", pkg], timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True   # cannot tell -> do not nag


def missing_packages(include_recommended: bool = True) -> list[tuple[str, str]]:
    """Packages that are not installed. Empty on systems without pacman (nothing we can do for them)."""
    if not pacman_available():
        return []
    wanted = REQUIRED + (RECOMMENDED if include_recommended else [])
    return [(p, why) for p, why in wanted if not is_installed(p)]


def manual_install_command(pkgs: list[str]) -> str:
    return "sudo pacman -S --needed " + " ".join(pkgs)


def install_packages(pkgs: list[str]) -> tuple[bool, str]:
    if not pkgs:
        return True, "Nothing to install."
    manual = manual_install_command(pkgs)
    if not pacman_available():
        return False, f"This is not an Arch system. Install these with your package manager: {' '.join(pkgs)}"
    if not shutil.which("pkexec"):
        return False, f"Could not ask for permission automatically. Run this once in a terminal:\n{manual}"
    try:
        r = _run(["pkexec", "pacman", "-S", "--needed", "--noconfirm", *pkgs], timeout=3600)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Installing failed ({e}). Run this in a terminal:\n{manual}"
    if r.returncode == 0:
        return True, f"Installed {', '.join(pkgs)}."
    if r.returncode in (126, 127):   # prompt dismissed / no authentication agent running
        return False, ("The password prompt was cancelled or no authentication agent is running. "
                       f"You can instead run this once in a terminal:\n{manual}")
    tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["unknown error"]
    return False, (f"pacman failed: {tail[0]}\nIf your system is out of date, update it first "
                   f"(sudo pacman -Syu), then try again.")


# ---------------------------------------------------------------- "ask for my password" before risky actions
def authorize(timeout: float = 300) -> tuple[str, str]:
    """Show the system password prompt (polkit) and report what happened. Nothing privileged is run: the prompt is
    only used as a lock. Returns (status, message) where status is "ok", "denied", "no_agent" or "missing"."""
    if not shutil.which("pkexec"):
        return "missing", "This computer has no password prompt (pkexec) installed."
    try:
        r = _run(["pkexec", "/usr/bin/true"], timeout=timeout)
    except subprocess.TimeoutExpired:
        return "denied", "The password prompt timed out."
    except (OSError, subprocess.SubprocessError) as e:
        return "missing", f"Could not show the password prompt ({e})."
    if r.returncode == 0:
        return "ok", ""
    text = (r.stderr or "") + (r.stdout or "")
    if r.returncode == 127 or "No authentication agent" in text:
        return "no_agent", ("Your desktop has no password prompt running (a polkit agent), so nothing was deleted.")
    return "denied", "The password was cancelled or wrong, so nothing was deleted."


# ---------------------------------------------------------------- background service
def _systemctl(*args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    return _run(["systemctl", "--user", *args], timeout=timeout)


def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / UNIT


def ensure_unit_file() -> Path:
    """Write the service file if the installer did not (e.g. the app was started from a source folder)."""
    p = unit_path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            "[Unit]\nDescription=GoPro Offload - notice GoPro cards when they are inserted\n\n"
            f"[Service]\nType=simple\nExecStart={sys.executable} -m goffload watch\n"
            "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n")
    return p


def service_enabled() -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        return _systemctl("is-enabled", UNIT, timeout=10).stdout.strip() == "enabled"
    except (OSError, subprocess.SubprocessError):
        return False


def set_service(enabled: bool) -> tuple[bool, str]:
    if not shutil.which("systemctl"):
        return False, "systemd is not available on this system."
    try:
        if enabled:
            ensure_unit_file()
            _systemctl("daemon-reload")
            r = _systemctl("enable", "--now", UNIT)
        else:
            r = _systemctl("disable", "--now", UNIT)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Could not change the background service: {e}"
    if r.returncode != 0:
        return False, f"Could not change the background service: {(r.stderr or r.stdout).strip()[-200:]}"
    return True, ("The background watcher is on: you will be told when a card is plugged in." if enabled
                  else "The background watcher is off. You can still use the Import tab.")


# ---------------------------------------------------------------- Google Drive
def rclone_remotes() -> list[str]:
    exe = shutil.which("rclone")
    if not exe:
        return []
    try:
        return [r.rstrip(":") for r in _run([exe, "listremotes"], timeout=20).stdout.split()]
    except (OSError, subprocess.SubprocessError):
        return []


def setup_google_drive(name: str = "gdrive") -> tuple[bool, str]:
    """Create an rclone remote for Google Drive. rclone opens your browser so you can sign in.

    Uses the `drive.file` scope: goffload can only see files it uploaded itself,
    not the rest of your Drive."""
    exe = shutil.which("rclone")
    if not exe:
        return False, "rclone is not installed yet."
    if name in rclone_remotes():
        return True, "Google Drive is already set up."
    try:
        r = _run([exe, "config", "create", name, "drive", "scope", "drive.file"], timeout=600)
    except subprocess.TimeoutExpired:
        return False, "Sign-in timed out. Try again and finish the sign-in in the browser window."
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"Google Drive setup failed: {e}"
    if r.returncode != 0 or name not in rclone_remotes():
        return False, f"Google Drive sign-in did not complete: {(r.stderr or r.stdout).strip()[-200:]}"
    return True, "Signed in to Google Drive."


# ---------------------------------------------------------------- colours
def theme_template_source() -> Path | None:
    for p in (Path(__file__).resolve().parent.parent / "data" / "goffload.css",
              Path(sys.prefix) / "share" / "goffload" / "goffload.css",
              Path("/usr/share/goffload/goffload.css")):
        if p.is_file():
            return p
    return None


def install_theme() -> tuple[bool, str]:
    src = theme_template_source()
    if not src:
        return False, "The colour template file was not found."
    dst_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "caelestia" / "templates"
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst_dir / "goffload.css")
    except OSError as e:
        return False, f"Could not install the colour template: {e}"
    return True, "Colour template installed. Change your Caelestia scheme or wallpaper once and the app will pick the colours up."
