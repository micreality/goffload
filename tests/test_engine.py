# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import threading
from pathlib import Path

import pytest

from goffload import engine
from goffload.engine import (Offloader, build_plan, delete_candidates, delete_from_source,
                             verify_now, InsufficientSpace)
from goffload.sources.base import classify, recording_key, Source, Cap, RemoteFile
from goffload.sources.mounted import MountedCardSource, has_gopro_media
from conftest import make_card


def run(source, catalog, cfg):
    plan = build_plan(source, catalog, cfg)
    off = Offloader(source, catalog, cfg)
    return plan, off, off.run(plan)


# ---------------------------------------------------------------- helpers
def test_classify_and_recording_key():
    assert classify("GX010001.MP4") == "video"
    assert classify("GOPR0003.JPG") == "photo"
    assert classify("GX010001.LRV") == "proxy"
    assert classify("GX010001.THM") == "thumb"
    assert classify("notes.txt") == "other"
    assert recording_key("GX010001.MP4") == recording_key("GX020001.MP4") == "GX0001"
    assert recording_key("GX010001.LRV") == "GX0001"
    assert recording_key("GOPR0003.JPG") == "GOPR0003"


def test_card_detection(card, tmp_path):
    assert has_gopro_media(card)
    assert not has_gopro_media(tmp_path / "empty")


def test_proxy_filter(card):
    src = MountedCardSource(card)
    names = {f.name for f in src.list_files()}
    assert "GX010001.LRV" not in names and "GX010001.THM" in names
    assert "GX010001.LRV" in {f.name for f in src.list_files(include_proxies=True)}


# ---------------------------------------------------------------- copying
def test_full_offload_verified(card, cfg, catalog):
    src = MountedCardSource(card)
    plan, off, rep = run(src, catalog, cfg)
    assert rep.success and len(rep.ok) == len(plan.items) == 6 - 1  # LRV skipped by default
    assert all(r.verified for r in rep.ok)
    # files exist with identical bytes, in a date folder, no stray .part files
    for r in rep.ok:
        assert r.item.dst.read_bytes() == Path(r.item.file.path).read_bytes()
        assert r.item.dst.parent.parent == cfg.library
    assert not list(cfg.library.rglob("*.part"))
    # media is in the catalog by hash; the thumb is not a clip
    assert catalog.stats()["clips"] == 4
    clip = catalog.clips(kind="photo")[0]
    assert len(clip["id"]) == 64 and catalog.local_path(clip["id"]).exists()


def test_rerun_skips_everything(card, cfg, catalog):
    src = MountedCardSource(card)
    run(src, catalog, cfg)
    plan2, _, rep2 = run(src, catalog, cfg)
    assert not plan2.items and len(plan2.skipped) == 5 and rep2.success


def test_reimports_when_library_file_vanished(card, cfg, catalog):
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    victim = rep.ok[0].item.dst
    victim.unlink()
    plan2 = build_plan(src, catalog, cfg)
    assert [i.file.name for i in plan2.items] == [rep.ok[0].item.file.name]


def test_flat_layout(card, cfg, catalog):
    cfg.date_folders = False
    _, _, rep = run(MountedCardSource(card), catalog, cfg)
    assert all(r.item.dst.parent == cfg.library for r in rep.ok)


def test_name_clash_gets_suffix(card, cfg, catalog, tmp_path):
    cfg.date_folders = False
    cfg.library.mkdir(parents=True)
    (cfg.library / "GX010002.MP4").write_bytes(b"someone else's file")
    _, _, rep = run(MountedCardSource(card), catalog, cfg)
    names = {r.item.dst.name for r in rep.ok}
    assert "GX010002_1.MP4" in names
    assert (cfg.library / "GX010002.MP4").read_bytes() == b"someone else's file"


def test_cancel_leaves_no_partial_files_or_catalog_rows(tmp_path, cfg, catalog):
    card = make_card(tmp_path / "big", {f"GX01{i:04d}.MP4": 40_000_000 for i in range(1, 5)})
    src = MountedCardSource(card)
    plan = build_plan(src, catalog, cfg)
    off = Offloader(src, catalog, cfg, on_file=lambda r: None)
    cfg.jobs = 1
    t = threading.Timer(0.05, off.cancel)
    t.start()
    rep = off.run(plan)
    t.join()
    assert rep.cancelled
    assert not list(cfg.library.rglob("*.part"))
    done = {r.item.dst for r in rep.ok}
    on_disk = {p for p in cfg.library.rglob("*.MP4")}
    assert on_disk == done                       # only fully-copied files remain
    assert catalog.stats()["clips"] == len(done)  # catalog agrees
    # resume: a second run finishes only what is missing
    cfg.jobs = 3
    plan2 = build_plan(src, catalog, cfg)
    assert len(plan2.items) == 4 - len(done)
    assert Offloader(src, catalog, cfg).run(plan2).success


def test_size_mismatch_is_reported_not_silently_accepted(tmp_path, cfg, catalog):
    class Liar(MountedCardSource):
        def list_files(self, include_proxies=False):
            fs = super().list_files(include_proxies)
            return [RemoteFile(f.source_id, f.path, f.name, f.size + 10, f.mtime, f.kind) for f in fs]
    card = make_card(tmp_path / "c", {"GX010001.MP4": 100_000})
    _, _, rep = run(Liar(card), catalog, cfg)
    assert len(rep.failed) == 1 and "size mismatch" in rep.failed[0].error
    assert not list(cfg.library.rglob("*.MP4")) and catalog.stats()["clips"] == 0


