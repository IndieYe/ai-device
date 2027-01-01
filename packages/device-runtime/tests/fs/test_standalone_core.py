"""Reusable file operations and typed failures."""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from device_runtime._fs import core


def test_local_text_operations_and_plain_results(tmp_path):
    target = tmp_path / "nested/file.txt"
    written = core.write_file(str(target), "alpha\nbeta\n")
    assert isinstance(written, core.FileResult)
    assert written.data["success"] is True
    assert written.metadata["path"] == str(target)
    assert core.read_file(str(target), type="lines", offset=1, limit=1).data["content"] == "beta\n"
    assert core.read_file(str(target), direction="backward", limit=5).data["content"] == "beta\n"
    assert core.read_file(str(target), max_chars=3).data["truncated"] is True
    preview = core.edit_file(
        str(target),
        [{"oldText": "alpha", "newText": "first"}],
        dry_run=True,
        include_diff=True,
    )
    assert preview.data["dry_run"] is True
    assert "-alpha" in preview.data["diff"]["content"]
    assert target.read_text() == "alpha\nbeta\n"
    edited = core.edit_file(str(target), [{"oldText": "alpha", "newText": "first"}])
    assert edited.data["summary"]["edits_applied"] == 1
    assert target.read_text() == "first\nbeta\n"


def test_long_diff_points_to_read_text_on_same_device(tmp_path):
    target = tmp_path / "sample.txt"
    target.write_text("old")
    replacement = "x" * 11000
    diff = core.edit_file(
        str(target),
        [{"oldText": "old", "newText": replacement}],
        dry_run=True,
        include_diff=True,
        temp_dir=tmp_path,
    ).data["diff"]
    assert diff["truncated"] is True
    hint = diff["message"].split(diff["temp_file"])[-1]
    assert "read_text" in hint and "same device" in hint
    assert "read_file" not in hint
    assert replacement in Path(diff["temp_file"]).read_text()
    assert target.read_text() == "old"


def test_local_errors_and_atomic_write_failure(tmp_path):
    target = tmp_path / "file.txt"
    assert core.read_file(str(target)).data["error"] == "FileNotFoundError"
    core.write_file(str(target), "original")
    failed_edit = core.edit_file(str(target), [{"oldText": "absent", "newText": "other"}])
    assert failed_edit.data["success"] is False
    assert target.read_text() == "original"
    with patch("device_runtime._fs.io_utils.os.replace", side_effect=OSError("replace failed")):
        failed_write = core.write_file(str(target), "replacement")
    assert failed_write.data["error"]["code"] == "WRITE_FILE_ERROR"
    assert target.read_text() == "original"
    assert list(tmp_path.iterdir()) == [target]


def test_diff_fallback_uses_explicit_directory(tmp_path):
    target = tmp_path / "large.txt"
    original = "old-" + "x" * 12000
    replacement = "new-" + "y" * 12000
    core.write_file(str(target), original)
    output_dir = tmp_path / "caller-output"
    result = core.edit_file(
        str(target),
        [{"oldText": original, "newText": replacement}],
        dry_run=True,
        include_diff=True,
        temp_dir=output_dir,
    )
    diff = result.data["diff"]
    assert diff["truncated"] is True
    full_output = Path(diff["temp_file"])
    assert full_output.parent == output_dir
    assert original in full_output.read_text()
    assert target.read_text() == original


def test_image_core_returns_original_bytes_and_typed_errors(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (2, 3), "red").save(path)
    result = core.read_image(str(path))
    assert isinstance(result, core.ImageResult)
    assert result.path == str(path)
    assert result.info.data == path.read_bytes()
    assert result.info.mime_type == "image/png"
    assert (result.info.width, result.info.height) == (2, 3)
    with pytest.raises(core.ImageReadError) as caught:
        core.read_image(str(tmp_path / "missing.png"))
    assert caught.value.code == "IMAGE_NOT_FOUND"
    with pytest.raises(core.ImageReadError) as caught:
        core.read_image(str(path), max_bytes=1)
    assert caught.value.code == "IMAGE_TOO_LARGE"


@pytest.mark.parametrize("failure_point", ["stat", "open"])
def test_image_access_failure_is_a_typed_core_error(tmp_path, failure_point):
    from types import SimpleNamespace
    from unittest.mock import Mock

    source = Mock()
    source.exists.return_value = True
    source.is_file.return_value = True
    source.stat.return_value = SimpleNamespace(st_size=10)
    getattr(source, failure_point).side_effect = PermissionError("access denied")
    with (
        patch.object(
            importlib.import_module("device_runtime._fs.core.read_image"),
            "validate_path",
            return_value=source,
        ),
        pytest.raises(core.ImageReadError) as caught,
    ):
        core.read_image(str(tmp_path / "image.png"))
    assert caught.value.code == "IMAGE_READ_ERROR"
    assert "access denied" in caught.value.details["reason"]
