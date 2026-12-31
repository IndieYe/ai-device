"""Real stdio SDK -> isolated loopback; no device command execution."""

import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from device_runtime import __version__
from device_runtime.protocol import MAX_READ_CHARS

mcp = pytest.importorskip("mcp")
ClientSession = mcp.ClientSession
StdioServerParameters = mcp.StdioServerParameters
stdio_client = pytest.importorskip("mcp.client.stdio").stdio_client


@contextmanager
def center():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(value)
            data = json.dumps(
                {
                    "device_id": value["device_id"],
                    "operation_id": value["operation_id"],
                    "state": "unknown",
                    "result": None,
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


async def test_advertised_tool_names_use_server_namespace():
    from device_runtime.mcp_server import create_mcp

    tools = await create_mcp("http://127.0.0.1:1", "isolated-schema-token").list_tools()
    assert {tool.name for tool in tools} == {
        "get_version",
        "list_devices",
        "get_operation",
        "run",
        "bash",
        "get",
        "read_text",
        "write_file",
        "edit_file",
        "read_image",
    }
    assert len(tools) == 10
    for tool in tools:
        key = getattr(tool.annotations, "summary_key", None)
        if tool.name in {"run", "bash"}:
            assert key == "purpose"
            assert "中文" in tool.inputSchema["properties"][key]["description"]
            assert key not in tool.inputSchema["required"]
        else:
            assert key is None


async def test_stdio_run_integer_contract(tmp_path):
    with center() as (port, calls):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "device_runtime.mcp_server"],
            env={
                "DEVICE_RUNTIME_API_URL": f"http://127.0.0.1:{port}/device-runtime",
                "DEVICE_RUNTIME_ADMIN_TOKEN": "isolated-stdio-token",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            },
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            identity = await session.initialize()
            assert identity.serverInfo.version == __version__
            for tool, source in (
                ("run", {"argv": ["pwd"]}),
                ("bash", {"command": "pwd"}),
            ):
                result = await session.call_tool(
                    tool,
                    {
                        "device_id": "test-device",
                        "operation_id": f"home-{tool}",
                        "purpose": "查看默认目录",
                        **source,
                    },
                )
                assert not result.isError, result.content
                assert result.meta == {"summary": "查看默认目录"}
                assert result.structuredContent == json.loads(result.content[0].text)
                assert calls[-1]["arguments"]["purpose"] == "查看默认目录"
                assert calls[-1]["arguments"]["cwd"] is None
            base = {
                "device_id": "test-device",
                "argv": ["/bin/echo", "never-run"],
                "cwd": str(tmp_path),
            }
            for index, arguments in enumerate(
                (
                    {},
                    {"timeout": 60},
                    {"timeout": 1, "bytes": 1},
                    {"timeout": 300, "bytes": 131072},
                )
            ):
                before = len(calls)
                result = await session.call_tool(
                    "run", {**base, "operation_id": f"valid-{index}", **arguments}
                )
                assert not result.isError, result.content
                assert len(calls) == before + 1
                args = calls[-1]["arguments"]
                assert args["timeout"] == arguments.get("timeout", 60)
                assert isinstance(args["timeout"], (int, float))
                assert args["bytes"] == arguments.get("bytes", 8192)
            for index, arguments in enumerate(
                (
                    {"timeout": 0},
                    {"timeout": 301},
                    {"timeout": "60"},
                    {"bytes": 131073},
                    {"bytes": 1.5},
                    {"bytes": "1"},
                    {"bytes": True},
                )
            ):
                before = len(calls)
                result = await session.call_tool(
                    "run", {**base, "operation_id": f"invalid-{index}", **arguments}
                )
                assert result.isError
                assert len(calls) == before


@pytest.mark.parametrize("key,maximum,default", [("timeout", 300, 60), ("bytes", 131072, 8192)])
async def test_run_advertised_schema_matches_protocol(key, maximum, default):
    from device_runtime.mcp_server import create_mcp

    tools = await create_mcp("http://127.0.0.1:1", "isolated-schema-token").list_tools()
    schema = next(t.inputSchema for t in tools if t.name == "run")
    field = schema["properties"][key]
    assert field["type"] == ("number" if key == "timeout" else "integer")
    assert field.get("minimum", field.get("exclusiveMinimum")) == 0
    assert field["maximum"] == maximum
    assert field["default"] == default


async def test_get_schema_has_execution_id_without_query_id():
    from device_runtime.mcp_server import create_mcp

    tools = await create_mcp("http://127.0.0.1:1", "isolated-schema-token").list_tools()
    schema = next(tool for tool in tools if tool.name == "get").inputSchema
    assert set(schema["required"]) == {"device_id", "execution_id"}
    assert schema["properties"]["timeout"]["default"] == 0


async def test_read_text_advertised_schema_matches_protocol():
    from device_runtime.mcp_server import create_mcp

    tools = await create_mcp("http://127.0.0.1:1", "isolated-schema-token").list_tools()
    schema = next(t.inputSchema for t in tools if t.name == "read_text")
    field = schema["properties"]["max_chars"]
    assert field["type"] == "integer"
    assert field["minimum"] == 1
    assert field["maximum"] == MAX_READ_CHARS
    assert field["default"] == 10000


async def test_stdio_read_text_max_chars_contract(tmp_path):
    with center() as (port, calls):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "device_runtime.mcp_server"],
            env={
                "DEVICE_RUNTIME_API_URL": f"http://127.0.0.1:{port}/device-runtime",
                "DEVICE_RUNTIME_ADMIN_TOKEN": "isolated-stdio-token",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            },
        )
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            base = {
                "device_id": "test-device",
                "path": str(tmp_path / "sample.txt"),
            }
            for index, arguments in enumerate(
                ({}, {"max_chars": 1}, {"max_chars": MAX_READ_CHARS})
            ):
                before = len(calls)
                result = await session.call_tool(
                    "read_text", {**base, "operation_id": f"read-valid-{index}", **arguments}
                )
                assert not result.isError, result.content
                assert len(calls) == before + 1
                assert calls[-1]["arguments"]["max_chars"] == arguments.get("max_chars", 10000)
            for index, arguments in enumerate(
                (
                    {"max_chars": 0},
                    {"max_chars": -1},
                    {"max_chars": MAX_READ_CHARS + 1},
                    {"max_chars": 1.5},
                    {"max_chars": "100"},
                    {"max_chars": True},
                )
            ):
                before = len(calls)
                result = await session.call_tool(
                    "read_text", {**base, "operation_id": f"read-invalid-{index}", **arguments}
                )
                assert result.isError
                assert len(calls) == before


