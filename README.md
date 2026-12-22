# GoPro Offload

A Linux app for getting footage off a GoPro. Plug in the card (or the camera), look through what's on it, pick what
you want, and import it. It keeps a library of everything you've imported, with bookmarks, ratings and tags, and can
back it all up to a NAS or Google Drive.

It's built with GTK4 and libadwaita, mostly tested on Arch with Niri and iNiR, and should run on any desktop. After
the install you never need the terminal.

I wrote it because I wanted two rules that most import tools don't follow:

- Nothing gets copied until you say so.
- Nothing gets deleted from the card unless you pick it yourself, after the copy has been checked.

## Screenshots

These are from the real app, running against a fake card of generated test footage (see `tools/make_test_media.py`).
The colours are a sample palette. On your desktop the app uses the colours from your own wallpaper.

| | |
|---|---|
| ![Import](docs/screenshots/01-import.png) | ![Card browser](docs/screenshots/02-card-browser.png) |
| Plug in a card and nothing is copied yet. | Look through the card, tick what you want, sort it. |
| ![Photo preview](docs/screenshots/03-photo-preview.png) | ![Clear the card](docs/screenshots/04-clear-card.png) |
| Preview photos and videos straight from the card. | Pick what to delete after the import. Only checked copies can be chosen. |
| ![Delete prompt](docs/screenshots/04b-delete-prompt.png) | ![Library](docs/screenshots/05-library.png) |
| Before anything is deleted you confirm, then enter your password. | The library, grouped by shoot and by day. |
| ![Backup](docs/screenshots/07-backup.png) | ![Settings](docs/screenshots/08-settings.png) |
| Backups to a NAS or Google Drive. They only copy. | Settings. |
| ![Narrow window](docs/screenshots/10-narrow-library.png) | |
| In a narrow window the tabs move to the bottom. | |

## Install

You need an Arch-based system. The installer asks for your password once if it has to install packages.

```bash
sudo pacman -S --needed git
git clone https://github.com/micreality/goffload.git ~/goffload
~/goffload/install.sh
```

That installs the app, adds GoPro Offload to your launcher, turns on a small background service that notices cards,
and opens the app.

To update, open the app. It checks GitHub when it starts (at most once every six hours) and shows an Update now bar
if there's something new. It never installs anything on its own, and never while an import is running. You can turn
the check off in Settings, under Updates. From a terminal, `goffload update` does the same thing.

To remove it, run `~/goffload/install.sh --remove`. Your footage, library and settings stay where they are.

## Using it

**Looking at a card.** Plug it in. A notification appears and the app opens with thumbnails of everything on the
card. Click a clip's play button to watch it from the card. Nothing has been copied at this point.

**Importing.** Click clips to tick them, or use Select all, then press Import. The window closes and the copy runs in
the background. You can keep using the app, and closing the main window just hides it until the copy is done. To
import the whole card without looking, use Import everything on the Import tab.

**Sorting.** The sort menu in the card window covers date, name, size, type, and "not imported yet". The app
remembers your choice.

**Where footage goes.** By default into `GoPro Footage` on your Desktop. You can change it in Settings, and a folder on
a NAS works too.

**Clearing the card.** After an import a list opens showing the recordings that were copied and verified. You tick the
ones to delete, then a prompt lists exactly what will go and the system password prompt appears (if your desktop has no password prompt, turn that off in Settings and you type DELETE instead). Nothing is
ticked for you, and the app never deletes by itself.

**The library.** Footage is grouped by day and by shoot. Open a clip to play it. Press B to drop a bookmark, R to mark a
range, and use the side panel for stars, tags and notes. The camera's own HiLight tags show up as bookmarks.

**When a card is plugged in.** Settings lets you choose between showing you what's on it (the default), importing
everything automatically, or doing nothing.

**Cameras.** Connect a HERO13 with a USB-C cable and switch it on. It shows up on the Import tab like a card. More in
[docs/camera.md](docs/camera.md). The app never deletes anything from a camera.

**Backups.** On the Backup tab, pick a folder (a NAS or an external drive) or sign in to Google Drive, then press Back up
now. Backups only ever copy files. If a network share isn't connected, the backup waits instead of writing into an
empty folder on your own disk. With Google Drive the app can only see files that it uploaded itself.

**If a card doesn't show up.** On the Import tab, press "Card or camera not showing up?" It shows what the computer can
see and has a button to mount the card.

**After reinstalling your system.** Install the app again, copy your footage back, then use Backup, Choose backup, and
pick your backup folder. Ratings, tags, bookmarks and settings come back with it.

## How the copying works

Files are copied in parallel, checked against a SHA-256 hash, and written as `.part` files that only get their real
name once they're complete. If you pull the card or lose power halfway, importing again picks up where it stopped.
Files you've already imported are skipped.

The player supports bookmarks, in/out ranges and lossless export of a range. Keys: Space plays and pauses, the arrow
keys skip five seconds, and comma and period step one frame.

New ways to get footage can be added as `Source` classes in `goffload/sources/`. Cards and USB cameras are done.
Wi-Fi and MTP are not.

## What's been tested

There's a pytest suite covering importing, verification, resuming, corrupted files, selective import, the delete list,
the catalog, thumbnails, bookmarks, backups, restoring, the installer and the updater. One of the tests opens the real
GTK window with no screen attached and clicks through it.

What hasn't been tried on real hardware, because the app was developed without a GoPro or Niri on hand:

- Card detection on a real card reader. An early version didn't find a card on the author's laptop, and detection
  was rewritten afterwards, but it hasn't been confirmed there yet.
- The password prompt for the Install button. It needs a polkit agent running in your session. If there isn't one, the
  app shows the command to run instead.
- The USB camera connection. It's been tested against a stand-in that imitates the camera, not a real one.
- Google Drive sign-in and real uploads.
- HiLight tags from a HERO13, and smooth playback of 5.3K HEVC video.
- The notification opening the window from the background service. It depends on how your session starts.

Not built yet: camera settings control, copying over the camera's Wi-Fi, MTP, and a Mac version.

## Notes for Niri and iNiR

Details are in [docs/desktop.md](docs/desktop.md): window rules, colours, mounting and notifications.

## Command line

Everything is available from the app, but there's also a `goffload` command (add `~/.local/bin` to your PATH):
`gui`, `watch`, `devices`, `pull`, `backup`, `update`, `doctor` and a few more. `goffload doctor` prints a report of what
the app can see, which is the first thing to send if you report a problem.

## Development

```bash
python -m venv --system-site-packages .venv
.venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

Screenshots can be regenerated with `tools/showcase.py`.

## License and credit

Copyright (c) 2026 micreality. Released under the MIT License, see [LICENSE](LICENSE).

You can use, change and share this freely, including in your own projects. The one condition is that you keep the
copyright notice and the license text with any copy or substantial part of the code. If you fork it, please say where
it came from.

This is an independent project. It isn't made by, or connected to, GoPro, Inc. GoPro, HERO and HiLight are
trademarks of their owner. The camera support is written against GoPro's public Open GoPro documentation.

It relies on a lot of other people's work: GTK, libadwaita, PyGObject, FFmpeg, rsync, rclone and udisks2.

## iPhone

There is also an iPhone app. GitHub builds it, so you don't need Xcode. See [docs/iphone.md](docs/iphone.md).
