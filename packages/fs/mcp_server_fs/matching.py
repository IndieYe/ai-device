"""Exact matching shared by text edits and patch hunks."""

from dataclasses import dataclass

_MAX_CANDIDATES = 20


@dataclass(frozen=True)
class MatchResult:
    """Character offset and actual matched length in the current text."""

    index: int
    length: int


class AmbiguousMatchError(ValueError):
    """Bounded diagnostics without exposing file content."""

    def __init__(self, content: str, positions: list[int]) -> None:
        super().__init__("Multiple exact matches")
        lines = []
        line, previous = 1, 0
        for pos in positions[:_MAX_CANDIDATES]:
            line += content.count("\n", previous, pos)
            lines.append(line)
            previous = pos
        truncated = len(positions) > _MAX_CANDIDATES
        self.details = {
            "match_count": None if truncated else len(lines),
            "match_lines": lines,
            "truncated": truncated,
        }


def find_unique_match(
    content: str, old_text: str, *, allow_missing_final_newline: bool = False
) -> MatchResult | None:
    """Return the unique span or None; reject empty and ambiguous searches."""
    if not old_text:
        raise ValueError("Empty search text")
    positions = []
    pos = content.find(old_text)
    while pos >= 0:
        positions.append(pos)
        if len(positions) > _MAX_CANDIDATES:
            raise AmbiguousMatchError(content, positions)
        # Count overlapping occurrences, e.g. 'aa' in 'aaa'.
        pos = content.find(old_text, pos + 1)

    length = len(old_text)
    # A patch's last line can also match an unterminated EOF. It competes
    # with full matches, including when it is the 21st candidate.
    if (
        allow_missing_final_newline
        and length > 1
        and old_text.endswith("\n")
        and content.endswith(old_text[:-1])
    ):
        length -= 1
        positions.append(len(content) - length)
    if len(positions) > 1:
        raise AmbiguousMatchError(content, positions)
    return MatchResult(positions[0], length) if positions else None
