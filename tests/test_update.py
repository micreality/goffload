# SPDX-License-Identifier: MIT
# Copyright (c) 2026 micreality
import subprocess

import pytest

from goffload import update


def git(cwd, *a):
    subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": str(cwd)})


@pytest.fixture
def repos(tmp_path, monkeypatch):
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, capture_output=True)
    (work / "install.sh").write_text("#!/bin/bash\necho ran > \"$(dirname \"$0\")/installed.flag\"\n")
    git(work, "add", "-A"); git(work, "commit", "-qm", "first"); git(work, "push", "-q", "origin", "HEAD:main")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    monkeypatch.setenv("GOFFLOAD_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    update.source_file().write_text(str(clone))
    return work, clone


def publish(work, msg):
    (work / "f.txt").write_text(msg)
    git(work, "add", "-A"); git(work, "commit", "-qm", msg); git(work, "push", "-q", "origin", "HEAD:main")


def test_up_to_date_then_update_available(repos):
    work, clone = repos
    assert update.source_dir() == clone
    assert update.check().available is False
    publish(work, "Faster imports")
    info = update.check()
    assert info.available and info.behind == 1 and info.changes == ["Faster imports"]


def test_apply_fast_forwards_and_runs_installer(repos):
    work, clone = repos
    publish(work, "v2")
    ok, msg = update.apply()
    assert ok, msg
    assert (clone / "f.txt").read_text() == "v2"
    assert (clone / "installed.flag").exists()
    assert update.check().available is False


def test_edited_clone_is_left_alone(repos):
    work, clone = repos
    publish(work, "v2")
    (clone / "install.sh").write_text("#!/bin/bash\n# my edit\n")
    assert update.check().dirty is True
    ok, msg = update.apply()
    assert not ok and "changes of its own" in msg
    assert not (clone / "f.txt").exists()


def test_no_clone_means_no_self_update(tmp_path, monkeypatch):
    monkeypatch.setenv("GOFFLOAD_DATA_DIR", str(tmp_path))
    assert update.source_dir() is None
    assert "cannot update itself" in update.check().error
    assert update.apply()[0] is False


def test_unreachable_remote_reports_an_error(repos):
    work, clone = repos
    git(clone, "remote", "set-url", "origin", "/nonexistent/place.git")
    info = update.check()
    assert info.error and not info.available


def test_check_is_throttled(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert update.due()
    update.mark_checked(1000.0)
    assert not update.due(now=1000.0 + 60)
    assert update.due(now=1000.0 + update.CHECK_EVERY + 1)
