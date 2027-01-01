"""Fault injection at the actual filesystem boundary, using isolated files."""

import os
import tempfile

import pytest

from device_runtime._fs.core import edit_file


def test_change_during_staging_is_not_overwritten(tmp_path, monkeypatch):
    target = tmp_path / "file"
    target.write_bytes(b"old\n")
    create = tempfile.mkstemp

    def change(**kwargs):
        target.write_bytes(b"ext\n")
        return create(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", change)
    result = edit_file(str(target), [{"oldText": "old", "newText": "new"}]).data
    assert result["error"]["code"] == "FILE_CHANGED"
    assert not result["applied"]
    assert target.read_bytes() == b"ext\n"
    assert list(tmp_path.iterdir()) == [target]


def test_dry_run_never_creates_directories_or_temp_files(tmp_path, monkeypatch):
    def forbidden(**kwargs):
        pytest.fail("dry run staged a file")

    monkeypatch.setattr(tempfile, "mkstemp", forbidden)
    target = tmp_path / "file"
    target.write_text("old")
    result = edit_file(str(target), [{"oldText": "old", "newText": "new"}], dry_run=True)
    assert result.data["success"]
    assert target.read_text() == "old"
    assert list(tmp_path.iterdir()) == [target]


def test_edit_preserves_permissions_and_requires_exact_final_newline(tmp_path):
    target = tmp_path / "file"
    target.write_text("old")
    target.chmod(0o751)
    assert not edit_file(str(target), [{"oldText": "old\n", "newText": "new"}]).data["success"]
    assert edit_file(str(target), [{"oldText": "old", "newText": "new"}]).data["success"]
    assert target.read_bytes() == b"new"
    assert target.stat().st_mode & 0o777 == 0o751


def test_simultaneous_edits_only_one_publishes(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "file"
    target.write_bytes(b"old\n")
    barrier = threading.Barrier(2, timeout=5)
    stage = tempfile.mkstemp

    def simultaneous(*args, **kwargs):
        temp = stage(*args, **kwargs)
        barrier.wait()
        return temp

    monkeypatch.setattr(tempfile, "mkstemp", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(edit_file, str(target), [{"oldText": "old", "newText": "alt"}])
        b = pool.submit(edit_file, str(target), [{"oldText": "old", "newText": "new"}])
        results = [a.result().data, b.result().data]
    assert sum(item["success"] for item in results) == 1
    assert next(item for item in results if not item["success"])["error"]["code"] == "FILE_CHANGED"
    assert target.read_bytes() == (b"alt\n" if results[0]["success"] else b"new\n")


def test_symlink_target_changed_before_publish(tmp_path, monkeypatch):
    target = tmp_path / "file"
    other = tmp_path / "other"
    target.write_bytes(b"old\n")
    other.write_bytes(b"ext\n")
    create = tempfile.mkstemp

    def change(**kwargs):
        target.unlink()
        target.symlink_to(other)
        return create(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", change)
    result = edit_file(str(target), [{"oldText": "old", "newText": "new"}]).data
    assert result["error"]["code"] == "FILE_CHANGED"
    assert target.is_symlink()
    assert other.read_bytes() == b"ext\n"


def test_edit_commit_failure_retains_original_fields(tmp_path, monkeypatch):
    path = tmp_path / "a"
    path.write_text("old")

    def deny(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "replace", deny)
    result = edit_file(str(path), [{"oldText": "old", "newText": "new"}], include_diff=True)
    details = result.data["error"]["details"]
    assert details["exception_type"] == "PermissionError"
    assert details["reason"] == "denied"
    assert details["edits_requested"] == 1 and details["include_diff"] is True
    assert details["state"] == "rejected"
    assert path.read_text() == "old"
    assert list(tmp_path.iterdir()) == [path]
