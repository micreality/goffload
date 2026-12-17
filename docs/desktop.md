# Desktop notes (Niri / iNiR, and other setups)

The app is plain GTK4 + libadwaita, so it runs on any Wayland or X11 desktop. Nothing here is required.

## Auto-detect, pop-up and background service

The installer turns on a small background service (`goffload-watch`, a systemd *user* service). When a
card is plugged in it sends a notification and opens the app so you can look at what is on the card.
**Nothing is copied until you choose.** Change this in the app: **Settings → When a card is plugged in**
(show me what is on it / import everything / do nothing) and **Watch for cards in the background**.

The service needs two things from your session:
* a running notification daemon (iNiR's shell provides one; any freedesktop-compatible daemon works), and
* the graphical session's environment (`WAYLAND_DISPLAY`) imported into systemd's user manager so the
  pop-up can open the window. Most Niri/iNiR setups launched through a session manager do this. If the
  notification appears but the window does not open, just click **GoPro Offload** in your launcher.

## Mounting the card

goffload does not need your file manager. If nothing else has mounted the card, it asks `udisks2` to
mount a freshly inserted FAT/exFAT card, and it looks for cards wherever they get mounted (not only under
`/run/media`). If a card is plugged in but not listed, open the Import tab and press **Card not showing up?**:
it lists the drives the computer sees and says exactly what is wrong, and **Mount the card** mounts it for you and shows the real error if that fails (not detected, not mounted,
unreadable filesystem, no GoPro folder on it).

## The password prompt for "Install"

The **Install** button uses `pkexec`, which needs a polkit authentication agent running in your session.
Many standalone Wayland setups do not start one. If none is running the app says so and shows the single
command to run instead (`sudo pacman -S --needed ...`).

## Windows under Niri

The card browser, "Clear the card" list, diagnostics, photo preview and player are ordinary top-level windows
(no parent, not modal), so Niri tiles them like any other app. If your setup floats them instead, force tiling
(iNiR may manage its own config, so check where user rules belong, usually `~/.config/niri/config.kdl`):

```kdl
window-rule {
    match app-id=r#"^dev\.goffload\.GoPro$"#
    open-floating false
}
```

Use `open-floating true` instead if you would rather they float.

## Colours

The app is GTK4 + libadwaita, which reads `~/.config/gtk-4.0/gtk.css`. iNiR writes that file from your wallpaper
colours, so the app matches your desktop with no setup. If the desktop does not announce light/dark itself, the
app works it out from that file's window background (or `settings.ini`). `goffload doctor` shows whether the
file was found. On Caelestia, **Settings → Appearance** installs a colour template; that row is hidden
elsewhere. A stylesheet at `~/.config/goffload/theme.css` works as a manual override.
