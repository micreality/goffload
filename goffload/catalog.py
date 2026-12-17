# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""SQLite catalog of everything imported.

Design notes (so cross-machine sync can be added without a rewrite):
  * a clip's id is the SHA-256 of its bytes, so the same clip is recognised on
    every machine regardless of file name
  * every user edit (rating, notes, tags, bookmarks, shoots) is also appended to
    an `events` log with a timestamp and this machine's device id
  * `locations` records which machine / path holds each clip
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS clips(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL,
  kind TEXT NOT NULL, recording TEXT,
  captured_at REAL,
  duration REAL, width INTEGER, height INTEGER, fps REAL, codec TEXT,
  rating INTEGER NOT NULL DEFAULT 0,
  flag TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  shoot_id TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS clips_rec ON clips(recording);
CREATE INDEX IF NOT EXISTS clips_cap ON clips(captured_at);
CREATE TABLE IF NOT EXISTS locations(
  clip_id TEXT NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
  device_id TEXT NOT NULL, path TEXT NOT NULL,
  source TEXT, verified INTEGER NOT NULL DEFAULT 0, imported_at REAL NOT NULL,
  PRIMARY KEY(clip_id, device_id, path)
);
CREATE TABLE IF NOT EXISTS imports(
  key TEXT PRIMARY KEY, clip_id TEXT, path TEXT NOT NULL, sha256 TEXT, imported_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tags(
  clip_id TEXT NOT NULL REFERENCES clips(id) ON DELETE CASCADE, tag TEXT NOT NULL,
  PRIMARY KEY(clip_id, tag)
);
CREATE TABLE IF NOT EXISTS bookmarks(
  id TEXT PRIMARY KEY,
  clip_id TEXT NOT NULL REFERENCES clips(id) ON DELETE CASCADE,
  t_start REAL NOT NULL, t_end REAL,
  label TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  origin TEXT NOT NULL DEFAULT 'user',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS shoots(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, parent_id TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL, device_id TEXT NOT NULL,
  entity TEXT NOT NULL, entity_id TEXT NOT NULL, field TEXT NOT NULL, value TEXT
);
"""

USER_FIELDS = {"rating", "flag", "notes", "shoot_id"}
MEDIA_FIELDS = {"duration", "width", "height", "fps", "codec", "captured_at"}


class Catalog:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()
        self.device_id = self._get_device_id()

    # ---------- plumbing ----------
    def close(self) -> None:
        with self._lock:
            self._db.close()

    def snapshot(self, dest: Path | str) -> None:
        """Consistent copy of the whole catalog (safe while the app is running)."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        out = sqlite3.connect(str(dest))
        try:
            with self._lock:
                self._db.backup(out)
        finally:
            out.close()

    def _get_device_id(self) -> str:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key='device_id'").fetchone()
            if row:
                return row["value"]
            did = uuid.uuid4().hex
            self._db.execute("INSERT INTO meta(key,value) VALUES('device_id',?)", (did,))
            self._db.commit()
            return did

    def _emit(self, entity: str, entity_id: str, field: str, value: Any) -> None:
        self._db.execute(
            "INSERT INTO events(ts,device_id,entity,entity_id,field,value) VALUES(?,?,?,?,?,?)",
            (time.time(), self.device_id, entity, entity_id, field, json.dumps(value)),
        )

    def _rows(self, sql: str, args: Iterable = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, tuple(args)).fetchall()]

    def _one(self, sql: str, args: Iterable = ()) -> dict | None:
        rows = self._rows(sql, args)
        return rows[0] if rows else None

    # ---------- imports ----------
    def find_import(self, key: str) -> dict | None:
        return self._one("SELECT * FROM imports WHERE key=?", (key,))

    def record_import(self, *, key: str, name: str, size: int, mtime: float, kind: str,
                      recording: str, sha256: str, dest: Path, source: str,
                      verified: bool, is_media: bool = True) -> str | None:
        """Register a copied file. Non-media sidecars (thumbs, proxies) only get an
        `imports` row so they are not copied twice."""
        now = time.time()
        with self._lock:
            clip_id = sha256 if is_media else None
            if is_media:
                exists = self._db.execute("SELECT 1 FROM clips WHERE id=?", (clip_id,)).fetchone()
                if not exists:
                    self._db.execute(
                        "INSERT INTO clips(id,name,size,mtime,kind,recording,captured_at,created_at,updated_at)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (clip_id, name, size, mtime, kind, recording, mtime, now, now))
                    self._emit("clip", clip_id, "add", {"name": name, "size": size, "kind": kind})
                self._db.execute(
                    "INSERT OR REPLACE INTO locations(clip_id,device_id,path,source,verified,imported_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (clip_id, self.device_id, str(dest), source, int(verified), now))
            self._db.execute(
                "INSERT OR REPLACE INTO imports(key,clip_id,path,sha256,imported_at) VALUES(?,?,?,?,?)",
                (key, clip_id, str(dest), sha256, now))
            self._db.commit()
        return clip_id

    def mark_verified(self, clip_id: str, path: str, verified: bool = True) -> None:
        with self._lock:
            self._db.execute("UPDATE locations SET verified=? WHERE clip_id=? AND device_id=? AND path=?",
                             (int(verified), clip_id, self.device_id, path))
            self._db.commit()

    # ---------- clips ----------
    def get_clip(self, clip_id: str) -> dict | None:
        return self._one("SELECT * FROM clips WHERE id=?", (clip_id,))

    def clips(self, *, shoot_id: str | None = None, day: str | None = None, kind: str | None = None,
              min_rating: int = 0, tag: str | None = None, text: str | None = None,
              order: str = "captured_at DESC", limit: int | None = None) -> list[dict]:
        sql = ["SELECT c.* FROM clips c"]
        where, args = [], []
        if tag:
            sql.append("JOIN tags t ON t.clip_id=c.id")
            where.append("t.tag=?")
            args.append(tag)
        if shoot_id:
            where.append("c.shoot_id=?")
            args.append(shoot_id)
        if day:
            where.append("date(c.captured_at,'unixepoch','localtime')=?")
            args.append(day)
        if kind:
            where.append("c.kind=?")
            args.append(kind)
        if min_rating:
            where.append("c.rating>=?")
            args.append(min_rating)
        if text:
            where.append("(c.name LIKE ? OR c.notes LIKE ?)")
            args += [f"%{text}%", f"%{text}%"]
        if where:
            sql.append("WHERE " + " AND ".join(where))
        allowed = {"captured_at DESC", "captured_at ASC", "name ASC", "size DESC", "rating DESC"}
        sql.append("ORDER BY " + (order if order in allowed else "captured_at DESC"))
        if limit:
            sql.append(f"LIMIT {int(limit)}")
        return self._rows(" ".join(sql), args)

    def days(self) -> list[dict]:
        return self._rows(
            "SELECT date(captured_at,'unixepoch','localtime') AS day, COUNT(*) AS n, SUM(size) AS bytes"
            " FROM clips GROUP BY day ORDER BY day DESC")

    def set_media_info(self, clip_id: str, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in MEDIA_FIELDS}
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE clips SET {sets} WHERE id=?", (*fields.values(), clip_id))
            self._db.commit()

    def set_field(self, clip_id: str, field: str, value: Any) -> None:
        if field not in USER_FIELDS:
            raise ValueError(f"not an editable field: {field}")
        with self._lock:
            self._db.execute(f"UPDATE clips SET {field}=?, updated_at=? WHERE id=?",
                             (value, time.time(), clip_id))
            self._emit("clip", clip_id, field, value)
            self._db.commit()

    # ---------- locations ----------
    def locations(self, clip_id: str) -> list[dict]:
        return self._rows("SELECT * FROM locations WHERE clip_id=?", (clip_id,))

    def local_path(self, clip_id: str) -> Path | None:
        for loc in self.locations(clip_id):
            if loc["device_id"] == self.device_id and Path(loc["path"]).exists():
                return Path(loc["path"])
        return None

    def missing_files(self) -> list[dict]:
        """Locations on this machine whose file has disappeared."""
        return [r for r in self._rows("SELECT * FROM locations WHERE device_id=?", (self.device_id,))
                if not Path(r["path"]).exists()]

    # ---------- tags ----------
    def tags(self, clip_id: str) -> list[str]:
        return [r["tag"] for r in self._rows("SELECT tag FROM tags WHERE clip_id=? ORDER BY tag", (clip_id,))]

    def add_tag(self, clip_id: str, tag: str) -> None:
        tag = tag.strip().lower()
        if not tag:
            return
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO tags(clip_id,tag) VALUES(?,?)", (clip_id, tag))
            self._emit("clip", clip_id, "tag+", tag)
            self._db.commit()

    def remove_tag(self, clip_id: str, tag: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM tags WHERE clip_id=? AND tag=?", (clip_id, tag.strip().lower()))
            self._emit("clip", clip_id, "tag-", tag.strip().lower())
            self._db.commit()

    # ---------- bookmarks ----------
    def bookmarks(self, clip_id: str) -> list[dict]:
        return self._rows("SELECT * FROM bookmarks WHERE clip_id=? ORDER BY t_start", (clip_id,))

    def add_bookmark(self, clip_id: str, t_start: float, *, t_end: float | None = None, label: str = "",
                     color: str = "", note: str = "", origin: str = "user") -> str:
        bid = uuid.uuid4().hex
        with self._lock:
            self._db.execute(
                "INSERT INTO bookmarks(id,clip_id,t_start,t_end,label,color,note,origin,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (bid, clip_id, t_start, t_end, label, color, note, origin, time.time()))
            self._emit("bookmark", bid, "add", {"clip": clip_id, "t": t_start, "label": label})
            self._db.commit()
        return bid

    def update_bookmark(self, bid: str, **fields: Any) -> None:
        allowed = {"t_start", "t_end", "label", "color", "note"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._db.execute(f"UPDATE bookmarks SET {sets} WHERE id=?", (*fields.values(), bid))
            for k, v in fields.items():
                self._emit("bookmark", bid, k, v)
            self._db.commit()

    def delete_bookmark(self, bid: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM bookmarks WHERE id=?", (bid,))
            self._emit("bookmark", bid, "delete", True)
            self._db.commit()

    # ---------- shoots (folders / trips) ----------
    def shoots(self) -> list[dict]:
        return self._rows(
            "SELECT s.*, (SELECT COUNT(*) FROM clips c WHERE c.shoot_id=s.id) AS n"
            " FROM shoots s ORDER BY s.name COLLATE NOCASE")

    def create_shoot(self, name: str, parent_id: str | None = None) -> str:
        sid = uuid.uuid4().hex
        with self._lock:
            self._db.execute("INSERT INTO shoots(id,name,parent_id,created_at) VALUES(?,?,?,?)",
                             (sid, name.strip(), parent_id, time.time()))
            self._emit("shoot", sid, "add", {"name": name.strip(), "parent": parent_id})
            self._db.commit()
        return sid

    def rename_shoot(self, sid: str, name: str) -> None:
        with self._lock:
            self._db.execute("UPDATE shoots SET name=? WHERE id=?", (name.strip(), sid))
            self._emit("shoot", sid, "name", name.strip())
            self._db.commit()

    def delete_shoot(self, sid: str) -> None:
        """Clips stay in the library; they just leave the shoot."""
        with self._lock:
            self._db.execute("UPDATE clips SET shoot_id=NULL WHERE shoot_id=?", (sid,))
            self._db.execute("DELETE FROM shoots WHERE id=?", (sid,))
            self._emit("shoot", sid, "delete", True)
            self._db.commit()

    # ---------- sync support ----------
    def events_since(self, last_id: int = 0) -> list[dict]:
        return self._rows("SELECT * FROM events WHERE id>? ORDER BY id", (last_id,))

    def stats(self) -> dict:
        row = self._one("SELECT COUNT(*) AS clips, COALESCE(SUM(size),0) AS bytes FROM clips") or {}
        return {"clips": row.get("clips", 0), "bytes": row.get("bytes", 0)}
