"""Offline checks for one version source, one distribution and isolated extras."""

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]

DEVICE = ROOT / "packages/device-runtime/pyproject.toml"
DEVICE_INIT = ROOT / "packages/device-runtime/src/device_runtime/__init__.py"


def _project(path):
    with path.open("rb") as handle:
        return tomllib.load(handle)["project"]


def device_version():
    """Read `ai-device`'s version from its hatch source of truth.

    The device package declares ``dynamic = ["version"]``; the authoritative
    value lives in ``device_runtime.__version__``.
    """
    source = DEVICE_INIT.read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"$', source, re.MULTILINE)
    assert match, "device_runtime.__version__ must stay a plain module-level literal"
    return match.group(1)


def test_declared_versions_are_pep440():
    Version(device_version())
    assert _project(DEVICE)["dynamic"] == ["version"], (
        "ai-device must keep hatch dynamic versioning as the single source"
    )


def test_device_version_matches_hatch_source():
    """The hatch reader and this test must agree on where the version lives."""
    hatch = tomllib.loads(DEVICE.read_text(encoding="utf-8"))["tool"]["hatch"][
        "version"
    ]
    assert hatch["path"] == "src/device_runtime/__init__.py"


def test_one_workspace_member_and_no_retired_dependencies():
    project = _project(DEVICE)
    assert project["name"] == "ai-device"
    assert set(project["scripts"]) == {"device-runtime", "device-mcp"}
    workspace = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"][
        "workspace"
    ]
    assert workspace["members"] == ["packages/device-runtime"]
    locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    assert {p["name"] for p in locked if p["name"].startswith("ai-device")} == {
        "ai-device"
    }
    extras = project["optional-dependencies"]
    assert set(extras) == {"client", "mcp", "server", "ops"}
    for role, items in {"base": project["dependencies"], **extras}.items():
        deps = {canonicalize_name(r.name): r for r in map(Requirement, items)}
        assert not {"ai-device-bash", "ai-device-fs", "fastmcp"}.intersection(deps)
        if role == "client":
            assert set(deps) == {"pillow", "psutil"}
            assert (
                "12.2.0" in deps["pillow"].specifier
                and "12.3.0" not in deps["pillow"].specifier
            )
            assert (
                "7.0.0" in deps["psutil"].specifier
                and "6.0.0" not in deps["psutil"].specifier
            )
        else:
            assert not {"pillow", "psutil"}.intersection(deps)


def test_release_scripts_do_not_hardcode_the_device_version():
    """Guards the fix that removes duplicate version literals from tooling.

    Kept as a separate assertion so a future edit cannot reintroduce a second
    source of truth without failing a named test.
    """
    offenders = []
    for path in sorted((ROOT / "scripts").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r'release_version\s*=\s*"([^"]+)"', text):
            offenders.append(f"{path.name}: release_version={match.group(1)}")
    assert not offenders, (
        "release scripts must derive the version from built artifacts, not "
        f"hardcode it: {offenders}"
    )
