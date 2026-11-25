"""Optional Core-only provisioning. No service is started by installation."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERMES_COMMIT = "bf0203a794a07aac3ff764972ab9087baa4e4f4e"
HERMES_REPOSITORY = "https://github.com/NousResearch/hermes-agent.git"
ASSETS = Path(__file__).absolute().parent
MARKER = ".core-bootstrap.json"
TEMPORAL_FILES = ("compose.yaml", "setup-postgres.sh", "dynamicconfig.yaml", "service.py")


def fail(message):
    raise ValueError(message)


def safe_path(path, directory=True):
    for ancestor in (*reversed(path.parents), path):
        if ancestor.is_symlink():
            fail(f"Refuse symlink: {ancestor}")
        if ancestor.exists() and ancestor != path and not ancestor.is_dir():
            fail(f"Refuse non-directory ancestor: {ancestor}")
    if path.exists() and (not path.is_dir() if directory else not path.is_file()):
        fail(f"Refuse conflicting path type: {path}")


def exact_file(path, expected):
    safe_path(path, directory=False)
    if path.exists() and path.read_bytes() != expected:
        fail(f"Existing asset differs; reconcile explicitly: {path}")


def create_file(path, content, mode=0o600):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".bootstrap-write-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def run(command, **kwargs):
    subprocess.run([str(argument) for argument in command], check=True, **kwargs)


def git_output(source, *args, env=None):
    return subprocess.check_output(["git", "-C", str(source), *args], text=True, env=env).strip()


def state_directory(component, target):
    return target.parents[1] / "States/System" / ("Temporal" if component == "temporal" else "Hermes")


def hermes_environment(target):
    state = state_directory("hermes", target)
    # Deliberately do not inherit provider credentials, Python/uv overrides or user config.
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT") if key in os.environ}
    env["PATH"] = str(target / "no-system-packages") + os.pathsep + env.get("PATH", os.defpath)
    env.update({
        "HOME": str(state / "private-home"),
        "HERMES_HOME": str(state),
        "HERMES_RUNTIME_DIR": str(target / "tools"),
        "XDG_CACHE_HOME": str(target / "cache"),
        "XDG_CONFIG_HOME": str(state / "private-home/.config"),
        "XDG_DATA_HOME": str(state / "private-home/.local/share"),
        "UV_CACHE_DIR": str(target / "cache/uv"),
        "UV_PYTHON_INSTALL_DIR": str(target / "bootstrap-python"),
        "UV_PYTHON_BIN_DIR": str(state / "private-home/bin"),
        "UV_NO_CONFIG": "1",
        "NPM_CONFIG_CACHE": str(target / "cache/npm"),
        "NPM_CONFIG_USERCONFIG": str(state / "private-home/.npmrc"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


def generated_files(component, target):
    if component == "temporal":
        return {name: (ASSETS / "temporal" / name).read_bytes() for name in TEMPORAL_FILES}
    # Resolve the wrapper relative to itself, not the caller's cwd; paths may contain spaces.
    wrapper = """#!/bin/sh
set -eu
runtime=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
exec python3 -B "$runtime/launch.py" "$@"
"""
    launcher = """import os
from pathlib import Path
import sys
from bootstrap import hermes_environment
root = Path(__file__).absolute().parent
os.execve(str(root / 'hermes-agent/.hermes/bin/hermes'),
          [str(root / 'hermes-agent/.hermes/bin/hermes'), *sys.argv[1:]],
          hermes_environment(root))
