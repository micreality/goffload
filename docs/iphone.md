# GoPro Offload on iPhone

An iPhone version of the app lives in `ios/`. GitHub builds it for you, so you don't need a Mac or Xcode.

## Get the app

1. Go to the **Releases** page of this repo and open **iPhone build (latest)**.
2. Download `GoProOffload.ipa` to your computer.
3. Install [Sideloadly](https://sideloadly.io) (Windows or Mac). You can also use AltStore.
4. On the iPhone: Settings, Privacy & Security, Developer Mode, turn it on, and restart.
5. Plug the iPhone in, open Sideloadly, drag the .ipa in, type your Apple ID, press Start.
6. On the iPhone: Settings, General, VPN & Device Management, trust your Apple ID.

A free Apple ID signs the app for 7 days. After that, run Sideloadly again to refresh it. Your footage and library stay put.

## Using it

- **Import**: pick the card (plug a card reader into the USB-C port and choose it in the Files picker), or join the camera's Wi-Fi and tap Camera Wi-Fi. Tap files to select, long-press to preview, then tap Import. Nothing is copied before that.
- **Clear card**: lists only files that were copied and checked. You confirm, then unlock with Face ID or your passcode. It never touches a camera.
- **Library**: folders by day, search, ratings, tags, notes. The player has bookmarks, your camera's HiLight tags, and in/out ranges you can cut out without re-encoding.
- **Backup**: copies to any folder the Files app can reach. It only adds files.

## Limits

- The iPhone can't read a GoPro over a USB cable. Use a card reader or the Wi-Fi.
- Free Apple IDs can't give the app extra powers, so you join the camera's Wi-Fi yourself in iOS Settings. The Bluetooth button in Settings can switch the camera's Wi-Fi on for you.
- It has not been tried on a real HERO13 yet. Expect rough edges and tell me what breaks.
