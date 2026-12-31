"""Stage validated files and reconcile public PyPI hashes; never uploads."""

import argparse
import hashlib
import json
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

from capture_evidence import validate_candidate

# Dependency order: the groups before the next upload must already match PyPI.
GROUPS = {"bash": "ai-device-bash", "fs": "ai-device-fs", "device": "ai-device"}


def stage(root, target):
    validate_candidate(root)
    if target.exists():
        raise ValueError("release directory must not already exist")
    manifest = {}
    for group, name in GROUPS.items():
        files = sorted((root / "dist").glob(name.replace("-", "_") + "-*"))
        if len(files) != 2:
            raise ValueError(f"expected exactly two files for {name}")
        for source in files:
            destination = target / group / source.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            manifest[str(destination.relative_to(target))] = hashlib.sha256(
                destination.read_bytes()
            ).hexdigest()
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def check_files(target, *, attestations_for=None):
    manifest = json.loads((target / "manifest.json").read_text())
    # The publish action writes sidecars next to uploaded artifacts. Only public
    # reconciliation permits these exact names; upload preflight stays strict.
    sidecars = {
        name + ".publish.attestation"
        for name in manifest
        if attestations_for in GROUPS and name.startswith(attestations_for + "/")
    }
    actual = {
        str(p.relative_to(target)) for g in GROUPS for p in (target / g).iterdir()
    }
    for name in actual & sidecars:
        if not (target / name).is_file() or (target / name).is_symlink():
            raise ValueError(f"invalid attestation sidecar: {name}")
    actual -= sidecars
    if actual != set(manifest) or len(actual) != 6:
        raise ValueError("release file set mismatch")
    for name, digest in manifest.items():
        if hashlib.sha256((target / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"release hash mismatch: {name}")
    return manifest


def group_version(manifest, group):
    (wheel,) = (
        Path(n).name
        for n in manifest
        if n.startswith(group + "/") and n.endswith(".whl")
    )
    return wheel.split("-")[1]


def preflight(target, first):
    """Check all dependencies and all pending versions before publishing anything."""
    manifest = check_files(target)
    groups = list(GROUPS)
    start = groups.index(first)
    for group in groups[:start]:
        check_public(target, group, after_upload=False)
    for group in groups[start:]:
        project = GROUPS[group]
        version = group_version(manifest, group)
        url = f"https://pypi.org/pypi/{project}/{version}/json"
        try:
            with urllib.request.urlopen(url, timeout=20):
                raise ValueError(
                    f"{project} {version} already exists; stop and reconcile"
                )
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
        print(f"Confirmed absent: {project} {version}")


def check_public(target, group, *, after_upload=True):
    manifest = check_files(target, attestations_for=group if after_upload else None)
    files = {Path(n).name: h for n, h in manifest.items() if n.startswith(group + "/")}
    version = group_version(manifest, group)
    url = f"https://pypi.org/pypi/{GROUPS[group]}/{version}/json"
    # Only wait for propagation immediately after an upload, never for reused files.
    deadline = time.monotonic() + 300
    while True:
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                data = json.load(response)
            public = {f["filename"]: f for f in data["urls"]}
            if set(public) != set(files):
                raise ValueError("PyPI file set differs from release")
            for name, digest in files.items():
                entry = public[name]
                if entry["digests"]["sha256"] != digest or entry.get("yanked"):
                    raise ValueError(f"PyPI metadata mismatch: {name}")
                download = entry["url"]
                if not download.startswith("https://files.pythonhosted.org/"):
                    raise ValueError("unexpected download host")
                with urllib.request.urlopen(download, timeout=30) as response:
                    downloaded = hashlib.file_digest(response, "sha256").hexdigest()
                if downloaded != digest:
                    raise ValueError(f"download mismatch: {name}")
            print(f"Public hashes and downloads verified: {GROUPS[group]} {version}")
            return
        except urllib.error.HTTPError as error:
            if not after_upload or error.code != 404 or time.monotonic() >= deadline:
                raise
            time.sleep(10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["stage", "check", "preflight", "public"])
    parser.add_argument("--directory", type=Path, default=Path("release"))
    parser.add_argument("--group", choices=list(GROUPS))
    args = parser.parse_args()
    if args.action == "stage":
        stage(Path(__file__).resolve().parents[1], args.directory)
    elif args.action == "check":
        check_files(args.directory)
    elif args.group is None:
        parser.error(f"{args.action} requires --group")
    elif args.action == "preflight":
        preflight(args.directory, args.group)
    else:
        check_public(args.directory, args.group)


if __name__ == "__main__":
    main()
