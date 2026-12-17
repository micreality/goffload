# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
"""Offload engine: plan -> parallel verified copy -> catalog -> delete review.

Nothing here knows about GTK or about where files come from; it only talks to
the Source interface and the Catalog."""
from __future__ import annotations

import errno
import fcntl
import hashlib
import os
import queue
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .catalog import Catalog
from .config import Config, data_dir
from .mounts import NotMounted, require_mounted  # noqa: F401  (NotMounted re-exported)
from .sources.base import MEDIA_KINDS, Cap, RemoteFile, Source

CHUNK = 8 * 1024 * 1024
PIPELINE_DEPTH = 4            # chunks in flight between the reader and the writer (32 MB)
_inflight_lock = threading.Lock()
_inflight: set[str] = set()   # keys being copied right now, across all sources/jobs


class Cancelled(Exception):
    pass


class InsufficientSpace(Exception):
    pass


# ---------------------------------------------------------------- progress
class Progress:
    """Thread-safe byte counter with a smoothed speed estimate."""

    def __init__(self, total: int):
        self.total = total
        self.done = 0
        self.t0 = time.monotonic()
        self._lock = threading.Lock()
        self._last_t, self._last_done, self._rate = self.t0, 0, 0.0

    def add(self, n: int) -> None:
        with self._lock:
            self.done += n

    def snapshot(self) -> dict:
        with self._lock:
            now = time.monotonic()
            dt = now - self._last_t
            if dt >= 0.5:
                inst = (self.done - self._last_done) / dt
                self._rate = inst if self._rate == 0 else 0.7 * self._rate + 0.3 * inst
                self._last_t, self._last_done = now, self.done
            remaining = self.total - self.done
            eta = remaining / self._rate if self._rate > 1 else None
            return {"done": self.done, "total": self.total, "rate": self._rate, "eta": eta,
                    "fraction": (self.done / self.total) if self.total else 1.0}


# ---------------------------------------------------------------- planning
@dataclass
class PlanItem:
    file: RemoteFile
    dst: Path


@dataclass
class Plan:
    items: list[PlanItem] = field(default_factory=list)
    skipped: list[RemoteFile] = field(default_factory=list)
    total_files: int = 0

    @property
    def total_bytes(self) -> int:
        return sum(i.file.size for i in self.items)


def _unique(dst: Path, taken: set[Path]) -> Path:
    cand, n = dst, 1
    while cand.exists() or cand in taken:
        cand = dst.with_name(f"{dst.stem}_{n}{dst.suffix}")
        n += 1
    return cand


def build_plan(source: Source, catalog: Catalog, cfg: Config,
               only_recordings: set[str] | None = None) -> Plan:
    """What would be copied. `only_recordings` limits it to the chosen recordings
    (all their files: chapters, thumbnail, optional proxy); None means everything."""
    files = source.list_files(include_proxies=cfg.include_proxies)
    if only_recordings is not None:
        files = [f for f in files if f.recording in only_recordings]
    plan = Plan(total_files=len(files))
    taken: set[Path] = set()
    for f in files:
        prior = catalog.find_import(f.key)
        if prior and Path(prior["path"]).exists():
            plan.skipped.append(f)
            continue
        folder = cfg.library
        if cfg.date_folders:
            folder = folder / datetime.fromtimestamp(f.mtime).strftime("%Y-%m-%d")
        dst = _unique(folder / f.name, taken)
        taken.add(dst)
        plan.items.append(PlanItem(f, dst))
    return plan


def check_space(plan: Plan, library: Path, mountpoint: str | None = None) -> None:
    require_mounted(library, mountpoint=mountpoint or None, what="library folder")
    probe = library
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free = shutil.disk_usage(probe).free
    need = int(plan.total_bytes * 1.02) + 64 * 1024 * 1024
    if free < need:
        raise InsufficientSpace(
            f"Need about {need/1e9:.1f} GB free in {probe} but only {free/1e9:.1f} GB is available.")


# ---------------------------------------------------------------- copying
def sha256_file(path: Path, cancel: threading.Event | None = None) -> str:
    """Hash a file by reading it back from storage (not from the page cache, so a bad write is caught)."""
    h = hashlib.sha256()
    buf = bytearray(CHUNK)
    view = memoryview(buf)
    with open(path, "rb", buffering=0) as f:
        if hasattr(os, "posix_fadvise"):
            try:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_SEQUENTIAL)
            except OSError:
                pass
        while True:
            n = f.readinto(buf)
            if not n:
                break
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            h.update(view[:n])
    return h.hexdigest()


@dataclass
class CopyResult:
    item: PlanItem
    sha256: str = ""
    verified: bool = False
    error: str = ""
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return not self.error and not self.cancelled and bool(self.sha256)


_read_locks: dict[str, threading.Lock] = {}
_read_locks_guard = threading.Lock()


