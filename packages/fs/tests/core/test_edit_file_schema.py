"""MCP schema and validation tests for edit_file."""

from __future__ import annotations

import json

import anyio
import pytest
from fastmcp import Client

from mcp_server_fs.server import create_mcp


def _call_edit_file(arguments: dict):
    mcp, _ = create_mcp()

    async def call_tool():
        async with Client(mcp) as client:
            return await client.call_tool(
                "edit_file",
                arguments,
                raise_on_error=False,
            )

    return anyio.run(call_tool)


def test_registered_edit_file_schema_requires_strict_edit_fields():
    mcp, _ = create_mcp()

    async def list_registered_tools():
        async with Client(mcp) as client:
            return await client.list_tools()

    tools = anyio.run(list_registered_tools)
    edit_file_tool = next(tool for tool in tools if tool.name == "edit_file")
    edit_item_schema = edit_file_tool.inputSchema["properties"]["edits"]["items"]

    assert edit_item_schema["type"] == "object"
    assert edit_item_schema["additionalProperties"] is False
    assert edit_item_schema["required"] == ["oldText", "newText"]
    assert edit_item_schema["properties"] == {
        "oldText": {"type": "string"},
        "newText": {"type": "string"},
    }


def test_edit_file_accepts_valid_structured_edit(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_text("hello", encoding="utf-8")

    result = _call_edit_file(
        {
            "path": str(target),
            "edits": [{"oldText": "hello", "newText": "goodbye"}],
        }
    )

    assert result.is_error is False
    assert json.loads(result.content[0].text)["success"] is True
    assert target.read_text(encoding="utf-8") == "goodbye"


@pytest.mark.parametrize(
    ("edit", "expected_error_field"),
    [
        ({"old_text": "hello", "newText": "goodbye"}, "oldText"),
        ({"oldText": "hello"}, "newText"),
        ({"oldText": "hello", "newText": "goodbye", "extra": "value"}, "extra"),
    ],
)
def test_edit_file_rejects_invalid_edit_shape_before_execution(
    tmp_path,
    edit,
    expected_error_field,
):
    target = tmp_path / "sample.txt"
    target.write_text("hello", encoding="utf-8")

    result = _call_edit_file({"path": str(target), "edits": [edit]})

    assert result.is_error is True
    assert expected_error_field in result.content[0].text
    assert target.read_text(encoding="utf-8") == "hello"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    ("text", "old", "lines"),
    [
        ("甲\n乙\n甲", "甲", [1, 3]),
        ("aaa", "aa", [1, 1]),
        ("a\nb\na\nb", "a\nb", [1, 3]),
    ],
)
def test_ambiguous_edit_refuses_write(tmp_path, dry_run, text, old, lines):
    target = tmp_path / "sample.txt"
    target.write_text(text)
    result = _call_edit_file(
        {
            "path": str(target),
            "dry_run": dry_run,
            "edits": [{"oldText": old, "newText": "changed"}],
        }
    )
    data = json.loads(result.content[0].text)
    assert target.read_text() == text
    assert not data["success"] and not data["applied"]
    assert data["error"]["code"] == "AMBIGUOUS_MATCH"
    details = data["error"]["details"]
    assert details["match_lines"] == lines and details["match_count"] == 2
    assert details["edit_index"] == 0


def test_unique_match_is_checked_on_each_intermediate_text(tmp_path):
    from mcp_server_fs.core import edit_file

    target = tmp_path / "sample.txt"
    target.write_text("A\nB")
    edits = [{"oldText": "A", "newText": "B"}, {"oldText": "B", "newText": "C"}]
    data = edit_file(str(target), edits).data
    assert data["error"]["details"]["edit_index"] == 1
    assert target.read_text() == "A\nB"
    edits[1]["oldText"] = "B\nB"
    assert edit_file(str(target), edits).data["success"]
    assert target.read_text() == "C"
    assert not edit_file(str(target), [{"oldText": "", "newText": "bad"}]).data[
        "success"
    ]
    assert target.read_text() == "C"


def test_candidate_lines_are_bounded(tmp_path):
    from mcp_server_fs.core import edit_file

    target = tmp_path / "many.txt"
    target.write_text("x\n" * 21)
    result = edit_file(str(target), [{"oldText": "x", "newText": "y"}])
    details = result.data["error"]["details"]
    assert details["truncated"] and details["match_count"] is None
    assert details["match_lines"] == list(range(1, 21))
    assert target.read_text() == "x\n" * 21


def test_edit_does_not_relax_final_newline_like_patch(tmp_path):
    from mcp_server_fs.core import edit_file

    target = tmp_path / "sample.txt"
    target.write_text("same\nsame", encoding="utf-8")
    edits = [{"oldText": "same\n", "newText": "other\n"}]
    assert edit_file(str(target), edits).data["success"]
    assert edit_file(str(target), edits).data["error"]["code"] == "EDIT_FILE_ERROR"
    assert target.read_text(encoding="utf-8") == "other\nsame"
