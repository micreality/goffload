# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import pytest

from goffload.catalog import Catalog


def add(cat, sha="a" * 64, name="GX010001.MP4", mtime=1_700_000_000.0):
    return cat.record_import(key=f"{name}|1|{int(mtime)}", name=name, size=1, mtime=mtime, kind="video",
                             recording="GX0001", sha256=sha, dest=f"/tmp/{name}", source="card:/x", verified=True)


def test_clip_id_is_hash_and_duplicates_merge(catalog):
    a = add(catalog)
    b = add(catalog, name="renamed.MP4")     # same bytes, different name -> same clip
    assert a == b == "a" * 64 and catalog.stats()["clips"] == 1
    assert len(catalog.locations(a)) == 2


def test_device_id_is_stable(tmp_path):
    c1 = Catalog(tmp_path / "x.db"); d = c1.device_id; c1.close()
    c2 = Catalog(tmp_path / "x.db"); assert c2.device_id == d; c2.close()


def test_user_edits_are_logged_for_sync(catalog):
    cid = add(catalog)
    catalog.set_field(cid, "rating", 4)
    catalog.add_tag(cid, " Surf ")
    bid = catalog.add_bookmark(cid, 12.5, label="big wave")
    catalog.update_bookmark(bid, note="nice")
    ev = catalog.events_since(0)
    fields = [(e["entity"], e["field"]) for e in ev]
    assert ("clip", "rating") in fields and ("clip", "tag+") in fields
    assert ("bookmark", "add") in fields and ("bookmark", "note") in fields
    assert all(e["device_id"] == catalog.device_id for e in ev)
    assert catalog.events_since(ev[-1]["id"]) == []


def test_rejects_unknown_field(catalog):
    cid = add(catalog)
    with pytest.raises(ValueError):
        catalog.set_field(cid, "name; DROP TABLE clips", "x")


def test_filters_and_shoots(catalog):
    a = add(catalog, sha="a" * 64, name="A.MP4", mtime=1_700_000_000)
    b = add(catalog, sha="b" * 64, name="B.MP4", mtime=1_700_100_000)
    catalog.set_field(a, "rating", 5)
    catalog.add_tag(a, "moab")
    s = catalog.create_shoot("Moab trip")
    catalog.set_field(b, "shoot_id", s)
    assert [c["id"] for c in catalog.clips(min_rating=5)] == [a]
    assert [c["id"] for c in catalog.clips(tag="moab")] == [a]
    assert [c["id"] for c in catalog.clips(shoot_id=s)] == [b]
    assert [c["id"] for c in catalog.clips(text="A.M")] == [a]
    assert catalog.shoots()[0]["n"] == 1
    catalog.delete_shoot(s)
    assert catalog.get_clip(b)["shoot_id"] is None and catalog.stats()["clips"] == 2


def test_bookmarks_sorted_and_cascade(catalog):
    cid = add(catalog)
    catalog.add_bookmark(cid, 30.0, label="late")
    catalog.add_bookmark(cid, 5.0, t_end=9.0, label="early")
    assert [b["label"] for b in catalog.bookmarks(cid)] == ["early", "late"]
    bid = catalog.bookmarks(cid)[0]["id"]
    catalog.delete_bookmark(bid)
    assert len(catalog.bookmarks(cid)) == 1


def test_missing_files_detected(catalog, tmp_path):
    real = tmp_path / "here.mp4"; real.write_bytes(b"x")
    catalog.record_import(key="k1", name="here.mp4", size=1, mtime=1, kind="video", recording="R",
                          sha256="c" * 64, dest=real, source="s", verified=True)
    catalog.record_import(key="k2", name="gone.mp4", size=1, mtime=1, kind="video", recording="R2",
                          sha256="d" * 64, dest=tmp_path / "gone.mp4", source="s", verified=True)
    assert [m["path"] for m in catalog.missing_files()] == [str(tmp_path / "gone.mp4")]
