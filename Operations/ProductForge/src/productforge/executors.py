"""Executor registry: harnesses, role assignments and skill binding.

`config/executors.json` declares three things:

- harnesses: how to start one interactive CLI (an argv template with
  `{model}`, `{effort}`, `{home}`, `{brief}`, `{agent}` and `{role}`
  placeholders), its model aliases and efforts, and the files or links it
  needs on disk;
- roles: the executors (`<harness>:<model alias>:<effort>`) assigned to each
  workflow role, and the skills each role must use and must not use;
- skill groups that deny lists reference as `@<group>`.

A new model is one alias line; a new harness is one entry (plus a template
file when the CLI needs one). The skills a role uses are rendered into one
role brief that the harness injects into the system prompt, while the
harness's own skill discovery is switched off; nothing else is loadable.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Any

from productforge.config import executors_path, operation_root, repo_root

_REF = re.compile(r"\A([a-z][a-z0-9-]*):([A-Za-z0-9][A-Za-z0-9._-]*):([a-z]+)\Z")
_NAME = re.compile(r"\A[a-z][a-z0-9_]*\Z")
_SKILL = re.compile(r"\A[a-z0-9]+(-[a-z0-9]+)*\Z")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_ARGV_KEYS = frozenset({"home", "brief", "agent", "model", "effort", "role"})
_PATH_KEYS = frozenset({"home", "agent", "role"})
BRIEF_DIR = Path("Runtimes") / "productforge" / "harness" / "briefs"


class RegistryError(ValueError):
    """Every problem found in config/executors.json."""


@dataclass(frozen=True)
class FileSpec:
    path: str
    template: str
    merge: str | None = None  # "json": own only the template's top-level keys
    sandbox_only: bool = False  # written only for sandboxed launches (into the private home)


@dataclass(frozen=True)
class LinkSpec:
    path: str
    target: str


@dataclass(frozen=True)
class BindSpec:
    """One host path made visible inside a sandbox (see `sandbox.py`).

    `src` and `dst` start with `~` (the real home) or `/`; `dst` may also start with
    `${HOME}` (the node's private home). `rw` needs a `why`: a writable bind is a deliberate,
    documented exception (for example a credential file the harness refreshes in place).
    """

    src: str
    dst: str | None = None
    rw: bool = False
    optional: bool = False
    why: str = ""


@dataclass(frozen=True)
class SandboxProfile:
    """Per-harness sandbox profile: what the OS boundary lets the harness see and use."""

    supported: bool
    reason: str = ""
    home: str | None = None  # private-home-relative directory that replaces {home} in argv
    path: tuple[str, ...] = ()
    binds: tuple[BindSpec, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    status: str = "pty"  # how hc learns agent status: "pty" (OSC 7501 on the pane pty; no hc socket)
    devpts: bool = False


@dataclass(frozen=True)
class Harness:
    name: str
    argv: tuple[str, ...]
    models: dict[str, str]
    efforts: tuple[str, ...]
    home: str | None = None
    files: tuple[FileSpec, ...] = ()
    links: tuple[LinkSpec, ...] = ()
    max_panes: int = 0  # provider slots per harness for spec panes; 0 = not slot-limited
    sandbox: SandboxProfile | None = None


@dataclass(frozen=True)
class Executor:
    ref: str
    harness: str
    model: str
    effort: str


@dataclass(frozen=True)
class Role:
    name: str
    description: str
    executors: tuple[Executor, ...]
    use: tuple[str, ...]
    deny: tuple[str, ...]
    dispatch: bool = False

    @property
    def harnesses(self) -> tuple[str, ...]:
        return tuple(executor.harness for executor in self.executors)


@dataclass(frozen=True)
class ApiRole:
    name: str
    description: str
    api: str
    model: str
    credential: str


@dataclass(frozen=True)
class Registry:
    version: str
    harnesses: dict[str, Harness]
    roles: dict[str, Role]
    api_roles: dict[str, ApiRole]
    skills_root: Path
    op_root: Path


@dataclass(frozen=True)
class Launch:
    """Everything needed to start one role's pane: argv plus files to materialize."""

    role: str
    executor: str
    argv: tuple[str, ...]
    files: tuple[tuple[Path, str, str | None], ...]
    links: tuple[tuple[Path, Path], ...]
    harness: str = ""
    max_panes: int = 0
    sandbox: SandboxProfile | None = None
    sandbox_home: Path | None = None  # set when resolved for a sandboxed node


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def _placeholders(text: str) -> set[str]:
    return set(_PLACEHOLDER.findall(text))


def _skill_text(skills_root: Path, name: str) -> str:
    return (skills_root / name / "SKILL.md").read_text(encoding="utf-8")


def _frontmatter_name(text: str) -> str | None:
    match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None
    for line in match.group(1).splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return None


_ENV_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_PROFILE_KEYS = frozenset({"supported", "reason", "home", "path", "binds", "env", "status", "devpts"})
_BIND_KEYS = frozenset({"src", "dst", "rw", "optional", "why"})
_STATUS_CHANNELS = frozenset({"pty"})


def _bind_path_ok(text: str, *, dst: bool) -> bool:
    if text.startswith("${HOME}"):
        rest = text[len("${HOME}"):]
        return dst and (rest == "" or rest.startswith("/")) and ".." not in Path(rest).parts
    if text == "~" or text.startswith("~/") or text.startswith("/"):
        return ".." not in Path(text).parts
    return False


def _parse_sandbox(where: str, entry: Any, uses_home: bool, problems: list[str]) -> SandboxProfile | None:
    if entry is None:
        return None
    if not isinstance(entry, dict):
        problems.append(f"{where}: expected an object")
        return None
    unknown = set(entry) - _PROFILE_KEYS
    if unknown:
        problems.append(f"{where}: unknown key(s) {sorted(unknown)}")
    supported = entry.get("supported")
    if not isinstance(supported, bool):
        problems.append(f"{where}.supported: expected a boolean")
        supported = False
    reason = entry.get("reason", "")
    if not isinstance(reason, str):
        problems.append(f"{where}.reason: expected text")
        reason = ""
    if not supported:
        if not reason.strip():
            problems.append(f"{where}.reason: an unsupported harness needs the reason it cannot be sandboxed")
        return SandboxProfile(False, reason.strip())
    home = entry.get("home")
    if home is not None and (not isinstance(home, str) or Path(home).is_absolute() or ".." in Path(home).parts):
        problems.append(f"{where}.home: expected a private-home-relative path")
        home = None
    if uses_home and home is None:
        problems.append(f"{where}.home: required because the harness argv uses {{home}}")
    path = entry.get("path", [])
    if not _strings(path) and path != []:
        problems.append(f"{where}.path: expected a list of directories")
        path = []
    for item in path:
        if not _bind_path_ok(item, dst=True):
            problems.append(f"{where}.path: {item!r} must start with ~, ${{HOME}} or /")
    binds: list[BindSpec] = []
    for i, spec in enumerate(entry.get("binds") or []):
        here = f"{where}.binds[{i}]"
        if not isinstance(spec, dict) or not isinstance(spec.get("src"), str):
            problems.append(f"{here}: expected an object with src")
            continue
        extra = set(spec) - _BIND_KEYS
        if extra:
            problems.append(f"{here}: unknown key(s) {sorted(extra)}")
        src, dst = spec["src"], spec.get("dst")
        if not _bind_path_ok(src, dst=False):
            problems.append(f"{here}.src: {src!r} must start with ~ or /")
        if dst is not None and (not isinstance(dst, str) or not _bind_path_ok(dst, dst=True)):
            problems.append(f"{here}.dst: {dst!r} must start with ~, ${{HOME}} or /")
        rw, optional, why = spec.get("rw", False), spec.get("optional", False), spec.get("why", "")
        if not isinstance(rw, bool) or not isinstance(optional, bool) or not isinstance(why, str):
            problems.append(f"{here}: rw and optional are booleans, why is text")
            continue
        if rw and not why.strip():
            problems.append(f"{here}: a writable bind needs a why (document why it cannot be read-only)")
        binds.append(BindSpec(src, dst if isinstance(dst, str) else None, rw, optional, why.strip()))
    env = entry.get("env", {})
    if not isinstance(env, dict) or not all(
        isinstance(k, str) and _ENV_NAME.fullmatch(k) and isinstance(v, str) for k, v in env.items()
    ):
        problems.append(f"{where}.env: expected a name -> text map")
        env = {}
    forbidden = [k for k in env if k.startswith("HC_") or k in ("SSH_AUTH_SOCK", "HOME") or k.startswith(("GH_", "GITHUB_"))]
    if forbidden:
        problems.append(f"{where}.env: {sorted(forbidden)} are scrubbed or set by the sandbox itself")
    status = entry.get("status", "pty")
    if status not in _STATUS_CHANNELS:
        problems.append(f"{where}.status: expected one of {sorted(_STATUS_CHANNELS)}")
        status = "pty"
    devpts = entry.get("devpts", False)
    if not isinstance(devpts, bool):
        problems.append(f"{where}.devpts: expected a boolean")
        devpts = False
    return SandboxProfile(True, reason.strip(), home, tuple(path), tuple(binds), tuple(sorted(env.items())), status, devpts)


def load_registry(path: Path | None = None, op_root: Path | None = None) -> Registry:
    """Load and fully validate the executor registry, reporting every problem."""
    op = operation_root() if op_root is None else Path(op_root)
    file = executors_path(op) if path is None else Path(path)
    raw = json.loads(file.read_text(encoding="utf-8"))
    problems: list[str] = []
    if not isinstance(raw, dict):
        raise RegistryError(f"{file}: expected an object")

    harnesses: dict[str, Harness] = {}
    for name, entry in (raw.get("harnesses") or {}).items():
        where = f"harnesses.{name}"
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name) or not isinstance(entry, dict):
            problems.append(f"{where}: invalid harness")
            continue
        argv = entry.get("argv")
        models = entry.get("models")
        efforts = entry.get("efforts")
        if not _strings(argv):
            problems.append(f"{where}.argv: expected non-empty strings")
            argv = []
        for part in argv:
            unknown = _placeholders(part) - _ARGV_KEYS
            if unknown:
                problems.append(f"{where}.argv: unknown placeholder(s) {sorted(unknown)}")
        if not isinstance(models, dict) or not models or not all(
            isinstance(k, str) and k and isinstance(v, str) and v for k, v in models.items()
        ):
            problems.append(f"{where}.models: expected a non-empty alias map")
            models = {}
        if not _strings(efforts) or not efforts:
            problems.append(f"{where}.efforts: expected non-empty strings")
            efforts = []
        home = entry.get("home")
        if home is not None and (not isinstance(home, str) or Path(home).is_absolute() or ".." in Path(home).parts):
            problems.append(f"{where}.home: expected a repository-relative path")
            home = None
        uses_home = any("{home}" in part for part in argv)
        if uses_home and home is None:
            problems.append(f"{where}: argv uses {{home}} without home")
        files = []
        for i, spec in enumerate(entry.get("files") or []):
            if not isinstance(spec, dict) or not isinstance(spec.get("path"), str) or not isinstance(spec.get("template"), str):
                problems.append(f"{where}.files[{i}]: expected path and template")
                continue
            if _placeholders(spec["path"]) - _PATH_KEYS:
                problems.append(f"{where}.files[{i}].path: only {{home}}, {{agent}} and {{role}} are allowed")
            if not (op / spec["template"]).is_file():
                problems.append(f"{where}.files[{i}].template: missing {spec['template']}")
            merge = spec.get("merge")
            if merge not in (None, "json"):
                problems.append(f"{where}.files[{i}].merge: only \"json\" is supported")
            only = spec.get("sandbox_only", False)
            if not isinstance(only, bool):
                problems.append(f"{where}.files[{i}].sandbox_only: expected a boolean")
                only = False
            files.append(FileSpec(spec["path"], spec["template"], merge, only))
        links = []
        for i, spec in enumerate(entry.get("links") or []):
            if not isinstance(spec, dict) or not isinstance(spec.get("path"), str) or not isinstance(spec.get("target"), str):
                problems.append(f"{where}.links[{i}]: expected path and target")
                continue
            links.append(LinkSpec(spec["path"], spec["target"]))
        max_panes = entry.get("max_panes", 0)
        if not isinstance(max_panes, int) or isinstance(max_panes, bool) or not 0 <= max_panes <= 64:
            problems.append(f"{where}.max_panes: expected an integer from 0 to 64")
            max_panes = 0
        profile = _parse_sandbox(f"{where}.sandbox", entry.get("sandbox"), any("{home}" in part for part in argv), problems)
        harnesses[name] = Harness(
            name, tuple(argv), dict(models), tuple(efforts), home, tuple(files), tuple(links), max_panes, profile
        )

    skills_cfg = raw.get("skills") if isinstance(raw.get("skills"), dict) else {}
    skills_root = op / str(skills_cfg.get("root") or "worker-skills")
    groups = skills_cfg.get("groups") or {}
    if not isinstance(groups, dict) or not all(_strings(v) for v in groups.values()):
        problems.append("skills.groups: expected lists of skill names or patterns")
        groups = {}

    roles: dict[str, Role] = {}
    api_roles: dict[str, ApiRole] = {}
    for name, entry in (raw.get("roles") or {}).items():
        where = f"roles.{name}"
        if not _NAME.fullmatch(name) or not isinstance(entry, dict):
            problems.append(f"{where}: invalid role")
            continue
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip():
            problems.append(f"{where}.description: expected prose")
            description = ""
        if "api" in entry:
            model, credential = entry.get("model"), entry.get("credential")
            if not isinstance(model, str) or not model or not isinstance(credential, str) or not credential:
                problems.append(f"{where}: API roles need model and credential")
                continue
            if Path(credential).is_absolute() or ".." in Path(credential).parts:
                problems.append(f"{where}.credential: must be repository-relative")
                continue
            if "executors" in entry or "skills" in entry:
                problems.append(f"{where}: API roles have no executors or skills")
                continue
            api_roles[name] = ApiRole(name, description, str(entry["api"]), model, credential)
            continue
        executors: list[Executor] = []
        refs = entry.get("executors")
        if not _strings(refs) or not refs:
            problems.append(f"{where}.executors: expected a non-empty list")
            refs = []
        for ref in refs:
            match = _REF.fullmatch(ref)
            if not match:
                problems.append(f"{where}.executors: {ref!r} is not <harness>:<model>:<effort>")
                continue
            harness_name, model, effort = match.groups()
            harness = harnesses.get(harness_name)
            if harness is None:
                problems.append(f"{where}.executors: unknown harness in {ref!r}")
                continue
            if model not in harness.models:
                problems.append(f"{where}.executors: {harness_name} has no model alias {model!r}")
            if effort not in harness.efforts:
                problems.append(f"{where}.executors: {harness_name} has no effort {effort!r}")
            executors.append(Executor(ref, harness_name, model, effort))
        if len({e.harness for e in executors}) != len(executors):
            problems.append(f"{where}.executors: one executor per harness")
        skills = entry.get("skills") if isinstance(entry.get("skills"), dict) else {}
        use, deny = skills.get("use"), skills.get("deny", [])
        if not _strings(use) or not use:
            problems.append(f"{where}.skills.use: expected a non-empty list")
            use = []
        if not isinstance(deny, list) or not all(isinstance(d, str) and d for d in deny):
            problems.append(f"{where}.skills.deny: expected a list")
            deny = []
        expanded: list[str] = []
        for item in deny:
            if item.startswith("@"):
                if item[1:] not in groups:
                    problems.append(f"{where}.skills.deny: unknown group {item}")
                    continue
                expanded.extend(groups[item[1:]])
            else:
                expanded.append(item)
        expanded = list(dict.fromkeys(expanded))
        for skill in use:
            if not _SKILL.fullmatch(skill):
                problems.append(f"{where}.skills.use: invalid skill name {skill!r}")
                continue
            skill_file = skills_root / skill / "SKILL.md"
            if not skill_file.is_file():
                problems.append(f"{where}.skills.use: missing {skill_file.relative_to(op)}")
            elif _frontmatter_name(skill_file.read_text(encoding="utf-8")) != skill:
                problems.append(f"{where}.skills.use: {skill} frontmatter name differs")
            clash = [pattern for pattern in expanded if fnmatch.fnmatchcase(skill, pattern)]
            if clash:
                problems.append(f"{where}.skills: {skill} is both used and denied by {clash}")
        dispatch = entry.get("dispatch", False)
        if not isinstance(dispatch, bool):
            problems.append(f"{where}.dispatch: expected a boolean")
            dispatch = False
        roles[name] = Role(name, description.strip(), tuple(executors), tuple(use), tuple(expanded), dispatch)

    if problems:
        raise RegistryError("\n".join(problems))
    return Registry(str(raw.get("version") or ""), harnesses, roles, api_roles, skills_root, op)


