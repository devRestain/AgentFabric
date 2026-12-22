"""Check or apply the tracked blacksmith pi settings, project trust, auth link and launcher."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import shutil
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from productforge.config import repo_root


SOURCE_DIR = Path("Operations/ProductForge/director/blacksmith")
AGENT_DIR = Path("Runtimes/productforge/harness/blacksmith")
TRUST_TEMPLATE = Path("Operations/ProductForge/config/harness/pi-trust.json")


def live_root(af_root: Path | None) -> Path:
    root = (repo_root() if af_root is None else af_root).resolve()
    if ("Tmp", "worktrees") in zip(root.parts, root.parts[1:]):
        raise ValueError(f"{root} is a task worktree; pass --af-root with the live checkout")
    return root


def load_overlay(source: Path) -> dict[str, tuple[Any, str]]:
    entries = json.loads((source / "config.json").read_text(encoding="utf-8"))["settings"]
    settings = {entry["key"]: (entry["value"], entry["why"]) for entry in entries}
    if len(settings) != len(entries):
        raise ValueError("duplicate keys in the blacksmith overlay")
    return settings


def _settings(path: Path) -> dict[str, Any]:
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return {}
    if not isinstance(current, dict):
        raise ValueError("expected a JSON object")
    return current


def _write(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as draft:
        temp = Path(draft.name)
        try:
            draft.write(content)
            draft.close()
            temp.chmod(mode)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def _configure(
    af_root: Path | None, agent_dir: Path | None, bin_dir: Path | None, *, apply: bool
) -> list[str]:
    root = live_root(af_root)
    source = root / SOURCE_DIR
    home = Path.home()
    agent = (root / AGENT_DIR if agent_dir is None else agent_dir).resolve()
    launcher = (home / ".local/bin" if bin_dir is None else bin_dir).resolve() / "blacksmith"
    auth_source = home / ".pi/agent/auth.json"
    if agent == auth_source.parent.resolve():
        raise ValueError("blacksmith needs an isolated agent directory, not the shared pi agent directory")

    settings_path = agent / "settings.json"
    desired = {key: value for key, (value, _) in load_overlay(source).items()}
    blockers = []
    try:
        current = _settings(settings_path)
    except (ValueError, OSError) as error:
        current = {}
        blockers.append(f"{settings_path}: {error}")
    changed = {key: value for key, value in desired.items() if key not in current or current[key] != value}
    problems = [
        f"{key}: {current[key]!r} != {value!r}" if key in current else f"{key}: missing (expected {value!r})"
        for key, value in changed.items()
    ]

    trust_path = agent / "trust.json"
    trust = {
        key.replace("{root}", str(root)): value
        for key, value in json.loads((root / TRUST_TEMPLATE).read_text(encoding="utf-8")).items()
    }
    try:
        saved_trust = _settings(trust_path)
    except (ValueError, OSError) as error:
        saved_trust = {}
        blockers.append(f"{trust_path}: {error}")
    trust_drift = any(saved_trust.get(key) is not value for key, value in trust.items())
    if trust_drift:
        problems.append(f"trust.json: {trust_path} lacks the tracked project trust")

    auth = agent / "auth.json"
    auth_drift = not auth.is_symlink() or auth.readlink() != auth_source
    if not auth_source.is_file():
        blockers.append(f"shared pi auth is missing: {auth_source}")
    if auth_drift and not auth.is_symlink() and auth.exists():
        blockers.append(f"{auth} exists and is not a symlink; refusing to replace it")
    if auth_drift:
        problems.append(f"auth.json: {auth} does not link to {auth_source}")

    script = (source / "blacksmith").read_text(encoding="utf-8")
    script = script.replace("af_root=''\n", f"af_root={shlex.quote(str(root))}\n", 1)
    script = script.replace("agent_dir=''\n", f"agent_dir={shlex.quote(str(agent))}\n", 1)
    if launcher.exists() and not launcher.is_file() and not launcher.is_symlink():
        blockers.append(f"{launcher} is not a regular file; refusing to replace it")
    launcher_drift = (
        launcher.is_symlink() or not launcher.is_file()
        or launcher.read_bytes() != script.encode("utf-8")
        or launcher.stat().st_mode & 0o777 != 0o755
    )
    if launcher_drift:
        problems.append(f"launcher: {launcher} differs from the rendered live-checkout launcher")

    if not apply:
        return blockers + problems
    if blockers:
        raise RuntimeError("\n".join(blockers))
    done = []
    if launcher_drift and (launcher.exists() or launcher.is_symlink()):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        backup = agent / "backups" / f"blacksmith-{stamp}"
        backup.mkdir(parents=True, mode=0o700)
        shutil.copy2(launcher, backup / "blacksmith", follow_symlinks=False)
        done.append(f"backup {backup / 'blacksmith'}")
    if changed:
        _write(settings_path, json.dumps({**current, **changed}, indent=2, ensure_ascii=False) + "\n", 0o600)
        done.extend(f"set {key}" for key in changed)
    if trust_drift:
        _write(trust_path, json.dumps({**saved_trust, **trust}, indent=2, ensure_ascii=False) + "\n", 0o600)
        done.append(f"set project trust in {trust_path}")
    if auth_drift:
        agent.mkdir(parents=True, exist_ok=True)
        auth.unlink(missing_ok=True)
        auth.symlink_to(auth_source)
        done.append(f"linked {auth}")
    if launcher_drift:
        _write(launcher, script, 0o755)
        done.append(f"installed {launcher}")
    return done


def check(af_root: Path | None = None, *, agent_dir: Path | None = None, bin_dir: Path | None = None) -> list[str]:
    return _configure(af_root, agent_dir, bin_dir, apply=False)


def apply(af_root: Path | None = None, *, agent_dir: Path | None = None, bin_dir: Path | None = None) -> list[str]:
    return _configure(af_root, agent_dir, bin_dir, apply=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.blacksmith", description=__doc__)
    parser.add_argument("command", choices=("check", "apply", "show"))
    parser.add_argument("--af-root", type=Path, help="live AgentFabric checkout (default: this checkout)")
    parser.add_argument("--agent-dir", type=Path, help="override the isolated pi agent directory")
    parser.add_argument("--bin-dir", type=Path, help="override ~/.local/bin")
    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            for key, (value, why) in load_overlay(live_root(args.af_root) / SOURCE_DIR).items():
                print(f"{key} = {json.dumps(value)}  # {why}")
            return 0
        action = check if args.command == "check" else apply
        lines = action(args.af_root, agent_dir=args.agent_dir, bin_dir=args.bin_dir)
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 1 if args.command == "check" and lines else 0


if __name__ == "__main__":
    sys.exit(main())
