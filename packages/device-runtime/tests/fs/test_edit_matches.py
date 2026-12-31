import pytest

from device_runtime._fs.core import edit_file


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
    data = edit_file(str(target), [{"oldText": old, "newText": "changed"}], dry_run=dry_run).data
    assert target.read_text() == text
    assert not data["success"] and not data["applied"]
    assert data["error"]["code"] == "AMBIGUOUS_MATCH"
    details = data["error"]["details"]
    assert details["match_lines"] == lines and details["match_count"] == 2
    assert details["edit_index"] == 0


def test_unique_match_is_checked_on_each_intermediate_text(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_text("A\nB")
    edits = [{"oldText": "A", "newText": "B"}, {"oldText": "B", "newText": "C"}]
    data = edit_file(str(target), edits).data
    assert data["error"]["details"]["edit_index"] == 1
    assert target.read_text() == "A\nB"
    edits[1]["oldText"] = "B\nB"
    assert edit_file(str(target), edits).data["success"]
    assert target.read_text() == "C"
    assert not edit_file(str(target), [{"oldText": "", "newText": "bad"}]).data["success"]
    assert target.read_text() == "C"


def test_candidate_lines_are_bounded(tmp_path):
    target = tmp_path / "many.txt"
    target.write_text("x\n" * 21)
    result = edit_file(str(target), [{"oldText": "x", "newText": "y"}])
    details = result.data["error"]["details"]
    assert details["truncated"] and details["match_count"] is None
    assert details["match_lines"] == list(range(1, 21))
    assert target.read_text() == "x\n" * 21


def test_edit_does_not_relax_final_newline_like_patch(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_text("same\nsame", encoding="utf-8")
    edits = [{"oldText": "same\n", "newText": "other\n"}]
    assert edit_file(str(target), edits).data["success"]
    assert edit_file(str(target), edits).data["error"]["code"] == "EDIT_FILE_ERROR"
    assert target.read_text(encoding="utf-8") == "other\nsame"
