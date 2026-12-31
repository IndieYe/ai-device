import pytest

from device_runtime._fs.core import edit_file, read_file


@pytest.mark.parametrize("ending", [b"\r\n", b"\r", b"\n"])
def test_noop_does_not_publish(tmp_path, ending):
    p = tmp_path / "text"
    original = b"a" + ending + b"b" + ending
    p.write_bytes(original)
    inode = p.stat().st_ino
    data = edit_file(str(p), [{"oldText": "a", "newText": "a"}], include_diff=True).data
    assert data["success"] and p.read_bytes() == original
    assert p.stat().st_ino == inode
    assert data["summary"]["files_updated"] == 0


def test_mixed_sequential(tmp_path):
    p = tmp_path / "text"
    original = b"a\r\nb\nc\rd\r\ne"
    p.write_bytes(original)
    edits = [
        {"oldText": "a\nb\nc", "newText": "A\nB\nC"},
        {"oldText": "C\rd\r\ne", "newText": "Z\nD\nE"},
    ]
    assert edit_file(str(p), edits, dry_run=True).data["success"]
    assert p.read_bytes() == original
    assert edit_file(str(p), edits).data["success"]
    assert p.read_bytes() == b"A\r\nB\nZ\rD\r\nE"


def test_edit_adds_line_with_local_line_endings(tmp_path):
    p = tmp_path / "text"
    p.write_bytes(b"a\r\nb\r\n")
    result = edit_file(str(p), [{"oldText": "b", "newText": "x\nb"}])
    assert result.data["success"]
    assert p.read_bytes() == b"a\r\nx\r\nb\r\n"


@pytest.mark.parametrize(
    ("kind", "offset", "limit", "expected"),
    [
        ("chars", 0, None, "末尾"),
        ("lines", 0, None, "末尾"),
        ("chars", 1, 4, "\n末"),
        ("lines", 1, 2, "B\n"),
    ],
)
def test_tail_budget(tmp_path, kind, offset, limit, expected):
    p = tmp_path / "text"
    p.write_bytes("首\r\nB\r\n末尾".encode())
    data = read_file(
        str(p), type=kind, direction="backward", offset=offset, limit=limit, max_chars=2
    ).data
    assert data["content"] == expected
    assert data["truncated"] and data["returned_chars"] == 2
    assert read_file(str(p), type=kind, max_chars=2).data["content"] == "首\n"
