# GoPro Offload

Look through a GoPro card, import only what you want, then organise, bookmark and back up the footage.
Linux, GTK4 + libadwaita; developed for Arch with Niri/iNiR but it runs on any desktop. After the one-time
install **everything is done with buttons**; there is nothing to type.

## Screenshots

Taken from the real app against a fake card of generated test footage (`tools/make_test_media.py`, so no copyrighted
clips). The colours are a *sample* iNiR palette; on your desktop the app uses your own wallpaper colours.
Regenerate them with `tools/showcase.py`.

| | |
|---|---|
| ![Import](docs/screenshots/01-import.png) | ![Card browser](docs/screenshots/02-card-browser.png) |
| **Plug in a card:** nothing is copied until you choose. | **Look through the card first:** tick what you want, sort, preview. |
| ![Photo preview](docs/screenshots/03-photo-preview.png) | ![Clear the card](docs/screenshots/04-clear-card.png) |
| **Preview** photos and videos straight from the card. | **Clear the card:** only verified copies can be picked; never automatic. |
| ![Library](docs/screenshots/05-library.png) | ![Backup](docs/screenshots/07-backup.png) |
| **Library** with shoots, days, ratings and tags. | **Backup** to a NAS or Google Drive (copy only). |
| ![Settings](docs/screenshots/08-settings.png) | ![Narrow window](docs/screenshots/10-narrow-library.png) |
| **Settings.** | **Small windows** switch to a bottom tab bar. |

## Install: one line, once

Open a terminal (the only time you need one) and paste this. It assumes the download is in `~/Downloads`:

```fish
tar xzf ~/Downloads/goffload.tar.gz -C ~ && ~/goffload/install.sh
```

It installs any missing packages (asks for your password once), installs the app, turns on the
background card watcher, adds **GoPro Offload** to your launcher, and opens it. Re-run the same line to upgrade.
To remove: `~/goffload/install.sh --remove` (your footage, notes and settings are kept).

## Using it (all clicks)

| I want to... | Do this |
|---|---|
| Look at a card before importing | Plug it in. You get a notification and the app opens showing **everything on the card as thumbnails**. Press ▶ on a clip to play it straight from the card. **Nothing is copied yet.** |
| Import only some of it | Click clips to tick them (or *Select all*), then **Import N selected**. Only those recordings are copied. |
| Import the whole card | **Import** tab → *Import everything*. |
| Import from the camera itself | Connect it by USB-C and switch it on. It appears on the **Import** tab like a card. See [docs/camera.md](docs/camera.md). |
| Sort the recordings | Top right of the preview window: date, name, size, type, or not imported first. Your choice is remembered. |
| Find my footage | It is saved in **Desktop → GoPro Footage** by default (change it in Settings → *Library folder*, or use the Desktop / Videos / Documents buttons). The folder icon opens it. |
| Keep importing while doing something else | Importing runs in the background. The preview window closes when you press Import, progress shows on the Import tab, and closing the main window only hides it until the copy finishes. |
| Free up the card | After an import the **Clear card** list opens. Tick the recordings to delete, confirm. Only copied-and-verified recordings can be ticked; nothing is ticked for you. |
| Browse, rate, tag, bookmark | **Library** tab. Click a recording. In the player: `B` bookmark, `R` mark a range, stars, tags, notes. |
| Change what happens on plug-in | **Settings → When a card is plugged in**: show me what is on it (default) / import everything automatically / do nothing. |
| Card not showing up | **Import** tab → *Card not showing up?* explains what the computer and the app can see, and has a *Copy this report* button. |
| Install anything missing | A banner appears at the top; click **Install**. (**Settings → System check** shows the details.) |
| Back up to a NAS or external drive | **Backup** → *Choose folder…* then *Back up now*. Network shares are detected: if the share is not connected, backups wait instead of filling your disk. |
| Back up to Google Drive | **Backup** → *Sign in…*. Your browser opens to sign in. The app can only see files it uploads itself. |
| Match Caelestia colours (Caelestia only) | **Settings → Appearance** → *Set up*. The row only shows if you use Caelestia. |
| Change where footage is stored | **Settings** → *Library folder* (the folder button). A NAS folder works too. |
| Restore after reinstalling Arch | Reinstall with the line above, copy your footage back, then **Backup** → *Choose backup…* and pick your backup folder. Ratings, tags, bookmarks and settings come back. |
| Get the app onto GitHub | See below (one-time, terminal). |

