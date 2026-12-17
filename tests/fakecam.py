# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""A stand-in for a GoPro's HTTP server (Open GoPro API), for tests. It can also misbehave:
drop the connection part-way through a download, or ignore Range requests."""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeCamera:
    def __init__(self, files: dict[str, bytes], folder: str = "100GOPRO", model: str = "HERO13 Black",
                 drop_after: int | None = None, support_range: bool = True, thumb: bytes | None = None):
        self.files, self.folder, self.model = files, folder, model
        self.drop_after, self.support_range, self.thumb = drop_after, support_range, thumb
        self.drops_left = 1 if drop_after else 0
        self.requests: list[str] = []
        cam = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # quiet
                pass

            def _send(self, code, body=b"", ctype="application/json", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                cam.requests.append(self.path)
                path = self.path
                if path.startswith("/gopro/camera/info"):
                    return self._send(200, json.dumps({"info": {"model_name": cam.model, "serial_number": "C3461324998059"}}).encode())
                if path.startswith("/gopro/media/list"):
                    fs = [{"n": n, "cre": "1700000000", "mod": "1700000100", "s": str(len(b))} for n, b in cam.files.items()]
                    fs.append({"n": "GX010001.LRV", "cre": "1", "mod": "1", "s": "10"})
                    return self._send(200, json.dumps({"id": "1", "media": [{"d": cam.folder, "fs": fs}]}).encode())
                if path.startswith("/gopro/media/thumbnail"):
                    if cam.thumb:
                        return self._send(200, cam.thumb, "image/jpeg")
                    return self._send(404)
                if path.startswith("/videos/DCIM/"):
                    name = path.rsplit("/", 1)[-1].replace("%20", " ")
                    data = cam.files.get(name)
                    if data is None:
                        return self._send(404)
                    start, code, extra = 0, 200, {}
                    rng = self.headers.get("Range")
                    if rng and cam.support_range:
                        start = int(rng.split("=")[1].split("-")[0])
                        code = 206
                        extra = {"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"}
                    body = data[start:]
                    self.send_response(code)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(body)))
                    for k, v in extra.items():
                        self.send_header(k, v)
                    self.end_headers()
                    if cam.drops_left and start == 0 and len(body) > (cam.drop_after or 0):
                        cam.drops_left -= 1
                        self.wfile.write(body[: cam.drop_after])
                        self.wfile.flush()
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)   # the camera gives up mid-file
                        return
                    self.wfile.write(body)
                    return
                self._send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()
