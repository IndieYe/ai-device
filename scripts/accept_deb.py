"""Destructive installation test for accept-deb.yml's clean hosted Ubuntu VM only."""

import json
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path("/opt/ai-device-client")
PYTHON = ROOT / "runtime/bin/python3"
STATE = Path("/var/lib/ai-device-client")
CONFIG = Path("/etc/ai-device-client")
UNIT = "ai-device-client.service"
SERVICE = Path("/etc/systemd/system") / UNIT


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def version(deb):
    return output("dpkg-deb", "-f", deb, "Version")


def install(deb):
    subprocess.run(["dpkg", "-i", deb], check=True)
    actual = output("dpkg-query", "-W", "-f=${Status} ${Version}", "ai-device-client")
    assert actual == "install ok installed " + version(deb), actual
    assert json.loads((ROOT / "client-package-version.json").read_text())[
        "package_version"
    ] == version(deb)
    identity = json.loads((ROOT / "client-identity.json").read_text())
    assert (
        identity["build_id"]
        and json.loads(output("ai-device-client", "--version")) == identity
    )
    print(actual, identity, flush=True)


def ready():
    subprocess.run(["systemctl", "is-enabled", UNIT], check=True)
    subprocess.run(["systemctl", "is-active", UNIT], check=True)
    pid = int(output("systemctl", "show", UNIT, "-p", "MainPID", "--value"))
    probe = """
import json
from pathlib import Path
from device_runtime.maintenance import request
print(json.dumps(request(Path('/var/lib/ai-device-client/maintenance.sock'), 'status', 'deb_check')))
"""
    status = json.loads(output(PYTHON, "-I", "-B", "-c", probe))
    assert pid > 0 and status["pid"] == pid and status["ready"]
    assert status["runtime_version"] == json.loads(
        output("ai-device-client", "--version")
    )
    print("ready:", pid, status["runtime_version"], flush=True)
    return pid


def snapshot():
    assert (CONFIG / "token").stat().st_mode & 0o777 == 0o600
    saved = [
        p.read_bytes() for p in (CONFIG / "client.json", CONFIG / "token", SERVICE)
    ]
    for name in ("operations", "tasks"):
        path = STATE / (name + ".sqlite3")
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            assert db.execute("pragma quick_check").fetchall() == [("ok",)]
            saved.append(db.execute("select owner from metadata").fetchone())
            rows = db.execute(
                "select operation_id, state, result from operations "
                "where state='succeeded' order by operation_id"
            ).fetchall()
            assert rows, f"missing successful loopback operation in {name}"
            saved.append(rows)
    return saved


def main(temp, scenario):
    if (
        not __debug__
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or scenario not in ("fresh", "upgrade")
        or not (temp / "new.deb").is_file()
    ):
        raise SystemExit("invalid test inputs")
    for path in (ROOT, STATE, CONFIG, SERVICE, Path("/var/log/ai-device-client")):
        if path.exists() or path.is_symlink():
            raise SystemExit(f"not a clean test VM: {path}")
    new, old = temp / "new.deb", temp / "old.deb"
    upgrade = scenario == "upgrade"
    if upgrade:
        subprocess.run(
            ["dpkg", "--compare-versions", version(old), "lt", version(new)], check=True
        )
    install(old if upgrade else new)
    assert not SERVICE.exists() and not CONFIG.exists()
    subprocess.run(
        [
            PYTHON,
            "-I",
            "-B",
            "-m",
            "device_runtime.client_setup",
            "--config-dir",
            CONFIG,
            "--state-dir",
            STATE,
            "--server-url",
            "ws://127.0.0.1:18765",
            "--device-id",
            "deb-test",
            "--token-stdin",
        ],
        input=secrets.token_hex(32),
        text=True,
        check=True,
    )
    subprocess.run(["ai-device-client-register", "--user", "root"], check=True)
    subprocess.run(
        [PYTHON, "-I", "-B", "-m", "device_runtime.client_package", "activate"],
        check=True,
    )
    before = ready()
    if upgrade:
        # The existing loopback fixture submits a finite task and proves a busy
        # upgrade cannot replace the running client. Verify that record survives.
        probe = (
            Path(__file__).resolve().parents[1]
            / "packages/device-runtime/scripts/probe-client-deb-busy.py"
        )
        subprocess.run(
            [PYTHON, "-I", "-B", probe, "--package", new], check=True, timeout=65
        )
        assert ready() == before
        saved = snapshot()
        install(new)
        assert ready() != before
        assert snapshot() == saved, "registration or persisted operation changed"
    print("PASS:", scenario, flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
