"""Use paired stage-one local cores only; never resolve a server-host path."""

import base64
import sys
from pathlib import Path

from .command_executor import CommandExecutor
from .limits import DEFAULT_CONCURRENCY, positive_limit
from .protocol import CAPABILITIES, ImagePayload, Operation
from .tasks import BackgroundTasks


class LocalExecutor(CommandExecutor):
    capabilities = CAPABILITIES

    def __init__(self, state_dir: Path, device_id: str, *, max_active_tasks=DEFAULT_CONCURRENCY):
        max_active_tasks = positive_limit(max_active_tasks)
        if sys.platform not in ("darwin", "linux"):
            raise RuntimeError("only macOS/Linux clients are supported")
        super().__init__(state_dir)
        try:
            from mcp_server_fs.core import (
                ImageReadError,
                edit_file,
                insert_file,
                read_file,
                read_image,
                write_file,
            )
        except ImportError:
            raise RuntimeError(
                "install the paired Bash/FS core builds; published 0.1.0 alone "
                "does not prove that the core API exists"
            ) from None
        self._image_error = ImageReadError
        self._read_image = read_image
        self.files = {
            "fs.read_file": read_file,
            "fs.write_file": write_file,
            "fs.edit_file": edit_file,
            "fs.insert_file": insert_file,
        }
        self.device_id = device_id
        self._file_results = state_dir / "file-results"
        self.tasks = BackgroundTasks(
            state_dir,
            device_id,
            self.runtime,
            self._run_command,
            self._offload,
            max_active_tasks=max_active_tasks,
        )

    def _image_data(self, arguments):
        image = self._read_image(**arguments)
        info = image.info
        return {
            "success": True,
            "path": image.path,
            "image": ImagePayload(
                mime_type=info.mime_type,
                base64=base64.b64encode(info.data).decode("ascii"),
                size=info.size,
                width=info.width,
                height=info.height,
                animated=info.animated,
            ).model_dump(),
        }

    async def __call__(self, operation: Operation):
        if self._closed:
            raise RuntimeError("local executor is closed")
        args = operation.arguments
        if operation.action in {"bash.execute", "bash.get"}:
            data = await self.tasks.execute(operation)
        elif operation.action == "fs.read_image":
            try:
                data = await self._offload(self._image_data, args)
            except self._image_error as exc:
                data = {"success": False, "code": exc.code, "message": exc.message}
        else:
            # Cancellation cannot stop a filesystem thread. Keep ownership until
            # the thread finishes, even if its awaiting operation becomes unknown.
            options = (
                {"temp_dir": self._file_results}
                if operation.action in {"fs.edit_file", "fs.insert_file"}
                else {}
            )
            result = await self._offload(self.files[operation.action], **args, **options)
            data = result.data
        # read_file's successful payload has content, not a success key. Its
        # failure contract is an error field; writes/edits and Bash use success.
        success = "error" not in data if operation.action == "fs.read_file" else data["success"]
        state = "succeeded" if success else "failed"
        return state, {
            "location": {"namespace": "device", "device_id": self.device_id},
            "action": operation.action,
            "data": data,
        }

    async def _close_tasks(self):
        await self.tasks.aclose()
