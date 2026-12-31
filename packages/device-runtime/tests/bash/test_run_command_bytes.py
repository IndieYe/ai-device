import asyncio
import tempfile
import time

import pytest

from device_runtime._bash import tracking
from device_runtime._bash.output_capture import read_preview_file


@pytest.mark.asyncio
async def test_run_command_uses_head_output_with_default_cap(runtime):
    result = await runtime.run_command(
        command="python3 -c \"print('abcdef')\"",
        cwd=".",
        max_output_bytes=4,
    )

    assert result["success"] is True
    assert result["output"] == "abcd"
    assert result["truncated"] is True
    assert result["returned_output_bytes"] == len("abcd".encode("utf-8"))
    assert result["total_bytes"] == len("abcdef\n".encode("utf-8"))


def test_preview_returns_head_and_tail_and_keeps_full_output(tmp_path):
    path = tmp_path / "output.log"
    original = "START " + "m" * 90 + " END"
    path.write_text(original, encoding="utf-8")

    output, truncated, total_bytes = read_preview_file(str(path), 48)

    assert truncated is True
    assert output.startswith("START ")
    assert "...[output omitted]..." in output
    assert output.endswith(" END")
    assert len(output.encode("utf-8")) <= 48
    assert total_bytes == len(original)
    assert path.read_text() == original


def test_preview_preserves_complete_short_output_and_utf8_boundaries(tmp_path):
    path = tmp_path / "utf8.log"
    original = "首" * 30 + "终" * 30
    path.write_text(original, encoding="utf-8")
    output, truncated, total_bytes = read_preview_file(str(path), 54)
    assert truncated is True
    assert output.startswith("首")
    assert output.endswith("终")
    assert "�" not in output
    assert len(output.encode("utf-8")) <= 54
    assert total_bytes == len(original.encode("utf-8"))
    assert read_preview_file(str(path), total_bytes) == (original, False, total_bytes)


def test_tiny_background_preview_keeps_latest_tail(tmp_path):
    path = tmp_path / "progress.log"
    path.write_text("start-middle-finish", encoding="utf-8")
    assert read_preview_file(str(path), 6) == ("start-", True, 19)
    assert read_preview_file(str(path), 6, prefer_tail_when_small=True) == ("finish", True, 19)


@pytest.mark.asyncio
async def test_run_command_uses_head_and_tail_for_long_output(runtime):
    result = await runtime.run_command(
        command='python3 -c \'print("START" + "x" * 100 + "END")\'',
        cwd=".",
        max_output_bytes=50,
    )
    assert result["output"].startswith("START")
    assert result["output"].endswith("END\n")
    assert "...[output omitted]..." in result["output"]
    assert result["truncated"] is True
    assert result["returned_output_bytes"] <= 50


@pytest.mark.asyncio
async def test_run_command_allows_zero_bytes_and_returns_empty_output(runtime):
    result = await runtime.run_command(
        command="python3 -c \"print('abcdef')\"",
        cwd=".",
        max_output_bytes=4,
        output_bytes=0,
    )

    assert result["success"] is True
    assert result["output"] == ""
    assert result["truncated"] is True
    assert result["returned_output_bytes"] == 0
    assert result["total_bytes"] == len("abcdef\n".encode("utf-8"))


@pytest.mark.asyncio
async def test_run_command_rejects_negative_bytes(runtime):
    result = await runtime.run_command(
        command="python3 -c \"print('abcdef')\"",
        cwd=".",
        max_output_bytes=4,
        output_bytes=-1,
    )

    assert result["success"] is False
    assert result["code"] == "INVALID_BYTES"
    assert result["message"] == "bytes 不能小于 0"
    assert result["returned_output_bytes"] == 0
    assert result["total_bytes"] == 0


@pytest.mark.asyncio
async def test_run_command_clamps_requested_bytes_to_hard_cap(runtime):
    result = await runtime.run_command(
        command="python3 -c \"print('abcdef')\"",
        cwd=".",
        max_output_bytes=4,
        output_bytes=99,
    )

    assert result["success"] is True
    assert result["output"] == "abcd"
    assert result["truncated"] is True
    assert result["returned_output_bytes"] == len("abcd".encode("utf-8"))
    assert result["total_bytes"] == len("abcdef\n".encode("utf-8"))


@pytest.mark.asyncio
async def test_run_command_returns_empty_output_when_command_is_silent(runtime):
    result = await runtime.run_command(
        command='python3 -c "pass"',
        cwd=".",
        max_output_bytes=4,
        output_bytes=0,
    )

    assert result["success"] is True
    assert result["output"] == ""
    assert result["truncated"] is False
    assert result["returned_output_bytes"] == 0
    assert result["total_bytes"] == 0


@pytest.mark.asyncio
async def test_run_command_nonzero_exit_is_unsuccessful(runtime):
    result = await runtime.run_command(
        command="printf 'before-exit'; exit 7",
        cwd=".",
    )

    assert result["success"] is False
    assert result["code"] == "COMMAND_ERROR"
    assert result["exit_code"] == 7
    assert result["output"] == "before-exit"


