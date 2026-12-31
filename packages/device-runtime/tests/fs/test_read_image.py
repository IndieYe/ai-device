"""Tests for local image reading and validation."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from device_runtime._fs.core import ImageReadError, read_image
from device_runtime._fs.image_utils import HARD_MAX_IMAGE_BYTES


def save_image(path: Path, image_format: str, *, size: tuple[int, int] = (3, 2)) -> bytes:
    image = Image.new("RGB", size, color=(20, 40, 60))
    image.save(path, format=image_format)
    return path.read_bytes()


@pytest.mark.parametrize(
    ("image_format", "suffix", "mime_type"),
    [("PNG", ".png", "image/png"), ("JPEG", ".jpg", "image/jpeg"), ("WEBP", ".webp", "image/webp")],
)
def test_read_image_returns_original_bytes_and_metadata(tmp_path, image_format, suffix, mime_type):
    target = tmp_path / f"sample{suffix}"
    raw = save_image(target, image_format)

    result = read_image(str(target))

    assert result.info.data == raw
    assert result.info.mime_type == mime_type
    assert result.info.format == image_format
    assert (result.info.width, result.info.height) == (3, 2)
    assert result.path == str(target)


def test_read_image_uses_file_content_not_extension(tmp_path):
    target = tmp_path / "looks-like-jpeg.jpg"
    save_image(target, "PNG")

    result = read_image(str(target))

    assert result.info.mime_type == "image/png"
    assert result.info.format == "PNG"


def test_read_image_rejects_animated_webp(tmp_path):
    target = tmp_path / "animated.webp"
    frames = [Image.new("RGB", (2, 2), color=color) for color in ("red", "blue")]
    frames[0].save(
        target, format="WEBP", save_all=True, append_images=frames[1:], duration=50, loop=0
    )

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_ANIMATED_UNSUPPORTED"


def test_read_image_rejects_apng(tmp_path):
    target = tmp_path / "animated.png"
    frames = [Image.new("RGBA", (2, 2), color=color) for color in ("red", "blue")]
    frames[0].save(
        target, format="PNG", save_all=True, append_images=frames[1:], duration=50, loop=0
    )

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_ANIMATED_UNSUPPORTED"


@pytest.mark.parametrize("image_format", ["GIF", "BMP", "TIFF"])
def test_read_image_rejects_unsupported_formats(tmp_path, image_format):
    target = tmp_path / f"unsupported-{image_format.lower()}"
    save_image(target, image_format)

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_FORMAT_UNSUPPORTED"
    assert caught.value.details["format"] == image_format


@pytest.mark.parametrize(
    ("name", "content", "image_format"),
    [
        ("vector.svg", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "SVG"),
        ("document.pdf", b"%PDF-1.7\n", "PDF"),
    ],
)
def test_read_image_rejects_known_non_raster_formats(tmp_path, name, content, image_format):
    target = tmp_path / name
    target.write_bytes(content)

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_FORMAT_UNSUPPORTED"
    assert caught.value.details["format"] == image_format


def test_read_image_rejects_corrupt_image(tmp_path):
    target = tmp_path / "corrupt.png"
    target.write_bytes(b"not-an-image")

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_INVALID"


def test_read_image_rejects_truncated_image(tmp_path):
    target = tmp_path / "truncated.png"
    raw = save_image(target, "PNG", size=(40, 40))
    target.write_bytes(raw[:-12])

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_INVALID"


def test_read_image_rejects_truncated_jpeg(tmp_path):
    target = tmp_path / "truncated.jpg"
    raw = save_image(target, "JPEG", size=(40, 40))
    target.write_bytes(raw[:-2])

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_INVALID"


@pytest.mark.parametrize(
    ("target_kind", "code"),
    [("missing", "IMAGE_NOT_FOUND"), ("directory", "IMAGE_NOT_A_FILE"), ("empty", "IMAGE_EMPTY")],
)
def test_read_image_rejects_invalid_paths(tmp_path, target_kind, code):
    target = tmp_path / target_kind
    if target_kind == "directory":
        target.mkdir()
    elif target_kind == "empty":
        target.touch()

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == code


def test_read_image_rejects_file_over_call_limit_before_read(tmp_path, monkeypatch):
    target = tmp_path / "large.png"
    target.write_bytes(b"1234")

    def fail_open(_self, *_args, **_kwargs):
        raise AssertionError("file content should not be read after stat rejects it")

    monkeypatch.setattr(Path, "open", fail_open)
    with pytest.raises(ImageReadError) as caught:
        read_image(str(target), max_bytes=3)

    assert caught.value.code == "IMAGE_TOO_LARGE"


def test_read_image_limits_actual_read_after_file_growth(tmp_path, monkeypatch):
    target = tmp_path / "growing.png"
    target.write_bytes(b"12")
    read_sizes: list[int] = []

    class TrackingBytesIO(io.BytesIO):
        def read(self, size=-1):
            read_sizes.append(size)
            return super().read(size)

    monkeypatch.setattr(Path, "open", lambda *_args, **_kwargs: TrackingBytesIO(b"123456789"))
    with pytest.raises(ImageReadError) as caught:
        read_image(str(target), max_bytes=3)

    assert read_sizes == [4]
    assert caught.value.code == "IMAGE_TOO_LARGE"


@pytest.mark.parametrize("max_bytes", [0, -1, True, HARD_MAX_IMAGE_BYTES + 1])
def test_read_image_rejects_invalid_max_bytes(tmp_path, max_bytes):
    target = tmp_path / "sample.png"
    save_image(target, "PNG")

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target), max_bytes=max_bytes)

    assert caught.value.code == "IMAGE_INVALID_ARGUMENT"


def test_read_image_rejects_excessive_pixels(tmp_path, monkeypatch):
    target = tmp_path / "pixels.png"
    save_image(target, "PNG", size=(3, 2))
    monkeypatch.setattr("device_runtime._fs.image_utils.MAX_IMAGE_PIXELS", 5)

    with pytest.raises(ImageReadError) as caught:
        read_image(str(target))

    assert caught.value.code == "IMAGE_TOO_MANY_PIXELS"
    assert caught.value.details["pixels"] == 6
