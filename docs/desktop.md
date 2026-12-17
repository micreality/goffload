# Notes for Niri, iNiR and other desktops

The app is plain GTK4 and libadwaita, so it runs on any Wayland or X11 desktop. None of this is required reading.

## Noticing cards and the pop-up

The installer turns on a small user service called `goffload-watch`. When a card goes in, it sends a notification and
opens the app so you can look through what's on it. Nothing is copied until you choose. You can change this under
Settings, in "When a card is plugged in", and you can switch the background watching off there too.

The service needs two things from your session:

- A notification daemon. iNiR has one, and any freedesktop-compatible one works.
- Your display settings (`WAYLAND_DISPLAY`) passed to systemd's user manager, so the pop-up can open a window. Most
  Niri setups started through a session manager do this already. If you get the notification but no window, click
  GoPro Offload in your launcher.

## Mounting the card

The app doesn't depend on your file manager. If nothing has mounted a new FAT or exFAT card, it asks `udisks2` to do it,
and it looks for cards wherever they end up mounted, not only under `/run/media`.

If a card is plugged in but doesn't appear, go to the Import tab and press "Card or camera not showing up?". It lists
the drives the computer can see and says what's wrong (not detected, not mounted, unreadable filesystem, no GoPro
folder). The Mount the card button tries to mount it and shows the real error if that fails.

## The password prompt for Install

The Install button uses `pkexec`, which needs a polkit agent running in your session. Plenty of standalone Wayland
setups don't start one. If there isn't one, the app tells you and shows the command to run yourself
(`sudo pacman -S --needed ...`).

## Windows under Niri

The card browser, the clear-the-card list, the photo preview, the player and the diagnostics window are all normal
top-level windows. They have no parent and aren't modal, so Niri tiles them like any other app. If yours float
instead, add a rule. iNiR may manage its own Niri config, so check where your own rules belong. Usually it's
`~/.config/niri/config.kdl`:

```kdl
window-rule {
    match app-id=r#"^dev\.goffload\.GoPro$"#
    open-floating false
}
```

Use `open-floating true` if you'd rather they float.

## Colours

iNiR writes your wallpaper's colours to `~/.local/state/quickshell/user/generated/colors.json`. The app reads that file
and builds its window, header, card and accent colours from it. It reloads whenever the file changes, so a new
wallpaper changes the app too, and it switches between light and dark to match.

If that file isn't there, the app falls back to `~/.config/gtk-4.0/gtk.css`, which libadwaita reads on its own. Failing
that, it uses your GTK theme. `goffload doctor` shows which one it found.

To override everything, put your own stylesheet at `~/.config/goffload/theme.css`. On Caelestia, Settings, then
Appearance, can install a colour template. That row is hidden on other setups.