def api_role(name: str, registry: Registry | None = None) -> ApiRole:
    """Return an API role (for example `system1`)."""
    reg = load_registry() if registry is None else registry
    if name not in reg.api_roles:
        raise KeyError(f"Unknown API role: {name!r}")
    return reg.api_roles[name]


def select(role: Role, harness: str | None = None) -> Executor:
    """Return the role's executor for `harness`, or its first executor."""
    if harness is None:
        return role.executors[0]
    for executor in role.executors:
        if executor.harness == harness:
            return executor
    raise KeyError(f"Role {role.name!r} has no {harness!r} executor (options: {', '.join(role.harnesses)})")


def _demote(body: str, levels: int) -> str:
    out, fence = [], False
    for line in body.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        if not fence and re.match(r"#{1,6} ", line):
            line = "#" * levels + line
        out.append(line)
    return "\n".join(out)


def render_brief(registry: Registry, role_name: str) -> str:
    """Render the role brief: every bound skill in full plus the prohibited list."""
    role = registry.roles[role_name]
    parts = [
        f"# ProductForge role `{role.name}`",
        "",
        role.description,
        "",
        "The skills below are bound to this role. They are already loaded and stay in force for "
        "the whole session; follow them. The task prompt you receive adds the task's specifics.",
    ]
    for skill in role.use:
        text = _skill_text(registry.skills_root, skill)
        body = re.sub(r"\A---\n.*?\n---\n", "", text, count=1, flags=re.S).strip()
        parts += ["", f"## Skill `{skill}`", "", _demote(body, 2)]
    if role.deny:
        names = ", ".join(f"`{item}`" for item in role.deny)
        parts += [
            "",
            "## Prohibited skills",
            "",
            "Never load, read or follow these skills, even when a file such as `AGENTS.md` points "
            f"to them: {names}. Use no skill other than those bound above.",
        ]
    return "\n".join(parts) + "\n"


