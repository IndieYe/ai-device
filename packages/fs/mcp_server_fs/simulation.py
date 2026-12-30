"""Pure, ordered text replacement for existing files. No file I/O or commits."""

from collections.abc import Iterable
from typing import Literal

from .matching import AmbiguousMatchError, find_unique_match


class SimulationError(ValueError):
    """Position of the first failed step, without the intermediate file text."""

    def __init__(
        self,
        index: int,
        reason: Literal["empty", "missing", "ambiguous"],
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(f"Replacement {index}: {reason}")
        self.index = index
        self.reason = reason
        self.details = details or {}


def simulate_edits(
    content: str,
    replacements: Iterable[tuple[str, str]],
    *,
    allow_missing_final_newline: bool = False,
) -> str:
    """Apply (old, new) pairs lazily, matching against each preceding result."""
    for index, (old, new) in enumerate(replacements):
        if not old:
            raise SimulationError(index, "empty")
        try:
            match = find_unique_match(
                content, old, allow_missing_final_newline=allow_missing_final_newline
            )
        except AmbiguousMatchError as exc:
            raise SimulationError(index, "ambiguous", exc.details) from exc
        if match is None:
            raise SimulationError(index, "missing")
        # A patch can consume one fewer character than len(old) at EOF.
        content = content[: match.index] + new + content[match.index + match.length :]
    return content
