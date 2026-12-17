# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""The source interface. SD cards, MTP cameras, cameras on the network and so
on all implement `Source`; the engine and UI only ever see this interface."""
from __future__ import annotations

import enum
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import BinaryIO

VIDEO_EXT = {".mp4", ".360", ".mov"}
PHOTO_EXT = {".jpg", ".jpeg", ".gpr", ".heic", ".dng"}
AUDIO_EXT = {".wav"}
PROXY_EXT = {".lrv"}
THUMB_EXT = {".thm"}
MEDIA_KINDS = ("video", "photo", "audio")

_CHAPTER = re.compile(r"^(G[HXOPL])(\d{2})(\d{4})$", re.I)


def classify(name: str) -> str:
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in VIDEO_EXT:
        return "video"
    if ext in PHOTO_EXT:
        return "photo"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in PROXY_EXT:
        return "proxy"
    if ext in THUMB_EXT:
        return "thumb"
    return "other"


def stem(name: str) -> str:
    return name.rsplit(".", 1)[0].upper()


def recording_key(name: str) -> str:
    """GX010001 and GX020001 are chapters of one recording -> 'GX0001'.
    Anything that does not follow the chapter scheme keeps its own stem."""
    s = stem(name)
    m = _CHAPTER.match(s)
    return f"{m.group(1)}{m.group(3)}" if m else s


class Cap(enum.Flag):
    NONE = 0
    DELETE = enum.auto()       # files can be removed from the source
    REMOVABLE = enum.auto()    # source can be unmounted / ejected
    NEEDS_AWAKE = enum.auto()  # camera must stay on during transfer
    FAST = enum.auto()         # wired / card-reader speeds


@dataclass(frozen=True)
class RemoteFile:
    source_id: str
    path: str       # source-specific locator
    name: str
    size: int
    mtime: float
    kind: str

    @property
    def key(self) -> str:
        """Cheap identity used to skip already-imported files before copying."""
        return f"{self.name}|{self.size}|{int(self.mtime)}"

    @property
    def stem(self) -> str:
        return stem(self.name)

    @property
    def recording(self) -> str:
        return recording_key(self.name)


class Source(ABC):
    kind = "generic"
    caps = Cap.NONE

    @property
    @abstractmethod
    def id(self) -> str:
        """Stable identifier for this source instance."""

    @property
    @abstractmethod
    def label(self) -> str:
        """Human-readable name for the UI."""

    @abstractmethod
    def list_files(self, include_proxies: bool = False) -> list[RemoteFile]:
        ...

    @abstractmethod
    def open(self, f: RemoteFile) -> BinaryIO:
        """Open a file for binary reading. Caller closes it."""

    def local_path(self, f: RemoteFile):
        """A real file on this computer holding `f`, or None when the file is only reachable through `open`."""
        return None

    def url(self, f: RemoteFile) -> str | None:
        """An http(s) address a media player can stream `f` from, or None."""
        return None

    def thumbnail(self, f: RemoteFile) -> bytes | None:
        """JPEG bytes the source can supply cheaply (a camera's own thumbnail), or None."""
        return None

    def delete(self, f: RemoteFile) -> None:
        raise NotImplementedError(f"{self.kind} sources cannot delete files")

    def eject(self) -> bool:
        return False

    def is_present(self) -> bool:
        return True

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.id}>"
