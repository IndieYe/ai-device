"""Protocol-independent local implementation for the edit_file tool."""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from pathlib import Path

from ..commit import (
    CommitError,
    FileChangedError,
    commit_edit,
    read_snapshot,
)
from ..path_utils import validate_path
from ..responses import (
    build_action_summary,
    build_error_response,
    build_success_response,
)
from ..simulation import SimulationError, simulate_edits
from .results import FileResult


def edit_file(
    path: str,
    edits: list[Mapping[str, str]],
    dry_run: bool = False,
    include_diff: bool = False,
    *,
    temp_dir: str | Path | None = None,
) -> FileResult:
    """
    对文本文件执行精确文本替换。

    按顺序替换，每步的 oldText 必须非空且在当前文本中唯一匹配。
    多处匹配请补充上下文；任一步匹配失败，整批不写入。

    Args:
        path: 文件路径。支持绝对路径、相对路径和 `~`。
        edits: 编辑操作列表。每项必须包含 `oldText` 和 `newText`，
            并按给定顺序依次执行精确匹配替换。
        dry_run: 默认 `False`。为 `True` 时只计算结果，不落盘。
        include_diff: 默认 `False`。为 `True` 时在响应中附带 unified diff；
            非必要情况下建议保持关闭，以减少 token 消耗。

    Returns:
        FileResult containing a plain data dictionary and operation metadata.
    """
    try:
        edit_payloads = [dict(edit) for edit in edits]
        file_path = validate_path(path)
        snapshot = read_snapshot(file_path)
        content = snapshot.data.decode("utf-8")

        replacements = ((edit["oldText"], edit["newText"]) for edit in edit_payloads)
        try:
            modified_content = simulate_edits(content, replacements)
        except SimulationError as exc:
            if exc.reason == "empty":
                raise ValueError(f"Empty oldText at edit index {exc.index}") from exc
            if exc.reason == "missing":
                raise ValueError(f"Could not find exact match for edit at index {exc.index}") from exc
            return FileResult(
                data=build_error_response(
                    code="AMBIGUOUS_MATCH",
                    message="Multiple matches; include more surrounding text in oldText.",
                    details={
                        "path": str(file_path),
                        "edit_index": exc.index,
                        **exc.details,
                        "dry_run": dry_run,
                    },
                ),
                metadata={"path": str(file_path), "error_code": "AMBIGUOUS_MATCH"},
            )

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
                "edits_applied": len(edits),
            },
            operations=[
                {
                    "type": "edit_file",
                    "path": str(file_path),
                    "status": "dry_run_ok" if dry_run else "applied",
                    "edits_applied": len(edits),
                }
            ],
        )
        if not dry_run and modified_content != content:
            response["warnings"] = commit_edit(file_path, snapshot, modified_content.encode("utf-8"))
        return FileResult(
            data=response,
            metadata={
                "summary": build_action_summary("edit", str(path)),
                "path": str(file_path),
            },
        )
    except (CommitError, FileChangedError) as exc:
        if isinstance(exc, CommitError):
            code = exc.code or "EDIT_FILE_ERROR"
            details = exc.details
        else:
            code = "FILE_CHANGED"
            details = {"state": "rejected"}
        return FileResult(
            data=build_error_response(
                code=code,
                message="Failed to edit file",
                details={
                    "path": path,
                    "dry_run": dry_run,
                    "reason": str(exc),
                    "exception_type": type(exc).__name__,
                    "edits_requested": len(edits),
                    "include_diff": include_diff,
                    **details,
                },
            ),
            metadata={"path": path, "error_code": code},
        )
    except Exception as exc:  # noqa: BLE001 - return structured errors at the tool boundary
        response = build_error_response(
            code="EDIT_FILE_ERROR",
            message="Failed to edit file",
            details={
                "path": path,
                "reason": str(exc),
                "exception_type": type(exc).__name__,
                "edits_requested": len(edits),
                "dry_run": dry_run,
                "include_diff": include_diff,
            },
        )
        return FileResult(
            data=response,
            metadata={
                "summary": build_action_summary("edit", str(path)),
                "path": str(path),
            },
        )
