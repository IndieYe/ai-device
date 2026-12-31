"""Rebuild sdists and test installed wheels outside the checkout (no real devices)."""

import argparse
import hashlib
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

from capture_evidence import candidate_files
from verify_delivery import execute

ROOT = Path(__file__).resolve().parents[1]


def run(args, cwd, env, timeout=240):
    print(execute(args, cwd, env, timeout=timeout), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", default="3.13")
    args = parser.parse_args()
    inputs = candidate_files(ROOT)
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(
            ("DEVICE_", "MCP_", "PYTHONPATH", "UV_PROJECT", "VIRTUAL_ENV")
        ):
            env.pop(key, None)
    env["UV_NO_CACHE"] = "1"
    with tempfile.TemporaryDirectory(prefix="ai-device-artifacts-") as directory:
        # Resolve the temp root: on macOS TMPDIR is under the /tmp -> private/tmp
        # symlink, so an unresolved path makes Path(__file__) (as pytest reports
        # it) and Path(__file__).resolve() (as the build scripts use it) disagree
        # on a path that points at the same file. One launcher-build test compares
        # those two spellings directly. Resolving here keeps them identical and
        # is a no-op where the temp root has no symlink.
        work = Path(directory).resolve()
        wheels = work / "wheels"
        wheels.mkdir()
        for archive in sorted((ROOT / "dist").glob("*.tar.gz")):
            unpack = work / archive.name.removesuffix(".tar.gz")
            unpack.mkdir()
            with tarfile.open(archive) as tar:
                tar.extractall(unpack, filter="data")
            source = next(unpack.iterdir())
            run(
                ["uv", "build", "--wheel", "--out-dir", str(wheels), str(source)],
                work,
                env,
            )
        artifacts = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in wheels.glob("*.whl")
        }
        if artifacts != {n: h for n, h in inputs.items() if n.endswith(".whl")}:
            raise ValueError("rebuilt wheel differs from candidate")
        (wheel,) = wheels.glob("ai_device-*.whl")
        base = work / "device-base"
        run(["uv", "venv", "--python", args.python, str(base)], work, env)
        run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(base / "bin/python"),
                str(wheel),
            ],
            work,
            env,
        )
        run(
            [
                str(base / "bin/python"),
                "-I",
                "-c",
                "import importlib.util,importlib.metadata as m,pathlib,sys; import device_runtime,device_runtime.protocol; assert pathlib.Path(device_runtime.__file__).resolve().is_relative_to(pathlib.Path(sys.prefix).resolve()); assert m.version('ai-device'); assert all(importlib.util.find_spec(n) is None for n in ('fastapi','httpx','mcp','PIL','psutil','fastmcp','mcp_server_bash','mcp_server_fs')); print('Device base installed independently')",
            ],
            work,
            env,
        )
        venv = work / "venv"
        run(["uv", "venv", "--python", args.python, str(venv)], work, env)
        python = venv / "bin/python"
        requirements = [
            str(wheel) + "[client,server,ops,mcp]",
            "pytest",
            "pytest-asyncio",
        ]
        run(["uv", "pip", "install", "--python", str(python), *requirements], work, env)
        run(
            [
                str(python),
                "-I",
                "-c",
                """import importlib.util, pathlib, sys
from importlib.metadata import distribution
import device_runtime, device_runtime._bash.core, device_runtime._fs.core
for module in (device_runtime, device_runtime._bash.core, device_runtime._fs.core):
    assert pathlib.Path(module.__file__).resolve().is_relative_to(pathlib.Path(sys.prefix).resolve())
assert all(importlib.util.find_spec(n) is None for n in ('mcp_server_bash','mcp_server_fs','fastmcp'))
dist = distribution('ai-device')
assert dist.version == device_runtime.__version__
assert {e.name for e in dist.entry_points if e.group == 'console_scripts'} == {'device-runtime','device-mcp'}
""",
            ],
            work,
            env,
        )
        # The tests resolve their fixtures as Path(__file__).parents[1], so the
        # checkout directories they read must sit next to the copied tests. They
        # also need native/ (C sources) and src/ (package sources used via
        # PYTHONPATH in subprocess scenarios), not just scripts/.
        #
        # They go under ctx/ rather than directly in work/, because
        # device_runtime.version walks up fixed parents from the *installed*
        # package to find native/ and fold those bytes into build_id. Placed at
        # work/native it would become part of the running build's fingerprint,
        # and the ready-state identity assertions would compare a digest of the
        # checkout's sources against one computed from the installed wheel.
        # Under ctx/ that root stays absent, matching a Linux-style tree.
        ctx = work / "ctx"
        ctx.mkdir()
        for name in ("scripts", "tests", "native", "src"):
            shutil.copytree(
                ROOT / "packages/device-runtime" / name,
                ctx / name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        tests = ctx / "tests"
        (work / "pytest.ini").write_text(
            "[pytest]\nasyncio_mode = auto\nasyncio_default_fixture_loop_scope = function\n"
        )
        run(
            [
                str(python),
                "-I",
                "-m",
                "pytest",
                "-c",
                str(work / "pytest.ini"),
                str(tests),
                "-q",
            ],
            work,
            env,
            # The full installed-wheel suite takes ~5 minutes on an arm64 Mac;
            # the default 240s cap cuts a passing run off mid-suite.
            timeout=1800,
        )
        if candidate_files(ROOT) != inputs:
            raise ValueError("candidate changed during verification")
        report = {
            "python": args.python,
            "rebuilt_wheels": artifacts,
            "input_artifacts": inputs,
            "scope": "sdist rebuild, isolated base and bundled core imports, installed-wheel Device full tests; no real deployment",
        }
        (ROOT / "artifacts").mkdir(exist_ok=True)
        (ROOT / "artifacts/artifact-verification.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )


if __name__ == "__main__":
    main()
