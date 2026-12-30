"""Explicit local operations. No center credentials, HTTP or operation replay.

A command owner survives the short CLI process while Bash drains a background
command. Only background results need a cross-process snapshot, never a PID.
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path


def make_operation(device_id, operation_id, action, arguments):
    from .local_args import LocalOperation
    from .protocol import Operation

    model = Operation
    if device_id == "local":
        model = LocalOperation
        if operation_id is not None:
            raise ValueError("local does not support operation_id")
        operation_id = uuid.uuid4().hex
        arguments = arguments.copy()
        key = "cwd" if action == "bash.execute" else "path"
        if key == "cwd" and arguments.get(key) is None:
            arguments[key] = os.getcwd()
        if arguments.get(key):
            arguments[key] = str(Path(arguments[key]).expanduser().absolute())
    elif operation_id is None:
        raise ValueError("remote operation_id required")
    return model(device_id=device_id, operation_id=operation_id, action=action, arguments=arguments)


def _root():
    path = Path.home() / ".device-runtime" / "local"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError("unsafe local state directory")
    return path


def _receipt(action, data):
    return {
        "device_id": "local",
        "state": "unknown"
        if data["state"] == "unknown"
        else ("succeeded" if data["success"] else "failed"),
        "result": {
            "location": {"namespace": "local", "device_id": "local"},
            "action": action,
            "data": data,
        },
    }


_SCOPE_KEYS = ("AI_ASSISTANT_BRANCH_ID", "AI_ASSISTANT_SANDBOX_RUNTIME_GENERATION")
_CONTEXT_TOKEN = "AI_ASSISTANT_SANDBOX_CONTEXT_TOKEN"
_CONTEXT_KEYS = (
    *_SCOPE_KEYS,
    _CONTEXT_TOKEN,
    "AI_ASSISTANT_SESSION_ID",
    "AI_ASSISTANT_PROJECT_ID",
    "AI_ASSISTANT_AGENT_ID",
    "AI_ASSISTANT_WORK_DIR",
)


def _command_env(shell_env, token_env):
    # The stdio host supplies per-call metadata. Never inherit a previous caller,
    # accept arbitrary environment overrides or persist context in an Operation.
    env = os.environ.copy()
    for key in (*_CONTEXT_KEYS, "AI_ASSISTANT_CALLER_SESSION_ID"):
        env.pop(key, None)
    if isinstance(shell_env, dict) and shell_env.get(_CONTEXT_TOKEN):
        selected = {key: shell_env[key] for key in _CONTEXT_KEYS if key in shell_env}
        if (
            not all(isinstance(v, str) and v and "\0" not in v for v in selected.values())
            or not selected.get("AI_ASSISTANT_PROJECT_ID")
            or not selected.get("AI_ASSISTANT_SESSION_ID")
            or sum(key in selected for key in _SCOPE_KEYS) != 1
        ):
            raise ValueError("invalid host CLI context")
        # Authentication and expiry are verified by the issuing host's CLI API.
        env.update(selected)
    for key in (
        "DEVICE_RUNTIME_ADMIN_TOKEN",
        "DEVICE_RUNTIME_DEVICE_TOKENS",
        "DEVICE_RUNTIME_TOKEN",
        "DEVICE_RUNTIME_API_URL",
        "BASH_CALLER_CONTEXT_TOKEN",
        token_env,
    ):
        if key:
            env.pop(key, None)
    return env


async def local_patch(device_id, patch, dry_run):
    if device_id != "local" or type(dry_run) is not bool or len(patch.encode()) > 4 * 1024**2:
        raise ValueError("invalid local patch")
    from mcp_server_fs.core import apply_patch

    data = (await asyncio.to_thread(apply_patch, patch, dry_run=dry_run)).data
    return _receipt(
        "fs.apply_patch", {**data, "state": "succeeded" if data["success"] else "failed"}
    )


async def execute_local(op, *, token_env=None, shell_env=None):
    if op.device_id != "local":
        raise ValueError("explicit local device required")
    from importlib.util import find_spec

    if not all(find_spec(name) for name in ("mcp_server_bash", "mcp_server_fs")):
        raise ImportError("local requires the client extra")
    if op.action != "bash.execute":
        from .executor import LocalExecutor

        executor = LocalExecutor(await asyncio.to_thread(_root), "local")
        try:
            state, result = await executor(op)
            result["location"]["namespace"] = "local"
            return {"device_id": "local", "state": state, "result": result}
        finally:
            await executor.aclose()
    env = _command_env(shell_env, token_env)
    # Keep the command's output streams independent from MCP stdio. In particular
    # no inherited pipe may keep the caller waiting after BACKGROUND is returned.
    args = [sys.executable, *(["-I"] if sys.flags.isolated else ["-P"]), "-m", __name__]
    data = await asyncio.to_thread(_submit, args, env, op.model_dump_json().encode())
    return _receipt(op.action, data)


def _submit(args, env, payload):
    process = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    try:
        with process.stdin, process.stdout:
            process.stdin.write(payload)
            process.stdin.close()
            line = process.stdout.readline()
        if not line:
            raise OSError("local execution owner failed; check effects before retrying")
        return json.loads(line)
    finally:
        # CLI may exit immediately; a long-lived MCP still needs to reap children.
        if process.poll() is None:
            threading.Thread(target=process.wait, daemon=True).start()


def _save(directory, data):
    tmp = directory / "snapshot.tmp"
    tmp.write_text(json.dumps({k: v for k, v in data.items() if k != "output"}))
    tmp.replace(directory / "snapshot.json")


def _expire(root, now):
    # Only new, explicitly finished owners are eligible. Never interpret paths
    # from snapshots as deletion targets, or follow links into user directories.
    marker = root / ".last-sweep"
    if marker.is_symlink() or (marker.exists() and now - marker.stat().st_mtime < 3600):
        return
    marker.touch(mode=0o600)
    for directory in root.iterdir():
        if not re.fullmatch("[0-9a-f]{32}", directory.name) or directory.is_symlink():
            continue
        done = directory / "finished"
        try:
            if done.is_symlink() or not done.is_file() or now - done.stat().st_mtime < 604800:
                continue
            out = directory / "output"
            if out.is_symlink():
                continue
            if out.is_dir():
                for item in out.iterdir():
                    if re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}\.log", item.name):
                        item.unlink(missing_ok=True)
                out.rmdir()
            artifacts = directory / "artifacts"
            if artifacts.exists():
                artifacts.rmdir()  # only empty, never remove unknown files
            for name in ("snapshot.json", "owner.lock", "finished"):
                (directory / name).unlink(missing_ok=True)
            directory.rmdir()
        except OSError:
            # Concurrent readers/sweepers or unexpected contents: never recurse.
            continue


async def _owner(execution_id, arguments):
    import fcntl

    from .command_executor import CommandExecutor

    lease = None
    root = _root()
    try:
        _expire(root, time.time())
    except OSError:
        pass  # Maintenance must not prevent command execution.
    directory = root / execution_id
    directory.mkdir(mode=0o700)
    executor = CommandExecutor(directory)
    try:
        data = await executor._run_command(arguments)
        pid = data.pop("background_pid", None)
        if data["code"] != "BACKGROUND":
            data["state"] = "succeeded" if data["success"] else "failed"
            print(json.dumps(data), flush=True)
            return
        lease = (directory / "owner.lock").open("xb")
        fcntl.flock(lease, fcntl.LOCK_EX)
        data.update(state="running", execution_id=execution_id)
        _save(directory, data)
        print(json.dumps(data), flush=True)
        sys.stdout.close()
        while True:
            result = await executor.runtime.get_background_result(pid, timeout=30, output_bytes=0)
            if result["code"] != "RUNNING":
                result.pop("background_pid", None)
                result.update(
                    state="succeeded" if result["success"] else "failed",
                    execution_id=execution_id,
                )
                _save(directory, result)
                break
    finally:
        if lease is not None:
            lease.close()
        await executor.aclose()
        (directory / "finished").touch(mode=0o600)


def _snapshot(execution_id, budget):
    try:
        return _read_snapshot(execution_id, budget)
    except FileNotFoundError:  # Expired while being read.
        return {
            "success": False,
            "state": "unknown",
            "code": "EXECUTION_NOT_FOUND",
            "execution_id": execution_id,
        }


def _read_snapshot(execution_id, budget):
    import fcntl

    f = _root() / execution_id / "snapshot.json"
    data = json.loads(f.read_text())
    if data["state"] == "running":
        try:
            with (f.parent / "owner.lock").open("rb") as lease:
                fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            data["code"] = "RUNNING"
        except FileNotFoundError:
            data.update(state="unknown", success=False, code="OWNER_LOST", exit_code=None)
        else:
            # A normal owner writes the terminal snapshot before releasing its lock.
            data = json.loads(f.read_text())
            if data["state"] == "running":
                data.update(state="unknown", success=False, code="OWNER_LOST", exit_code=None)
    if data.get("output_path"):
        try:
            with open(data["output_path"], "rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - budget))
                tail = stream.read(budget)
        except OSError:
            data.update(output="", output_unavailable=True)
        else:
            data.update(
                output=tail.decode(errors="replace"),
                total_bytes=size,
                returned_output_bytes=len(tail),
                truncated=size > budget,
            )
    return data


async def local_get(execution_id, timeout, output_bytes):
    if (
        not re.fullmatch("[a-f0-9]{32}", execution_id)
        or not 0 <= timeout <= 300
        or not 0 <= output_bytes <= 131072
    ):
        raise ValueError("invalid local get arguments")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        data = await asyncio.to_thread(_snapshot, execution_id, output_bytes)
        if data["state"] != "running" or loop.time() >= deadline:
            return _receipt("bash.get", data)
        await asyncio.sleep(min(0.1, deadline - loop.time()))


if __name__ == "__main__":
    # Private stdin pipe; the parent has already validated LocalOperation.
    request = json.load(sys.stdin.buffer)
    if (
        request["device_id"] != "local"
        or request["action"] != "bash.execute"
        or not re.fullmatch("[a-f0-9]{32}", request["operation_id"])
    ):
        raise ValueError("invalid execution owner request")
    asyncio.run(_owner(request["operation_id"], request["arguments"]))
