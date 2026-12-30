"""Device MCP: only the explicit local target bypasses the center."""

import base64
import os
import sys
from contextlib import asynccontextmanager, nullcontext
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent
from pydantic import Field

from .direct import execute_local, local_get, local_patch, make_operation
from .http_client import DeviceAPI
from .local_args import MIB, LocalEdit
from .protocol import (
    MAX_IMAGE_BYTES,
    MAX_READ_CHARS,
    Identifier,
    ImagePayload,
    canonical,
)
from .version import runtime_version

Target = Annotated[
    Identifier,
    Field(description="Explicit local for this host, otherwise a remote device ID; no fallback"),
]
OperationID = Annotated[
    Identifier | None, Field(description="Required for remote, omit for local (no replay)")
]
DevicePath = Annotated[
    str,
    Field(
        min_length=1,
        max_length=4096,
        description="Remote: absolute POSIX path; local: relative or absolute",
    ),
]


DeviceCwd = Annotated[
    DevicePath | None,
    Field(description="Remote: absolute or omit for home; local: defaults to working directory"),
]


def operation_result(receipt: dict) -> CallToolResult:
    """Keep image bytes out of text/structured summaries; never open device paths here."""
    result = receipt.get("result") or {}
    data = result.get("data") or {}
    image = data.get("image")
    content = []
    if image is not None:
        payload = ImagePayload.model_validate(image)
        raw = base64.b64decode(payload.base64, validate=True)
        if len(raw) != payload.size:
            raise ValueError("image payload size mismatch")
        metadata = payload.model_dump(exclude={"base64"})
        receipt = {
            **receipt,
            "result": {**result, "data": {**data, "image": metadata}},
        }
        content.append(ImageContent(type="image", data=payload.base64, mimeType=payload.mime_type))
    content.insert(0, TextContent(type="text", text=canonical(receipt)))
    return CallToolResult(content=content, structuredContent=receipt)


class DeviceMCP(FastMCP):
    # FastMCP 1.x ignores extra arguments when constructing its argument model.
    # Check raw keys before conversion: a misspelled dry_run must never write.
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema["additionalProperties"] = False
        return tools

    async def call_tool(self, name, arguments):
        tool = self._tool_manager.get_tool(name)
        if tool is not None and arguments.keys() - tool.parameters["properties"].keys():
            raise ToolError("Unknown tool argument; check the input schema")
        return await super().call_tool(name, arguments)


