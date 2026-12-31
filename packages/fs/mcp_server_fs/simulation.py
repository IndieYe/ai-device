"""Pure text editing for existing files. No file I/O or commits."""

import re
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


def _logical(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _raw_offset(content: str, index: int) -> int:
    # Each CRLF before a logical boundary takes one extra character on disk.
    for pair in re.finditer(r"\r\n", content):
        if pair.start() >= index:
            break
        index += 1
    return index


_ENDING = re.compile(r"\r\n|\r|\n")


def _splice(content: str, start: int, end: int, text: str) -> str:
    # Reuse replaced separators in order. Extra LF inherits the local style;
    # explicitly supplied CRLF and CR remain literal.
    if "\n" in text and "\r" in content:
        replaced = _ENDING.finditer(content, start, end)
        nearby = _ENDING.search(content, start) or _ENDING.search(content)
        fallback = nearby.group() if nearby else "\n"

        def separator(match: re.Match[str]) -> str:
            previous = next(replaced, None)
            if match.group() != "\n":
                return match.group()
            return previous.group() if previous else fallback

        text = _ENDING.sub(separator, text)
    return content[:start] + text + content[end:]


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
                content if allow_missing_final_newline else _logical(content),
                old if allow_missing_final_newline else _logical(old),
                allow_missing_final_newline=allow_missing_final_newline,
            )
        except AmbiguousMatchError as exc:
            raise SimulationError(index, "ambiguous", exc.details) from exc
        if match is None:
            raise SimulationError(index, "missing")
        # A patch can consume one fewer character than len(old) at EOF.
        if allow_missing_final_newline:
            # Patch execution owns its own newline policy.
            content = (
                content[: match.index] + new + content[match.index + match.length :]
            )
        elif old != new:
            start = _raw_offset(content, match.index)
            end = _raw_offset(content, match.index + match.length)
            content = _splice(content, start, end, new)
    return content


def simulate_insert(
    content: str,
    text: str,
    *,
    line: int | None = None,
    before: str | None = None,
    after: str | None = None,
    at_end: bool = False,
) -> tuple[str, str]:
    """Return the edited text and insertion mode, without touching the file."""
    modes_used = sum(value is not None for value in (line, before, after)) + int(at_end)
    if modes_used != 1:
        raise ValueError(
            "Exactly one of line, before, after, or at_end=True must be provided"
        )

    if line is not None:
        if line < 1:
            raise ValueError("line must be >= 1")
        lines = content.splitlines(keepends=True)
        max_line = len(lines) + 1
        if line > max_line:
            raise ValueError(f"line {line} out of range (max {max_line})")
        insertion_index = sum(len(item) for item in lines[: line - 1])
        insertion_mode = "line"
    elif at_end:
        insertion_index = len(content)
        insertion_mode = "at_end"
    else:
        insertion_mode = "before" if before is not None else "after"
        anchor = before if before is not None else after
        if not anchor:
            raise ValueError(f"{insertion_mode} anchor must not be empty")
        match = find_unique_match(_logical(content), _logical(anchor))
        if match is None:
            raise ValueError(f"{insertion_mode} anchor not found")
        insertion_index = match.index + (match.length if after is not None else 0)

        insertion_index = _raw_offset(content, insertion_index)

    modified_content = _splice(content, insertion_index, insertion_index, text)
    return modified_content, insertion_mode
