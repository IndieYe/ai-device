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
        ("insert_file", {"at_end": True, "text": "!"}),
        ("edit_file", {"edits": [{"oldText": "hi", "newText": "ok"}]}),
    ]:
        r = await execute_local(op("fs." + kind, path="file", **args))
        assert r["state"] == "succeeded"
    assert (await execute_local(op("fs.read_file", path="file")))["result"]["data"][
        "content"
    ] == "ok!"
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
        ("script", {"script": "printf ok"}),
        ("write_file", {"path": "test", "content": "value"}),
        ("read_file", {"path": "test"}),
    ]:
        result = await m.call_tool(name, {"device_id": "local", **params})
        r = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
        assert r["state"] == "succeeded"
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

    result = cli("bash", "--timeout", "0.05", "--command", "sleep 0.4; printf done")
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
