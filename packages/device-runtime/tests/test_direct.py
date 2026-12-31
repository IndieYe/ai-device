import json
import sys

import pytest

from device_runtime.direct import execute_local, local_get, make_operation


async def test_direct(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEVICE_RUNTIME_ADMIN_TOKEN", "fixture")

    def op(kind, **args):
        return make_operation("local", None, kind, args)

    for kind, args in [
        ("write_file", {"content": "hi"}),
        ("edit_file", {"edits": [{"oldText": "hi", "newText": "ok"}]}),
    ]:
        r = await execute_local(op("fs." + kind, path="file", **args))
        assert r["state"] == "succeeded"
    assert (await execute_local(op("fs.read_file", path="file")))["result"]["data"][
        "content"
    ] == "ok"
    r = await execute_local(
        op(
            "bash.execute",
            argv=[
                sys.executable,
                "-c",
                "import os;assert 'DEVICE_RUNTIME_ADMIN_TOKEN' not in os.environ;print(os.getcwd())",
            ],
        )
    )
    assert r["result"]["data"]["output"].strip() == str(tmp_path.resolve())
    r = await execute_local(
        op("bash.execute", mode="script", script="sleep 0.3; printf end", timeout=0.05)
    )
    data = r["result"]["data"]
    assert data["code"] == "BACKGROUND"
    result = await local_get(data["execution_id"], 4, 2)
    assert result["result"]["data"]["output"] == "nd" and result["result"]["data"]["exit_code"] == 0


def test_boundaries():
    for device, opid in [("local", "invalid"), ("remote", None), ("remote", "stable")]:
        with pytest.raises(ValueError):
            make_operation(device, opid, "fs.read_file", {"path": "relative"})


async def test_local_mcp_offline(monkeypatch, tmp_path):
    from mcp.server.fastmcp.exceptions import ToolError

    from device_runtime.mcp_server import create_mcp

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    m = create_mcp("", "")
    for name, params in [
        ("run", {"argv": ["printf", "%s", 'a & "b"']}),
        ("bash", {"command": "printf ok"}),
        ("bash", {"command": "cat", "stdin": "中文 $HOME"}),
        ("write_file", {"path": "test", "content": "value"}),
        ("read_text", {"path": "test"}),
    ]:
        result = await m.call_tool(name, {"device_id": "local", **params})
        r = _structured(result)
        assert r["state"] == "succeeded"
        if name == "bash" and "stdin" in params:
            assert r["result"]["data"]["output"] == params["stdin"]
        if name == "run":
            assert r["result"]["data"]["output"] == 'a & "b"'
    for params in [
        {},
        {"device_id": "remote"},
        {"device_id": "remote", "operation_id": "op"},
        {"device_id": "local", "operation_id": "op"},
    ]:
        with pytest.raises(ToolError):
            await m.call_tool(
                "write_file", {"path": str(tmp_path / "no"), "content": "no", **params}
            )
        assert not (tmp_path / "no").exists()


def test_cli_background(tmp_path, monkeypatch):
    import os
    import subprocess

    monkeypatch.setenv("HOME", str(tmp_path))

    def cli(*args):
        p = subprocess.run(
            [
                sys.executable,
                "-m",
                "device_runtime.cli",
                "ops",
                args[0],
                "--device-id",
                "local",
                *args[1:],
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=6,
            env={**os.environ, "DEVICE_RUNTIME_API_URL": "", "DEVICE_RUNTIME_ADMIN_TOKEN": ""},
        )
        assert p.returncode == 0, p.stdout
        return json.loads(p.stdout)["data"]["result"]["data"]

    source = tmp_path / "shell.txt"
    source.write_text("read -r data\nprintf '%s' \"$data\"", encoding="utf-8")
    assert cli("bash", "--command-file", str(source), "--stdin", "a $b\n")["output"] == "a $b"
    result = cli("bash", "--timeout", "0.05", "--command", "sleep 0.4; cat", "--stdin", "done")
    assert result["code"] == "BACKGROUND"
    done = cli("get", "--execution-id", result["execution_id"], "--timeout", "3")
    assert done["exit_code"] == 0 and done["output"] == "done"


def test_reserved_remote(tmp_path):
    from device_runtime.server import create_app

    with pytest.raises(ValueError, match="reserved"):
        create_app(
            tmp_path,
            admin_token="admin-fixture-only",
            device_tokens={"local": "device-fixture-only"},
        )


async def test_lost_owner_and_missing_output(tmp_path, monkeypatch):
    from device_runtime.direct import _root

    monkeypatch.setenv("HOME", str(tmp_path))
    key = "f" * 32
    assert (await local_get(key, 0, 1))["state"] == "unknown"
    directory = _root() / key
    directory.mkdir()
    (directory / "snapshot.json").write_text(
        json.dumps({"state": "running", "execution_id": key, "output_path": str(tmp_path / "gone")})
    )
    for missing in (True, False):
        if not missing:
            (directory / "owner.lock").touch()
        r = await local_get(key, 0, 1)
        assert r["state"] == "unknown"
        data = r["result"]["data"]
        assert data["code"] == "OWNER_LOST" and data["output_unavailable"]


async def test_concurrent_failure_and_env(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("HOME", str(tmp_path))
    keys = [
        "CUSTOM_TEST_TOKEN",
        "BASH_CALLER_CONTEXT_TOKEN",
        "DEVICE_RUNTIME_ADMIN_TOKEN",
        "DEVICE_RUNTIME_TOKEN",
        "DEVICE_RUNTIME_DEVICE_TOKENS",
    ]
    for key in keys:
        monkeypatch.setenv(key, "fixture")

    async def launch(code):
        op = make_operation(
            "local",
            None,
            "bash.execute",
            {
                "argv": [
                    sys.executable,
                    "-c",
                    f"import os,time;assert not set({keys!r}).intersection(os.environ);time.sleep(0.6);print({code});raise SystemExit({code})",
                ],
                "timeout": 0.05,
            },
        )
        r = await execute_local(op, token_env=keys[0])
        return r["result"]["data"]["execution_id"]

    ids = await asyncio.gather(launch(0), launch(7))
    assert ids[0] != ids[1]
    results = await asyncio.gather(*(local_get(key, 5, 30) for key in ids))
    for r, code in zip(results, [0, 7], strict=True):
        data = r["result"]["data"]
        assert data["exit_code"] == code and data["output"].strip() == str(code)
        assert r["state"] == data["state"] == ("failed" if code else "succeeded")


async def test_large_local_output_and_expiry(tmp_path, monkeypatch):
    import time
    from pathlib import Path

    from device_runtime.direct import _expire, _root

    monkeypatch.setenv("HOME", str(tmp_path))
    root = _root()
    op = make_operation(
        "local",
        None,
        "bash.execute",
        {
            "argv": [sys.executable, "-c", 'import sys;sys.stdout.write("x"*17000000)'],
            "bytes": 3,
            "timeout": 0.001,
        },
    )
    first = (await execute_local(op))["result"]["data"]
    assert first["code"] == "BACKGROUND"
    key = first["execution_id"]
    result = (await local_get(key, 10, 3))["result"]["data"]
    assert result["output"] == "xxx" and result["total_bytes"] == 17000000
    path = Path(result["output_path"])
    assert path.stat().st_size == 17000000 and path.parent.parent == root / key
    import asyncio

    for _ in range(100):
        if (root / key / "finished").exists():
            break
        await asyncio.sleep(0.01)
    live = root / ("a" * 32)
    live.mkdir()
    (live / "snapshot.json").touch()
    (root / ("b" * 32)).symlink_to(live, target_is_directory=True)
    guard = root / ("c" * 32)
    guard.mkdir()
    (guard / "finished").touch()
    (guard / "output").symlink_to(live, target_is_directory=True)
    _expire(root, time.time() + 86400)
    assert path.exists()
    _expire(root, time.time() + 8 * 86400)
    assert not path.exists() and (live / "snapshot.json").exists() and (guard / "finished").exists()
    assert (await local_get(key, 0, 0))["state"] == "unknown"
    with pytest.raises(ValueError):
        await local_get("12345", 0, 0)


def _structured(result):
    from mcp.types import CallToolResult

    if isinstance(result, CallToolResult):
        return result.structuredContent
    return result[1] if isinstance(result, tuple) else json.loads(result[0].text)


async def test_patch_only_available_outside_mcp(tmp_path, monkeypatch):
    from mcp.server.fastmcp.exceptions import ToolError

    from device_runtime.direct import local_patch
    from device_runtime.mcp_server import create_mcp
    from device_runtime.operations_cli import main

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    m = create_mcp("", "")
    patch = "*** Begin Patch\n*** Add File: example.txt\n+中文\n*** End Patch\n"
    target = tmp_path / "example.txt"
    assert "apply_patch" not in {tool.name for tool in await m.list_tools()}
    with pytest.raises(ToolError):
        await m.call_tool("apply_patch", {"device_id": "local", "patch": patch})
    assert not target.exists()
    with pytest.raises(ValueError):
        await local_patch("remote", patch, False)
    result = await local_patch("local", patch, True)
    assert result["state"] == "succeeded" and not target.exists()
    import asyncio

    src = tmp_path / "patch"
    src.write_text(patch)
    assert (
        await asyncio.to_thread(
            main, ["apply-patch", "--device-id", "local", "--patch-file", str(src)]
        )
        == 0
    )
    assert target.read_text().strip() == "中文"
    result = await local_patch("local", "invalid", False)
    assert result["state"] == "failed" and target.read_text().strip() == "中文"


async def test_local_limits_do_not_change_wire(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from device_runtime.mcp_server import create_mcp

    m = create_mcp("", "")
    for action, args in [
        ("bash.execute", {"argv": ["true"] * 4096}),
        ("bash.execute", {"argv": ["true", "x" * 8193]}),
        ("bash.execute", {"mode": "script", "script": "#" + "x" * 300000}),
        ("fs.write_file", {"path": str(tmp_path / "x"), "content": "中" * 300000}),
        (
            "fs.edit_file",
            {"path": str(tmp_path / "x"), "edits": [{"oldText": "x", "newText": "y" * 70000}]},
        ),
    ]:
        make_operation("local", None, action, args)
        with pytest.raises(ValueError):
            make_operation("remote", "stable", action, args)
    result = await m.call_tool(
        "run", {"device_id": "local", "argv": ["wc", "-c"], "stdin": "x" * (4 * 1024**2)}
    )
    assert _structured(result)["result"]["data"]["output"].strip() == "4194304"
    for args in [
        {"argv": ["true"] * 4097},
        {"argv": ["true", "中" * 100000]},
        {"argv": ["true"], "stdin": "中" * 1500000},
        {"mode": "script", "script": ""},
    ]:
        with pytest.raises(ValueError):
            make_operation("local", None, "bash.execute", args)


async def test_local_cli_large_input_and_preview_budget(tmp_path, monkeypatch):
    import asyncio
    import subprocess

    monkeypatch.setenv("HOME", str(tmp_path))
    src = tmp_path / "content"
    src.write_text("中" * 300000)
    dest = tmp_path / "dest"
    cmd = [sys.executable, "-m", "device_runtime.cli", "ops"]
    await asyncio.to_thread(
        subprocess.run,
        [
            *cmd,
            "write-file",
            "--device-id",
            "local",
            "--path",
            str(dest),
            "--content-file",
            str(src),
        ],
        capture_output=True,
        check=True,
    )
    assert dest.read_bytes() == src.read_bytes()
    op = make_operation("local", None, "bash.execute", {"argv": ["cat", str(src)], "bytes": 12000})
    data = (await execute_local(op))["result"]["data"]
    assert data["truncated"] and 11990 <= data["returned_output_bytes"] <= 12000


async def test_bash_preflight_and_large_source(tmp_path, monkeypatch):
    from device_runtime.mcp_server import create_mcp

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    mcp = create_mcp("", "")

    async def invoke(command):
        result = await mcp.call_tool("bash", {"device_id": "local", "command": command})
        receipt = _structured(result)
        return receipt["result"]["data"]

    error = await invoke("touch unintended\nif then")
    assert error["code"] == "SCRIPT_SYNTAX_ERROR"
    assert not (tmp_path / "unintended").exists()
    data = await invoke(
        "#" + "x" * 300000 + '\nprintf "%s" "$0" | grep -q script.sh && printf done'
    )
    assert data["exit_code"] == 0 and data["output"] == "done"


@pytest.mark.parametrize("missing", ["psutil", "PIL"])
async def test_local_requires_client_before_start_or_write(tmp_path, monkeypatch, missing):
    from device_runtime import command_executor, direct
    from device_runtime.executor import LocalExecutor

    # Both internal modules ship even in remote-only wheels. Legacy top-level
    # modules, if present, cannot substitute for the client dependencies.
    monkeypatch.setattr(command_executor, "find_spec", lambda name: name != missing)
    monkeypatch.setattr(direct, "_submit", lambda *args: pytest.fail("command started"))
    target = tmp_path / "not-written"
    op = make_operation("local", None, "fs.write_file", {"path": str(target), "content": "x"})
    with pytest.raises(ImportError, match=r"ai-device\[client\]"):
        await execute_local(op)
    command = make_operation("local", None, "bash.execute", {"mode": "script", "script": "true"})
    with pytest.raises(ImportError, match=r"ai-device\[client\]"):
        await execute_local(command)
    with pytest.raises(ImportError, match=r"ai-device\[client\]"):
        await direct.local_patch(
            "local", f"*** Begin Patch\n*** Add File: {target}\n+x\n*** End Patch", False
        )
    with pytest.raises(ImportError, match=r"ai-device\[client\]"):
        LocalExecutor(tmp_path, "test")
    assert not target.exists()


@pytest.mark.parametrize("name", ["run", "bash"])
@pytest.mark.parametrize("purpose", [None, "  ", "  检查命令退出状态  "])
async def test_command_summary_on_failure(name, purpose, tmp_path, monkeypatch):
    from device_runtime.mcp_server import create_mcp

    monkeypatch.setenv("HOME", str(tmp_path))
    args = {"argv": ["/bin/sh", "-c", "exit 7"]} if name == "run" else {"command": "exit 7"}
    result = await create_mcp("", "").call_tool(
        name, {"device_id": "local", "purpose": purpose, **args}
    )
    assert result.meta == {"summary": (purpose or "").strip() or f"device__{name}"}
    assert result.structuredContent["result"]["data"]["exit_code"] == 7
    assert json.loads(result.content[0].text) == result.structuredContent
