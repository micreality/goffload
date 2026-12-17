# Importing straight from the camera

Plug a HERO13 into the laptop with a USB-C cable and switch it on. It shows up on the Import tab next to any memory
card and works the same way: look through it, tick what you want, press Import. Your Wi-Fi stays connected the whole
time, because the camera talks over the cable.

When you plug it in, the camera looks like a small network adapter to the computer. It answers at an address like
`172.2X.1YZ.51` on port 8080 and speaks GoPro's published Open GoPro HTTP API. The app finds that address itself.
If your camera has an address of its own (its own Wi-Fi is `10.5.5.9`), type it into Settings, under Cameras.

## What it does

- Lists photos and videos, shows the camera's thumbnails, and plays clips straight from the camera.
- Imports with the same checksum verification as a card.
- If the connection drops in the middle of a file, it reconnects and continues from the same byte.
- It never deletes anything from the camera, and the Clear card button doesn't appear for cameras.

Camera settings (resolution and so on) aren't built yet.

## Not tested on a real camera

This was written from GoPro's documentation and tested against a stand-in that behaves the same way. If the camera
doesn't show up on your HERO13:

1. Make sure it's switched on and awake.
2. Try a different cable or port. Some cables only charge.
3. Open "Card or camera not showing up?" on the Import tab, press Copy this report, and send it along.

## Wi-Fi without losing your internet

A camera can join your home Wi-Fi ("Camera on the Home Network"), which would let the laptop keep its connection while
importing wirelessly. Setting that up needs a one-time Bluetooth pairing, and that isn't built. Until it is, USB-C gives
you the same result with a cable.
