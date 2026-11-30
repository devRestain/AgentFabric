"""Root-scoped Temporal controls. Stop never removes database bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DIRECTORY = Path(__file__).absolute().parent
MARKER = ".host-provision.json"
# Docker on macOS runs in a VM that pauses with host sleep and resumes minutes behind until its
# own NTP poll; Temporal timers then expire on the late correction. Align it to the host first.
CLOCK_TOLERANCE_SECONDS = 0.5
CLOCK_SAMPLES = 3
# Runs in a throwaway container with only CAP_SYS_TIME; the VM kernel clock is shared by all
# containers. The delta is applied to the guest's own reading, so container start-up latency
# does not enter the result.
CLOCK_STEP = ('now=$(date +%s.%N); date -u -s "@$(awk -v n="$now" -v d="$AF_CLOCK_DELTA" '
              "'BEGIN{printf \"%.6f\", n + d}')\" >/dev/null")


def safe(path, directory):
    for ancestor in (*reversed(path.parents), path):
        if ancestor.is_symlink():
            raise ValueError(f"Refuse symlink: {ancestor}")
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"Required {'directory' if directory else 'file'} missing: {path}")


def configuration(port=7233):
    safe(DIRECTORY, True)
    for name in ("compose.yaml", "setup-postgres.sh", "dynamicconfig.yaml", MARKER):
        safe(DIRECTORY / name, False)
    marker = json.loads((DIRECTORY / MARKER).read_text())
    root = DIRECTORY.parents[1]
    if marker.get("root") != str(root) or marker.get("component") != "temporal":
        raise ValueError("Service was moved or has unrecognized ownership; rebind explicitly")
    state = root / "States/System/Temporal"
    safe(state, True)
    safe(state / MARKER, False)
    if json.loads((state / MARKER).read_text()) != marker:
        raise ValueError("Temporal service and durable State ownership differ")
    safe(state / "postgres", True)
    credentials = state / "credentials.json"
    safe(credentials, False)
    if credentials.stat().st_mode & 0o077:
        raise ValueError("Temporal credentials must be private (chmod 600)")
    password = json.loads(credentials.read_text())["password"]
    if not isinstance(password, str) or len(password) < 32:
        raise ValueError("Invalid private Temporal credentials")
    project = "af-temporal-" + hashlib.sha256(str(root).encode()).hexdigest()[:20]
    env = os.environ.copy()
    # Keep service selection, schema controls, credentials and loopback binding root-scoped.
    for key in tuple(env):
        if key.startswith(("COMPOSE_", "AF_SCHEMA_", "AF_TEMPORAL_")):
            env.pop(key)
    env.update(AF_TEMPORAL_DB_PASSWORD=password, AF_TEMPORAL_STATE=str(state),
               AF_TEMPORAL_PORT=str(port))
    command = ["docker", "compose", "--env-file", os.devnull, "--project-name", project,
               "--file", str(DIRECTORY / "compose.yaml")]
    return command, env, project


# Docker daemon architecture -> the platform selected from each pinned image index.
PLATFORMS = {"x86_64": "linux/amd64", "amd64": "linux/amd64",
             "aarch64": "linux/arm64", "arm64": "linux/arm64"}


def docker_platform(env):
    """Map the Docker daemon (not the client) architecture to a pinned image platform."""
    result = subprocess.run(["docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"],
                            env=env, check=True, text=True, stdout=subprocess.PIPE)
    os_type, _, architecture = result.stdout.strip().partition("/")
    if os_type != "linux" or architecture not in PLATFORMS:
        raise ValueError(f"Unsupported Docker daemon platform {result.stdout.strip()!r}; "
                         "the recipe pins linux/arm64 and linux/amd64 only")
    return PLATFORMS[architecture]


def frontend_port(value):
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be an integer between 1 and 65535") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def sync_clock(compose, env, platform=sys.platform):
    """Step the Docker VM clock to this host's clock when they differ beyond the tolerance."""
    if platform != "darwin":
        print("Clock: Docker shares this host's kernel clock; nothing to align")
        return

    def offset():
        samples = []
        for _ in range(CLOCK_SAMPLES):
            before = time.time()
            guest = float(compose("exec", "-T", "postgres", "date", "+%s.%N", capture=True))
            after = time.time()
            samples.append((after - before, guest - (before + after) / 2))
        return min(samples)[1]  # the shortest round trip bounds the reading error best

    measured = offset()
    if abs(measured) <= CLOCK_TOLERANCE_SECONDS:
        print(f"Clock: Docker VM within {measured:+.3f}s of host; unchanged")
        return
    image = next((line for line in compose("config", "--images", capture=True).splitlines()
                  if line.startswith("postgres:")), None)
    if image is None:
        raise ValueError("Temporal recipe declares no postgres image to step the clock with")
    subprocess.run(["docker", "run", "--rm", "--pull", "never", "--network", "none",
                    "--cap-add", "SYS_TIME", "--entrypoint", "sh",
                    "--env", f"AF_CLOCK_DELTA={-measured:.6f}", image, "-c", CLOCK_STEP],
                   env=env, cwd=DIRECTORY, check=True, text=True, stdout=subprocess.DEVNULL)
    residual = offset()
    print(f"Clock: Docker VM was {measured:+.3f}s from host; stepped; residual {residual:+.3f}s")
    if abs(residual) > CLOCK_TOLERANCE_SECONDS:
        raise ValueError(f"Docker VM clock still differs from host by {residual:+.3f}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start", help="Start Temporal with a loopback-only frontend")
    start.add_argument("--port", type=frontend_port, default=7233,
                       help="Host loopback frontend port (default: 7233)")
    for action in ("stop", "status", "pull"):
        actions.add_parser(action)
    actions.add_parser("sync-clock", help="Align the Docker VM clock with this host (macOS only)")
    args = parser.parse_args()
    command, env, project = configuration(getattr(args, "port", 7233))
    env["AF_TEMPORAL_PLATFORM"] = docker_platform(env)

    def compose(*arguments, capture=False):
        result = subprocess.run([*command, *arguments], env=env, cwd=DIRECTORY,
                                check=True, text=True, stdout=subprocess.PIPE if capture else None)
        return result.stdout.strip() if capture else None

    def sql(database, query):
        return compose("exec", "-T", "postgres", "psql", "-X", "-v", "ON_ERROR_STOP=1",
                       "-U", "temporal", "-d", database, "-Atc", query, capture=True)

    if args.action == "pull":
        compose("--profile", "schema", "pull", "postgres", "schema", "server")
    elif args.action == "stop":
        # Removes only this root's containers/network, not its bind-mounted database.
        compose("--profile", "schema", "down", "--remove-orphans")
    elif args.action == "status":
        print(f"Project: {project}; private network: {project}_private; "
              f"platform: {env['AF_TEMPORAL_PLATFORM']}")
        running = compose("ps", "--status", "running", "--quiet", "server", capture=True)
        if running:
            endpoint = compose("port", "server", "7233", capture=True)
            print(f"Loopback endpoint (published): {endpoint}")
        else:
            print("Loopback endpoint: not running (start defaults to 127.0.0.1:7233)")
        print("No Operation namespaces are created; namespace provisioning is Operation-owned.")
        compose("--profile", "schema", "ps", "--all")
    elif args.action == "sync-clock":
        sync_clock(compose, env)
    else:
        compose("up", "--detach", "--wait", "--wait-timeout", "180", "postgres")
        for database in ("temporal", "temporal_visibility"):
            if sql("postgres", f"SELECT 1 FROM pg_database WHERE datname = '{database}'") != "1":
                sql("postgres", f'CREATE DATABASE "{database}"')
            initialized = sql(database, "SELECT to_regclass('public.schema_version') IS NOT NULL") == "t"
            if initialized:
                # An interrupted setup with an empty version table must still run setup-schema.
                initialized = bool(sql(database, "SELECT curr_version FROM schema_version LIMIT 1"))
            env.update(AF_SCHEMA_DATABASE=database, AF_SCHEMA_INITIALIZE="no" if initialized else "yes")
            compose("--profile", "schema", "run", "--rm", "--no-deps", "schema")
        compose("up", "--detach", "--wait", "--wait-timeout", "180", "server")
        print(f"Temporal ready at 127.0.0.1:{args.port}; private network: {project}_private "
              "at server:7233; no Operation namespaces are created")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        print(f"temporal service: {error}", file=sys.stderr)
        raise SystemExit(2)