@pytest.mark.asyncio
async def test_get_not_running_returns_null_total_bytes_and_zero_returned_output_bytes(runtime):
    result = await runtime.get_background_result(pid=999999, output_bytes=200)

    assert result["success"] is False
    assert result["code"] == "NOT_RUNNING"
    assert result["output"] == ""
    assert result["returned_output_bytes"] == 0
    assert result["total_bytes"] is None


@pytest.mark.asyncio
async def test_get_background_result_returns_final_result_without_consuming_finished_process(
    runtime, monkeypatch
):
    task = asyncio.get_running_loop().create_future()
    task.set_result(0)
    process = tracking.BackgroundProcess(
        pid=123,
        display_command="echo hi",
        output_path="/tmp/nope",
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    runtime._tracker.processes.update({123: process})

    result = await runtime.get_background_result(pid=123, output_bytes=50)

    assert result["code"] == "OK"
    assert result["exit_code"] == 0
    assert runtime._tracker.processes == {123: process}


@pytest.mark.asyncio
async def test_get_background_result_can_read_finished_process_repeatedly(
    runtime, monkeypatch, tmp_path
):
    output_path = tmp_path / "repeat.log"
    output_path.write_text("repeat-output", encoding="utf-8")
    task = asyncio.get_running_loop().create_future()
    task.set_result(0)
    process = tracking.BackgroundProcess(
        pid=124,
        display_command="echo repeat",
        output_path=str(output_path),
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    runtime._tracker.processes.update({124: process})

    first = await runtime.get_background_result(pid=124, output_bytes=50)
    second = await runtime.get_background_result(pid=124, output_bytes=50)

    assert first["code"] == "OK"
    assert second["code"] == "OK"
    assert first["output"] == "repeat-output"
    assert second["output"] == "repeat-output"
    assert runtime._tracker.processes == {124: process}


@pytest.mark.asyncio
async def test_get_background_result_returns_running_when_wait_timeout_expires(
    runtime, monkeypatch, tmp_path
):
    output_path = tmp_path / "running.log"
    output_path.write_text("partial", encoding="utf-8")
    task = asyncio.get_running_loop().create_future()
    process = tracking.BackgroundProcess(
        pid=125,
        display_command="sleep 1",
        output_path=str(output_path),
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    runtime._tracker.processes.update({125: process})

    result = await runtime.get_background_result(pid=125, timeout=0.01, output_bytes=50)

    assert result["code"] == "RUNNING"
    assert result["background_pid"] == 125
    assert not task.done()


@pytest.mark.asyncio
async def test_completed_process_retention_cleanup_removes_record(runtime, monkeypatch, tmp_path):
    output_path = tmp_path / "retained.log"
    output_path.write_text("done", encoding="utf-8")
    task = asyncio.get_running_loop().create_future()
    task.set_result(0)
    process = tracking.BackgroundProcess(
        pid=126,
        display_command="echo done",
        output_path=str(output_path),
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    processes = runtime._tracker.processes
    processes[126] = process
    monkeypatch.setattr(runtime._tracker, "retention_seconds", 0)

    runtime._tracker.schedule_cleanup(process)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert processes == {}


@pytest.mark.asyncio
async def test_get_background_result_returns_empty_output_for_silent_process(
    runtime, monkeypatch, tmp_path
):
    output_path = tmp_path / "silent.log"
    output_path.touch()
    task = asyncio.get_running_loop().create_future()
    task.set_result(0)
    process = tracking.BackgroundProcess(
        pid=457,
        display_command="silent command",
        output_path=str(output_path),
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    runtime._tracker.processes.update({457: process})

    result = await runtime.get_background_result(pid=457, output_bytes=50)

    assert result["success"] is True
    assert result["code"] == "OK"
    assert result["output"] == ""
    assert result["returned_output_bytes"] == 0
    assert result["total_bytes"] == 0


@pytest.mark.asyncio
async def test_get_background_result_returns_command_error_after_completion(runtime, monkeypatch):
    with tempfile.NamedTemporaryFile("w+", encoding="utf-8", delete=False) as f:
        f.write("tail-output")
        output_path = f.name

    task = asyncio.get_running_loop().create_future()

    async def complete_later():
        await asyncio.sleep(0)
        task.set_result(7)

    asyncio.create_task(complete_later())
    process = tracking.BackgroundProcess(
        pid=456,
        display_command="bad command",
        output_path=output_path,
        start_time=time.monotonic(),
        task=task,
        tool_mode="bash",
    )
    runtime._tracker.processes.update({456: process})

    result = await runtime.get_background_result(pid=456, timeout=1, output_bytes=50)

    assert result["success"] is False
    assert result["code"] == "COMMAND_ERROR"
    assert result["exit_code"] == 7
    assert result["output"] == "tail-output"
    assert runtime._tracker.processes == {456: process}
