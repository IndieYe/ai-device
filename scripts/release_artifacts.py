"""Stage validated files and reconcile public PyPI hashes; never uploads."""

import argparse
import hashlib
import json
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

from capture_evidence import validate_candidate

GROUPS = {"device": "ai-device"}


def stage(root, target):
    hashes = validate_candidate(root)
    if target.exists():
        raise ValueError("release directory must not already exist")
    (target / "device").mkdir(parents=True)
    manifest = {}
    for name, expected in hashes.items():
        destination = target / "device" / name
        shutil.copyfile(root / "dist" / name, destination)
        manifest[f"device/{name}"] = expected
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    check_files(target)


def check_files(target, *, attestations_for=None, groups=GROUPS):
    manifest = json.loads((target / "manifest.json").read_text())
    if {p.name for p in target.iterdir() if p.is_dir()} != set(groups):
        raise ValueError("release group set mismatch")
    # The publish action writes sidecars next to uploaded artifacts. Only public
    # reconciliation permits these exact names; upload preflight stays strict.
    sidecars = {
        name + ".publish.attestation"
        for name in manifest
        if attestations_for in groups and name.startswith(attestations_for + "/")
    }
    actual = {
        str(p.relative_to(target)) for g in groups for p in (target / g).iterdir()
    }
    for name in actual & sidecars:
        if not (target / name).is_file() or (target / name).is_symlink():
            raise ValueError(f"invalid attestation sidecar: {name}")
    actual -= sidecars
    if actual != set(manifest) or len(actual) != 2 * len(groups):
        raise ValueError("release file set mismatch")
    for group, project in groups.items():
        version = group_version(manifest, group)
        prefix = group + "/" + project.replace("-", "_") + "-" + version
        if not {prefix + ".tar.gz", prefix + "-py3-none-any.whl"} <= actual:
            raise ValueError("release file set mismatch")
    for name, digest in manifest.items():
        if (target / name).is_symlink() or not (target / name).is_file():
            raise ValueError(f"invalid release file: {name}")
        if hashlib.sha256((target / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"release hash mismatch: {name}")
    return manifest


def group_version(manifest, group):
    (wheel,) = (
        Path(n).name
        for n in manifest
        if n.startswith(group + "/") and n.endswith(".whl")
    )
    version = wheel.split("-")[1] if "-" in wheel else ""
    if not re.fullmatch(r"[0-9][A-Za-z0-9.+_]*", version):
        raise ValueError("invalid wheel version")
    return version


def preflight(target, group):
    """Only an exact 404 for the new Device version allows a first upload."""
    project = GROUPS[group]
    version = group_version(check_files(target), group)
    url = f"https://pypi.org/pypi/{project}/{version}/json"
    try:
        with urllib.request.urlopen(url, timeout=20):
            raise ValueError(f"{project} {version} already exists; stop and reconcile")
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
    print(f"Confirmed absent: {project} {version}")


def check_public(target, group, *, groups=GROUPS):
    manifest = check_files(target, attestations_for=group, groups=groups)
    files = {Path(n).name: h for n, h in manifest.items() if n.startswith(group + "/")}
    version = group_version(manifest, group)
    url = f"https://pypi.org/pypi/{groups[group]}/{version}/json"
    deadline = time.monotonic() + 300
    while True:
        try:
            with urllib.request.urlopen(url, timeout=20) as response:
                data = json.load(response)
            public = {f["filename"]: f for f in data["urls"]}
            if len(data["urls"]) != len(files) or set(public) != set(files):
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
            print(f"Public hashes and downloads verified: {groups[group]} {version}")
            return
        except urllib.error.HTTPError as error:
            if error.code != 404 or time.monotonic() >= deadline:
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