def _read_lock(source: Source) -> threading.Lock | None:
    """A memory card is fastest when one file is read straight through at a time; several readers make the
    card seek and slow everyone down. Other sources (network, NAS) are allowed to read in parallel."""
    if not source.caps & Cap.REMOVABLE:
        return None
    with _read_locks_guard:
        return _read_locks.setdefault(source.id, threading.Lock())


def _pipelined_copy(fi, fo, h, size: int, progress: Progress, cancel: threading.Event) -> None:
    """Read in this thread while another thread hashes and writes, so the card never waits on the disk."""
    q: queue.Queue = queue.Queue(maxsize=PIPELINE_DEPTH)
    failure: list[BaseException] = []

    def writer() -> None:
        try:
            while (chunk := q.get()) is not None:
                if failure:
                    continue                       # keep draining so the reader never blocks
                h.update(chunk)
                fo.write(chunk)
                progress.add(len(chunk))
        except BaseException as e:  # noqa: BLE001
            failure.append(e)
            while q.get() is not None:             # unblock the reader
                pass

    t = threading.Thread(target=writer, daemon=True, name="goffload-writer")
    t.start()
    try:
        while not failure:
            chunk = fi.read(CHUNK)
            if not chunk:
                break
            if cancel.is_set():
                raise Cancelled()
            q.put(chunk)
    finally:
        q.put(None)
        t.join()
    if failure:
        raise failure[0]


def copy_one(source: Source, item: PlanItem, verify: bool, progress: Progress,
             cancel: threading.Event) -> CopyResult:
    f, dst = item.file, item.dst
    tmp = dst.with_name(dst.name + ".part")
    res = CopyResult(item)
    lock = _read_lock(source)
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        if lock:
            lock.acquire()
        try:
            with source.open(f) as fi, open(tmp, "wb") as fo:
                if hasattr(os, "posix_fadvise"):
                    try:
                        os.posix_fadvise(fi.fileno(), 0, 0, os.POSIX_FADV_SEQUENTIAL)
                    except (OSError, AttributeError, ValueError):
                        pass
                if hasattr(os, "posix_fallocate") and f.size > 0:
                    try:                              # reserve the space up front: less fragmentation, fails early when full
                        os.posix_fallocate(fo.fileno(), 0, f.size)
                    except OSError as e:
                        if e.errno == errno.ENOSPC:
                            raise
                _pipelined_copy(fi, fo, h, f.size, progress, cancel)
                fo.flush()
                os.ftruncate(fo.fileno(), fo.tell())   # drop any unused reserved tail
                # the card is free for the next file now; flushing to disk and checking happen alongside it
                if lock:
                    lock.release()
                    lock = None
                os.fsync(fo.fileno())
        finally:
            if lock:
                lock.release()
        if tmp.stat().st_size != f.size:
            raise IOError(f"size mismatch: card says {f.size}, copied {tmp.stat().st_size}")
        digest = h.hexdigest()
        if verify:
            if sha256_file(tmp, cancel) != digest:
                raise IOError("checksum mismatch after copy")
            res.verified = True
        os.utime(tmp, (f.mtime, f.mtime))
        os.replace(tmp, dst)
        res.sha256 = digest
    except Cancelled:
        res.cancelled = True
        tmp.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 - report every failure per file
        res.error = str(e) or type(e).__name__
        tmp.unlink(missing_ok=True)
    return res


@dataclass
class Report:
    results: list[CopyResult] = field(default_factory=list)
    skipped: int = 0
    cancelled: bool = False
    elapsed: float = 0.0
    total_bytes: int = 0

    @property
    def ok(self) -> list[CopyResult]:
        return [r for r in self.results if r.ok]

    @property
    def failed(self) -> list[CopyResult]:
        return [r for r in self.results if r.error]

    @property
    def success(self) -> bool:
        return not self.failed and not self.cancelled


class Offloader:
    def __init__(self, source: Source, catalog: Catalog, cfg: Config, on_file=None):
        self.source, self.catalog, self.cfg = source, catalog, cfg
        self.on_file = on_file          # callback(CopyResult) from worker threads
        self.cancel_event = threading.Event()
        self.progress = Progress(0)

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self, plan: Plan) -> Report:
        t0 = time.monotonic()
        report = Report(skipped=len(plan.skipped), total_bytes=plan.total_bytes)
        self.progress = Progress(plan.total_bytes)
        if not plan.items:
            return report
        check_space(plan, self.cfg.library, self.cfg.library_mountpoint)

        def job(item: PlanItem) -> CopyResult:
            key = item.file.key
            with _inflight_lock:
                if key in _inflight:  # another job (maybe another source) has this file
                    return CopyResult(item, error="already being copied by another job")
                _inflight.add(key)
            try:
                return copy_one(self.source, item, self.cfg.verify, self.progress, self.cancel_event)
            finally:
                with _inflight_lock:
                    _inflight.discard(key)

        with ThreadPoolExecutor(max_workers=max(1, self.cfg.jobs)) as ex:
            futs = [ex.submit(job, it) for it in plan.items]
            for fut in as_completed(futs):
                r = fut.result()
                if r.ok:
                    self._record(r)
                report.results.append(r)
                if self.on_file:
                    try:
                        self.on_file(r)
                    except Exception:  # noqa: BLE001 - a UI callback must not kill the copy
                        pass
        report.cancelled = self.cancel_event.is_set()
        report.elapsed = time.monotonic() - t0
        return report

    def _record(self, r: CopyResult) -> None:
        f = r.item.file
        self.catalog.record_import(
            key=f.key, name=f.name, size=f.size, mtime=f.mtime, kind=f.kind, recording=f.recording,
            sha256=r.sha256, dest=r.item.dst, source=self.source.id, verified=r.verified,
            is_media=f.kind in MEDIA_KINDS)


