"""Optimistic, process-local commits for simulated edits and patches."""

from __future__ import annotations

import errno
import os
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# Serialize only the final check/publish/recovery window, not text simulation.
_publish_lock = threading.Lock()


class FileChangedError(OSError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"File changed during editing: {path}")
        self.path = path


@dataclass(frozen=True)
class Snapshot:
    data: bytes
    info: os.stat_result
    reader: BinaryIO | None = None

    def text(self) -> str:
        # Equivalent to read_text(newline=None), but keep original bytes for recovery.
        return self.data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def read_snapshot(path: Path) -> Snapshot:
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        data = stream.read()
        after = os.fstat(stream.fileno())
    if not _same_version(before, after) or before.st_ctime_ns != after.st_ctime_ns:
        raise FileChangedError(path)
    return Snapshot(data, after)


def _same_version(a: os.stat_result, b: os.stat_result) -> bool:
    # Publishing a temporary inode itself changes ctime.
    return (
        os.path.samestat(a, b)
        and a.st_mode == b.st_mode
        and a.st_mtime_ns == b.st_mtime_ns
        and a.st_size == b.st_size
    )


def _check(path: Path, expected: Snapshot | None, *, restoring: bool = False) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if expected is None:
            return
        raise FileChangedError(path) from None
    if expected is None or not _same_version(info, expected.info):
        raise FileChangedError(path)
    if restoring:
        if expected.reader is not None:
            expected.reader.seek(0)
            current = expected.reader.read(len(expected.data) + 1)
        else:
            current = path.read_bytes()
        if current != expected.data:
            raise FileChangedError(path)
    elif info.st_ctime_ns != expected.info.st_ctime_ns:
        raise FileChangedError(path)


@dataclass(frozen=True)
class Change:
    # None means absent, distinct from an empty file.
    before: Snapshot | None
    after: bytes | None
    mode: int | None = None
    move_source: Path | None = None


class CommitError(Exception):
    def __init__(
        self,
        cause: Exception,
        committed: list[Path],
        failed: dict[str, str],
        warnings: list[str],
        backups: dict[str, str],
    ) -> None:
        state = "partial" if failed else "rolled_back" if committed else "rejected"
        super().__init__(f"File commit {state}: {cause}")
        self.code = "FILE_CHANGED" if isinstance(cause, FileChangedError) else None
        self.details = {
            "state": state,
            "recovery_backups": backups,
            "reason": str(cause),
            "exception_type": type(cause).__name__,
            "warnings": warnings,
            "error": str(cause),
            "committed": [str(p) for p in committed],
            "recovery_required": list(failed),
            "recovery_errors": failed,
        }
        if isinstance(cause, FileChangedError):
            self.details["path"] = str(cause.path)


def _stage(
    path: Path,
    data: bytes,
    mode: int | None,
    temps: list[Path],
    *,
    backup: bool = False,
    readers: dict[Path, BinaryIO],
) -> Path:
    fd, name = tempfile.mkstemp(
        dir=path.parent,
        prefix=".fs-recovery-" if backup else ".tmp_",
        suffix=".bak" if backup else ".txt",
    )
    temp = Path(name)
    temps.append(temp)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    # mkstemp honours umask; even owner read may have been masked off.
    # Keep backups owner-only and readable before any later restore.
    if backup:
        temp.chmod(0o600)
    else:
        final_mode = stat.S_IMODE(mode if mode is not None else temp.stat().st_mode)
        if not final_mode & stat.S_IRUSR:
            temp.chmod(0o600)
            readers[temp] = temp.open("rb", buffering=0)
        temp.chmod(final_mode)
    return temp


def _publish(
    path: Path, temp: Path | None, expected: Snapshot | None, *, restoring: bool = False
) -> None:
    _check(path, expected, restoring=restoring)
    if temp is None:
        path.unlink()
    elif expected is None:
        # No overwrite if a concurrent creator wins after the check.
        try:
            os.link(temp, path)
        except FileExistsError as exc:
            raise FileChangedError(path) from exc
    else:
        os.replace(temp, path)


