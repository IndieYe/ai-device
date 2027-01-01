"""Private operator entry contract; standard library only, no installation side effects."""

import hashlib
import json
import os
import re
import stat


def read_json(path, private=False):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("regular file required")
    if private and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError("private file required")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise TypeError("object required")
    return value


def resolve(root):
    active = read_json(root / "active-release.json", private=True)
    release_id = active["release_id"]
    if active["schema_version"] != 1 or not isinstance(release_id, str):
        raise ValueError("invalid binding")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", release_id):
        raise ValueError("invalid release id")
    release = root / "releases" / release_id
    if release.is_symlink() or not release.is_dir():
        raise ValueError("release unavailable")
    manifest_path = release / "release.json"
    manifest = read_json(manifest_path)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if digest != active["manifest_sha256"]:
        raise ValueError("manifest mismatch")
    if manifest["schema_version"] != 1 or manifest["release_id"] != release_id:
        raise ValueError("manifest identity mismatch")
    item = manifest["roles"]["mcp"]
    if item["python"] != "mcp/venv/bin/python":
        raise ValueError("invalid role executable")
    python = release / item["python"]
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError("interpreter unavailable")
    return python


def run(root):
    python = resolve(root)
    env = os.environ.copy()
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "DEVICE_RUNTIME_ADMIN_TOKEN",
        "DEVICE_RUNTIME_DEVICE_TOKENS",
        "DEVICE_RUNTIME_TOKEN",
        "DEVICE_RUNTIME_API_URL",
    ):
        env.pop(key, None)
    # A partial profile must still fail closed.
    if any(
        os.path.lexists(root / name) for name in ("config.json", "credentials.json")
    ):
        config = read_json(root / "config.json", private=True)
        token = read_json(root / "credentials.json", private=True)["admin_token"]
        server_url = config.get("server_url")
        if (
            not isinstance(server_url, str)
            or not server_url
            or not isinstance(token, str)
            or len(token) < 16
        ):
            raise ValueError("private profile unavailable")
        env["DEVICE_RUNTIME_API_URL"] = server_url
        env["DEVICE_RUNTIME_ADMIN_TOKEN"] = token
    os.execve(str(python), [str(python), "-I", "-m", "device_runtime.mcp_server"], env)


def main(root):
    try:
        run(root)
    except (OSError, ValueError, KeyError, TypeError):
        # Do not expose profile, credentials, input payloads or exception strings.
        print(
            json.dumps(
                {"ok": False, "code": "operator_entry_unavailable", "data": None}
            ),
            file=__import__("sys").stderr,
        )
        return 2
    return 0