def _expand(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _host_path(text: str, tilde: Path | None = None) -> Path:
    """Expand a leading `~`; with `tilde` set (sandboxed launch) it names the private home."""
    if tilde is not None and (text == "~" or text.startswith("~/")):
        return tilde / text[2:] if text != "~" else tilde
    return Path(os.path.expanduser(text))


def resolve(
    role_name: str,
    harness: str | None = None,
    *,
    registry: Registry | None = None,
    root: Path | None = None,
    sandbox_home: Path | None = None,
) -> Launch:
    """Compute the launch for one role (pure: writes nothing).

    With `sandbox_home` (the node's private home) the launch is for a sandboxed node: the
    role brief, `{home}` and every generated file live under that private home, the
    harness's real-home links are not used (the sandbox profile binds credentials instead)
    and the harness must have a supported sandbox profile.
    """
    reg = load_registry() if registry is None else registry
    if role_name in reg.api_roles:
        raise RuntimeError(f"Role {role_name!r} uses an API and has no interactive command")
    if role_name not in reg.roles:
        raise KeyError(f"Unknown executor role: {role_name!r}")
    role = reg.roles[role_name]
    executor = select(role, harness)
    spec = reg.harnesses[executor.harness]
    base = repo_root() if root is None else Path(root)
    tilde: Path | None = None
    if sandbox_home is not None:
        profile = spec.sandbox
        if profile is None or not profile.supported:
            reason = profile.reason if profile is not None else "no sandbox profile"
            raise RuntimeError(f"Harness {spec.name!r} cannot run sandboxed: {reason}")
        tilde = Path(sandbox_home)
        brief_path = tilde / ".productforge" / "briefs" / f"{role.name}.md"
    else:
        brief_path = base / BRIEF_DIR / f"{role.name}.md"
    brief_text = render_brief(reg, role.name)
    values = {
        "role": role.name,
        "agent": "pf-" + role.name.replace("_", "-"),
        "model": spec.models[executor.model],
        "effort": executor.effort,
        "brief": str(brief_path),
    }
    if tilde is not None:
        if spec.sandbox is not None and spec.sandbox.home is not None:
            values["home"] = str(tilde / spec.sandbox.home)
    elif spec.home is not None:
        values["home"] = str(base / spec.home)
    argv = tuple(_expand(part, values) for part in spec.argv)
    files: list[tuple[Path, str, str | None]] = [(brief_path, brief_text, None)]
    for file in spec.files:
        if file.sandbox_only and tilde is None:
            continue
        template = (reg.op_root / file.template).read_text(encoding="utf-8")
        content = _expand(template, {**values, "brief_text": brief_text.rstrip("\n")})
        files.append((_host_path(_expand(file.path, values), tilde), content, file.merge))
    links = () if tilde is not None else tuple(
        (_host_path(_expand(link.path, values)), _host_path(link.target)) for link in spec.links
    )
    return Launch(
        role.name, executor.ref, argv, tuple(files), links, spec.name, spec.max_panes, spec.sandbox, tilde
    )


def command_for(role_name: str, harness: str | None = None, *, root: Path | None = None) -> list[str]:
    """Return the argv for a role without writing anything."""
    return list(resolve(role_name, harness, root=root).argv)


def _wanted(path: Path, content: str, merge: str | None) -> str | None:
    """Return the content to write, or None when the file already matches.

    With merge "json" only the template's top-level keys are owned; keys the
    harness adds itself (such as pi's `lastChangelogVersion`) are kept.
    """
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    if merge != "json":
        return None if existing == content else content
    desired = json.loads(content)
    try:
        current = json.loads(existing) if existing is not None else {}
    except ValueError:
        current = {}
    if not isinstance(current, dict):
        current = {}
    if existing is not None and all(current.get(k) == v for k, v in desired.items()):
        return None
    return json.dumps({**current, **desired}, indent=2) + "\n"


def materialize(launch: Launch) -> list[Path]:
    """Write the launch's files and links when they differ; return what changed."""
    changed: list[Path] = []
    for path, content, merge in launch.files:
        content = _wanted(path, content, merge)
        if content is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
        changed.append(path)
    for path, target in launch.links:
        if path.is_symlink():
            if Path(os.readlink(path)) == target:
                continue
            path.unlink()
        elif path.exists():
            raise RuntimeError(f"{path} exists and is not a link to {target}; refusing to replace it")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
        changed.append(path)
    return changed


def drift(launch: Launch) -> list[str]:
    """Describe files or links that differ from the registry (read-only)."""
    problems = []
    for path, content, merge in launch.files:
        if not path.is_file():
            problems.append(f"missing {path}")
        elif _wanted(path, content, merge) is not None:
            problems.append(f"stale {path}")
    for path, target in launch.links:
        if not path.is_symlink() or Path(os.readlink(path)) != target:
            problems.append(f"link {path} does not point to {target}")
    return problems


def _all_launches(reg: Registry) -> list[Launch]:
    return [resolve(name, e.harness, registry=reg) for name, role in reg.roles.items() for e in role.executors]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.executors", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="validate the registry and report drift of installed files (read-only)")
    sub.add_parser("install", help="write every role's brief, harness files and links")
    show = sub.add_parser("argv", help="install one role's files and print its argv, one argument per line")
    show.add_argument("role")
    show.add_argument("--harness")
    show.add_argument("--shell", action="store_true", help="print one shell-quoted line instead")
    sub.add_parser("brief", help="print the role brief").add_argument("role")
    args = parser.parse_args(argv)
    try:
        reg = load_registry()
        if args.command == "check":
            problems = [p for launch in _all_launches(reg) for p in drift(launch)]
            for name, role in reg.roles.items():
                print(f"{name}: {', '.join(e.ref for e in role.executors)} | use {', '.join(role.use)}")
            for name, role in reg.api_roles.items():
                print(f"{name}: {role.api} {role.model}")
            for problem in dict.fromkeys(problems):
                print(f"drift: {problem}")
            return 1 if problems else 0
        if args.command == "install":
            for launch in _all_launches(reg):
                for path in materialize(launch):
                    print(f"wrote {path}")
            return 0
        if args.command == "brief":
            sys.stdout.write(render_brief(reg, args.role))
            return 0
        launch = resolve(args.role, args.harness, registry=reg)
        materialize(launch)
        print(shlex.join(launch.argv) if args.shell else "\n".join(launch.argv))
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
