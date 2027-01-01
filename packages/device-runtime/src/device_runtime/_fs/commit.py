"""Optimistic, process-local publication of a single text edit."""

from __future__ import annotations

import os
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

# Serialize only the final check/publish window, not text simulation.
_publish_lock = threading.Lock()


class FileChangedError(OSError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"File changed during editing: {path}")
        self.path = path


@dataclass(frozen=True)
class Snapshot:
    data: bytes
    info: os.stat_result


def read_snapshot(path: Path) -> Snapshot:
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        data = stream.read()
        after = os.fstat(stream.fileno())
    if not _same_version(before, after):
        raise FileChangedError(path)
    return Snapshot(data, after)


def _same_version(a: os.stat_result, b: os.stat_result) -> bool:
    return (
        os.path.samestat(a, b)
        and a.st_ctime_ns == b.st_ctime_ns
        and a.st_mode == b.st_mode
        and a.st_mtime_ns == b.st_mtime_ns
        and a.st_size == b.st_size
    )


class CommitError(Exception):
    def __init__(self, cause: Exception, warnings: list[str]) -> None:
        super().__init__(f"File commit rejected: {cause}")
        self.code = "FILE_CHANGED" if isinstance(cause, FileChangedError) else None
        # Keep the existing error shape for consumers of edit_file.
        self.details = {
            "state": "rejected",
            "recovery_backups": {},
            "reason": str(cause),
            "exception_type": type(cause).__name__,
            "warnings": warnings,
            "error": str(cause),
            "committed": [],
            "recovery_required": [],
            "recovery_errors": {},
        }
        if isinstance(cause, FileChangedError):
            self.details["path"] = str(cause.path)


def commit_edit(path: Path, before: Snapshot, data: bytes) -> list[str]:
    """Stage beside the target and replace only if the original is unchanged."""
    warnings: list[str] = []
    temp = None
    try:
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".txt")
        temp = Path(name)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        temp.chmod(stat.S_IMODE(before.info.st_mode))
        with _publish_lock:
            try:
                current = path.lstat()
            except FileNotFoundError:
                raise FileChangedError(path) from None
            if not _same_version(current, before.info):
                raise FileChangedError(path)
            os.replace(temp, path)
            temp = None
    except Exception as exc:
        raise CommitError(exc, warnings) from exc
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError as exc:
                warnings.append(f"Could not remove temporary file {temp}: {exc}")
    return warnings
