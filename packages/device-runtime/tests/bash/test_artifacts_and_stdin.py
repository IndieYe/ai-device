import os
import stat
import sys
import time
from pathlib import Path

import pytest

from device_runtime._bash import artifacts as artifact_manager


def test_create_stdin_artifact_is_private_and_cleanup_is_idempotent(tmp_path):
    root = tmp_path / "artifacts"
    stdin_path, execution_artifacts = artifact_manager.create_stdin_artifact(
        "中文\n$HOME\n".encode(),
        str(root),
    )
    path = Path(stdin_path)

    assert path.read_bytes() == "中文\n$HOME\n".encode()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    artifact_manager.cleanup_artifacts(execution_artifacts, str(root))
    artifact_manager.cleanup_artifacts(execution_artifacts, str(root))
    assert not path.parent.exists()


def test_cleanup_artifacts_refuses_paths_outside_managed_root(tmp_path):
    root = tmp_path / "artifacts"
    outside = tmp_path / ("a" * 32)
    outside.mkdir()
    marker = outside / "keep"
    marker.write_text("safe")

    artifact_manager.cleanup_artifacts(
        artifact_manager.ExecutionArtifacts(local_paths=(str(outside),)),
        str(root),
    )

    assert marker.exists()


def test_cleanup_expired_artifacts_only_removes_valid_old_directories(tmp_path):
    root = tmp_path / "artifacts"
    root.mkdir()
    old = root / ("a" * 32)
    fresh = root / ("b" * 32)
    invalid = root / "not-an-execution"
    old.mkdir()
    fresh.mkdir()
    invalid.mkdir()
    now = time.time()
    os.utime(old, (now - 100, now - 100))
    os.utime(fresh, (now, now))
    os.utime(invalid, (now - 100, now - 100))

    removed = artifact_manager.cleanup_expired_artifacts(
        str(root),
        50,
        now=now,
    )

    assert removed == 1
    assert not old.exists()
    assert fresh.exists()
    assert invalid.exists()


@pytest.mark.parametrize("stdin", ["", "中文\nline2\n$HOME"])
@pytest.mark.asyncio
async def test_local_run_reads_stdin_exactly_and_cleans_artifact(runtime, tmp_path, stdin):
    artifact_root = tmp_path / "artifacts"
    stdin_path, execution_artifacts = artifact_manager.create_stdin_artifact(
        stdin.encode(),
        str(artifact_root),
    )
    execution_dir = Path(stdin_path).parent

    result = await runtime.run_argv(
        argv=(sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"),
        cwd=str(tmp_path),
        output_dir=str(tmp_path),
        stdin_path=stdin_path,
        artifacts=execution_artifacts,
        artifact_dir=str(artifact_root),
    )

    assert result["code"] == "OK"
    assert result["output"] == stdin
    assert not execution_dir.exists()


@pytest.mark.asyncio
async def test_large_stdin_does_not_block_background_return_and_cleans_after_finish(
    runtime,
    monkeypatch,
    tmp_path,
):
    artifact_root = tmp_path / "artifacts"
    stdin_path, execution_artifacts = artifact_manager.create_stdin_artifact(
        b"x" * (1024 * 1024),
        str(artifact_root),
    )
    execution_dir = Path(stdin_path).parent

    started = time.monotonic()
    result = await runtime.run_argv(
        argv=(sys.executable, "-c", "import time; time.sleep(0.15)"),
        cwd=str(tmp_path),
        timeout=0.01,
        output_dir=str(tmp_path),
        stdin_path=stdin_path,
        artifacts=execution_artifacts,
        artifact_dir=str(artifact_root),
    )

    assert result["code"] == "BACKGROUND"
    assert time.monotonic() - started < 0.5
    assert execution_dir.exists()

    finished = await runtime.get_background_result(
        result["background_pid"],
        timeout=1,
        output_bytes=100,
    )
    assert finished["code"] == "OK"
    assert not execution_dir.exists()


@pytest.mark.asyncio
async def test_start_failure_cleans_stdin_artifact(runtime, tmp_path):
    artifact_root = tmp_path / "artifacts"
    stdin_path, execution_artifacts = artifact_manager.create_stdin_artifact(
        b"input",
        str(artifact_root),
    )
    execution_dir = Path(stdin_path).parent

    result = await runtime.run_argv(
        argv=(str(tmp_path / "missing-program"),),
        cwd=str(tmp_path),
        output_dir=str(tmp_path),
        stdin_path=stdin_path,
        artifacts=execution_artifacts,
        artifact_dir=str(artifact_root),
    )

    assert result["code"] == "EXECUTION_ERROR"
    assert not execution_dir.exists()


@pytest.mark.asyncio
async def test_timeout_kill_cleans_stdin_artifact(runtime, tmp_path):
    artifact_root = tmp_path / "artifacts"
    stdin_path, execution_artifacts = artifact_manager.create_stdin_artifact(
        b"input",
        str(artifact_root),
    )
    execution_dir = Path(stdin_path).parent

    result = await runtime.run_argv(
        argv=(sys.executable, "-c", "import time; time.sleep(10)"),
        cwd=str(tmp_path),
        timeout=0.01,
        timeout_behavior="kill",
        output_dir=str(tmp_path),
        stdin_path=stdin_path,
        artifacts=execution_artifacts,
        artifact_dir=str(artifact_root),
    )

    assert result["code"] == "TIMEOUT"
    assert not execution_dir.exists()


def test_create_script_artifacts_are_private_and_share_execution_dir(tmp_path):
    script_path, stdin_path, execution_artifacts = artifact_manager.create_script_artifacts(
        b"printf ok\n",
        b"input",
        str(tmp_path),
    )

    script_file = Path(script_path)
    stdin_file = Path(stdin_path)
    assert script_file.parent == stdin_file.parent
    assert stat.S_IMODE(script_file.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(script_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(stdin_file.stat().st_mode) == 0o600
    assert script_file.read_bytes() == b"printf ok\n"
    assert stdin_file.read_bytes() == b"input"

    artifact_manager.cleanup_artifacts(execution_artifacts, str(tmp_path))
    assert not script_file.parent.exists()