def test_corruption_detected_by_verify(card, cfg, catalog, monkeypatch):
    real = engine.sha256_file
    monkeypatch.setattr(engine, "sha256_file", lambda p, c=None: "0" * 64 if p.name.startswith("GX010002") else real(p, c))
    _, _, rep = run(MountedCardSource(card), catalog, cfg)
    bad = [r for r in rep.failed]
    assert len(bad) == 1 and "checksum" in bad[0].error
    assert not any(p.name.startswith("GX010002") for p in cfg.library.rglob("*"))


def test_insufficient_space(card, cfg, catalog, monkeypatch):
    import shutil, collections
    U = collections.namedtuple("U", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: U(10, 10, 1000))
    src = MountedCardSource(card)
    with pytest.raises(InsufficientSpace):
        Offloader(src, catalog, cfg).run(build_plan(src, catalog, cfg))
    assert not list(cfg.library.rglob("*.MP4"))


def test_two_jobs_never_copy_same_file_twice(card, cfg, catalog):
    src = MountedCardSource(card)
    p1, p2 = build_plan(src, catalog, cfg), build_plan(src, catalog, cfg)
    out = {}
    def go(name, plan):
        out[name] = Offloader(src, catalog, cfg).run(plan)
    ts = [threading.Thread(target=go, args=(n, p)) for n, p in (("a", p1), ("b", p2))]
    [t.start() for t in ts]; [t.join() for t in ts]
    # whichever job won each file, the library holds exactly one copy of each,
    # byte-identical to the card, with no ".part" or "_1" leftovers
    names = sorted(p.name for p in cfg.library.rglob("*") if p.is_file())
    assert names == sorted(f.name for f in src.list_files())
    for p in cfg.library.rglob("*"):
        if p.is_file():
            assert p.read_bytes() == (card / "DCIM/100GOPRO" / p.name).read_bytes()
    assert catalog.stats()["clips"] == 4


def test_inflight_lock_blocks_duplicate_copy(card, cfg, catalog):
    src = MountedCardSource(card)
    plan = build_plan(src, catalog, cfg)
    busy = plan.items[0].file
    engine._inflight.add(busy.key)
    try:
        rep = Offloader(src, catalog, cfg).run(plan)
    finally:
        engine._inflight.discard(busy.key)
    blocked = [r for r in rep.failed if r.item.file.key == busy.key]
    assert len(blocked) == 1 and "already being copied" in blocked[0].error
    assert not (plan.items[0].dst).exists()
    assert len(rep.ok) == len(plan.items) - 1


# ---------------------------------------------------------------- delete review
def test_delete_review_groups_chapters_and_proxies(card, cfg, catalog):
    cfg.include_proxies = True
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    cands = {c.recording: c for c in delete_candidates(src, rep)}
    assert set(cands) == {"GX0001", "GX0002", "GOPR0003"}
    assert sorted(f.name for f in cands["GX0001"].files) == [
        "GX010001.LRV", "GX010001.MP4", "GX010001.THM", "GX020001.MP4"]
    assert all(c.verified for c in cands.values())


def test_delete_only_selected_and_only_verified(card, cfg, catalog):
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    cands = delete_candidates(src, rep)
    chosen = [c for c in cands if c.recording == "GX0002"]
    deleted, errors = delete_from_source(src, chosen, confirmed=True)
    assert deleted == 1 and not errors
    left = {f.name for f in src.list_files(include_proxies=True)}
    assert "GX010002.MP4" not in left and "GX010001.MP4" in left and "GOPR0003.JPG" in left
    # library copies are untouched
    assert catalog.stats()["clips"] == 4


def test_unverified_or_new_files_are_locked(card, cfg, catalog):
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    make_card(card, {"GX010009.MP4": 1000})           # recorded after the offload
    locked = [c for c in delete_candidates(src, rep) if c.recording == "GX0009"][0]
    assert not locked.verified and "not copied" in locked.reason
    deleted, errors = delete_from_source(src, [locked], confirmed=True)
    assert deleted == 0 and errors and (card / "DCIM/100GOPRO/GX010009.MP4").exists()


def test_verify_off_then_verify_now_unlocks(card, cfg, catalog):
    cfg.verify = False
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    assert not any(c.verified for c in delete_candidates(src, rep))
    assert verify_now(catalog, rep) == len(rep.ok)
    assert all(c.verified for c in delete_candidates(src, rep))


def test_delete_refuses_paths_outside_card(card, tmp_path):
    src = MountedCardSource(card)
    outside = tmp_path / "precious.mp4"
    outside.write_bytes(b"x")
    f = RemoteFile(src.id, str(outside), "precious.mp4", 1, 0, "video")
    with pytest.raises(PermissionError):
        src.delete(f)
    assert outside.exists()


def test_source_without_delete_capability_offers_nothing(card, cfg, catalog):
    class ReadOnly(MountedCardSource):
        caps = Cap.FAST
    src = ReadOnly(card)
    _, _, rep = run(src, catalog, cfg)
    assert delete_candidates(src, rep) == []


def test_delete_refuses_without_confirmation(card, cfg, catalog):
    src = MountedCardSource(card)
    _, _, rep = run(src, catalog, cfg)
    cands = delete_candidates(src, rep)
    with pytest.raises(PermissionError):
        delete_from_source(src, cands)
    assert {f.name for f in src.list_files(include_proxies=True)} >= {"GX010001.MP4", "GX010002.MP4"}
