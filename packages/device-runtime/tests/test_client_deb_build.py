import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/build-client-deb.py"
spec = importlib.util.spec_from_file_location("client_deb_build", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_build_hooks_and_layout(tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    cache = tree / "runtime/lib/__pycache__"
    cache.mkdir(parents=True)
    (cache / "module.cpython-313.pyc").write_bytes(b"cache")
    (cache.parent / "legacy.pyc").write_bytes(b"cache")
    (cache.parent / "module.py").write_text("pass")
    original = subprocess.run
    calls = []

    def run(argv, **kwargs):
        if argv[0] == "sh":
            return original(argv, **kwargs)
        calls.append(argv)

    monkeypatch.setattr(module.subprocess, "run", run)
    output = tmp_path / "build"
    result = module.build(tree, output, "0.3.4~dev3")
    assert result.name == "ai-device-client_0.3.4~dev3_amd64.deb"
    assert (output / "root/opt/ai-device-client/runtime/bin/python3").is_file()
    payload = output / "root/opt/ai-device-client"
    assert not list(payload.rglob("*.pyc"))
    assert not list(payload.rglob("__pycache__"))
    assert (payload / "runtime/lib/module.py").is_file()
    entry = output / "root/usr/bin/ai-device-client"
    assert 'device_runtime.client_cli "$@"' in entry.read_text()
    assert entry.stat().st_mode & 0o777 == 0o755
    assert calls[0][:2] == ["dpkg-deb", "--root-owner-group"]
    prerm = (output / "root/DEBIAN/prerm").read_text()
    assert (output / "root/DEBIAN/preinst").read_text() == module.PREINST
    assert "upgrade|remove|deconfigure" in prerm
    assert "inactive:0:0|failed:0:0" in prerm
    assert "python3 -I -B -m device_runtime.client_package stop" in prerm
    postrm = (output / "root/DEBIAN/postrm").read_text()
    assert postrm.index("grep -Fxq") < postrm.index("systemctl disable")
    assert "/var/lib/ai-device-client" not in postrm
    removals = [line.strip() for line in postrm.splitlines() if line.strip().startswith("rm ")]
    assert removals == [
        "rm /etc/systemd/system/ai-device-client.service",
        "rm -rf /etc/ai-device-client || exit 1",
    ]
    # State directories hold the device journal and must never be swept here.
    assert "state" not in postrm.replace("state-dir", "")
    # purge removes configuration and credentials; a plain remove keeps them.
    purge = postrm.split("purge)", 2)[-1]
    assert "/etc/ai-device-client" in purge
    remove_only = postrm.split("purge)")[0]
    assert "rm -rf /etc/ai-device-client" not in remove_only
    # Interpreter caches are created at run time and are not in the manifest.
    assert "__pycache__" in postrm
    assert "-prune" in postrm
    # Caches are often the only content of their directory, so dpkg's own removal
    # leaves the parents behind; prune only what is empty, never a directory
    # that still holds files.
    assert "-depth -type d -empty -delete" in postrm


def test_stop_explains_the_failure_consequence():
    """dpkg cannot roll back a stop when unpacking fails, so say so up front."""
    assert "reinstall a complete package to repair" in module.STOP
    # The note must precede the stop, not follow it: after the stop the
    # remaining scripts see an inactive unit and would skip the message.
    note = module.STOP.index("reinstall a complete package to repair")
    stop = module.STOP.index("client_package stop")
    assert note < stop


@pytest.mark.parametrize("version", ["", "bad", "1\nInjected: yes", "1;false"])
def test_invalid_version_before_writes(tmp_path, version):
    with pytest.raises(ValueError):
        module.build(tmp_path, tmp_path / "output", version)
    assert not (tmp_path / "output").exists()


def test_stop_skips_when_service_is_unregistered(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    script = module.STOP.replace("/etc/systemd/system", str(units))
    result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_stop_refuses_unknown_service_state(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "ai-device-client.service").write_text("[Service]\n")
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "*ActiveState*) echo ActiveState=activating ;;\n"
        "*MainPID*) echo MainPID=42 ;;\n"
        "*ControlPID*) echo ControlPID=0 ;;\n"
        "*) exit 91 ;;\nesac\n"
    )
    systemctl.chmod(0o755)
    script = module.STOP.replace("/etc/systemd/system", str(units))
    result = subprocess.run(
        ["/bin/sh", "-c", script],
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "client state unknown" in result.stderr


def test_postrm_rejects_unrelated_command_without_disabling(tmp_path, monkeypatch):
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    original_run = subprocess.run
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: None)
    output = tmp_path / "output"
    module.build(tree, output, "0.3.4~test")
    units = tmp_path / "units"
    units.mkdir()
    unit = units / "ai-device-client.service"
    content = "ExecStart=/opt/ai-device-client/runtime/bin/python3 -m unrelated\n"
    unit.write_text(content)
    script = (output / "root/DEBIAN/postrm").read_text().replace(
        "/etc/systemd/system", str(units)
    )
    # Replace systemctl with a visible marker; no real service operation.
    marker = tmp_path / "systemctl-called"
    script = script.replace("systemctl ", f"touch {marker}; false ")
    result = original_run(["/bin/sh", "-c", script, "postrm", "remove"], check=False)
    assert result.returncode != 0
    assert unit.read_text() == content
    assert not marker.exists()


def test_postrm_prunes_only_empty_directories(tmp_path, monkeypatch):
    """A cache-only stdlib directory must not survive; a populated one must."""
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    original_run = subprocess.run
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: None)
    output = tmp_path / "output"
    module.build(tree, output, "0.3.4~test")

    program = tmp_path / "opt/ai-device-client"
    cache_only = program / "runtime/lib/python3.13/json"
    cache_only.mkdir(parents=True)
    (cache_only / "__pycache__").mkdir()
    (cache_only / "__pycache__/codec.pyc").write_text("cache")
    kept = program / "runtime/lib/python3.13/asyncio"
    kept.mkdir(parents=True)
    (kept / "tasks.py").write_text("source")

    units = tmp_path / "units"
    units.mkdir()
    script = (output / "root/DEBIAN/postrm").read_text()
    script = script.replace("/etc/systemd/system", str(units))
    script = script.replace("/opt/ai-device-client", str(program))
    script = script.replace("systemctl ", "true # ")

    result = original_run(
        ["/bin/sh", "-c", script, "postrm", "remove"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert not cache_only.exists(), "cache-only directory must be pruned"
    assert (kept / "tasks.py").is_file(), "contents must never be removed"


def test_depends_declares_the_real_glibc_floor(tmp_path, monkeypatch):
    """The declared floor must match what the tree actually needs.

    Shipping the build host's glibc here silently rejects every older host that
    can run the package, so the declaration is checked explicitly.
    """
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **kwargs: None)

    module.build(tree, tmp_path / "build", "0.4.2")
    control = (tmp_path / "build/root/DEBIAN/control").read_text()

    assert f"libc6 (>= {module.MINIMUM_GLIBC})" in control
    # Guards against reintroducing the build host's version as the floor.
    assert "libc6 (>= 2.39)" not in control
    assert control.count("libc6 (>= ") == 1


def test_declared_glibc_floor_matches_the_runtime_requirement():
    """Builders declare a literal so they can run without importing the package.

    That duplication is only safe if something checks it, which is this test.
    """
    from device_runtime import dependencies
    from device_runtime.client_host_glibc import MINIMUM_GLIBC as CLIENT_FLOOR

    assert module.MINIMUM_GLIBC == dependencies.MINIMUM_GLIBC == CLIENT_FLOOR
    assert module.MINIMUM_GLIBC == dependencies.TARGET["glibc"]
    assert module.MINIMUM_GLIBC in dependencies.SUPPORTED_GLIBC


def test_generated_hooks_are_shell_valid(tmp_path, monkeypatch):
    """All four script bodies must survive sh -n with the new branching."""
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **kwargs: None)
    module.build(tree, tmp_path / "build", "0.4.3")
    for name in ("preinst", "prerm", "postinst", "postrm"):
        path = tmp_path / "build/root/DEBIAN" / name
        subprocess.run(["sh", "-n", str(path)], check=True)


def test_strict_umask_leaves_no_unreadable_directory(tmp_path, monkeypatch):
    """A root build under umask 077 must not ship 0700 directories.

    mkdir(mode=...) is still masked by the umask, and dpkg-deb packages payload
    modes verbatim: it only rejects a bad control directory. Measured on a real
    Linux host, the package contained ``drwx------ root/root ./usr/``, which
    would have narrowed the host's own /usr after install. Asserting on every
    directory catches the ones created implicitly by mkdir(parents=True).
    """
    tree = tmp_path / "tree"
    binary = tree / "runtime/bin/python3"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture")
    monkeypatch.setattr(module.subprocess, "run", lambda argv, **kwargs: None)

    previous = os.umask(0o077)
    try:
        module.build(tree, tmp_path / "build", "0.5.6")
    finally:
        os.umask(previous)

    root = tmp_path / "build/root"
    unreadable = [
        str(path.relative_to(root))
        for path in root.rglob("*")
        if path.is_dir() and not path.is_symlink()
        and path.stat().st_mode & 0o055 != 0o055
    ]
    assert unreadable == []
    assert (root / "usr").stat().st_mode & 0o777 == 0o755
    assert (root / "usr/bin").stat().st_mode & 0o777 == 0o755


def _preinst(tmp_path, action="upgrade", guard=None):
    script = module.PREINST.replace(module.STOP, guard or module.STOP)
    script = script.replace("/etc/systemd/system", str(tmp_path / "units"))
    script = script.replace(
        "/opt/ai-device-client/runtime/lib/python3.13/site-packages", str(tmp_path.resolve())
    )
    assert "/opt/ai-device-client/runtime/lib" not in script
    return subprocess.run(["/bin/sh", "-c", script, "preinst", action], check=False)


@pytest.mark.parametrize("pilot", [False, True])
def test_upgrade_removes_retired_caches_before_unpack(tmp_path, pilot):
    dirs = [
        "device_runtime/_fs/patch",
        "mcp_server_fs/core",
        "mcp_server_fs/patch",
        "mcp_server_fs",
        "mcp_server_bash/backends",
        "mcp_server_bash",
    ]
    for name in dirs:
        package = tmp_path / name
        cache = package / "__pycache__"
        cache.mkdir(parents=True)
        (cache / "__init__.cpython-313.pyc").write_bytes(b"cache")
        if not pilot:
            (package / "__init__.py").write_text("pass")
    assert _preinst(tmp_path).returncode == 0
    if not pilot:
        # Simulate dpkg removing only the old manifest's files and directories.
        for name in dirs:
            (tmp_path / name / "__init__.py").unlink()
            (tmp_path / name).rmdir()
    assert list(tmp_path.iterdir()) == [tmp_path / "device_runtime"]
    assert not list((tmp_path / "device_runtime/_fs").iterdir())
    assert _preinst(tmp_path).returncode == 0


def test_upgrade_does_not_follow_links_or_sweep_unrelated_files(tmp_path):
    outside = tmp_path / "device_runtime/__pycache__"
    outside.mkdir(parents=True)
    external = tmp_path / "external/patch/__pycache__"
    external.mkdir(parents=True)
    (external / "keep.pyc").touch()
    (tmp_path / "device_runtime/_fs").symlink_to(tmp_path / "external")
    keep = outside / "live.pyc"
    keep.write_bytes(b"keep")
    fs = tmp_path / "mcp_server_fs"
    cache = fs / "__pycache__"
    cache.mkdir(parents=True)
    (cache / "link.pyc").symlink_to(keep)
    (cache / "notes").touch()
    (fs / "local.pyc").touch()
    (fs / "core").symlink_to(outside.parent)
    (fs / "patch").mkdir()
    (fs / "patch/__pycache__").symlink_to(outside)
    (tmp_path / "mcp_server_bash").symlink_to(outside.parent)
    assert _preinst(tmp_path).returncode == 0
    assert (external / "keep.pyc").exists()
    assert keep.read_bytes() == b"keep"
    assert (cache / "link.pyc").is_symlink()
    assert (cache / "notes").exists() and (fs / "local.pyc").exists()


def test_cleanup_only_after_successful_upgrade_guard(tmp_path):
    cache = tmp_path / "mcp_server_fs/__pycache__"
    cache.mkdir(parents=True)
    file = cache / "test.pyc"
    file.touch()
    assert _preinst(tmp_path, "install").returncode == 0
    assert _preinst(tmp_path, guard="set -eu\nfalse\necho unreachable\n").returncode != 0
    assert file.exists()
