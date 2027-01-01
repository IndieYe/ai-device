"""Exercise both bundled cores in a real isolated client-only installation."""

import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest

PROBE = r"""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys

assert importlib.util.find_spec("fastmcp") is None
assert importlib.util.find_spec("mcp") is None

from device_runtime._bash.core import ExecutionRuntime, create_script_artifacts, create_stdin_artifact

root = Path(sys.argv[1])

async def probe():
    async with ExecutionRuntime(output_dir=str(root / "outputs"), artifact_dir=str(root / "artifacts")) as runtime:
        bash = await runtime.run_command("printf core-shell", cwd=str(root))
        assert bash["code"] == "OK" and bash["output"] == "core-shell"
        stdin_path, artifacts = create_stdin_artifact(b"core-stdin", runtime.artifact_dir)
        run = await runtime.run_argv(
            (sys.executable, "-c", "import sys; print(sys.stdin.read())"),
            cwd=str(root), stdin_path=stdin_path, artifacts=artifacts,
        )
        assert run["code"] == "OK" and run["output"].strip() == "core-stdin"
        path, stdin_path, artifacts = create_script_artifacts(b"cat\n", b"script-stdin", runtime.artifact_dir)
        script = await runtime.run_script(path, cwd=str(root), stdin_path=stdin_path, artifacts=artifacts)
        assert script["code"] == "OK" and script["output"] == "script-stdin"
        background = await runtime.run_argv(
            (sys.executable, "-c", "import time; time.sleep(0.15); print('core-background')"),
            cwd=str(root), timeout=0.01,
        )
        assert background["code"] == "BACKGROUND"
        result = await runtime.get_background_result(background["background_pid"], timeout=2)
        assert result["code"] == "OK" and result["output"].strip() == "core-background"
        assert not list((root / "artifacts").iterdir())
    assert "fastmcp" not in sys.modules
    print(json.dumps({"without_mcp": True, "local_modes": 3, "background_get": "passed"}))

asyncio.run(probe())
"""


@pytest.fixture(scope="module")
def client_python(tmp_path_factory):
    work = tmp_path_factory.mktemp("client-wheel")
    repository = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["uv", "build", "--wheel", "--package", "ai-device", "--out-dir", str(work)],
        cwd=repository,
        check=True,
        timeout=120,
    )
    (wheel,) = work.glob("*.whl")
    env = work / "env"
    subprocess.run(
        ["uv", "venv", "--python", "3.13", str(env)], cwd=work, check=True, timeout=120
    )
    python = env / "bin/python"
    subprocess.run(
        ["uv", "pip", "install", "--python", str(python), f"{wheel}[client]"],
        cwd=work,
        check=True,
        timeout=120,
    )
    return str(python)


def test_core_executes_in_install_without_mcp(tmp_path, client_python):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AI_ASSISTANT_", "PYTHONPATH", "VIRTUAL_ENV"))
    }
    completed = subprocess.run(
        [client_python, "-I", "-c", PROBE, str(tmp_path)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert json.loads(completed.stdout) == {
        "without_mcp": True,
        "local_modes": 3,
        "background_get": "passed",
    }
    assert not (tmp_path / "logs").exists()


def test_built_wheel_runs_without_mcp_or_import_side_effects(tmp_path, client_python):
    work = tmp_path / "execution"
    work.mkdir()
    (work / ".env").write_text("FS_CORE_IMPORT_MARKER=loaded\n")
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("FS_CORE_IMPORT_MARKER", None)
    env["MCP_TEMP_DIR"] = str(work / "must-not-be-created")
    code = textwrap.dedent("""
        import importlib.util
        import os
        from pathlib import Path
        import sys
        import tempfile
        import PIL.Image

        for name in ("fastmcp", "mcp", "mcp_server_fs", "mcp_server_bash"):
            assert importlib.util.find_spec(name) is None, name
        before = set(Path.cwd().iterdir())
        from device_runtime._fs import core
        assert set(Path.cwd().iterdir()) == before
        assert "device_runtime.mcp_server" not in sys.modules
        assert "FS_CORE_IMPORT_MARKER" not in os.environ
        assert not Path(os.environ["MCP_TEMP_DIR"]).exists()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "file.txt"
            assert core.write_file(str(path), "first").data["success"]
            assert core.read_file(str(path)).data["content"] == "first"
            assert core.edit_file(str(path), [{"oldText":"first","newText":"second"}]).data["success"]
            assert path.read_text() == "second"
            assert not hasattr(core, "apply_patch")
            assert importlib.util.find_spec("device_runtime._fs.core.apply_patch") is None
            assert importlib.util.find_spec("device_runtime._fs.patch") is None
            image = root / "image.png"
            PIL.Image.new("RGB", (1, 1)).save(image)
            assert core.read_image(str(image)).info.data == image.read_bytes()
        print("standalone wheel: four operations passed")
    """)
    executed = subprocess.run(
        [
            client_python,
            "-I",
            "-c",
            code,
        ],
        cwd=work,
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert executed.returncode == 0, executed.stdout + executed.stderr
    assert "four operations passed" in executed.stdout
