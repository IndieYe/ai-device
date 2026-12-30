"""Operator-only limits. Never deserialize these models on the wire."""

from typing import ClassVar

from pydantic import Field, model_validator

from .protocol import ARGUMENTS, Edit, EditArgs, ExecutionArgs, InsertArgs, Operation, WriteArgs

MIB = 1024**2


class LocalExecution(ExecutionArgs):
    argv: list[str] | None = Field(default=None, max_length=4096)
    stdin: str | None = Field(default=None, max_length=4 * MIB)
    command: str | None = Field(default=None, min_length=1, max_length=MIB)
    script: str | None = Field(default=None, min_length=1, max_length=MIB)
    output_limit_bytes: int = Field(default=100 * MIB, ge=1024, le=100 * MIB)

    def validate_command(self):
        if not self.argv or not self.argv[0] or any("\0" in v for v in self.argv):
            raise ValueError("invalid argv")
        if sum(len(v.encode()) for v in self.argv) > 256 * 1024:
            raise ValueError("argv too large")

    @model_validator(mode="after")
    def check_bytes(self):
        if (
            len((self.stdin or "").encode()) > 4 * MIB
            or len((self.script or self.command or "").encode()) > MIB
        ):
            raise ValueError("local input too large")
        return self


class LocalWrite(WriteArgs):
    content: str = Field(max_length=4 * MIB)


class LocalInsert(InsertArgs):
    text: str = Field(max_length=4 * MIB)


class LocalEdit(Edit):
    oldText: str = Field(min_length=1, max_length=MIB)
    newText: str = Field(max_length=MIB)


class LocalEdits(EditArgs):
    edits: list[LocalEdit] = Field(min_length=1, max_length=1024)


class LocalOperation(Operation):
    argument_models: ClassVar = {
        **ARGUMENTS,
        "bash.execute": LocalExecution,
        "fs.write_file": LocalWrite,
        "fs.insert_file": LocalInsert,
        "fs.edit_file": LocalEdits,
    }
    payload_limit = 8 * MIB
