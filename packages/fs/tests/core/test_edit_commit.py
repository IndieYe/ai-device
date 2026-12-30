"""Fault injection at the actual filesystem boundary, using isolated files."""

import os
import stat
import tempfile
from pathlib import Path

import pytest

from mcp_server_fs.core import apply_patch, edit_file


def update(path):
    return f"*** Update File: {path}\n@@\n-old\n+new\n"


def patch(*operations, dry_run=False):
    return apply_patch(
        "*** Begin Patch\n" + "".join(operations) + "*** End Patch", dry_run
    ).data


def test_prepare_failure_before_first_replace(tmp_path, monkeypatch):
    first = tmp_path / "first"
    first.write_bytes(b"old\r\n")
    original = first.stat()
    create = tempfile.mkstemp

    def fail_second(**kwargs):
        if Path(kwargs["dir"]) != first.parent:
            raise OSError("out of space")
        return create(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", fail_second)
    result = patch(update(first), f"*** Add File: {tmp_path}/new/dir/second\n+new\n")
    assert result["error"]["details"]["state"] == "rejected"
    assert first.stat().st_ino == original.st_ino
    assert first.read_bytes() == b"old\r\n"
    assert list(tmp_path.iterdir()) == [first]


@pytest.mark.parametrize("entry", ["edit", "patch"])
def test_change_during_staging_is_not_overwritten(tmp_path, monkeypatch, entry):
    target = tmp_path / "file"
    target.write_bytes(b"old\n")
    create = tempfile.mkstemp

    def change(**kwargs):
        target.write_bytes(b"ext\n")
        return create(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", change)
    if entry == "edit":
        result = edit_file(str(target), [{"oldText": "old", "newText": "new"}]).data
    else:
        result = patch(update(target))
    assert result["error"]["code"] == "FILE_CHANGED"
    assert not result["applied"]
    assert target.read_bytes() == b"ext\n"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("conflict", [False, True])
def test_rollback_only_committed_paths_and_continue_after_conflict(
    tmp_path, monkeypatch, conflict
):
    first, second, third = (tmp_path / name for name in ("a", "b", "c"))
    for path in (first, second, third):
        path.write_bytes(b"old\r\n")
    first.chmod(0o751)
    replace = os.replace
    calls = []

    def fail_last(src, dst):
        calls.append(Path(dst))
        if dst == third:
            third.write_bytes(b"external")
            if conflict:
                second.write_bytes(b"other writer")
            raise OSError("injected failure")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_last)
    result = patch(update(first), update(second), update(third))
    assert not result["success"]
    details = result["error"]["details"]
    assert details["state"] == ("partial" if conflict else "rolled_back")
    assert details["recovery_required"] == ([str(second)] if conflict else [])
    assert calls == [first, second, third] + ([first] if conflict else [second, first])
    assert first.read_bytes() == b"old\r\n"
    assert stat.S_IMODE(first.stat().st_mode) == 0o751
    assert second.read_bytes() == (b"other writer" if conflict else b"old\r\n")
    assert third.read_bytes() == b"external"
    expected = {first, second, third}
    if conflict:
        backup = Path(details["recovery_backups"][str(second)])
        assert backup.read_bytes() == b"old\r\n"
        expected.add(backup)
    assert set(tmp_path.iterdir()) == expected


@pytest.mark.parametrize("blocked", [False, True])
def test_move_recovery_preserves_destination_if_source_cannot_be_restored(
    tmp_path, monkeypatch, blocked
):
    source, target, last = (tmp_path / name for name in ("src", "dst", "last"))
    source.write_bytes(b"old\r\n")
    source.chmod(0o750)
    last.write_bytes(b"old\n")

    def fail_last(src, dst):
        assert dst == last and not source.exists()
        assert target.read_bytes() == b"new\n"
        if blocked:
            source.write_bytes(b"external")
        raise OSError("cannot replace last")

    monkeypatch.setattr(os, "replace", fail_last)
    move = f"*** Update File: {source}\n*** Move to: {target}\n@@\n-old\n+new\n"
    result = patch(move, update(last))
    details = result["error"]["details"]
    if blocked:
        assert details["state"] == "partial"
        assert set(details["recovery_required"]) == {str(source), str(target)}
        assert source.read_bytes() == b"external"
        assert target.read_bytes() == b"new\n"
    else:
        assert details["state"] == "rolled_back"
        assert source.read_bytes() == b"old\r\n"
        assert stat.S_IMODE(source.stat().st_mode) == 0o750
        assert not target.exists()
    assert last.read_bytes() == b"old\n"


def test_create_race_restores_delete_without_overwriting_new_file(
    tmp_path, monkeypatch
):
    deleted, added = tmp_path / "deleted", tmp_path / "added"
    deleted.write_bytes(b"old\r\n")
    link = os.link

    def race(src, dst):
        if dst == added:
            added.write_bytes(b"external")
        link(src, dst)

    monkeypatch.setattr(os, "link", race)
    result = patch(f"*** Delete File: {deleted}\n", f"*** Add File: {added}\n+new\n")
    assert result["error"]["code"] == "FILE_CHANGED"
    assert result["error"]["details"]["state"] == "rolled_back"
    assert deleted.read_bytes() == b"old\r\n"
    assert added.read_bytes() == b"external"
    assert set(tmp_path.iterdir()) == {deleted, added}


def test_rollback_io_failure_reports_path_and_keeps_recovering(tmp_path, monkeypatch):
    first, second, third = (tmp_path / name for name in ("a", "b", "c"))
    for path in (first, second, third):
        path.write_bytes(b"old\n")
    replace = os.replace

    def fail_last_and_second_restore(src, dst):
        if dst == third or (dst == second and Path(src).read_bytes() == b"old\n"):
            raise PermissionError("denied")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_last_and_second_restore)
    result = patch(update(first), update(second), update(third))
    assert result["applied"] is None
    details = result["error"]["details"]
    assert details["state"] == "partial"
    assert details["recovery_errors"] == {str(second): "denied"}
    assert first.read_bytes() == third.read_bytes() == b"old\n"
    assert second.read_bytes() == b"new\n"
    backup = Path(details["recovery_backups"][str(second)])
    assert backup.read_bytes() == b"old\n"
    assert set(tmp_path.iterdir()) == {first, second, third, backup}


