# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""A GoPro reached over the network through the Open GoPro HTTP API.

Two ways to get there, and neither needs the laptop to leave your home Wi-Fi:

* USB-C cable. The camera shows up as a small network adapter and answers at
  172.2X.1YZ.51 (X, Y and Z come from its serial number), port 8080. Detected
  automatically; nothing to configure.
* An address you give it (Settings -> Cameras): the camera's own Wi-Fi network
  (10.5.5.9) or any address it has on your network.

The camera can be browsed, previewed and imported from. It cannot be cleared
from here: deleting over the network is not implemented, so footage on the camera
is never touched by this app.

Written against the published Open GoPro HTTP API (media list, media download,
thumbnails). Not yet verified on a real camera: see docs/camera.md."""
from __future__ import annotations

import http.client
import io
import json
import logging
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit

from . import register_provider
from .base import Cap, RemoteFile, Source, classify

log = logging.getLogger(__name__)
DEFAULT_PORT = 8080
PROBE_TIMEOUT = 1.5
_USB_NET = re.compile(r"inet (172\.2\d\.1\d\d)\.(\d{1,3})/")


class CameraError(OSError):
    pass


def parse_host(text: str) -> tuple[str, int]:
    """'10.5.5.9' or '10.5.5.9:8080' or 'http://10.5.5.9:8080/' -> (host, port)."""
    text = text.strip()
    if "://" not in text:
        text = "http://" + text
    u = urlsplit(text)
    if not u.hostname:
        raise ValueError(f"not a camera address: {text!r}")
    return u.hostname, u.port or DEFAULT_PORT


class HttpFile(io.RawIOBase):
    """Streaming read of one camera file. If the connection drops (cameras are not patient), it reconnects and
    carries on from the byte it stopped at instead of starting the file over."""

    def __init__(self, source: "GoProNetSource", path: str, size: int, retries: int = 6):
        super().__init__()
        self.source, self.path, self.size, self.retries = source, path, size, retries
        self.pos = 0
        self._conn: http.client.HTTPConnection | None = None
        self._resp: http.client.HTTPResponse | None = None

    def readable(self) -> bool:
        return True

    def _open_at(self, pos: int) -> None:
        self._drop()
        self._conn = self.source._connect(timeout=30)
        headers = {"Range": f"bytes={pos}-"} if pos else {}
        self._conn.request("GET", self.path, headers=headers)
        r = self._conn.getresponse()
        if r.status not in (200, 206):
            r.read()
            raise CameraError(f"camera answered {r.status} for {self.path}")
        if pos and r.status == 200:            # no range support: skip what was already received
            left = pos
            while left:
                got = r.read(min(left, 1 << 20))
                if not got:
                    raise CameraError("connection ended while resuming")
                left -= len(got)
        self._resp = r

    def _drop(self) -> None:
        for c in (self._resp, self._conn):
            try:
                if c is not None:
                    c.close()
            except OSError:
                pass
        self._resp = self._conn = None

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        attempt = 0
        while True:
            try:
                if self._resp is None:
                    self._open_at(self.pos)
                data = self._resp.read(n)
                if not data:
                    raise http.client.IncompleteRead(b"", self.size - self.pos)
                self.pos += len(data)
                return data
            except (OSError, http.client.HTTPException) as e:
                attempt += 1
                self._drop()
                if attempt > self.retries:
                    raise CameraError(f"lost the camera at {self.pos} of {self.size} bytes: {e}") from e
                log.warning("camera download interrupted at %d (%s); retry %d", self.pos, e, attempt)
                time.sleep(min(0.5 * attempt, 3))

    def readall(self) -> bytes:
        return self.read(-1)

    def close(self) -> None:
        self._drop()
        super().close()

    def fileno(self) -> int:
        raise io.UnsupportedOperation("network file has no descriptor")


class GoProNetSource(Source):
    kind = "camera"
    caps = Cap.NEEDS_AWAKE | Cap.FAST      # no Cap.DELETE: nothing is ever removed from the camera

    def __init__(self, host: str, port: int = DEFAULT_PORT, name: str = ""):
        self.host, self.port = host, int(port)
        self.name = name
        self._info: dict | None = None

    # ---- identity
    @property
    def id(self) -> str:
        return f"camera:{self.host}:{self.port}"

    @property
    def label(self) -> str:
        return f"GoPro camera ({self.name or self.host})"

    # ---- plumbing
    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _connect(self, timeout: float = 10) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _get(self, path: str, timeout: float = 10) -> tuple[int, bytes]:
        c = self._connect(timeout)
        try:
            c.request("GET", path)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def _json(self, path: str, timeout: float = 10) -> dict:
        status, body = self._get(path, timeout)
        if status != 200:
            raise CameraError(f"camera answered {status} for {path}")
        return json.loads(body.decode("utf-8", "replace") or "{}")

    def info(self) -> dict:
        if self._info is None:
            try:
                data = self._json("/gopro/camera/info", timeout=PROBE_TIMEOUT * 2)
            except (OSError, ValueError, http.client.HTTPException):
                data = {}
            self._info = data.get("info", data) if isinstance(data, dict) else {}
            model = self._info.get("model_name") or self._info.get("model number")
            if model and not self.name:
                self.name = str(model)
        return self._info

    def is_present(self) -> bool:
        try:
            status, _ = self._get("/gopro/camera/info", timeout=PROBE_TIMEOUT * 2)
            return status == 200
        except (OSError, http.client.HTTPException):
            return False

    # ---- files
    def list_files(self, include_proxies: bool = False) -> list[RemoteFile]:
        try:
            data = self._json("/gopro/media/list", timeout=30)
        except (OSError, ValueError, http.client.HTTPException) as e:
            raise CameraError(f"could not read the camera's file list: {e}") from e
        files: list[RemoteFile] = []
        for d in data.get("media", []):
            folder = d.get("d", "")
            for fe in d.get("fs", []):
                name = fe.get("n", "")
                kind = classify(name)
                if not name or kind in ("other", "thumb") or (kind == "proxy" and not include_proxies):
                    continue
                try:
                    size = int(fe.get("s", 0))
                    mtime = float(fe.get("mod") or fe.get("cre") or 0)
                except (TypeError, ValueError):
                    continue                     # the camera sends numbers as strings; skip an entry that is not numeric
                files.append(RemoteFile(self.id, f"{folder}/{name}", name, size, mtime, kind))
        files.sort(key=lambda f: (f.path))
        return files

    @staticmethod
    def _media_url_path(f: RemoteFile) -> str:
        return "/videos/DCIM/" + quote(f.path)

    def open(self, f: RemoteFile) -> HttpFile:
        return HttpFile(self, self._media_url_path(f), f.size)

    def url(self, f: RemoteFile) -> str:
        return self.base + self._media_url_path(f)

    def thumbnail(self, f: RemoteFile) -> bytes | None:
        try:
            status, body = self._get("/gopro/media/thumbnail?path=" + quote(f.path), timeout=15)
        except (OSError, http.client.HTTPException):
            return None
        return body if status == 200 and body[:2] == b"\xff\xd8" else None

    def delete(self, f: RemoteFile) -> None:
        raise PermissionError("this app never deletes files from the camera")


# ---------------------------------------------------------------- finding cameras
def _proc_route_text(path: str = "/proc/net/route") -> str | None:
    """Cheap, no-subprocess view of the local networks, rewritten into the 'inet a.b.c.d/nn' form
    usb_candidates() understands. None when the kernel file cannot be read."""
    try:
        lines = open(path).read().splitlines()[1:]
    except OSError:
        return None
    out = []
    for ln in lines:
        f = ln.split()
        if len(f) < 8 or f[1] == "00000000":
            continue
        try:
            d = int(f[1], 16).to_bytes(4, "little")
        except ValueError:
            continue
        out.append("inet %d.%d.%d.%d/24" % (d[0], d[1], d[2], 54))
    return "\n".join(out)


def usb_candidates(ip_output: str | None = None) -> list[tuple[str, int]]:
    """Camera addresses implied by the computer's own network addresses.
    A camera on USB gives the computer 172.2X.1YZ.n and lives at 172.2X.1YZ.51."""
    if ip_output is None:
        routes = _proc_route_text()
        if routes is not None:
            ip_output = routes
        else:
            try:
                ip_output = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True,
                                           timeout=3).stdout
            except (OSError, subprocess.SubprocessError):
                return []
    seen, out = set(), []
    for m in _USB_NET.finditer(ip_output):
        host = f"{m.group(1)}.51"
        if host not in seen:
            seen.add(host)
            out.append((host, DEFAULT_PORT))
    return out


_last_ok: dict[str, tuple[GoProNetSource, float]] = {}
GRACE = 45.0   # a camera busy sending a big file can be slow to answer; do not report it as unplugged for that


def _probe(host: str, port: int) -> GoProNetSource | None:
    s = GoProNetSource(host, port)
    try:
        status, body = s._get("/gopro/camera/info", timeout=PROBE_TIMEOUT)
    except (OSError, http.client.HTTPException):
        return None
    if status != 200:
        return None
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
        s._info = data.get("info", data) if isinstance(data, dict) else {}
        model = s._info.get("model_name")
        if model:
            s.name = str(model)
    except ValueError:
        s._info = {}
    return s


def configured_hosts() -> list[tuple[str, int]]:
    from ..config import Config
    out = []
    for entry in Config.load().camera_hosts:
        try:
            out.append(parse_host(str(entry)))
        except ValueError:
            continue
    return out


@register_provider
def detect_net_cameras(extra_roots: list[str] | None = None) -> list[Source]:
    cands = list(dict.fromkeys(usb_candidates() + configured_hosts()))
    if not cands:
        _last_ok.clear()
        return []
    with ThreadPoolExecutor(max_workers=min(4, len(cands))) as ex:
        probed = list(ex.map(lambda c: _probe(*c), cands))
    now, found = time.monotonic(), []
    for (host, port), s in zip(cands, probed):
        key = f"{host}:{port}"
        if s is not None:
            _last_ok[key] = (s, now)
            found.append(s)
        elif key in _last_ok and now - _last_ok[key][1] < GRACE:
            found.append(_last_ok[key][0])
    for key in [k for k in _last_ok if k not in {f"{h}:{p}" for h, p in cands}]:
        del _last_ok[key]
    return found


def diagnose_cameras() -> list[str]:
    """Plain-language lines about camera connections for the 'not showing up' report."""
    lines = []
    usb = usb_candidates()
    cfg = configured_hosts()
    if not usb and not cfg:
        lines.append("Camera over USB: no camera network adapter is visible. Plug the camera in with a USB-C cable and "
                     "switch it on (the camera must be awake). If it still does not appear, try another cable or port.")
    for host, port in list(dict.fromkeys(usb + cfg)):
        s = _probe(host, port)
        where = "USB" if (host, port) in usb else "the address you entered"
        lines.append(f"Camera at {host} (via {where}): " +
                     (f"answering ({s.name or 'GoPro'})." if s else "not answering. Wake it up, or check the address."))
    return lines
