# Security

## Reporting a problem

If you find a security problem, please don't open a public issue. Use the "Report a vulnerability" button on the
repository's Security tab, which sends it privately to the maintainer. I'll reply as soon as I can.

## What the app touches

- It never deletes anything from a camera, and it only deletes from a card when you pick the files yourself after a
  verified copy.
- Backups only copy files. They never delete at the destination.
- Google Drive access uses the `drive.file` scope, so the app can only see files it uploaded itself.
- The Update now button pulls from this repository and re-runs the installer. It only fast-forwards your clone,
  never while an import is running, and only when you click it.

## Supported versions

Only the latest version on `main` gets fixes.