async def test_unknown_arguments_rejected_before_dispatch(tmp_path):
    target = tmp_path / "sentinel"
    target.write_text("original")
    with center() as (port, calls):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "device_runtime.mcp_server"],
            env={
                "HOME": str(tmp_path),
                "DEVICE_RUNTIME_API_URL": f"http://127.0.0.1:{port}/device-runtime",
                "DEVICE_RUNTIME_ADMIN_TOKEN": "isolated-stdio-token",
            },
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            for tool in (await session.list_tools()).tools:
                assert tool.inputSchema["additionalProperties"] is False
                result = await session.call_tool(tool.name, {"unexpected": "not-for-echo"})
                assert result.isError and "Unknown tool argument" in result.content[0].text
                assert "not-for-echo" not in result.content[0].text
            for name, args in [
                ("write_file", {"path": str(target), "content": "changed", "dry_run": True}),
                (
                    "edit_file",
                    {
                        "path": str(target),
                        "edits": [{"oldText": "original", "newText": "changed"}],
                        "dryRun": True,
                    },
                ),
                ("run", {"argv": ["touch", str(tmp_path / "bad")], "workdir": str(tmp_path)}),
                ("bash", {"command": "true", "script": "data"}),
                ("bash", {"command": "true", "workdir": str(tmp_path)}),
            ]:
                for identity in [
                    {"device_id": "local"},
                    {"device_id": "test-device", "operation_id": "no-dispatch"},
                ]:
                    result = await session.call_tool(name, {**identity, **args})
                    assert result.isError and "Unknown tool argument" in result.content[0].text
                    assert target.read_text() == "original" and not (tmp_path / "bad").exists()
            assert not calls


async def test_host_identity_is_per_request_and_local_commands_only(tmp_path):
    import asyncio

    token_key = "AI_ASSISTANT_SANDBOX_CONTEXT_TOKEN"
    with center() as (port, calls):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "device_runtime.mcp_server"],
            env={
                "HOME": str(tmp_path),
                "DEVICE_RUNTIME_API_URL": f"http://127.0.0.1:{port}/device-runtime",
                "DEVICE_RUNTIME_ADMIN_TOKEN": "isolated-stdio-token",
                token_key: "stale",
                "AI_ASSISTANT_SESSION_ID": "stale",
                "AI_ASSISTANT_AGENT_ID": "stale",
            },
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()

            async def check(i):
                env = {
                    token_key: "fixture-only",
                    "AI_ASSISTANT_SESSION_ID": f"ses-{i}",
                    "AI_ASSISTANT_PROJECT_ID": "pro-1",
                    "AI_ASSISTANT_SANDBOX_RUNTIME_GENERATION": "2",
                    "INJECT_UNRELATED": "unexpected",
                }
                probe = 'test -n "$AI_ASSISTANT_SANDBOX_CONTEXT_TOKEN" && test -z "$INJECT_UNRELATED$AI_ASSISTANT_AGENT_ID" && printf %s "$AI_ASSISTANT_SESSION_ID"'
                mode, source = [
                    ("bash", {"command": probe}),
                    ("run", {"argv": ["/bin/sh", "-c", probe]}),
                    ("bash", {"command": probe, "stdin": "separate"}),
                ][i - 1]
                result = await session.call_tool(
                    mode, {"device_id": "local", **source}, meta={"shell_env": env}
                )
                assert not result.isError and "fixture-only" not in result.content[0].text
                assert json.loads(result.content[0].text)["result"]["data"]["output"] == f"ses-{i}"
                await session.call_tool(
                    mode,
                    {"device_id": "test-device", "operation_id": f"op-{i}", **source},
                    meta={"shell_env": env},
                )

            await asyncio.gather(*(check(i) for i in range(1, 4)))
            assert (
                len(calls) == 3
                and "fixture-only" not in json.dumps(calls)
                and "shell_env" not in json.dumps(calls)
            )
            result = await session.call_tool(
                "bash",
                {
                    "device_id": "local",
                    "command": 'test -z "$AI_ASSISTANT_SESSION_ID$AI_ASSISTANT_SANDBOX_CONTEXT_TOKEN$AI_ASSISTANT_AGENT_ID"',
                },
            )
            assert json.loads(result.content[0].text)["state"] == "succeeded"