# ---------------------------------------------------------------- delete review
@dataclass
class DeleteCandidate:
    recording: str
    files: list[RemoteFile]
    verified: bool            # every media file in the group was hash-verified
    reason: str = ""          # why it is locked, when it is

    @property
    def bytes(self) -> int:
        return sum(f.size for f in self.files)


def delete_candidates(source: Source, report: Report) -> list[DeleteCandidate]:
    """Group everything on the card by recording. A group may only be deleted
    when every media file in it was copied AND verified in this session."""
    if not source.caps & Cap.DELETE:
        return []
    verified_keys = {r.item.file.key for r in report.ok if r.verified}
    imported_keys = {r.item.file.key for r in report.ok}
    groups: dict[str, list[RemoteFile]] = {}
    for f in source.list_files(include_proxies=True):
        groups.setdefault(f.recording, []).append(f)
    out = []
    for rec, files in sorted(groups.items()):
        media = [f for f in files if f.kind in MEDIA_KINDS]
        unverified = [f.name for f in media if f.key not in verified_keys]
        reason = ""
        if unverified:
            not_copied = [f.name for f in media if f.key not in imported_keys]
            reason = (f"{len(not_copied)} file(s) not copied this session" if not_copied
                      else "copy was not verified")
        out.append(DeleteCandidate(rec, files, verified=not unverified and bool(media), reason=reason))
    return out


def delete_candidates_from_catalog(source: Source, catalog: Catalog) -> list[DeleteCandidate]:
    """Same review as `delete_candidates`, but derived from the catalog instead
    of an in-memory report, so it works any time later (for example when you
    open the app after the background service imported the card).

    A card file is only deletable if the catalog says it was imported, the copy
    is flagged verified, and that copy still exists on disk right now."""
    if not source.caps & Cap.DELETE:
        return []
    groups: dict[str, list[RemoteFile]] = {}
    for f in source.list_files(include_proxies=True):
        groups.setdefault(f.recording, []).append(f)
    out = []
    for rec, files in sorted(groups.items()):
        media = [f for f in files if f.kind in MEDIA_KINDS]
        problems = []
        for f in media:
            imp = catalog.find_import(f.key)
            if not imp or not imp["clip_id"]:
                problems.append(f"{f.name} not imported")
                continue
            ok = any(loc["verified"] and loc["path"] == imp["path"] and Path(loc["path"]).exists()
                     and loc["device_id"] == catalog.device_id
                     for loc in catalog.locations(imp["clip_id"]))
            if not ok:
                problems.append(f"{f.name} copy not verified")
        out.append(DeleteCandidate(rec, files, verified=bool(media) and not problems,
                                   reason="; ".join(problems[:2])))
    return out


@contextmanager
def source_lock(source: Source):
    """Cross-process lock so the background service and the app never offload
    the same card at once. Yields True if acquired."""
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha1(source.id.encode()).hexdigest()[:16]
    fh = open(d / f"lock-{name}", "w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        fh.close()   # closing releases the flock


def delete_from_source(source: Source, candidates: list[DeleteCandidate], *,
                       confirmed: bool = False) -> tuple[int, list[str]]:
    """Delete the chosen groups. Refuses any group that is not verified, and refuses everything unless the caller
    says the user has just confirmed it (confirmed=True). Nothing in the app calls this without asking first."""
    if not confirmed:
        raise PermissionError("Deleting from a card needs the user's confirmation first.")
    deleted, errors = 0, []
    for c in candidates:
        if not c.verified:
            errors.append(f"{c.recording}: refused ({c.reason or 'not verified'})")
            continue
        for f in c.files:
            try:
                source.delete(f)
                deleted += 1
            except Exception as e:  # noqa: BLE001
                errors.append(f"{f.name}: {e}")
    return deleted, errors


def verify_now(catalog: Catalog, report: Report, cancel: threading.Event | None = None) -> int:
    """For runs done with verification off: re-hash the destination copies so the
    delete review can unlock them. Returns the number verified."""
    n = 0
    for r in report.ok:
        if r.verified:
            n += 1
            continue
        if sha256_file(r.item.dst, cancel) == r.sha256:
            r.verified = True
            if r.item.file.kind in MEDIA_KINDS:
                catalog.mark_verified(r.sha256, str(r.item.dst))
            n += 1
    return n
