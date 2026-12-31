import pytest_asyncio

from device_runtime._bash.core import ExecutionRuntime


@pytest_asyncio.fixture
async def runtime(tmp_path):
    async with ExecutionRuntime(
        output_dir=str(tmp_path / "outputs"), artifact_dir=str(tmp_path / "artifacts")
    ) as instance:
        yield instance
