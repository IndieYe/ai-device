"""Local release staging fails closed without contacting or uploading to PyPI."""

import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_artifacts as release
from test_stage_c_tools import candidate


def test_stage_verified_candidate(tmp_path):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    assert len(release.check_files(target)) == 2
    assert all(len(list((target / group).iterdir())) == 2 for group in release.GROUPS)


def test_no_stage_stale_report(tmp_path):
    candidate(tmp_path)
    report = tmp_path / "artifacts/delivery-verification.json"
    data = json.loads(report.read_text())
    data["artifacts"] = {}
    report.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        release.stage(tmp_path, tmp_path / "release")
    assert not (tmp_path / "release").exists()


def test_refuse_existing_directory(tmp_path):
    candidate(tmp_path)
    target = tmp_path / "release"
    target.mkdir()
    with pytest.raises(ValueError, match="already exist"):
        release.stage(tmp_path, target)


@pytest.mark.parametrize("change", ["tamper", "missing", "extra"])
def test_check_rejects_changed_files(tmp_path, change):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    file = next((target / "device").iterdir())
    if change == "tamper":
        file.write_bytes(b"changed")
    elif change == "missing":
        file.unlink()
    else:
        (target / "device/extra.whl").write_bytes(b"extra")
    with pytest.raises(ValueError):
        release.check_files(target)


def test_preflight_requires_only_exact_device_404(tmp_path, monkeypatch):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    requests = []

    def missing(url, **kwargs):
        requests.append(url)
        raise HTTPError(url, 404, "missing", {}, None)

    monkeypatch.setattr(release.urllib.request, "urlopen", missing)
    release.preflight(target, "device")
    assert requests == ["https://pypi.org/pypi/ai-device/0.2.2/json"]


@pytest.mark.parametrize("code", [200, 403, 429, 503])
def test_preflight_stops_on_occupied_or_inconclusive_version(
    tmp_path, monkeypatch, code
):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)

    def response(url, **kwargs):
        if code == 200:
            return io.BytesIO(b"{}")
        raise HTTPError(url, code, "unknown", {}, None)

    monkeypatch.setattr(release.urllib.request, "urlopen", response)
    with pytest.raises(ValueError if code == 200 else HTTPError) as error:
        release.preflight(target, "device")
    if code == 200:
        assert "ai-device 0.2.2 already exists" in str(error.value)
    else:
        assert error.value.code == code


@pytest.mark.parametrize("group", release.GROUPS)
@pytest.mark.parametrize("attestation_count", [0, 1, 2])
def test_public_downloads_match(tmp_path, monkeypatch, group, attestation_count):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    manifest = release.check_files(target)
    if attestation_count:
        names = [name for name in manifest if name.startswith(group + "/")]
        for name in names[:attestation_count]:
            (target / (name + ".publish.attestation")).write_text("proof")
        with pytest.raises(ValueError, match="file set mismatch"):
            release.check_files(target)
    files = [
        {
            "filename": Path(n).name,
            "digests": {"sha256": digest},
            "yanked": False,
            "url": "https://files.pythonhosted.org/" + Path(n).name,
        }
        for n, digest in manifest.items()
        if n.startswith(group + "/")
    ]
    requests = []

    def response(url, **kwargs):
        requests.append(url)
        if url.startswith("https://pypi.org/"):
            return io.BytesIO(json.dumps({"urls": files}).encode())
        return io.BytesIO((target / group / url.rsplit("/", 1)[-1]).read_bytes())

    monkeypatch.setattr(release.urllib.request, "urlopen", response)
    release.check_public(target, group)
    assert len(requests) == 3


@pytest.mark.parametrize(
    "change",
    ["extra", "orphan", "other-group", "directory", "symlink", "missing", "tamper"],
)
def test_public_sidecars_do_not_relax_candidate_checks(tmp_path, monkeypatch, change):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    manifest = release.check_files(target)
    artifact = next(target / n for n in manifest if n.startswith("device/"))
    sidecar = artifact.with_name(artifact.name + ".publish.attestation")
    if change == "directory":
        sidecar.mkdir()
    elif change == "symlink":
        sidecar.symlink_to(artifact.name)
    else:
        sidecar.write_text("proof")
        if change == "extra":
            (target / "device/extra.whl").write_bytes(b"extra")
        elif change == "orphan":
            (target / "device/unknown.whl.publish.attestation").write_text("proof")
        elif change == "other-group":
            (target / "fs").mkdir()
            (target / "fs/other.publish.attestation").write_text("proof")
        elif change == "missing":
            artifact.unlink()
        elif change == "tamper":
            artifact.write_bytes(b"changed")

    def unexpected_network(*args, **kwargs):
        pytest.fail("invalid local candidate must fail before public lookup")

    monkeypatch.setattr(release.urllib.request, "urlopen", unexpected_network)
    with pytest.raises(ValueError):
        release.check_public(target, "device")


@pytest.mark.parametrize(
    "change", ["download", "digest", "missing", "yanked", "host", "duplicate"]
)
def test_public_sidecars_do_not_hide_public_mismatch(tmp_path, monkeypatch, change):
    candidate(tmp_path)
    target = tmp_path / "release"
    release.stage(tmp_path, target)
    manifest = release.check_files(target)
    files = []
    for name, digest in manifest.items():
        if name.startswith("device/"):
            (target / (name + ".publish.attestation")).write_text("proof")
            files.append(
                {
                    "filename": Path(name).name,
                    "digests": {"sha256": digest},
                    "yanked": False,
                    "url": "https://files.pythonhosted.org/" + Path(name).name,
                }
            )

    if change == "digest":
        files[0]["digests"]["sha256"] = "0" * 64
    elif change == "missing":
        files.pop()
    elif change == "duplicate":
        files.append(files[0])
    elif change == "yanked":
        files[0]["yanked"] = True
    elif change == "host":
        files[0]["url"] = "https://example.invalid/artifact"

    def response(url, **kwargs):
        if url.startswith("https://pypi.org/"):
            return io.BytesIO(json.dumps({"urls": files}).encode())
        if change == "download":
            return io.BytesIO(b"wrong public bytes")
        return io.BytesIO((target / "device" / url.rsplit("/", 1)[-1]).read_bytes())

    monkeypatch.setattr(release.urllib.request, "urlopen", response)
    with pytest.raises(ValueError):
        release.check_public(target, "device")
