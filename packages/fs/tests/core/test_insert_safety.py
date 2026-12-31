import pytest
from mcp_server_fs.core import insert_file


@pytest.mark.parametrize("mode", ["before", "after"])
@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize(
    ("anchor", "lines"), [("aa", [1, 1]), ("x", [2, 3]), ("", None)]
)
def test_reject_invalid_anchor(tmp_path, mode, preview, anchor, lines):
    path = tmp_path / "text"
    original = b"aaa\r\nx\r\nx"
    path.write_bytes(original)
    data = insert_file(str(path), "!", dry_run=preview, **{mode: anchor}).data
    assert not data["success"]
    error = data["error"]
    if lines:
        assert error["code"] == "AMBIGUOUS_MATCH"
        assert error["details"]["match_lines"] == lines
        assert error["details"]["mode"] == mode
    else:
        assert error["code"] == "INSERT_FILE_ERROR"
        assert "empty" in error["details"]["reason"]
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    ("position", "expected"),
    [
        ({"line": 1}, "!ab\r\n"),
        ({"line": 2}, "ab\r\n!"),
        ({"before": "ab"}, "!ab\r\n"),
        ({"after": "ab"}, "ab!\r\n"),
        ({"at_end": True}, "ab\r\n!"),
    ],
)
def test_preview_matches_commit(tmp_path, position, expected):
    path = tmp_path / "text"
    path.write_bytes(b"ab\r\n")
    path.chmod(0o750)
    preview = insert_file(
        str(path), "!", **position, dry_run=True, include_diff=True
    ).data
    assert path.read_bytes() == b"ab\r\n"
    actual = insert_file(str(path), "!", **position, include_diff=True).data
    assert preview["diff"] == actual["diff"]
    assert actual["operations"][0]["mode"] == next(iter(position))
    assert path.read_bytes() == expected.encode()
    assert path.stat().st_mode & 0o777 == 0o750


def test_insert_conflict(tmp_path, monkeypatch):
    from mcp_server_fs import commit

    path = tmp_path / "text"
    path.write_text("start")
    stage = commit._stage

    def race(*args, **kwargs):
        prepared = stage(*args, **kwargs)
        path.write_text("concurrent edit")
        return prepared

    monkeypatch.setattr(commit, "_stage", race)
    assert insert_file(str(path), "!", at_end=True, dry_run=True).data["success"]
    assert path.read_text() == "start"
    error = insert_file(str(path), "!", at_end=True).data["error"]
    assert error["code"] == "FILE_CHANGED"
    assert error["details"]["state"] == "rejected"
    assert path.read_text() == "concurrent edit"
    assert list(tmp_path.iterdir()) == [path]


def test_insert_publish_failure(tmp_path, monkeypatch):
    from mcp_server_fs import commit

    path = tmp_path / "text"
    path.write_bytes(b"ab\r\n")

    def fail(*args, **kwargs):
        raise OSError("publish failed")

    monkeypatch.setattr(commit, "_publish", fail)
    error = insert_file(str(path), "!", after="ab").data["error"]
    assert error["code"] == "INSERT_FILE_ERROR"
    assert error["details"]["state"] == "rejected"
    assert error["details"]["after"] == "ab"
    assert path.read_bytes() == b"ab\r\n"
    assert list(tmp_path.iterdir()) == [path]
