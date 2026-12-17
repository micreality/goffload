# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Guards against writing into an *unmounted* network share.

If /mnt/nas is not mounted, /mnt/nas/GoPro would happily be created on the local
disk instead. Anything under the usual mount locations must therefore sit on an
actual mounted volume before we write to it."""
from __future__ import annotations

import os
from pathlib import Path

MOUNT_ROOTS = ("/mnt", "/media", "/run/media")


class NotMounted(Exception):
    pass


def _under(path: Path, root: str) -> bool:
    r = Path(root)
    return r in path.parents and path != r


def on_mounted_volume(path: Path | str, *, mountpoint: str | None = None) -> bool:
    """True if `path` is safe to write to.

    - explicit `mountpoint`: that directory must be a mount point
    - path under /mnt, /media or /run/media: some directory between that root
      and the path (the volume's own folder) must be a mount point
    - anywhere else (your home directory, for example): always fine"""
    p = Path(path).expanduser()
    if mountpoint:
        return os.path.ismount(mountpoint)
    for root in MOUNT_ROOTS:
        if _under(p, root):
            rootp = Path(root)
            cur = p
            while cur != rootp and cur != cur.parent:
                if os.path.ismount(cur):
                    return True
                cur = cur.parent
            return False
    return True


def require_mounted(path: Path | str, *, mountpoint: str | None = None, what: str = "folder") -> None:
    if not on_mounted_volume(path, mountpoint=mountpoint):
        where = mountpoint or str(path)
        raise NotMounted(f"The {what} {where} is not mounted. Connect or mount it first "
                         f"(otherwise files would be written to your local disk by mistake).")


NETWORK_FS = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs", "fuse.rclone", "davfs", "9p"}


def find_mountpoint(path: Path | str, mounts: list[tuple[str, str, str]] | None = None) -> str:
    """The mount point that must be present for `path` to be safe to write, or ''
    for ordinary local folders. A path counts if it lives on a network share, or
    under /mnt, /media or /run/media."""
    from .sources.mounted import read_mounts   # local import: avoid a cycle at module load
    p = Path(path).expanduser()
    best = ""
    for _dev, mp, fs in (read_mounts() if mounts is None else mounts):
        mpp = Path(mp)
        if mp == "/" or not (p == mpp or mpp in p.parents):
            continue
        removable_area = any(_under(mpp, root) or mpp == Path(root) for root in MOUNT_ROOTS) or \
            any(_under(p, root) for root in MOUNT_ROOTS)
        if (fs in NETWORK_FS or removable_area) and len(mp) > len(best):
            best = mp
    return best
