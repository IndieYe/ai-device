"""Protocol-independent local implementation for the insert_file tool."""

from __future__ import annotations

import difflib
from pathlib import Path

from ..commit import (
    Change,
    CommitError,
    FileChangedError,
    commit_changes,
    read_snapshot,
)
from ..matching import AmbiguousMatchError
from ..path_utils import validate_path
from ..responses import (
    build_action_summary,
    build_error_response,
    build_success_response,
)
from ..simulation import simulate_insert
from .results import FileResult


def insert_file(
    path: str,
    text: str,
    line: int | None = None,
    before: str | None = None,
    after: str | None = None,
    at_end: bool = False,
    dry_run: bool = False,
    include_diff: bool = False,
    *,
    temp_dir: str | Path | None = None,
) -> FileResult:
    """
    在文件指定位置插入文本。

    这个工具适合单文件、小范围插入操作，支持四种定位方式：
    - `line`
    - `before`
    - `after`
    - `at_end`

    Args:
        path: 文件路径。支持绝对路径、相对路径和 `~`。
        text: 要插入的文本。
        line: 默认 `None`。1-based 行号，在该行前插入；等于总行数+1 时表示追加到末尾。
        before: 默认 `None`。在非空且唯一精确匹配的文本前插入。
        after: 默认 `None`。在非空且唯一精确匹配的文本后插入。
        at_end: 默认 `False`。为 `True` 时直接追加到文件末尾。
        dry_run: 默认 `False`。为 `True` 时只计算结果，不落盘。
        include_diff: 默认 `False`。为 `True` 时在响应中附带 unified diff；
            非必要情况下建议保持关闭，以减少 token 消耗。

    Notes:
        `line`、`before`、`after`、`at_end` 必须且只能提供一种定位方式。

    Returns:
        FileResult containing a plain data dictionary and operation metadata.
    """

    try:
        file_path = validate_path(path)
        snapshot = read_snapshot(file_path)
        content = snapshot.data.decode("utf-8")
        modified_content, insertion_mode = simulate_insert(
            content, text, line=line, before=before, after=after, at_end=at_end
        )
        diff_text = None
        if include_diff:
            diff_text = "\n".join(
                difflib.unified_diff(
                    content.splitlines(keepends=True),
                    modified_content.splitlines(keepends=True),
                    fromfile=path,
                    tofile=path,
                    lineterm="",
                )
            )

        response = build_success_response(
            dry_run=dry_run,
            include_diff=include_diff,
            temp_dir=temp_dir,
            diff_text=diff_text,
            summary={
                "files_updated": int(modified_content != content),
                "insertions_applied": 1,
                "inserted_chars": len(text),
            },
            operations=[
                {
                    "type": "insert_file",
                    "path": str(file_path),
                    "status": "dry_run_ok" if dry_run else "applied",
                    "mode": insertion_mode,
                    "inserted_chars": len(text),
                }
            ],
        )
        if not dry_run and modified_content != content:
            response["warnings"] = commit_changes(
                {file_path: Change(snapshot, modified_content.encode("utf-8"))}
            )
        return FileResult(
            data=response,
            metadata={
                "summary": build_action_summary("insert", str(path)),
                "path": str(file_path),
            },
        )
    except AmbiguousMatchError as exc:
        return FileResult(
            data=build_error_response(
                code="AMBIGUOUS_MATCH",
                message="Use a unique insertion anchor with more surrounding context",
                details={
                    "path": path,
                    "mode": "before" if before is not None else "after",
                    "dry_run": dry_run,
                    **exc.details,
                },
            ),
            metadata={"path": path, "error_code": "AMBIGUOUS_MATCH"},
        )
    except Exception as exc:
        code = "INSERT_FILE_ERROR"
        details = {}
        if isinstance(exc, CommitError):
            code = exc.code or code
            details = exc.details
        elif isinstance(exc, FileChangedError):
            code = "FILE_CHANGED"
            details = {"state": "rejected"}
        response = build_error_response(
            code=code,
            message="Failed to insert text into file",
            details={
                "path": path,
                "reason": str(exc),
                **details,
                "exception_type": type(exc).__name__,
                "line": line,
                "before": before,
                "after": after,
                "at_end": at_end,
                "dry_run": dry_run,
                "include_diff": include_diff,
                "inserted_chars": len(text),
            },
        )
        return FileResult(
            data=response,
            metadata={
                "summary": build_action_summary("insert", str(path)),
                "path": str(path),
                "error_code": code,
            },
        )
