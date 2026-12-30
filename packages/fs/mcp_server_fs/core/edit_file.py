"""Protocol-independent local implementation for the edit_file tool."""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from pathlib import Path

from ..io_utils import atomic_write_text
from ..path_utils import validate_path
from ..responses import (
    build_action_summary,
    build_error_response,
    build_success_response,
)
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
        content = file_path.read_text(encoding="utf-8")

        modified_content = content
        for index, edit in enumerate(edit_payloads):
            old_text = edit["oldText"]
            new_text = edit["newText"]
            if not old_text:
                raise ValueError(f"Empty oldText at edit index {index}")
            first = modified_content.find(old_text)
            if first < 0:
                raise ValueError(f"Could not find exact match for edit at index {index}")
            # Advance one character, not len(old_text): 'aa' overlaps in 'aaa'.
            pos = modified_content.find(old_text, first + 1)
            if pos >= 0:
                line = modified_content.count("\n", 0, first) + 1
                lines = [line]
                previous = first
                while pos >= 0 and len(lines) < 20:
                    line += modified_content.count("\n", previous, pos)
                    lines.append(line)
                    previous = pos
                    pos = modified_content.find(old_text, previous + 1)
                return FileResult(
                    data=build_error_response(
                        code="AMBIGUOUS_MATCH",
                        message="Multiple matches; include more surrounding text in oldText.",
                        details={
                            "path": str(file_path),
                            "edit_index": index,
                            "match_count": len(lines) if pos < 0 else None,
                            "match_lines": lines,
                            "truncated": pos >= 0,
                            "dry_run": dry_run,
                        },
                    ),
                    metadata={"path": str(file_path), "error_code": "AMBIGUOUS_MATCH"},
                )
            modified_content = modified_content.replace(old_text, new_text, 1)

        diff_text = "\n".join(
            difflib.unified_diff(
                content.splitlines(keepends=True),
                modified_content.splitlines(keepends=True),
                fromfile=path,
                tofile=path,
                lineterm="",
            )
        )

        if not dry_run:
            atomic_write_text(file_path, modified_content)

        response = build_success_response(
            dry_run=dry_run,
            include_diff=include_diff,
            temp_dir=temp_dir,
            diff_text=diff_text,
            summary={
                "files_updated": 1,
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
        return FileResult(
            data=response,
            metadata={
                "summary": build_action_summary("edit", str(path)),
                "path": str(file_path),
            },
        )
    except Exception as exc:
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
