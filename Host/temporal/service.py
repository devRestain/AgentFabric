"""Root-scoped Temporal controls. Stop never removes database bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

DIRECTORY = Path(__file__).absolute().parent


def safe(path, directory):
    for ancestor in (*reversed(path.parents), path):
        if ancestor.is_symlink():
            raise ValueError(f"Refuse symlink: {ancestor}")
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"Required {'directory' if directory else 'file'} missing: {path}")


def configuration():
    safe(DIRECTORY, True)
    for name in ("compose.yaml", "setup-postgres.sh", "dynamicconfig.yaml", ".core-bootstrap.json"):
        safe(DIRECTORY / name, False)
    marker = json.loads((DIRECTORY / ".core-bootstrap.json").read_text())
    root = DIRECTORY.parents[1]
    if marker.get("root") != str(root) or marker.get("component") != "temporal":
        raise ValueError("Service was moved or has unrecognized ownership; rebind explicitly")
    state = root / "States/System/Temporal"
    safe(state, True)
    safe(state / ".core-bootstrap.json", False)
    if json.loads((state / ".core-bootstrap.json").read_text()) != marker:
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
    # Do not allow an ambient Compose profile/file/project or .env to select other services.
    for key in tuple(env):
        if key.startswith("COMPOSE_") or key.startswith("AF_SCHEMA_"):
            env.pop(key)
    env.update(AF_TEMPORAL_DB_PASSWORD=password, AF_TEMPORAL_STATE=str(state))
    command = ["docker", "compose", "--env-file", os.devnull, "--project-name", project,
               "--file", str(DIRECTORY / "compose.yaml")]
    return command, env, project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "status", "pull"))
    args = parser.parse_args()
    command, env, project = configuration()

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
        print(f"Project: {project}; private network: {project}_private; endpoint: server:7233 (network only)")
        compose("--profile", "schema", "ps", "--all")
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
        print(f"Temporal ready on isolated Docker network {project}_private at server:7233; no host ports or Operation namespaces")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        print(f"temporal service: {error}", file=sys.stderr)
        raise SystemExit(2)
