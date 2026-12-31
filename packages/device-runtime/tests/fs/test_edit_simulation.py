"""Public contracts for ordered, in-memory editing across both entry points."""

import pytest

from device_runtime._fs.core import apply_patch, edit_file


@pytest.mark.parametrize("tool", ["edit", "patch"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_later_step_consumes_new_text_then_deletes_it(tmp_path, tool, dry_run):
    target = tmp_path / "text.txt"
    target.write_bytes(b"A\r\nB\r\n")
    if tool == "edit":
        result = edit_file(
            str(target),
            [{"oldText": "A\n", "newText": "X\n"}, {"oldText": "X\n", "newText": ""}],
            dry_run=dry_run,
        )
    else:
        result = apply_patch(
            f"*** Begin Patch\n*** Update File: {target}\n@@\n-A\n+X\n@@\n-X\n*** End Patch",
            dry_run=dry_run,
        )
    assert result.data["success"]
    expected = b"B\r\n" if tool == "edit" else b"B\n"
    assert target.read_bytes() == (b"A\r\nB\r\n" if dry_run else expected)


@pytest.mark.parametrize("dry_run", [False, True])
def test_missing_second_step_does_not_publish_partial_text(tmp_path, dry_run):
    first, second = tmp_path / "first", tmp_path / "second"
    for path in (first, second):
        path.write_bytes(b"A\n")
    edits = [{"oldText": "A", "newText": "X"}, {"oldText": "A", "newText": "Y"}]
    error = edit_file(str(second), edits, dry_run=dry_run).data["error"]
    assert error["code"] == "EDIT_FILE_ERROR"
    assert error["details"]["exception_type"] == "ValueError"
    assert error["details"]["reason"] == "Could not find exact match for edit at index 1"
    patch = f"""*** Begin Patch
*** Update File: {first}
@@
-A
+B
*** Update File: {second}
@@
-A
+X
@@
-A
+Y
*** End Patch"""
    error = apply_patch(patch, dry_run=dry_run).data["error"]
    assert error["code"] == "PATCH_CONTEXT_NOT_FOUND"
    assert error["details"] == {"path": str(second), "hunk_index": 1}
    assert first.read_bytes() == second.read_bytes() == b"A\n"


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


def test_patch_rejects_empty_match_instead_of_inserting(tmp_path):
    target = tmp_path / "sample"
    target.write_bytes(b"A\n")
    patch = f"*** Begin Patch\n*** Update File: {target}\n@@\n+B\n*** End Patch"
    result = apply_patch(patch).data
    assert result["error"]["code"] == "PATCH_INVALID_OPERATION"
    assert target.read_bytes() == b"A\n"
