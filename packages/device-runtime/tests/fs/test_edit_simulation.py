"""Public contracts for ordered, in-memory editing."""

import pytest

from device_runtime._fs.core import edit_file


@pytest.mark.parametrize("dry_run", [False, True])
def test_later_step_consumes_new_text_then_deletes_it(tmp_path, dry_run):
    target = tmp_path / "text.txt"
    target.write_bytes(b"A\r\nB\r\n")
    result = edit_file(
        str(target),
        [{"oldText": "A\n", "newText": "X\n"}, {"oldText": "X\n", "newText": ""}],
        dry_run=dry_run,
    )
    assert result.data["success"]
    expected = b"B\r\n"
    assert target.read_bytes() == (b"A\r\nB\r\n" if dry_run else expected)


@pytest.mark.parametrize("dry_run", [False, True])
def test_missing_second_step_does_not_publish_partial_text(tmp_path, dry_run):
    target = tmp_path / "file"
    target.write_bytes(b"A\n")
    edits = [{"oldText": "A", "newText": "X"}, {"oldText": "A", "newText": "Y"}]
    error = edit_file(str(target), edits, dry_run=dry_run).data["error"]
    assert error["code"] == "EDIT_FILE_ERROR"
    assert error["details"]["exception_type"] == "ValueError"
    assert error["details"]["reason"] == "Could not find exact match for edit at index 1"
    assert target.read_bytes() == b"A\n"


@pytest.mark.parametrize(
    ("old", "reason"), [("", "empty"), ("missing", "missing"), ("aa", "ambiguous")]
)
def test_simulation_stops_consuming_steps_on_failure(old, reason):
    from device_runtime._fs.simulation import SimulationError, simulate_edits

    def steps():
        yield "A", "aaa"
        yield old, "x"
        pytest.fail("read a step after the first failure")

    with pytest.raises(SimulationError) as caught:
        simulate_edits("A", steps())
    assert (caught.value.index, caught.value.reason) == (1, reason)
    if reason == "ambiguous":
        assert caught.value.details["match_lines"] == [1, 1]