def test_dry_run_never_creates_directories_or_temp_files(tmp_path, monkeypatch):
    def forbidden(**kwargs):
        pytest.fail("dry run staged a file")

    monkeypatch.setattr(tempfile, "mkstemp", forbidden)
    assert patch(f"*** Add File: {tmp_path}/sub/file\n+new\n", dry_run=True)["success"]
    assert not list(tmp_path.iterdir())


def test_simultaneous_edits_only_one_publishes(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from mcp_server_fs import commit

    target = tmp_path / "file"
    target.write_bytes(b"old\n")
    barrier = threading.Barrier(2, timeout=5)
    stage = commit._stage

    def simultaneous(*args, **kwargs):
        temp = stage(*args, **kwargs)
        barrier.wait()
        return temp

    monkeypatch.setattr(commit, "_stage", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(edit_file, str(target), [{"oldText": "old", "newText": "alt"}])
        b = pool.submit(patch, update(target))
        results = [a.result().data, b.result()]
    assert sum(item["success"] for item in results) == 1
    assert (
        next(item for item in results if not item["success"])["error"]["code"]
        == "FILE_CHANGED"
    )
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
    result = patch(update(target))
    assert result["error"]["code"] == "FILE_CHANGED"
    assert target.is_symlink()
    assert other.read_bytes() == b"ext\n"


def test_cleanup_error_does_not_report_failed_commit(tmp_path, monkeypatch):
    target = tmp_path / "new"
    unlink = Path.unlink

    def deny_cleanup(path, **kwargs):
        if path.name.startswith(".tmp_"):
            raise PermissionError("cleanup denied")
        unlink(path, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_cleanup)
    result = patch(f"*** Add File: {target}\n+new\n")
    assert result["success"] and "cleanup denied" in result["warnings"][0]
    assert target.read_bytes() == b"new\n"


def test_no_links_preserves_deleted_original(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"original\r\n")

    def unsupported(*args):
        raise OSError("hard links unavailable")

    monkeypatch.setattr(os, "link", unsupported)
    result = patch(f"*** Delete File: {a}\n", f"*** Add File: {b}\n+new\n")
    details = result["error"]["details"]
    assert details["state"] == "partial"
    backup = Path(details["recovery_backups"][str(a)])
    assert backup.read_bytes() == b"original\r\n"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert list(tmp_path.iterdir()) == [backup]


@pytest.mark.parametrize("lost", ["source", "target", "changed_target"])
def test_move_race_keeps_original(tmp_path, monkeypatch, lost):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"original\r\n")
    link = os.link

    def interfere(src, dst):
        link(src, dst)
        if lost == "source":
            a.unlink()
        elif lost == "target":
            b.unlink()
        else:
            b.write_bytes(b"external")

    monkeypatch.setattr(os, "link", interfere)
    result = patch(f"*** Update File: {a}\n*** Move to: {b}\n@@\n-original\n+edited\n")
    assert result["error"]["code"] == "FILE_CHANGED"
    details = result["error"]["details"]
    if lost == "source":
        assert details["state"] == "partial"
        assert Path(details["recovery_backups"][str(a)]).read_bytes() == b"original\r\n"
        assert b.read_bytes() == b"edited\n"
    else:
        assert a.read_bytes() == b"original\r\n"
        if lost == "changed_target":
            assert b.read_bytes() == b"external"


def test_concurrent_parent_creation(tmp_path, monkeypatch):
    parent = tmp_path / "shared"
    mkdir = Path.mkdir

    def concurrent(path, *args, **kwargs):
        if path == parent and not parent.exists():
            mkdir(parent)
            (parent / "other").write_bytes(b"external")
        mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", concurrent)
    assert patch(f"*** Add File: {parent}/new\n+created\n")["success"]
    assert (parent / "other").read_bytes() == b"external"


def test_edit_commit_failure_retains_original_fields(tmp_path, monkeypatch):
    path = tmp_path / "a"
    path.write_text("old")

    def deny(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "replace", deny)
    result = edit_file(
        str(path), [{"oldText": "old", "newText": "new"}], include_diff=True
    )
    details = result.data["error"]["details"]
    assert details["exception_type"] == "PermissionError"
    assert details["reason"] == "denied"
    assert details["edits_requested"] == 1 and details["include_diff"] is True
    assert details["state"] == "rejected"


def test_non_oserror_triggers_recovery(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    for path in (a, b):
        path.write_bytes(b"old\n")
    replace = os.replace

    def fail(src, dst):
        if dst == b:
            raise RuntimeError("second failed")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    result = patch(update(a), update(b))
    assert result["error"]["details"]["state"] == "rolled_back"
    assert a.read_bytes() == b.read_bytes() == b"old\n"
    assert set(tmp_path.iterdir()) == {a, b}


def test_backup_failure_precedes_all_destructive_operations(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    for path in (a, b):
        path.write_bytes(b"old\n")
    create = tempfile.mkstemp
    count = 0

    def fail(**kwargs):
        nonlocal count
        if kwargs["suffix"] == ".bak":
            count += 1
            if count == 2:
                raise OSError("no space")
        return create(**kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", fail)
    result = patch(f"*** Delete File: {a}\n", update(b))
    assert result["error"]["details"]["state"] == "rejected"
    assert a.read_bytes() == b.read_bytes() == b"old\n"
    assert set(tmp_path.iterdir()) == {a, b}


def test_move_target_removed_just_after_source_unlink(tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"old\r\n")
    unlink = Path.unlink

    def interfere(path, **kwargs):
        unlink(path, **kwargs)
        if path == a:
            unlink(b)

    monkeypatch.setattr(Path, "unlink", interfere)
    result = patch(f"*** Update File: {a}\n*** Move to: {b}\n@@\n-old\n+new\n")
    assert result["error"]["code"] == "FILE_CHANGED"
    assert a.read_bytes() == b"old\r\n"


def test_restored_move_source_lost_before_destination_cleanup(tmp_path, monkeypatch):
    a, b, c = (tmp_path / name for name in "abc")
    a.write_bytes(b"old\r\n")
    c.write_bytes(b"old\n")
    link = os.link

    def interfere(src, dst):
        link(src, dst)
        if dst == a:
            a.unlink()

    def fail(*args):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(os, "link", interfere)
    result = patch(
        f"*** Update File: {a}\n*** Move to: {b}\n@@\n-old\n+new\n", update(c)
    )
    details = result["error"]["details"]
    assert details["state"] == "partial"
    assert b.read_bytes() == b"new\n"
    assert Path(details["recovery_backups"][str(a)]).read_bytes() == b"old\r\n"


@pytest.fixture(params=[0o022, 0o400])
def restrictive_mask(request):
    previous = os.umask(request.param)
    try:
        yield
    finally:
        os.umask(previous)


@pytest.mark.usefixtures("restrictive_mask")
@pytest.mark.parametrize("rollback", [False, True])
def test_group_read_only_move_does_not_reopen_published_file(
    tmp_path, monkeypatch, rollback
):
    from mcp_server_fs.commit import Change, CommitError, commit_changes, read_snapshot

    source, target, last = (tmp_path / name for name in ("src", "dst", "last"))
    source.write_bytes(b"original")
    last.write_bytes(b"old")
    source.chmod(0o600)
    last.chmod(0o600)
    original = read_snapshot(source)
    changes = {
        target: Change(None, b"edited", 0o040, move_source=source),
        source: Change(original, None),
    }
    read = Path.read_bytes

    def deny_reopen(path):
        if path == target:
            raise PermissionError("owner has no read bit")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", deny_reopen)
    if rollback:

        def fail(*args):
            raise PermissionError("last failed")

        changes[last] = Change(read_snapshot(last), b"new")
        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(CommitError) as error:
            commit_changes(changes)
        assert error.value.details["state"] == "rolled_back"
        assert source.read_bytes() == b"original" and not target.exists()
    else:
        commit_changes(changes)
        assert not source.exists() and stat.S_IMODE(target.stat().st_mode) == 0o040
        target.chmod(0o600)
        assert read(target) == b"edited"
