"""Executor for apply_patch."""

from __future__ import annotations

import builtins
from collections.abc import Iterable
from pathlib import Path

from ..commit import (
    Change,
    CommitError,
    FileChangedError,
    Snapshot,
    commit_changes,
    read_snapshot,
)
from ..path_utils import validate_path
from ..simulation import SimulationError, simulate_edits
from .errors import PatchError
from .models import PatchDocument, PatchHunk, PatchOperation

MAX_PATCH_FILE_BYTES = 2 * 1024 * 1024


def _resolve_patch_path(path_str: str) -> Path:
    try:
        return validate_path(path_str)
    except Exception as exc:
        raise PatchError(
            "PATCH_INVALID_PATH",
            f"Invalid path: {path_str}",
            {
                "path": path_str,
                "error": builtins.type(exc).__name__,
                "reason": str(exc),
            },
        ) from exc


def _validate_write_target(path: Path, *, code: str, path_str: str) -> None:
    parent = path.parent
    if parent.exists() and not parent.is_dir():
        raise PatchError(
            code,
            f"Parent path is not a directory: {parent}",
            {"path": path_str, "parent": str(parent)},
        )


def _validate_file_size(path: Path) -> None:
    size = path.stat().st_size
    if size > MAX_PATCH_FILE_BYTES:
        raise PatchError(
            "PATCH_FILE_TOO_LARGE",
            f"File exceeds size limit for apply_patch: {path}",
            {"path": str(path), "size": size, "max_size": MAX_PATCH_FILE_BYTES},
        )


def _read_text_file(path: Path) -> tuple[Snapshot, str]:
    _validate_file_size(path)
    try:
        snapshot = read_snapshot(path)
        content = snapshot.text()
    except UnicodeDecodeError as exc:
        raise PatchError(
            "PATCH_BINARY_FILE_NOT_SUPPORTED",
            f"apply_patch only supports UTF-8 text files: {path}",
            {"path": str(path)},
        ) from exc
    if "\x00" in content:
        raise PatchError(
            "PATCH_BINARY_FILE_NOT_SUPPORTED",
            f"apply_patch only supports text files without null bytes: {path}",
            {"path": str(path)},
        )
    return snapshot, content


def _build_add_content(operation: PatchOperation) -> str:
    if not operation.added_lines:
        return ""
    return "\n".join(operation.added_lines) + "\n"


def _render_hunk_text(hunk: PatchHunk, include_kinds: Iterable[str]) -> str:
    lines = [line.text for line in hunk.lines if line.kind in include_kinds]
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _apply_hunks(content: str, operation: PatchOperation) -> str:
    replacements = (
        (
            _render_hunk_text(hunk, {"context", "delete"}),
            _render_hunk_text(hunk, {"context", "add"}),
        )
        for hunk in operation.hunks
    )
    try:
        return simulate_edits(
            content, replacements, allow_missing_final_newline=True
        )
    except SimulationError as exc:
        if exc.reason == "empty":
            code = "PATCH_INVALID_OPERATION"
            message = "Empty hunk replacements are not supported"
        elif exc.reason == "missing":
            code = "PATCH_CONTEXT_NOT_FOUND"
            message = f"Failed to apply hunk in {operation.path}: context not found"
        else:
            code = "PATCH_CONTEXT_AMBIGUOUS"
            message = f"Failed to apply hunk in {operation.path}: context is ambiguous"
        raise PatchError(
            code, message, {"path": operation.path, "hunk_index": exc.index, **exc.details}
        ) from exc


def _validate_operation_graph(document: PatchDocument) -> None:
    source_paths: set[str] = set()
    target_paths: set[str] = set()

    for operation in document.operations:
        normalized_source = str(_resolve_patch_path(operation.path))
        if normalized_source in source_paths:
            raise PatchError(
                "PATCH_INVALID_OPERATION",
                "A path may only appear once as an operation source",
                {"path": operation.path},
            )
        source_paths.add(normalized_source)

        normalized_target = (
            str(_resolve_patch_path(operation.move_to))
            if operation.move_to
            else normalized_source
        )
        if normalized_target in target_paths:
            raise PatchError(
                "PATCH_INVALID_OPERATION",
                "Multiple operations would write to the same target path",
                {"path": operation.move_to or operation.path},
            )
        target_paths.add(normalized_target)

        if operation.type != "update" and normalized_source in target_paths - {normalized_target}:
            raise PatchError(
                "PATCH_INVALID_OPERATION",
                "Conflicting source and target paths in patch document",
                {"path": operation.path},
            )

        if operation.move_to and normalized_target in source_paths:
            raise PatchError(
                "PATCH_INVALID_OPERATION",
                "Move target conflicts with another operation source",
                {"path": operation.move_to},
            )


