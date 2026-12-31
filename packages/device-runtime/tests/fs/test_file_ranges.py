"""Device 文件核心行为回归。"""

import tempfile
from pathlib import Path

import pytest

from device_runtime._fs.core import read_file, write_file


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


class TestNewReadFile:
    """测试新的 read_file 功能"""

    def test_read_by_chars(self, sample_files):
        """测试按字符读取"""
        file_result = read_file(str(sample_files["text_file"]), type="chars")
        result = file_result.data

        assert "content" in result
        assert "Hello World" in result["content"]
        assert result["truncated"] == False
        assert file_result.metadata["summary"] == "read test.txt"

    def test_read_by_lines(self, sample_files):
        """测试按行读取"""
        file_result = read_file(str(sample_files["text_file"]), type="lines", limit=2)
        result = file_result.data

        assert result["lines_read"] == 2
        assert "Hello World" in result["content"]
        assert result["total_lines"] == 3

    def test_read_backward(self, sample_files):
        """测试从后往前读取"""
        file_result = read_file(
            str(sample_files["text_file"]), type="lines", limit=1, direction="backward"
        )
        result = file_result.data

        assert "Line 3" in result["content"]

    def test_read_with_offset(self, sample_files):
        """测试带偏移量读取"""
        file_result = read_file(str(sample_files["text_file"]), type="lines", offset=1, limit=1)
        result = file_result.data

        assert "Line 2" in result["content"]
        assert result["lines_read"] == 1

    def test_read_file_error_path_keeps_type_parameter_compatible(self):
        """type 参数不应遮蔽内置 type() 导致错误路径二次异常"""
        file_result = read_file("\0", type="chars")
        result = file_result.data

        assert result["error"] == "ValueError"
        assert "embedded null" in result["message"]


class TestJSONReturns:
    """测试 JSON 返回格式"""

    def test_write_file_json(self, temp_dir):
        """测试 write_file 返回 JSON"""
        test_file = temp_dir / "new.txt"
        file_result = write_file(str(test_file), "test content")
        result = file_result.data

        assert result["success"] == True
        assert result["summary"]["bytes_written"] == len("test content".encode("utf-8"))
        assert result["operations"][0]["type"] == "write_file"
        assert test_file.exists()


class TestLargeFileHandling:
    """测试大文件处理"""

    def test_large_content_truncation(self, temp_dir):
        """测试大内容截断"""
        # 创建一个大文件
        large_file = temp_dir / "large.txt"
        large_content = "x" * 20000  # 超过默认的 10000 字符限制
        large_file.write_text(large_content)

        file_result = read_file(str(large_file), max_chars=5000)
        result = file_result.data

        assert result["truncated"] == True
        assert "temp_file" not in result  # read_file 不保存到临时文件
        assert result["total_content_chars"] == 20000
        assert result["returned_chars"] == 5000
        assert len(result["content"]) == 5000


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
