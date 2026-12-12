"""Provision shared Temporal and Discord notify transport without starting services."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ASSETS = Path(__file__).absolute().parent
REPO_ROOT = ASSETS.parent
MARKER = ".host-provision.json"
OWNER = "AgentFabric Host provisioning"
RUNTIME_DIRECTORIES = {
    "temporal": "Runtimes/Temporal-runtime",
    "notify": "Runtimes/Notify-runtime",
}
STATE_DIRECTORIES = {
    "temporal": "States/System/Temporal",
    "notify": "States/System/Notify",
}
RECIPE_FILES = {
    "temporal": ("compose.yaml", "setup-postgres.sh", "dynamicconfig.yaml", "service.py"),
    "notify": ("notify.py",),
}


def state_directory(component, target):
    return target.parents[1] / STATE_DIRECTORIES[component]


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


def validate_repo_root(root):
    if any(character in str(root) for character in "\n\r\x00"):
        fail("Repository root must not contain control characters")
    if not root.is_absolute() or str(root) == "/" or root.resolve() != root:
        fail("Repository root must be an absolute canonical non-root path without symlink ancestors")
    safe_path(root)
    if not root.is_dir():
        fail(f"Repository root is not a directory: {root}")
    return root


def exact_file(path, expected):
    safe_path(path, directory=False)
    if path.exists() and path.read_bytes() != expected:
        fail(f"Existing asset differs; reconcile explicitly: {path}")


def create_file(path, content, mode=0o600):
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix=".host-provision-write-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def run(command):
    subprocess.run(command, check=True)


def generated_files(component):
    return {name: (ASSETS / component / name).read_bytes() for name in RECIPE_FILES[component]}


def receipt(component, root, files):
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + data + b"\0")
    return {"owner": OWNER, "component": component,
            "root": str(root), "recipe_sha256": digest.hexdigest()}


def preflight_owned(directory, identity):
    safe_path(directory)
    marker = directory / MARKER
    safe_path(marker, directory=False)
    if marker.exists():
        if json.loads(marker.read_text()) != identity:
            fail(f"Different host provisioning ownership/root/recipe: {directory}")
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
    elif component == "notify":
        bots = state / "bots"
        safe_path(bots)
        if bots.exists() and stat.S_IMODE(bots.stat().st_mode) != 0o700:
            fail(f"Notify bots directory must be private (chmod 700): {bots}")


def temporal_prerequisites():
    if not shutil.which("docker"):
        fail("Preinstall docker; host provisioning never installs host prerequisites")
    run(["docker", "compose", "version"])
    run(["docker", "info", "--format", "{{.OSType}}"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", choices=("all", *RUNTIME_DIRECTORIES), default="all")
    parser.add_argument("--prepare", action="store_true", help="Materialize private recipes only; no Docker/network/install")
    parser.add_argument("--plan", action="store_true", help="Read-only preflight and readable plan; no dependencies needed")
    args = parser.parse_args()
    root = validate_repo_root(REPO_ROOT)
    components = RUNTIME_DIRECTORIES if args.component == "all" else (args.component,)
    selected = []
    for component in components:
        target = root / RUNTIME_DIRECTORIES[component]
        files = generated_files(component)
        identity = receipt(component, root, files)
        preflight(component, target, identity, files)
        selected.append((component, target, files, identity))
    for component, target, _, _ in selected:
        print(f"{component}: {target}; {'already installed' if (target / '.installed').exists() else 'prepare' if args.prepare else 'install'}; no automatic startup")
    if args.plan:
        return
    if not args.prepare and any(component == "temporal" and not (target / ".installed").exists()
                                for component, target, _, _ in selected):
        temporal_prerequisites()
    os.umask(0o077)
    for component, target, files, identity in selected:
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        create_file(target / MARKER, (json.dumps(identity, sort_keys=True) + "\n").encode())
        state = state_directory(component, target)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        create_file(state / MARKER, (json.dumps(identity, sort_keys=True) + "\n").encode())
        for name, data in files.items():
            # Container UID 1000 must read these nonsecret individual bind mounts.
            public_bind_file = component == "temporal" and name in ("setup-postgres.sh", "dynamicconfig.yaml")
            create_file(target / name, data, 0o644 if public_bind_file else 0o600)
        if component == "temporal":
            create_file(state / "credentials.json", (json.dumps({"password": secrets.token_hex(32)}) + "\n").encode())
            (state / "postgres").mkdir(mode=0o700, exist_ok=True)
            print("Temporal control: python3 " + shlex.quote(str(target / "service.py")) + " {start|stop|status}")
        else:
            (state / "bots").mkdir(mode=0o700, exist_ok=True)
            print("Notify CLI: python3 " + shlex.quote(str(target / "notify.py")) + " {send|thread|status}")
        if args.prepare or (target / ".installed").exists():
            continue
        if component == "temporal":
            run([sys.executable, "-B", target / "service.py", "pull"])
        # notify performs no network call and starts nothing; materialization completes install.
        create_file(target / ".installed", b"complete\n")


if __name__ == "__main__":
    try:
        if sys.version_info < (3, 11):
            fail("Preinstalled Python 3.11+ is required")
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"host-provision: {error}", file=sys.stderr)
        raise SystemExit(2)