def _simulate_operation(
    operation: PatchOperation,
) -> tuple[dict, dict[Path, Change]]:
    source_path = _resolve_patch_path(operation.path)

    if operation.type == "add":
        if source_path.exists():
            raise PatchError(
                "PATCH_TARGET_ALREADY_EXISTS",
                f"Cannot add existing file: {operation.path}",
                {"path": operation.path},
            )
        _validate_write_target(
            source_path,
            code="PATCH_INVALID_PATH",
            path_str=operation.path,
        )
        return (
            {
                "type": "add_file",
                "path": str(source_path),
                "status": "applied",
                "hunks": 0,
            },
            {source_path: Change(None, _build_add_content(operation).encode("utf-8"))},
        )

    if not source_path.exists():
        raise PatchError(
            "PATCH_TARGET_NOT_FOUND",
            f"Target file not found: {operation.path}",
            {"path": operation.path},
        )
    if not source_path.is_file():
        code = "PATCH_DELETE_NON_FILE" if operation.type == "delete" else "PATCH_UPDATE_NON_FILE"
        raise PatchError(
            code,
            f"Target path is not a regular file: {operation.path}",
            {"path": operation.path},
        )

    snapshot, current_content = _read_text_file(source_path)
    if operation.type == "delete":
        return (
            {
                "type": "delete_file",
                "path": str(source_path),
                "status": "applied",
                "hunks": 0,
            },
            {source_path: Change(snapshot, None)},
        )

    final_content = _apply_hunks(current_content, operation).encode("utf-8")

    target_path = _resolve_patch_path(operation.move_to) if operation.move_to else source_path
    if operation.move_to:
        if target_path.exists():
            raise PatchError(
                "PATCH_MOVE_TARGET_EXISTS",
                f"Move target already exists: {operation.move_to}",
                {"path": operation.move_to},
            )
        _validate_write_target(
            target_path,
            code="PATCH_INVALID_PATH",
            path_str=operation.move_to or operation.path,
        )
        return (
            {
                "type": "move_file",
                "path": str(source_path),
                "new_path": str(target_path),
                "status": "applied",
                "hunks": len(operation.hunks),
            },
            {
                target_path: Change(
                    None, final_content, snapshot.info.st_mode, move_source=source_path
                ),
                source_path: Change(snapshot, None),
            },
        )

    return (
        {
            "type": "update_file",
            "path": str(source_path),
            "status": "applied",
            "hunks": len(operation.hunks),
        },
        {source_path: Change(snapshot, final_content)},
    )


def execute_patch(document: PatchDocument, dry_run: bool = False) -> dict:
    """Validate, simulate, and optionally commit a patch document."""
    _validate_operation_graph(document)

    operations_result = []
    final_writes: dict[Path, Change] = {}
    for operation in document.operations:
        try:
            result_item, writes = _simulate_operation(operation)
        except FileChangedError as exc:
            raise PatchError(
                "FILE_CHANGED", str(exc), {"state": "rejected", "path": str(exc.path)}
            ) from exc
        except (OSError, UnicodeEncodeError) as exc:
            raise PatchError(
                "PATCH_INTERNAL_ERROR", str(exc), {"state": "rejected", "path": operation.path}
            ) from exc
        if final_writes.keys() & writes.keys():
            raise PatchError(
                "PATCH_INVALID_OPERATION", "Overlapping paths", {"path": operation.path}
            )
        operations_result.append(result_item)
        final_writes.update(writes)

    if dry_run:
        dry_run_operations = [
            {**operation_result, "status": "dry_run_ok"}
            for operation_result in operations_result
        ]
        return {
            "success": True,
            "dry_run": True,
            "summary": {
                "files_added": sum(op["type"] == "add_file" for op in operations_result),
                "files_updated": sum(op["type"] == "update_file" for op in operations_result),
                "files_deleted": sum(op["type"] == "delete_file" for op in operations_result),
                "files_moved": sum(op["type"] == "move_file" for op in operations_result),
                "hunks_applied": sum(op["hunks"] for op in operations_result),
            },
            "operations": dry_run_operations,
            "warnings": [],
        }

    try:
        warnings = commit_changes(final_writes)
    except CommitError as exc:
        raise PatchError(exc.code or "PATCH_INTERNAL_ERROR", str(exc), exc.details) from exc

    return {
        "success": True,
        "dry_run": False,
        "summary": {
            "files_added": sum(op["type"] == "add_file" for op in operations_result),
            "files_updated": sum(op["type"] == "update_file" for op in operations_result),
            "files_deleted": sum(op["type"] == "delete_file" for op in operations_result),
            "files_moved": sum(op["type"] == "move_file" for op in operations_result),
            "hunks_applied": sum(op["hunks"] for op in operations_result),
        },
        "operations": operations_result,
        "warnings": warnings,
    }
