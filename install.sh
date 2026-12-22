#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
# One-step installer for GoPro Offload. Safe to run again to upgrade.
#
#   ./install.sh               install everything, turn on the card watcher, open the app
#   ./install.sh --no-service  do not turn on the card watcher
#   ./install.sh --no-launch   do not open the app at the end
#   ./install.sh --no-deps     do not install missing packages with pacman
#   ./install.sh --remove      uninstall (keeps your footage, catalog and settings)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}"
VENV="$DATA/goffload/venv"
BIN="$HOME/.local/bin"
SERVICE=1; LAUNCH=1; DEPS=1; REMOVE=0
for a in "$@"; do
  case "$a" in
    --no-service) SERVICE=0 ;;
    --no-launch)  LAUNCH=0 ;;
    --no-deps)    DEPS=0 ;;
    --remove)     REMOVE=1 ;;
    --service)    SERVICE=1 ;;
    *) echo "Unknown option: $a"; exit 2 ;;
  esac
done

if [[ $REMOVE == 1 ]]; then
  systemctl --user disable --now goffload-watch.service 2>/dev/null || true
  rm -f "$BIN/goffload" "$DATA/applications/dev.goffload.GoPro.desktop" "$CONF/systemd/user/goffload-watch.service"
  # a running copy of the app keeps writing into its environment; stop it first, then retry once
  pkill -f "$VENV/" 2>/dev/null || true
  sleep 1
  rm -rf "$VENV" 2>/dev/null || { sleep 2; rm -rf "$VENV"; }
  systemctl --user daemon-reload 2>/dev/null || true
  echo "Removed. Your footage, catalog ($DATA/goffload/catalog.db) and settings were not touched."
  [[ -f /usr/share/polkit-1/actions/dev.goffload.policy ]] && \
    echo "(One small system file is left behind: sudo rm /usr/share/polkit-1/actions/dev.goffload.policy)"
  exit 0
fi

# ---- 1. system packages (Arch). Asks for your password once, only if something is missing.
PKGS=(python python-gobject gtk4 libadwaita ffmpeg libnotify udisks2 rsync rclone gst-libav gst-plugins-good gst-plugins-bad)
if [[ $DEPS == 1 ]] && command -v pacman >/dev/null 2>&1; then
  MISSING=()
  for p in "${PKGS[@]}"; do pacman -Qq "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
  if (( ${#MISSING[@]} )); then
    echo "Installing missing packages: ${MISSING[*]}"
    if command -v sudo >/dev/null 2>&1; then ELEV=(sudo); elif command -v doas >/dev/null 2>&1; then ELEV=(doas); \
    elif [[ $EUID == 0 ]]; then ELEV=(); else ELEV=(su -c); fi
    if [[ ${ELEV[*]:-} == "su -c" ]]; then CMD=(su -c "pacman -S --needed --noconfirm ${MISSING[*]}"); \
    else CMD=("${ELEV[@]}" pacman -S --needed --noconfirm "${MISSING[@]}"); fi
    if ! "${CMD[@]}"; then
      echo
      echo "Could not install the packages automatically. If your system is out of date, run (as an admin):"
      echo "    pacman -Syu"
      echo "then run this installer again."
      exit 1
    fi
  fi
fi

python3 - <<'PY' || { echo "PyGObject with GTK4 + libadwaita >= 1.5 is required."; \
                      echo "Arch:  sudo pacman -S python-gobject gtk4 libadwaita"; exit 1; }
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw
assert Adw.get_minor_version() >= 5, "libadwaita is older than 1.5"
PY

# ---- 2. the app itself. --system-site-packages lets the venv see the distro's python-gobject.
python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install --quiet --upgrade "$HERE"

mkdir -p "$BIN" "$DATA/applications" "$CONF/systemd/user" "$DATA/goffload"
# remember which folder this came from, so the app can offer updates from it
printf '%s\n' "$HERE" > "$DATA/goffload/source-dir"
ln -sf "$VENV/bin/goffload" "$BIN/goffload"
# absolute path: app launchers often do not have ~/.local/bin on their PATH
sed "s|^Exec=goffload|Exec=$BIN/goffload|" "$HERE/packaging/dev.goffload.GoPro.desktop" > "$DATA/applications/dev.goffload.GoPro.desktop"
chmod 644 "$DATA/applications/dev.goffload.GoPro.desktop"
install -m644 "$HERE/packaging/goffload-watch.service" "$CONF/systemd/user/goffload-watch.service"
systemctl --user daemon-reload 2>/dev/null || true
command -v update-desktop-database >/dev/null && update-desktop-database "$DATA/applications" 2>/dev/null || true

# ---- 2b. nicer wording for the password prompt shown before deleting from a card (optional, needs admin rights)
POLICY_SRC="$HERE/packaging/dev.goffload.policy"
POLICY_DST=/usr/share/polkit-1/actions/dev.goffload.policy
if [[ -f $POLICY_SRC ]] && ! cmp -s "$POLICY_SRC" "$POLICY_DST" 2>/dev/null; then
  if [[ $EUID == 0 ]]; then install -Dm644 "$POLICY_SRC" "$POLICY_DST"
  elif command -v sudo >/dev/null 2>&1 && { [[ -t 0 ]] && sudo install -Dm644 "$POLICY_SRC" "$POLICY_DST" \
        || sudo -n install -Dm644 "$POLICY_SRC" "$POLICY_DST"; } 2>/dev/null; then :
  else echo "(Skipped the password-prompt wording: it needs admin rights. The prompt still works, just with generic text.)"
  fi
fi

# ---- 3. auto-import in the background
if [[ $SERVICE == 1 ]]; then
  # enable, then restart so an upgrade runs the new code instead of the old copy that was already running
  if systemctl --user enable goffload-watch.service 2>/dev/null && systemctl --user restart goffload-watch.service 2>/dev/null; then
    echo "Card watcher is on: you get a notification when a card is plugged in. Nothing is copied until you choose."
  else
    echo "Could not start the background service now; turn it on later in the app (Settings)."
  fi
fi

echo
echo "Installed. 'GoPro Offload' is now in your app launcher."
case ":$PATH:" in *":$BIN:"*) ;; *) echo "(To also type 'goffload' in a terminal, add $BIN to your PATH.)" ;; esac

# ---- 4. open the app (detached, so this terminal can be closed)
if [[ $LAUNCH == 1 ]]; then
  nohup "$BIN/goffload" gui >/dev/null 2>&1 &
  echo "Opening the app..."
fi
