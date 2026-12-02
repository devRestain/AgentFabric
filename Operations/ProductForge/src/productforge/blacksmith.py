"""Apply or check the tracked `blacksmith` Hermes profile settings.

`hermes/blacksmith/config.json` lists every profile setting ProductForge owns,
each with its reason. `apply` backs up the profile files it touches, sets each
differing key with `hermes -p blacksmith config set`, stops bundled-skill
seeding (removing unmodified bundled skills), and installs the tracked
`SOUL.md` and launcher. `check` changes nothing and reports every difference.
Other profile settings (credentials, `_config_version`, owner choices) are
never touched.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import yaml

from productforge.config import operation_root, repo_root


@dataclass(frozen=True)
class Setting:
    key: str
    value: Any
    why: str


def overlay_path() -> Path:
    return operation_root() / "hermes" / "blacksmith" / "config.json"


def _substitute(value: Any, af_root: Path) -> Any:
    if isinstance(value, str):
        return value.replace("{AF_ROOT}", str(af_root))
    if isinstance(value, list):
        return [_substitute(item, af_root) for item in value]
    return value


def load_overlay(af_root: Path, path: Path | None = None) -> tuple[str, bool, list[Setting]]:
    raw = json.loads((overlay_path() if path is None else path).read_text(encoding="utf-8"))
    settings = [Setting(s["key"], _substitute(s["value"], af_root), s["why"]) for s in raw["settings"]]
    keys = [s.key for s in settings]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate keys in the blacksmith overlay")
    return str(raw["profile"]), raw.get("bundled_skills") == "opt-out", settings


def live_root(af_root: Path | None) -> Path:
    root = (repo_root() if af_root is None else Path(af_root)).resolve()
    if "Tmp" in root.parts and "worktrees" in root.parts:
        raise ValueError(f"{root} is a task worktree; pass --af-root with the live checkout")
    return root


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("HERMES_TUI_GATEWAY_URL", None)
    return env


def _hermes(profile: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["hermes", "-p", profile, *args], capture_output=True, text=True, env=_env())


def _encode(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def current(profile: str, key: str) -> Any:
    done = _hermes(profile, "config", "get", key)
    if done.returncode != 0 or done.stdout.startswith("Config key not set"):
        return None
    return yaml.safe_load(done.stdout)


def profile_dir(profile: str) -> Path:
    return Path.home() / ".hermes" / "profiles" / profile


def _sources() -> dict[str, tuple[Path, Path, int]]:
    src = operation_root() / "hermes" / "blacksmith"
    return {
        "SOUL.md": (src / "SOUL.md", profile_dir("blacksmith") / "SOUL.md", 0o600),
        "launcher": (src / "blacksmith", Path.home() / ".local" / "bin" / "blacksmith", 0o755),
    }


def check(af_root: Path | None = None) -> list[str]:
    profile, opt_out, settings = load_overlay(live_root(af_root))
    problems = []
    for setting in settings:
        have = current(profile, setting.key)
        if have != setting.value:
            problems.append(f"{setting.key}: {have!r} != {setting.value!r}")
    if opt_out and not (profile_dir(profile) / ".no-bundled-skills").exists():
        problems.append("bundled skills: not opted out")
    for name, (source, target, _mode) in _sources().items():
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            problems.append(f"{name}: {target} differs from {source}")
    return problems


def apply(af_root: Path | None = None) -> list[str]:
    profile, opt_out, settings = load_overlay(live_root(af_root))
    home = profile_dir(profile)
    if not home.is_dir():
        raise RuntimeError(f"{home} does not exist; create the profile first (blacksmith-profile skill)")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = home / "backups" / f"blacksmith-profile-{stamp}"
    backup.mkdir(parents=True, mode=0o700)
    done: list[str] = [f"backup {backup}"]
    for name, path in (("config.yaml", home / "config.yaml"), *((k, t) for k, (_, t, _) in _sources().items())):
        if path.is_file():
            shutil.copy2(path, backup / name)
    for setting in settings:
        if current(profile, setting.key) == setting.value:
            continue
        result = _hermes(profile, "config", "set", setting.key, _encode(setting.value))
        if result.returncode != 0 or current(profile, setting.key) != setting.value:
            raise RuntimeError(f"hermes config set {setting.key} failed: {result.stderr or result.stdout}")
        done.append(f"set {setting.key}")
    if opt_out and not (home / ".no-bundled-skills").exists():
        result = _hermes(profile, "skills", "opt-out", "--remove", "--yes")
        if result.returncode != 0:
            raise RuntimeError(f"hermes skills opt-out failed: {result.stderr or result.stdout}")
        done.append("bundled skills opted out")
    for name, (source, target, mode) in _sources().items():
        if target.is_file() and target.read_bytes() == source.read_bytes():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        target.chmod(mode)
        done.append(f"installed {name}")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.blacksmith", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("check", "apply", "show"))
    parser.add_argument("--af-root", type=Path, help="live AgentFabric checkout (default: this checkout)")
    args = parser.parse_args(argv)
    try:
        if args.command == "show":
            _profile, _opt_out, settings = load_overlay(live_root(args.af_root))
            for setting in settings:
                print(f"{setting.key} = {_encode(setting.value)}  # {setting.why}")
            return 0
        lines = check(args.af_root) if args.command == "check" else apply(args.af_root)
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 1 if args.command == "check" and lines else 0


if __name__ == "__main__":
    sys.exit(main())