"""
    files = {"bootstrap.py": Path(__file__).read_bytes(), "launch.py": launcher.encode(),
             "bin/hermes": wrapper.encode()}
    # Upstream PM can auto-repair Linux libatomic through host package managers.
    # Preflight diagnoses missing libraries; these subprocess-local guards forbid repair.
    refusal = b"#!/bin/sh\nprintf '%s\\n' 'System package installation is disabled in this scoped Hermes runtime; preinstall prerequisites explicitly.' >&2\nexit 2\n"
    for command in ("sudo", "apt-get", "dnf", "yum", "zypper", "pacman", "apk", "brew"):
        files["no-system-packages/" + command] = refusal
    return files


def receipt(component, root, files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + data + b"\0")
    digest.update(Path(__file__).read_bytes())
    return {"owner": "AgentFabric Core optional bootstrap", "component": component,
            "root": str(root), "recipe_sha256": digest.hexdigest()}


def preflight_owned(directory, identity):
    safe_path(directory)
    marker = directory / MARKER
    safe_path(marker, directory=False)
    if marker.exists():
        if json.loads(marker.read_text()) != identity:
            fail(f"Different bootstrap ownership/root/recipe: {directory}")
    elif directory.exists() and any(directory.iterdir()):
        fail(f"Refuse unowned nonempty installation/state: {directory}")


def preflight(component, target, identity, files):
    preflight_owned(target, identity)
    state = state_directory(component, target)
    preflight_owned(state, identity)
    for name, data in files.items():
        exact_file(target / name, data)
    exact_file(target / ".installed", b"complete\n")
    if component == "temporal":
        private = state
        safe_path(private / "postgres")
        credentials = private / "credentials.json"
        safe_path(credentials, directory=False)
        if credentials.exists():
            values = json.loads(credentials.read_text())
            if set(values) != {"password"} or not isinstance(values["password"], str) or len(values["password"]) < 32:
                fail("Unrecognized Temporal credentials; preserve and reconcile explicitly")
            if credentials.stat().st_mode & 0o077:
                fail(f"Credentials must be private (chmod 600): {credentials}")
        elif (private / "postgres").exists() and any((private / "postgres").iterdir()):
            fail("Database exists without its original credentials; refuse automatic recovery")
    else:
        for name in ("hermes-agent", "tools", "cache", "bootstrap-python"):
            safe_path(target / name)
        safe_path(state / "private-home")
        safe_path(state / "config.yaml", directory=False)
        source = target / "hermes-agent"
        if source.exists() and any(source.iterdir()):
            safe_path(source / ".git")
            if not (source / ".git").is_dir():
                fail(f"Unrecognized interrupted checkout: {source}")
            env = hermes_environment(target)
            remotes = git_output(source, "remote", env=env).splitlines()
            if remotes and (remotes != ["origin"] or git_output(source, "remote", "get-url", "origin", env=env) != HERMES_REPOSITORY):
                fail("Existing Hermes repository origin differs")
            head = subprocess.run(["git", "-C", str(source), "rev-parse", "--verify", "HEAD"],
                                  env=env, text=True, capture_output=True)
            if head.returncode == 0:
                if not remotes or head.stdout.strip() != HERMES_COMMIT:
                    fail("Existing Hermes checkout is not the pinned repository/commit")
                if git_output(source, "status", "--porcelain", "--untracked-files=no", env=env):
                    fail("Existing Hermes tracked source changed; no reset or overwrite is performed")


def prerequisites(components):
    for component in components:
        required = ("docker",) if component == "temporal" else ("git", "tar")
        for executable in required:
            if not shutil.which(executable):
                fail(f"Preinstall {executable}; bootstrap never installs host prerequisites")
        if component == "temporal":
            run(["docker", "compose", "version"])
            run(["docker", "info", "--format", "{{.OSType}}"])
        else:
            if platform.system() not in ("Darwin", "Linux") or platform.machine() not in ("arm64", "aarch64", "x86_64", "AMD64"):
                fail("Hermes bootstrap supports macOS and glibc Linux on arm64/x86_64 only")
            if platform.system() == "Linux":
                if platform.libc_ver()[0] != "glibc":
                    fail("Hermes bootstrap requires glibc Linux (musl/native Windows are not supported)")
                for library in ("libatomic.so.1", "libstdc++.so.6", "libgcc_s.so.1"):
                    try:
                        ctypes.CDLL(library)
                    except OSError:
                        fail(f"Preinstall native dependency {library}; no system package installation is allowed")


def install_hermes(target):
    env = hermes_environment(target)
    for directory in (target / "tools", target / "cache", state_directory("hermes", target) / "private-home"):
        directory.mkdir(mode=0o700, exist_ok=True)
    source = target / "hermes-agent"
    if not (source / ".git").exists():
        # Init/fetch leaves a recognizable repository when the transfer is interrupted.
        run(["git", "init", source], env=env)
    if not git_output(source, "remote", env=env):
        run(["git", "-C", source, "remote", "add", "origin", HERMES_REPOSITORY], env=env)
    head = subprocess.run(["git", "-C", str(source), "rev-parse", "--verify", "HEAD"],
                          env=env, capture_output=True, text=True)
    if head.returncode:
        run(["git", "-C", source, "fetch", "--depth", "1", "origin", HERMES_COMMIT], env=env)
        run(["git", "-C", source, "checkout", "--detach", HERMES_COMMIT], env=env)
    # Upstream PM bootstraps its independently locked runtime from a host interpreter,
    # verifies tool artifacts and owns the all-extra application generation.
    run([sys.executable, "-B", "-m", "pm.cli", "install", "--without", "agent-browser", "--without", "cua-driver"], cwd=source, env=env)
    run([sys.executable, "-I", "-B", "-X", "utf8", "hermes_cli/source_completion.py", "--source", source], cwd=source, env=env)
    if not (source / ".hermes/bin/hermes").is_file():
        fail("Upstream completion did not publish the checkout-local Hermes launcher")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Existing absolute Fabric root containing this Core")
    parser.add_argument("--component", choices=("all", "temporal", "hermes"), default="all")
    parser.add_argument("--prepare", action="store_true", help="Materialize private recipes only; no Docker/network/install")
    parser.add_argument("--plan", action="store_true", help="Read-only preflight and readable plan; no dependencies needed")
    args = parser.parse_args()
    root = args.root
    if not root.is_absolute() or str(root) == "/" or root.resolve() != root:
        fail("Fabric root must be an absolute canonical non-root path without symlink ancestors")
    safe_path(root)
    if not root.is_dir() or ASSETS.parent != root / "Core":
        fail("Place Core at the target root/Core and invoke that copy's bootstrap-host.sh")
    if any(character in str(root) for character in "\n\r\x00"):
        fail("Fabric root must not contain control characters")
    components = ("temporal", "hermes") if args.component == "all" else (args.component,)
    selected = []
    for component in components:
        target = root / ("Services/temporal" if component == "temporal" else "Runtimes/Hermes-runtime")
        files = generated_files(component, target)
        identity = receipt(component, root, files)
        preflight(component, target, identity, files)
        selected.append((component, target, files, identity))
    for component, target, _, _ in selected:
        print(f"{component}: {target}; {'already installed' if (target / '.installed').exists() else 'prepare' if args.prepare else 'install'}; no automatic startup")
    if args.plan:
        return
    pending = [component for component, target, _, _ in selected if not (target / ".installed").exists()]
    if not args.prepare:
        prerequisites(pending)
    os.umask(0o077)
    for component, target, files, identity in selected:
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        create_file(target / MARKER, (json.dumps(identity, sort_keys=True) + "\n").encode())
        state = state_directory(component, target)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        create_file(state / MARKER, (json.dumps(identity, sort_keys=True) + "\n").encode())
        for name, data in files.items():
            executable = name == "bin/hermes" or name.startswith("no-system-packages/")
            # Container UID 1000 must read these nonsecret individual bind mounts.
            public_bind_file = component == "temporal" and name in ("setup-postgres.sh", "dynamicconfig.yaml")
            mode = 0o644 if public_bind_file else 0o700 if executable else 0o600
            create_file(target / name, data, mode)
        if component == "temporal":
            create_file(state / "credentials.json", (json.dumps({"password": secrets.token_hex(32)}) + "\n").encode())
            (state / "postgres").mkdir(mode=0o700, exist_ok=True)
            print("Temporal control: python3 " + shlex.quote(str(target / "service.py")) + " {start|stop|status}")
        else:
            create_file(state / "config.yaml", b"cli:\n  expose_on_path: false\n")
            print("Hermes CLI: " + shlex.quote(str(target / "bin/hermes")))
        if args.prepare or (target / ".installed").exists():
            continue
        if component == "temporal":
            run([sys.executable, "-B", target / "service.py", "pull"])
        else:
            install_hermes(target)
        create_file(target / ".installed", b"complete\n")


if __name__ == "__main__":
    try:
        if sys.version_info < (3, 11):
            fail("Preinstalled Python 3.11+ is required")
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"bootstrap-host: {error}", file=sys.stderr)
        raise SystemExit(2)
