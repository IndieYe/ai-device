import json
import sys

import pytest

from device_runtime._bash.models import ExecutionRequest, ExecutionTarget


def test_execution_request_rejects_inconsistent_payload():
    target = ExecutionTarget(cwd="/tmp")

    with pytest.raises(ValueError):
        ExecutionRequest(
            tool_mode="run",
            command="echo bad",
            argv=("echo",),
            script_path=None,
            stdin_path=None,
            env_overrides={},
            target=target,
        )


def test_execution_request_rejects_unknown_tool_mode():
    target = ExecutionTarget(cwd="/tmp")

    with pytest.raises(ValueError, match="unsupported tool_mode"):
        ExecutionRequest(
            tool_mode="unknown",  # type: ignore[arg-type]
            command=None,
            argv=None,
            script_path="/tmp/script.sh",
            stdin_path=None,
            env_overrides={},
            target=target,
        )


@pytest.mark.asyncio
async def test_local_run_preserves_argv_boundaries_and_shell_literals(runtime, tmp_path):
    payload = [
        "",
        "space value",
        "$HOME",
        "$(printf injected)",
        "`printf injected`",
        "; echo injected",
        "a|b",
        "中文",
        "line1\nline2",
    ]
    code = "import json,sys; print(json.dumps(sys.argv[1:], ensure_ascii=False))"

    result = await runtime.run_argv(
        argv=(sys.executable, "-c", code, *payload),
        cwd=str(tmp_path),
        output_dir=str(tmp_path),
    )

    assert result["code"] == "OK"
    assert result["tool_mode"] == "run"
    assert json.loads(result["output"]) == payload


@pytest.mark.asyncio
async def test_local_run_receives_env_overrides(runtime, tmp_path):
    result = await runtime.run_argv(
        argv=(sys.executable, "-c", "import os; print(os.environ['RUN_TEST_ENV'])"),
        cwd=str(tmp_path),
        output_dir=str(tmp_path),
        env_overrides={"RUN_TEST_ENV": "visible"},
    )

    assert result["code"] == "OK"
    assert result["output"].strip() == "visible"


@pytest.mark.asyncio
async def test_local_run_background_get_retains_tool_mode(runtime, monkeypatch, tmp_path):

    result = await runtime.run_argv(
        argv=(sys.executable, "-c", "import time; time.sleep(0.1); print('done')"),
        cwd=str(tmp_path),
        timeout=0.01,
        output_dir=str(tmp_path),
    )

    assert result["code"] == "BACKGROUND"
    assert result["tool_mode"] == "run"
    finished = await runtime.get_background_result(
        pid=result["background_pid"],
        timeout=1,
        output_bytes=100,
    )
    assert finished["code"] == "OK"
    assert finished["tool_mode"] == "run"


def test_execution_request_accepts_script_payload():
    target = ExecutionTarget(cwd="/tmp")
    request = ExecutionRequest(
        tool_mode="script",
        command=None,
        argv=None,
        script_path="/tmp/script.sh",
        stdin_path=None,
        env_overrides={},
        target=target,
    )
    assert request.tool_mode == "script"
