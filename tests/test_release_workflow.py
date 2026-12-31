"""Static release contract; not proof of remote Actions or OIDC permissions.

Run with: uv run --no-sync --with pyyaml python -m pytest tests/test_release_workflow.py
"""

import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"


@pytest.fixture
def workflow():
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)


def test_manual_default_and_source_gate(workflow):
    assert set(workflow["on"]) == {"workflow_dispatch"}
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["publish"]["default"] == "false"
    assert inputs["expected_commit"]["required"] == "true"
    assert set(inputs) == {"expected_commit", "publish"}
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    prepare = workflow["jobs"]["prepare"]
    assert prepare["if"] == (
        "github.repository == 'IndieYe/ai-device' && github.ref == 'refs/heads/main'"
    )
    gate = next(s for s in prepare["steps"] if s.get("name") == "Check reviewed commit")
    assert gate["env"]["EXPECTED_COMMIT"] == "${{ inputs.expected_commit }}"
    assert '[[ "$EXPECTED_COMMIT" =~ ^[0-9a-f]{40}$ ]]' in gate["run"]
    assert 'test "$(git rev-parse HEAD)" = "$EXPECTED_COMMIT"' in gate["run"]


def test_only_device_can_publish_after_successful_prepare(workflow):
    job = workflow["jobs"]["publish-device"]
    assert job["if"] == "inputs.publish && needs.prepare.result == 'success'"
    assert job["needs"] == "prepare"
    assert job["environment"] == {
        "name": "pypi-device",
        "url": "https://pypi.org/p/ai-device",
    }
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    steps = job["steps"]
    download = next(s for s in steps if "download-artifact" in s.get("uses", ""))
    assert download["with"] == {
        "name": "pypi-release-${{ github.sha }}",
        "path": "release/",
    }
    uploads = [s for s in steps if "pypi-publish" in s.get("uses", "")]
    assert len(uploads) == 1
    assert uploads[0]["with"] == {"packages-dir": "release/device/"}
    check = next(
        s for s in steps if s.get("name") == "Verify immutable candidate before upload"
    )
    assert 'test "$(cat release/source-commit.txt)" = "$GITHUB_SHA"' in check["run"]
    assert check["run"].splitlines()[-1] == (
        "python scripts/release_artifacts.py preflight --group device"
    )
    assert steps.index(download) < steps.index(check) < steps.index(uploads[0])
    assert (
        steps[-1]["run"] == "python scripts/release_artifacts.py public --group device"
    )
    assert not any(s.get("continue-on-error") for s in steps)
    assert not any("uv build" in s.get("run", "") for s in steps)


def test_prepare_is_only_builder_and_has_no_oidc(workflow):
    assert set(workflow["jobs"]) == {
        "prepare",
        "publish-device",
    }
    prepare = workflow["jobs"]["prepare"]
    assert "id-token" not in prepare.get("permissions", {})
    runs = [s.get("run", "") for s in prepare["steps"]]
    required = [
        "uv build --package ai-device",
        "uv run --no-sync python scripts/verify_artifacts.py",
        "uv run --no-sync python scripts/verify_delivery.py",
        "uv run --no-sync python scripts/release_artifacts.py stage",
        "uv run --no-sync python scripts/release_artifacts.py preflight --group device",
    ]
    assert [runs.index(r) for r in required] == sorted(runs.index(r) for r in required)
    assert not any("pypi-publish" in s.get("uses", "") for s in prepare["steps"])


def test_prepare_retains_review_evidence_after_preflight(workflow):
    steps = workflow["jobs"]["prepare"]["steps"]
    check = next(s for s in steps if " preflight --group device" in s.get("run", ""))
    record = next(s for s in steps if "release/source-commit.txt" in s.get("run", ""))
    upload = next(s for s in steps if "upload-artifact" in s.get("uses", ""))
    assert steps.index(check) < steps.index(record) < steps.index(upload)
    assert (
        "artifact-verification.json" in record["run"]
        and "delivery-verification.json" in record["run"]
    )


def test_all_run_blocks_have_valid_bash_syntax(workflow):
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if "run" in step:
                subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)
