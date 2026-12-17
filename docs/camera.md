# Importing straight from the camera

Plug the HERO13 into the laptop with a **USB-C cable** and switch it on. It shows up on the **Import** tab next to
any memory card, and works the same way: preview first, tick what you want, press Import. Your Wi-Fi stays
connected to the internet the whole time, because the camera talks over the cable.

How it works: the camera appears to the computer as a small network adapter and answers at `172.2X.1YZ.51`
(port 8080) using GoPro's published Open GoPro HTTP API. goffload finds that address by itself. For a camera that
has an address of its own (its own Wi-Fi is `10.5.5.9`), type it into **Settings → Cameras**.

## What it does and does not do
* Lists photos and videos, shows the camera's own thumbnails, plays clips from the camera, and imports with the
  same checksum verification as a card.
* If the connection drops mid-file it reconnects and carries on from the same byte.
* It **never deletes anything from the camera**, and the "Clear card" button does not appear for cameras.
* Camera settings (resolution, etc.) are not built yet.

## Not verified on a real camera
This was written against GoPro's documentation and tested against a stand-in camera that behaves the same way.
The first time on your HERO13, if the camera does not appear:
1. Make sure it is switched on and awake.
2. Try another cable or port (some cables only charge).
3. Open **Card or camera not showing up?** on the Import tab, press *Copy this report* and send it.

## Wi-Fi without losing internet
A camera can join your **home** Wi-Fi ("Camera on the Home Network"), so the laptop keeps its connection. Setting that up
needs a one-time Bluetooth pairing that is not built yet. Until then, USB-C gives you the same result with a cable.