## What it does

* **Safe copying:** parallel, SHA-256 verified, written as `.part` and renamed only when complete.
  Interrupting is harmless; importing again finishes what is left. Already-imported files are skipped.
* **Nothing is copied or deleted without your say-so** (by default). Backups only copy; they never delete at the destination.
* **Library:** folders by day and by shoot/trip, thumbnails, chapters grouped into one recording,
  ratings, tags, notes, search, and the camera's own HiLight tags imported as bookmarks.
* **Player:** bookmarks, in/out ranges, lossless range export. Keys: `B` bookmark · `R` range ·
  `Space` play/pause · `←/→` ±5 s · `,` `.` single frame.
* **Plug-in sources:** the card/reader path is built; MTP, camera over Wi-Fi and wired USB slot in as new
  `Source` classes (see `goffload/sources/`).

## Put it on GitHub (so the app survives reinstalling Arch)

```fish
cd ~/goffload
git init -b main
git add -A
git commit -m "GoPro Offload"
gh repo create goffload --private --source=. --push
```

(No `gh`? Create an empty repo on github.com, then `git remote add origin git@github.com:YOU/goffload.git && git push -u origin main`.)
GitHub holds the **app**. Your footage and notes are backed up through the Backup tab.

## NAS notes

* Use **Backup → Choose folder…** on the mounted share. For automatic mounting, an `/etc/fstab` line like
  `//nas.local/video /mnt/nas cifs credentials=/etc/nas.cred,uid=1000,gid=1000,noauto,x-systemd.automount,_netdev 0 0`
  mounts it when first used.
* You can also make the NAS the library itself (Settings → Library folder). Gigabit is roughly 100 MB/s, so many
  people import locally and let *Run backups after each import* copy to the NAS.

## Optional command line

Everything above is also available as `goffload <command>` (needs `~/.local/bin` on your PATH):
`gui`, `watch`, `devices`, `pull [path]`, `backup [name]`, `backup-add`, `state-export`, `state-import`,
`theme-install`, `doctor`. `goffload doctor` prints a dependency report.
Notes on Niri/iNiR, mounting, notifications and the password prompt: [docs/desktop.md](docs/desktop.md).

## Status: what is tested and what is not

Tested automatically (`pytest`: 99 tests, one of which drives the real GTK4 window headlessly through 60+ checks): importing,
verification, cancel/resume, corruption detection, preview-before-import and selective import, delete-review safety, catalog, thumbnails, metadata,
range export, bookmarks, backups (rsync, pure-Python fallback), unmounted-NAS protection, restore, installer,
and every button above against stand-ins for `pacman`, `pkexec`, `systemctl` and `rclone`.

**Not verified on real hardware**, because it was built without access to a GoPro, a real card reader, iNiR/Niri
or Google Drive. Expect to report small issues here:

* **Card detection on your machine.** The first version did not find your card and I never saw why. Detection now
  looks at every mounted FAT/exFAT volume, not just the usual folders, and *Card not showing up?* explains
  failures, but it is untested against your reader.

* The password prompt for *Install* uses `pkexec`, which needs a polkit authentication agent running in your
  session. If none is running the app tells you and shows the one command to run instead.
* Google Drive sign-in (rclone opens your browser) and real uploads.
* HERO13 HiLight-tag import, and smooth 5.3K HEVC playback (GTK's GStreamer widget; a libmpv player is the planned upgrade).
* The pop-up opening the window from the background service (depends on your session's environment; see docs/desktop.md).

**Not built yet** (the design leaves room): camera over Wi-Fi / wired USB / MTP, camera settings control
(Open GoPro API), the Mac app with catalog sync, proxies.

## Development

```fish
python -m venv --system-site-packages .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

## Install and update from GitHub

```bash
sudo pacman -S --needed git
git clone https://github.com/micreality/goffload.git ~/goffload
~/goffload/install.sh
```

The app looks for a newer version on GitHub when it opens (at most every six hours) and shows an **Update now**
bar. Nothing is installed without your click, and never while an import is running. **Settings -> Updates** turns
the check off or runs it now. From a terminal: `goffload update --check` or `goffload update`.
Updating only fast-forwards the folder you cloned; if you edited files in it, it leaves them alone.

To remove it: `~/goffload/install.sh --remove` (your footage, catalog and settings are kept).
