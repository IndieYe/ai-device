"""Bash execution shared by the device client and lightweight local owner."""

import asyncio
from importlib.util import find_spec
from pathlib import Path


def require_client():
    # The cores ship in every role; only the client extra installs their dependencies.
    if not all(find_spec(name) for name in ("psutil", "PIL")):
        raise ImportError("local execution requires ai-device[client]")


class CommandExecutor:
    def __init__(self, state_dir: Path):
        require_client()
        from ._bash.artifacts import cleanup_artifacts
        from ._bash.core import (
            ExecutionRequest,
            ExecutionRuntime,
            ExecutionTarget,
            create_script_artifacts,
            create_stdin_artifact,
        )

        self._create_script = create_script_artifacts
        self._create_stdin = create_stdin_artifact
        self._cleanup_artifacts = cleanup_artifacts
        self._request = ExecutionRequest
        self._target = ExecutionTarget
        self.runtime = ExecutionRuntime(
            output_dir=str(state_dir / "output"), artifact_dir=str(state_dir / "artifacts")
        )
        self._workers = set()
        self._closed = False
        self._close_task = None

    def _track_worker(self, coroutine):
        worker = asyncio.create_task(coroutine)
        self._workers.add(worker)

        def done(task):
            self._workers.discard(task)
            if not task.cancelled():
                task.exception()

        worker.add_done_callback(done)
        return worker

    async def _offload(self, function, *args, **kwargs):
        return await asyncio.shield(
            self._track_worker(asyncio.to_thread(function, *args, **kwargs))
        )

    async def _prepare_stdin(self, text):
        worker = self._track_worker(
            asyncio.to_thread(self._create_stdin, text.encode("utf-8"), self.runtime.artifact_dir)
        )
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            # A preparation thread may finish after its caller is cancelled. Keep
            # ownership and clean that artifact before executor shutdown returns.
            async def discard():
                _, artifacts = await worker
                await asyncio.to_thread(
                    self._cleanup_artifacts, artifacts, self.runtime.artifact_dir
                )

            self._track_worker(discard())
            raise

    @staticmethod
    def _device_home():
        home = Path.home()
        if not home.is_absolute() or not home.is_dir():
            raise ValueError("invalid device home")
        return str(home)

    async def _run_command(self, args):
        cwd = args["cwd"]
        if cwd is None:
            try:
                cwd = await self._offload(self._device_home)
            except (OSError, RuntimeError, ValueError):
                return {"success": False, "code": "HOME_CWD_UNAVAILABLE", "exit_code": None}
        stdin_path, artifacts = None, None
        handed_off = False
        script_path = None
        mode = args["mode"]
        if mode == "script":
            worker = self._track_worker(
                asyncio.to_thread(
                    self._create_script,
                    args["script"].encode(),
                    args["stdin"].encode() if args.get("stdin") is not None else None,
                    self.runtime.artifact_dir,
                )
            )
            try:
                script_path, stdin_path, artifacts = await asyncio.shield(worker)
            except asyncio.CancelledError:

                async def discard():
                    _, _, pending = await worker
                    await asyncio.to_thread(
                        self._cleanup_artifacts, pending, self.runtime.artifact_dir
                    )

                self._track_worker(discard())
                raise
        elif args.get("stdin") is not None:
            stdin_path, artifacts = await self._prepare_stdin(args["stdin"])
        try:
            request = self._request(
                tool_mode=mode,
                command=args.get("command"),
                argv=tuple(args["argv"]) if mode == "run" else None,
                script_path=script_path,
                stdin_path=stdin_path,
                env_overrides={},
                target=self._target(cwd=cwd),
                artifacts=artifacts,
            )
            data = await self.runtime.run_execution(
                request,
                timeout=args["timeout"],
                max_output_bytes=args["bytes"],
                timeout_behavior=args["timeout_behavior"],
                max_output_file_bytes=args["output_limit_bytes"],
            )
            handed_off = data.get("code") == "BACKGROUND"
            return data
        finally:
            # Background drains, not the short start request, own stdin lifetime.
            if artifacts is not None and not handed_off:
                await self._offload(self._cleanup_artifacts, artifacts, self.runtime.artifact_dir)

    async def aclose(self):
        self._closed = True
        if self._close_task is None:

            async def cleanup():
                await self._close_tasks()
                while self._workers:
                    await asyncio.gather(*tuple(self._workers), return_exceptions=True)
                await self.runtime.aclose()

            self._close_task = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(self._close_task)
        except asyncio.CancelledError:
            while not self._close_task.done():
                try:
                    await asyncio.shield(self._close_task)
                except asyncio.CancelledError:
                    continue
            self._close_task.result()
            raise

    async def _close_tasks(self):
        """Only the remote client has a persistent task manager."""
