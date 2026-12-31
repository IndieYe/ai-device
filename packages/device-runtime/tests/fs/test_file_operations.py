"""Device 文件核心行为回归。"""

import stat
import tempfile
from pathlib import Path

import pytest

from device_runtime._fs.core import edit_file, read_file, write_file
from device_runtime._fs.formatting import format_size
from device_runtime._fs.path_utils import normalize_path, validate_path


@pytest.fixture
def temp_dir():
    """创建临时测试目录"""
    with tempfile.TemporaryDirectory() as tmpdir:
        temp_path = Path(tmpdir).resolve()
        yield temp_path


@pytest.fixture
def sample_files(temp_dir):
    """创建示例文件"""
    # 创建文本文件
    text_file = temp_dir / "test.txt"
    text_file.write_text("Hello World\nLine 2\nLine 3\n")

    # 创建子目录和文件
    sub_dir = temp_dir / "subdir"
    sub_dir.mkdir()
    (sub_dir / "file1.py").write_text("print('hello')")
    (sub_dir / "file2.txt").write_text("content")

    return {"text_file": text_file, "sub_dir": sub_dir}


class TestPathValidation:
    """测试路径验证功能"""

    def test_normalize_path(self, temp_dir):
        """测试路径规范化"""
        path = temp_dir / "test"
        normalized = normalize_path(path)
        assert normalized.is_absolute()

    def test_validate_path_success(self, temp_dir):
        """测试有效路径验证"""
        test_file = temp_dir / "test.txt"
        validated = validate_path(str(test_file))
        assert validated.parent == temp_dir


class TestUtilityFunctions:
    """测试工具函数"""

    def test_format_size(self):
        """测试文件大小格式化"""
        assert format_size(0) == "0 B"
        assert format_size(1024) == "1.00 KB"
        assert format_size(1024 * 1024) == "1.00 MB"
        assert format_size(1024 * 1024 * 1024) == "1.00 GB"


class TestNewReadFile:
    """测试新的 read_file 功能"""

    def test_read_file_full(self, sample_files):
        """测试读取完整文本文件"""
        file_result = read_file(str(sample_files["text_file"]))
        result = file_result.data
        assert "Hello World" in result["content"]
        assert "Line 2" in result["content"]
        assert file_result.metadata["summary"] == "read test.txt"

    def test_read_file_by_lines(self, sample_files):
        """测试按行读取文件"""
        file_result = read_file(str(sample_files["text_file"]), type="lines", limit=2)
        result = file_result.data
        assert result["lines_read"] == 2
        assert "Hello World" in result["content"]


class TestFileWriting:
    """测试文件写入功能"""

    def test_write_file(self, temp_dir):
        """测试写入文件"""
        test_file = temp_dir / "new_file.txt"
        file_result = write_file(str(test_file), "Test content")
        result = file_result.data
        assert result["success"] == True
        assert result["summary"]["files_written"] == 1
        assert result["operations"][0]["type"] == "write_file"
        assert test_file.read_text() == "Test content"
        assert file_result.metadata["summary"] == "write new_file.txt"

    def test_write_file_overwrite(self, sample_files):
        """测试覆盖现有文件"""
        file_result = write_file(str(sample_files["text_file"]), "New content")
        result = file_result.data
        assert result["success"] == True
        assert result["summary"]["bytes_written"] == len("New content".encode("utf-8"))
        assert sample_files["text_file"].read_text() == "New content"

    def test_write_file_overwrite_preserves_executable_bit(self, temp_dir):
        """覆盖已有文件时保留可执行权限"""
        target = temp_dir / "script.sh"
        target.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
        target.chmod(0o755)

        file_result = write_file(str(target), "#!/bin/sh\necho new\n")
        result = file_result.data

        assert result["success"] == True
        assert stat.S_IMODE(target.stat().st_mode) == 0o755

    def test_edit_file(self, sample_files):
        """测试编辑文件"""
        edits = [{"oldText": "Hello World", "newText": "Hello Python"}]
        file_result = edit_file(str(sample_files["text_file"]), edits, dry_run=False)
        result = file_result.data
        assert result["success"] == True
        assert "diff" not in result
        assert result["summary"]["edits_applied"] == 1
        assert result["operations"][0]["status"] == "applied"
        content = sample_files["text_file"].read_text()
        assert "Hello Python" in content
        assert file_result.metadata["summary"] == "edit test.txt"

    def test_edit_file_dry_run(self, sample_files):
        """测试编辑文件预览模式"""
        original_content = sample_files["text_file"].read_text()
        edits = [{"oldText": "Hello World", "newText": "Hello Python"}]
        file_result = edit_file(str(sample_files["text_file"]), edits, dry_run=True)
        result = file_result.data
        assert result["success"] == True
        assert result["dry_run"] == True
        assert result["operations"][0]["status"] == "dry_run_ok"
        assert "diff" not in result
        assert sample_files["text_file"].read_text() == original_content

    def test_edit_file_include_diff(self, sample_files):
        """测试编辑文件按需返回 diff"""
        edits = [{"oldText": "Hello World", "newText": "Hello Python"}]
        file_result = edit_file(
            str(sample_files["text_file"]),
            edits,
            dry_run=True,
            include_diff=True,
        )
        result = file_result.data
        assert result["success"] == True
        assert result["diff"]["truncated"] == False
        assert "Hello Python" in result["diff"]["content"]

    def test_edit_file_error_returns_json(self, sample_files):
        """测试 edit_file 失败时返回结构化 JSON"""
        edits = [{"oldText": "missing", "newText": "Hello Python"}]
        file_result = edit_file(str(sample_files["text_file"]), edits)
        result = file_result.data
        assert result["success"] == False
        assert result["applied"] == False
        assert result["error"]["code"] == "EDIT_FILE_ERROR"
        assert result["error"]["details"]["edits_requested"] == 1

    def test_edit_file_preserves_executable_bit(self, temp_dir):
        """编辑已有文件时保留可执行权限"""
        target = temp_dir / "script.sh"
        target.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
        target.chmod(0o755)

        file_result = edit_file(
            str(target),
            [{"oldText": "echo old", "newText": "echo new"}],
        )
        result = file_result.data

        assert result["success"] == True
        assert stat.S_IMODE(target.stat().st_mode) == 0o755


class TestFileOperations:
    """测试文件操作功能"""


class TestErrorHandling:
    """测试错误处理"""

    def test_read_nonexistent_file(self, temp_dir):
        """测试读取不存在的文件"""
        result = read_file(str(temp_dir / "nonexistent.txt"))
        data = result.data
        assert "error" in data
        assert data["error"] == "FileNotFoundError"