def create_mcp(url: str, token: str):
    api = DeviceAPI(url, token) if url or token else None

    def remote():
        if api is None:
            raise ValueError("center not configured")
        return api

    @asynccontextmanager
    async def lifespan(_):
        async with api if api else nullcontext():
            yield {}

    mcp = DeviceMCP("device_mcp", lifespan=lifespan)
    # FastMCP 1.x does not expose version in its constructor.
    mcp._mcp_server.version = runtime_version()["version"]
    read_only = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
    action = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False}

    @mcp.tool(annotations=read_only)
    async def get_version() -> dict:
        """Read running MCP and center software identities; no upgrade or execution."""
        return {"mcp": runtime_version(), "center": await remote().get_version()}

    @mcp.tool(annotations=read_only)
    async def list_devices(
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 40,
    ) -> dict:
        """List paired devices/online state/capabilities. No local fallback; bounded pagination."""
        return await remote().list_devices(offset=offset, limit=limit)

    @mcp.tool(annotations=read_only)
    async def get_operation(device_id: Identifier, operation_id: Identifier) -> CallToolResult:
        """Query the same operation, including standard image content when available.

        Text metadata retains the device namespace. unknown is not permission to retry.
        """
        if device_id == "local":
            raise ValueError("get_operation is remote only")
        return operation_result(await remote().get_operation(device_id, operation_id))

    async def submit_and_wait(device_id, operation_id, kind, arguments):
        """File operations finish quickly; wait for the result instead of returning 'sent'.

        An unfinished receipt is still returned unchanged, so the stable ID stays the
        only recovery handle; this never resubmits the operation.
        """
        op = make_operation(device_id, operation_id, kind, arguments)
        if device_id == "local":
            return await execute_local(op)
        return await remote().submit_and_wait(op)

    async def execute(device_id, operation_id, arguments):
        if device_id == "local":
            try:
                meta = mcp._mcp_server.request_context.meta
            except LookupError:  # Direct in-process calls have no MCP request.
                meta = None
            return await execute_local(
                make_operation(device_id, operation_id, "bash.execute", arguments),
                shell_env=getattr(meta, "shell_env", None),
            )
        if not operation_id:
            raise ValueError("remote operation_id required")
        return await remote().execute(device_id, operation_id, arguments)

    @mcp.tool(annotations=action)
    async def run(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        argv: Annotated[list[str], Field(min_length=1, max_length=4096)],
        cwd: DeviceCwd = None,
        timeout: Annotated[float, Field(strict=True, gt=0, le=300)] = 60,
        bytes: Annotated[int, Field(strict=True, ge=0, le=131072)] = 8192,
        timeout_behavior: Literal["background", "kill"] = "background",
        stdin: Annotated[str | None, Field(max_length=4 * MIB)] = None,
        purpose: Annotated[str | None, Field(max_length=1000)] = None,
    ) -> dict:
        """Execute argv on the explicit device. timeout is foreground wait; default continues in background.

        Local: up to 4096 argv items (256 KiB total), stdin 4 MiB. Remote: 256 items, 8192 characters each; keep operation_id for recovery; never replay uncertain execution under a new ID.
        Paths belong to device. Use get with the returned execution_id, not a PID.
        """
        return await execute(
            device_id,
            operation_id,
            {
                "mode": "run",
                "argv": argv,
                "cwd": cwd,
                "timeout": timeout,
                "bytes": bytes,
                "timeout_behavior": timeout_behavior,
                "stdin": stdin,
                "purpose": purpose,
            },
        )

    @mcp.tool(annotations=action)
    async def bash(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        command: str,
        cwd: DeviceCwd = None,
        timeout: Annotated[float, Field(strict=True, gt=0, le=300)] = 60,
        bytes: Annotated[int, Field(strict=True, ge=0, le=131072)] = 8192,
        timeout_behavior: Literal["background", "kill"] = "background",
        purpose: str | None = None,
    ) -> dict:
        """Run a Bash command on device, with the same background/timeout semantics as run."""
        return await execute(
            device_id,
            operation_id,
            {
                "mode": "bash",
                "command": command,
                "cwd": cwd,
                "timeout": timeout,
                "bytes": bytes,
                "timeout_behavior": timeout_behavior,
                "purpose": purpose,
            },
        )

    @mcp.tool(annotations=action)
    async def script(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        script: str,
        cwd: DeviceCwd = None,
        timeout: Annotated[float, Field(strict=True, gt=0, le=300)] = 60,
        bytes: Annotated[int, Field(strict=True, ge=0, le=131072)] = 8192,
        timeout_behavior: Literal["background", "kill"] = "background",
        stdin: Annotated[str | None, Field(max_length=4 * MIB)] = None,
        purpose: str | None = None,
    ) -> dict:
        """Run a managed Bash script after bash -n. Script and stdin are separate device artifacts."""
        return await execute(
            device_id,
            operation_id,
            {
                "mode": "script",
                "script": script,
                "cwd": cwd,
                "timeout": timeout,
                "bytes": bytes,
                "timeout_behavior": timeout_behavior,
                "stdin": stdin,
                "purpose": purpose,
            },
        )

    @mcp.tool(annotations=read_only)
    async def get(
        device_id: Target,
        execution_id: Identifier,
        timeout: Annotated[float, Field(strict=True, ge=0, le=300)] = 0,
        bytes: Annotated[int, Field(strict=True, ge=0, le=131072)] = 200,
    ) -> dict:
        """Get current execution status and output tail. timeout only waits; never cancels execution.

        Use returned execution_id (remote: original operation_id). Output paths are on device.
        """
        if device_id == "local":
            return await local_get(execution_id, timeout, bytes)
        return await remote().get_execution(
            device_id, execution_id, timeout=timeout, output_bytes=bytes
        )

    @mcp.tool(annotations={**read_only, "idempotentHint": True})
    async def read_file(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        path: DevicePath,
        max_chars: Annotated[int, Field(strict=True, ge=1, le=MAX_READ_CHARS)] = 10000,
        type: Literal["chars", "lines"] = "chars",
        offset: Annotated[int, Field(strict=True, ge=0)] = 0,
        limit: Annotated[int | None, Field(strict=True, ge=0)] = None,
        direction: Literal["forward", "backward"] = "forward",
    ) -> dict:
        """Read an explicit device path and return the completed result.

        Waits for the file result within a bounded budget; an unfinished receipt keeps
        the same operation_id for get_operation. Never reads through center FS.
        """
        return await submit_and_wait(
            device_id,
            operation_id,
            "fs.read_file",
            {
                "path": path,
                "max_chars": max_chars,
                "type": type,
                "offset": offset,
                "limit": limit,
                "direction": direction,
            },
        )

    @mcp.tool(annotations=action)
    async def apply_patch(
        device_id: Literal["local"],
        patch: str,
        dry_run: Annotated[bool, Field(strict=True)] = False,
    ) -> dict:
        """Local only: UTF-8 *** Begin Patch ... *** End Patch. Add, Update, Move or Delete File. dry_run previews without writing."""
        return await local_patch(device_id, patch, dry_run)

    @mcp.tool(annotations=action)
    async def write_file(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        path: DevicePath,
        content: Annotated[str, Field(max_length=4 * MIB)],
    ) -> dict:
        """Write an explicit device path. Remote stable ID deduplicates; unknown/failed may have side effects."""
        return await submit_and_wait(
            device_id, operation_id, "fs.write_file", {"path": path, "content": content}
        )

    @mcp.tool(annotations=action)
    async def edit_file(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        path: DevicePath,
        edits: Annotated[list[LocalEdit], Field(min_length=1, max_length=1024)],
        dry_run: Annotated[bool, Field(strict=True)] = False,
        include_diff: Annotated[bool, Field(strict=True)] = False,
    ) -> dict:
        """Use unique oldText with surrounding context for each sequential edit. Older clients may replace the first match. Remote stable ID required; never blindly retry."""
        return await submit_and_wait(
            device_id,
            operation_id,
            "fs.edit_file",
            {
                "path": path,
                "edits": [edit.model_dump() for edit in edits],
                "dry_run": dry_run,
                "include_diff": include_diff,
            },
        )

    @mcp.tool(annotations=action)
    async def insert_file(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        path: DevicePath,
        text: Annotated[str, Field(max_length=4 * MIB)],
        line: Annotated[int | None, Field(strict=True, ge=1)] = None,
        before: Annotated[str | None, Field(min_length=1, max_length=65536)] = None,
        after: Annotated[str | None, Field(min_length=1, max_length=65536)] = None,
        at_end: Annotated[bool, Field(strict=True)] = False,
        dry_run: Annotated[bool, Field(strict=True)] = False,
        include_diff: Annotated[bool, Field(strict=True)] = False,
    ) -> dict:
        """Insert at exactly one of line/before/after/at_end on the explicit device.
        Use nonempty unique anchors; older clients may use the first match.

        dry_run previews without writing. Every changed remote request needs its own stable ID;
        never change ID to retry an uncertain execution. Diff may be omitted by result limits.
        """
        return await submit_and_wait(
            device_id,
            operation_id,
            "fs.insert_file",
            {
                "path": path,
                "text": text,
                "line": line,
                "before": before,
                "after": after,
                "at_end": at_end,
                "dry_run": dry_run,
                "include_diff": include_diff,
            },
        )

    @mcp.tool(annotations=read_only)
    async def read_image(
        device_id: Target,
        *,
        operation_id: OperationID = None,
        path: DevicePath,
        max_bytes: Annotated[int, Field(strict=True, ge=1, le=MAX_IMAGE_BYTES)] = MAX_IMAGE_BYTES,
    ) -> CallToolResult:
        """Read PNG/JPEG/WebP on the explicit device (up to 5 MiB), local reads this host.

        Returns acceptance, not a completion promise. Poll get_operation with the same
        ID to receive standard MCP image content. No resizing or silent format conversion.
        """
        return operation_result(
            await submit_and_wait(
                device_id, operation_id, "fs.read_image", {"path": path, "max_bytes": max_bytes}
            )
        )

    return mcp


def main():
    import argparse
    import json

    parser = argparse.ArgumentParser(prog="device-mcp")
    parser.add_argument("--version", action="version", version=json.dumps(runtime_version()))
    parser.parse_args()
    try:
        mcp = create_mcp(
            os.environ.get("DEVICE_RUNTIME_API_URL", ""),
            os.environ.get("DEVICE_RUNTIME_ADMIN_TOKEN", ""),
        )
    except ValueError:
        print(
            "Configure DEVICE_RUNTIME_API_URL and a valid DEVICE_RUNTIME_ADMIN_TOKEN",
            file=sys.stderr,
        )
        return 2
    mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