def _restore(
    changes: dict[Path, Change],
    published: dict[Path, Snapshot | None],
    backups: dict[Path, Path],
    readers: dict[Path, BinaryIO],
) -> dict[str, str]:
    failures = {}
    for path in reversed(published):
        change = changes[path]
        source = change.move_source
        before = change.before
        try:
            if source is not None:
                # Never discard the destination just because a source restore
                # returned successfully: another writer can remove it again.
                if str(source) not in failures:
                    try:
                        original = changes[source].before
                        if source in published and original is not None:
                            restored = Snapshot(
                                original.data,
                                backups[source].stat(),
                                readers.get(backups[source]),
                            )
                            _check(source, restored, restoring=True)
                        else:
                            _check(source, original)
                    except Exception as exc:  # noqa: BLE001 - preserve both copies
                        failures[str(source)] = str(exc)
                if str(source) in failures:
                    failures[str(path)] = (
                        "Kept move destination because source recovery failed"
                    )
                    continue
            temp = None
            if before is not None:
                temp = backups[path]
                if not before.info.st_mode & stat.S_IRUSR:
                    readers[temp] = temp.open("rb", buffering=0)
                temp.chmod(stat.S_IMODE(before.info.st_mode))
            _publish(path, temp, published[path], restoring=True)
        except Exception as exc:  # noqa: BLE001 - isolate failures per recovery path
            failures[str(path)] = str(exc)
    return failures


def _prepare_parent(parent: Path, created_dirs: list[Path]) -> None:
    missing = []
    while not parent.exists() and parent != parent.parent:
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise
        else:
            created_dirs.append(directory)


def commit_changes(changes: dict[Path, Change]) -> list[str]:
    """Prepare all writes first; only recover paths that were actually published."""
    warnings: list[str] = []
    temps: list[Path] = []
    readers: dict[Path, BinaryIO] = {}
    created_dirs: list[Path] = []
    staged: dict[Path, Path | None] = {}
    published: dict[Path, Snapshot | None] = {}
    backups: dict[Path, Path] = {}
    retained: dict[str, str] = {}
    moves = {c.move_source: p for p, c in changes.items() if c.move_source is not None}
    try:
        for path, change in changes.items():
            # Single-file atomic replacement has no later step to roll back.
            if len(changes) > 1 and change.before is not None:
                backups[path] = _stage(
                    path, change.before.data, None, temps, backup=True, readers=readers
                )
            if change.after is None:
                staged[path] = None
                continue
            if change.before is None:
                _prepare_parent(path.parent, created_dirs)
            mode = change.before.info.st_mode if change.before else change.mode
            staged[path] = _stage(path, change.after, mode, temps, readers=readers)
        with _publish_lock:
            for path, change in changes.items():
                _check(path, change.before)
            try:
                for path, temp in staged.items():
                    change = changes[path]
                    post = None
                    if temp is not None and change.after is not None:
                        post = Snapshot(change.after, temp.stat(), readers.get(temp))
                    if path in moves:
                        target = moves[path]
                        _check(target, published[target], restoring=True)
                    _publish(path, temp, change.before)
                    published[path] = post
                for target in moves.values():
                    _check(target, published[target], restoring=True)
            except Exception as exc:
                failures = _restore(changes, published, backups, readers)
                for path, backup in backups.items():
                    if str(path) in failures:
                        retained[str(path)] = str(backup)
                        try:
                            backup.chmod(0o600)
                        except Exception as chmod_error:  # noqa: BLE001 - preserve recovery result
                            warnings.append(f"Cannot restrict {backup}: {chmod_error}")
                raise CommitError(
                    exc, list(published), failures, warnings, retained
                ) from exc
    except CommitError:
        raise
    except Exception as exc:
        raise CommitError(exc, [], {}, warnings, {}) from exc
    finally:
        # Cleanup must not turn a completed write into an apparent rejection,
        # or hide the outcome of a failed recovery.
        for reader in readers.values():
            try:
                reader.close()
            except OSError as exc:
                warnings.append(f"Could not close staged file: {exc}")
        for temp in temps:
            if str(temp) in retained.values():
                continue
            try:
                temp.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort
                warnings.append(f"Could not remove temporary file {temp}: {exc}")
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort
                if getattr(exc, "errno", None) not in (
                    errno.ENOTEMPTY,
                    errno.EEXIST,
                    errno.ENOENT,
                ):
                    warnings.append(f"Could not remove directory {directory}: {exc}")
    return warnings
