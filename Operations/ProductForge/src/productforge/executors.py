"""Executor registry: harnesses, role assignments and skill binding.

`config/executors.json` declares three things:

- harnesses: how to start one interactive CLI (an argv template with
  `{model}`, `{effort}`, `{home}`, `{brief}`, `{agent}` and `{role}`
  placeholders), its model aliases and efforts, and the files or links it
  needs on disk;
- roles: ordered SOULs starting with the shared worker SOUL, and skills it
  must use or must not use. Local roles bind one executor, with internal
  interactive roles only for composites. Model selection is separate in
  `config/role-bindings.json`;
- skill groups that deny lists reference as `@<group>`.

A new model is one alias line; a new harness is one entry (plus a template
file when the CLI needs one). The skills a role uses are rendered into one
role brief that the harness injects into the system prompt, while the
harness's own skill discovery is switched off; nothing else is loadable.
A model turn's brief also ends with its project's terms, so its brief and
harness agent files are named after the project and the terms digest.
"""

from __future__ import annotations

import argparse
from collections.abc import Collection
from dataclasses import dataclass, replace
import fcntl
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from tempfile import NamedTemporaryFile
import time
from typing import Any

from operationkit import models
from productforge.config import executors_path, operation_root, repo_root
from productforge.models import RoleBindings
from productforge.terms import Terms, render as render_terms

_REF = re.compile(r"\A([a-z][a-z0-9-]*):([A-Za-z0-9][A-Za-z0-9._-]*):([a-z]+)\Z")
LOCAL_REF = re.compile(r"productforge:[a-z][a-z0-9]*(?:-[a-z0-9]+)*:v[1-9][0-9]*")
_NAME = re.compile(r"\A[a-z][a-z0-9_]*\Z")
_SKILL = re.compile(r"\A[a-z0-9]+(-[a-z0-9]+)*\Z")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_ARGV_KEYS = frozenset({"home", "brief", "agent", "model", "effort", "role"})
_PATH_KEYS = frozenset({"home", "agent", "role"})
BRIEF_DIR = Path("Runtimes") / "productforge" / "harness" / "briefs"
TERMS_IDLE_SECS = 600  # a launch writes its brief before its pane exists
BINDINGS_FILE = Path("config/role-bindings.json")
_ANTIGRAVITY_SETTINGS = "~/.gemini/antigravity-cli/settings.json"
_WORKER_SOUL = "souls/worker.md"


class RegistryError(ValueError):
    """Invalid executor definitions or role bindings."""


@dataclass(frozen=True)
class FileSpec:
    path: str
    template: str
    merge: str | None = None  # "json": own only the template's top-level keys


@dataclass(frozen=True)
class LinkSpec:
    path: str
    target: str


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
    souls: tuple[str, ...] = ()

    @property
    def harnesses(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(executor.harness for executor in self.executors))


@dataclass(frozen=True)
class CompositeRole:
    ref: str
    internal_roles: tuple[str, ...]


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
    composite_roles: dict[str, CompositeRole]
    deterministic_roles: dict[str, str]
    skills_root: Path
    op_root: Path
    role_entries: dict[str, dict[str, Any]]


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


def load_definitions(path: Path | None = None, op_root: Path | None = None) -> Registry:
    """Load harness and role definitions without reading model selections."""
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
            files.append(FileSpec(spec["path"], spec["template"], merge))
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
        harnesses[name] = Harness(
            name, tuple(argv), dict(models), tuple(efforts), home, tuple(files), tuple(links), max_panes
        )

    skills_cfg = raw.get("skills") if isinstance(raw.get("skills"), dict) else {}
    skills_root = op / str(skills_cfg.get("root") or "worker-skills")
    groups = skills_cfg.get("groups") or {}
    if not isinstance(groups, dict) or not all(_strings(v) for v in groups.values()):
        problems.append("skills.groups: expected lists of skill names or patterns")
        groups = {}

    roles: dict[str, Role] = {}
    role_entries: dict[str, dict[str, Any]] = {}
    api_roles: dict[str, ApiRole] = {}
    composite_roles: dict[str, CompositeRole] = {}
    deterministic_roles: dict[str, str] = {}
    for name, entry in (raw.get("roles") or {}).items():
        where = f"roles.{name}"
        if not _NAME.fullmatch(name) or not isinstance(entry, dict):
            problems.append(f"{where}: invalid role")
            continue
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip():
            problems.append(f"{where}.description: expected prose")
            description = ""
        if "kind" in entry:
            kind = entry["kind"]
            fields = {"kind", "description", "executors"}
            if kind == "composite":
                fields.add("internal_roles")
            if kind not in ("composite", "deterministic") or entry.keys() != fields:
                problems.append(f"{where}: a local role binds only an executor (and internal roles for a composite), not skills or SOULs")
                continue
            refs = entry["executors"]
            if not _strings(refs) or len(refs) != 1 or not LOCAL_REF.fullmatch(refs[0]):
                problems.append(f"{where}.executors: expected one productforge:<name>:v<version> local executor key")
                continue
            if kind == "deterministic":
                deterministic_roles[name] = refs[0]
                role_entries[name] = entry
                continue
            internal = entry["internal_roles"]
            if not _strings(internal) or not internal or len(set(internal)) != len(internal):
                problems.append(f"{where}.internal_roles: expected distinct interactive roles")
                continue
            composite_roles[name] = CompositeRole(refs[0], tuple(internal))
            role_entries[name] = entry
            continue
        if "api" in entry:
            model, credential = entry.get("model"), entry.get("credential")
            if not isinstance(model, str) or not model or not isinstance(credential, str) or not credential:
                problems.append(f"{where}: API roles need model and credential")
                continue
            if Path(credential).is_absolute() or ".." in Path(credential).parts:
                problems.append(f"{where}.credential: must be repository-relative")
                continue
            if {"executors", "skills", "souls"} & entry.keys():
                problems.append(f"{where}: API roles have no executors, skills or SOULs")
                continue
            api_roles[name] = ApiRole(name, description, str(entry["api"]), model, credential)
            continue
        if "executors" in entry:
            problems.append(f"{where}.executors: model executors belong in {BINDINGS_FILE}")
        souls = entry.get("souls", [])
        if not _strings(souls):
            problems.append(f"{where}.souls: expected a list of paths")
            souls = []
        elif souls[:1] != [_WORKER_SOUL] or souls.count(_WORKER_SOUL) != 1:
            problems.append(f"{where}.souls: {_WORKER_SOUL} must appear exactly once, first")
        for soul in souls:
            path = Path(soul)
            if path.is_absolute() or ".." in path.parts or not (op / path).resolve().is_relative_to(op.resolve()):
                problems.append(f"{where}.souls: expected an Operation-relative path, got {soul!r}")
            elif not (op / path).is_file():
                problems.append(f"{where}.souls: missing {soul}")
        skills = entry.get("skills") if isinstance(entry.get("skills"), dict) else {}
        use, deny = skills.get("use"), skills.get("deny", [])
        if not _strings(use):
            problems.append(f"{where}.skills.use: expected a list of skill names")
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
        roles[name] = Role(name, description.strip(), (), tuple(use), tuple(expanded), tuple(souls))
        role_entries[name] = entry

    for name, composite in composite_roles.items():
        for role in composite.internal_roles:
            if role not in roles:
                problems.append(f"roles.{name}.internal_roles: {role!r} is not an interactive role")
    local_refs = [role.ref for role in composite_roles.values()] + list(deterministic_roles.values())
    if len(set(local_refs)) != len(local_refs):
        problems.append("roles: duplicate local executor key")
    if problems:
        raise RegistryError("\n".join(problems))
    return Registry(str(raw.get("version") or ""), harnesses, roles, api_roles, composite_roles, deterministic_roles,
                    skills_root, op, role_entries)


def admitted_executors(registry: Registry) -> dict[str, Executor]:
    """Return exact executor keys permitted by the harness definitions."""
    return {
        ref: Executor(ref, harness.name, model, effort)
        for harness in registry.harnesses.values()
        for model in harness.models
        for effort in harness.efforts
        if _REF.fullmatch(ref := f"{harness.name}:{model}:{effort}")
    }


def load_bindings(registry: Registry) -> models.Bindings:
    file = registry.op_root / BINDINGS_FILE
    try:
        return models.load_bindings(file)
    except (OSError, models.BindingsError) as error:
        raise RegistryError(f"{file}: {error}") from error


def with_bindings(registry: Registry, bindings: models.Bindings, *, guide: models.Guide | None = None,
                  guide_roles: frozenset[str] | None = None, model_roles: Collection[str] | None = None) -> Registry:
    admitted = admitted_executors(registry)
    names = registry.roles if model_roles is None else model_roles
    if problems := models.check_bindings(bindings, roles=names, admitted=admitted,
                                         guide=guide, guide_roles=guide_roles):
        raise RegistryError(f"{BINDINGS_FILE}: " + "; ".join(problems))
    return replace(registry, roles={name: replace(role, executors=tuple(admitted[ref] for ref in models.resolve(bindings, name)))
                                    for name, role in registry.roles.items() if name in names})


def load_registry(path: Path | None = None, op_root: Path | None = None) -> Registry:
    """Load executor and role definitions with the current model selections."""
    reg = load_definitions(path, op_root)
    return with_bindings(reg, load_bindings(reg))


def api_role(name: str, registry: Registry | None = None) -> ApiRole:
    """Return an API role (for example `system1`)."""
    reg = load_definitions() if registry is None else registry
    if name not in reg.api_roles:
        raise KeyError(f"Unknown API role: {name!r}")
    return reg.api_roles[name]


def select(role: Role, harness: str | None = None, *, executor_ref: str | None = None) -> Executor:
    """Select an exact ref, or default to the role's first executor (optionally by harness)."""
    if executor_ref is not None:
        for executor in role.executors:
            if executor.ref == executor_ref and harness in (None, executor.harness):
                return executor
        raise KeyError(f"Role {role.name!r} has no matching executor {executor_ref!r}")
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


def render_brief(registry: Registry, role_name: str, terms: Terms | None = None) -> str:
    """Render the ordered SOULs, the role's skill brief, then the project's terms, for any harness."""
    role = registry.roles[role_name]
    parts = []
    for soul in role.souls:
        parts += [(registry.op_root / soul).read_text(encoding="utf-8").rstrip("\n"), ""]
    parts += [f"# ProductForge role `{role.name}`", "", role.description]
    if role.use:
        parts += [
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
    return "\n".join(parts) + "\n" + (render_terms(terms) if terms else "")


def _expand(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _host_path(text: str) -> Path:
    """Expand a leading `~` to the real home."""
    return Path(os.path.expanduser(text))


def resolve(
    role_name: str,
    harness: str | None = None,
    *,
    executor_ref: str | None = None,
    registry: Registry | None = None,
    root: Path | None = None,
    terms: Terms | None = None,
) -> Launch:
    """Compute the launch for one role (pure: writes nothing). Without terms it is only the static part."""
    reg = load_registry() if registry is None else registry
    if role_name in reg.api_roles:
        raise RuntimeError(f"Role {role_name!r} uses an API and has no interactive command")
    if role_name in reg.composite_roles:
        raise RuntimeError(f"Role {role_name!r} is composite and has no interactive command")
    if role_name not in reg.roles:
        raise KeyError(f"Unknown executor role: {role_name!r}")
    role = reg.roles[role_name]
    executor = select(role, harness, executor_ref=executor_ref)
    return _launch(reg, role, executor, root, terms)


def resolve_admitted(role_name: str, executor_ref: str, *, role_bindings: RoleBindings,
                     harness: str | None = None, root: Path | None = None, terms: Terms | None = None) -> Launch:
    """Resolve an executor from the admitted role's selections, never from live bindings."""
    if executor_ref not in role_bindings.get(role_name, ()):
        raise RegistryError(f"Admitted role {role_name!r} has no matching executor {executor_ref!r}")
    reg = load_definitions(op_root=None if root is None else root / "Operations/ProductForge")
    executor = admitted_executors(reg).get(executor_ref)
    if executor is None or harness not in (None, executor.harness):
        raise RegistryError(f"Admitted role {role_name!r}: harness no longer admits {executor_ref!r}")
    return _launch(reg, reg.roles[role_name], executor, root, terms)


def _agent(role: str, terms_key: str = "") -> str:
    return "-".join(filter(None, ("pf", role.replace("_", "-"), terms_key)))


def _launch(reg: Registry, role: Role, executor: Executor, root: Path | None, terms: Terms | None = None) -> Launch:
    spec = reg.harnesses[executor.harness]
    base = repo_root() if root is None else Path(root)
    key = terms.key if terms else ""
    brief_path = base / BRIEF_DIR / key / f"{role.name}.md"
    brief_text = render_brief(reg, role.name, terms)
    values = {
        "root": str(base),
        "role": role.name,
        "agent": _agent(role.name, key),
        "model": spec.models[executor.model],
        "effort": executor.effort,
        "brief": str(brief_path),
    }
    if spec.home is not None:
        values["home"] = str(base / spec.home)
    argv = tuple(_expand(part, values) for part in spec.argv)
    files: list[tuple[Path, str, str | None]] = [(brief_path, brief_text, None)]
    for file in spec.files:
        template = (reg.op_root / file.template).read_text(encoding="utf-8")
        content = _expand(template, {**values, "brief_text": brief_text.rstrip("\n")})
        files.append((_host_path(_expand(file.path, values)), content, file.merge))
    links = tuple((_host_path(_expand(link.path, values)), _host_path(link.target)) for link in spec.links)
    return Launch(
        role.name, executor.ref, argv, tuple(files), links, spec.name, spec.max_panes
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


def unused_terms(launch: Launch) -> list[Path]:
    """Mark this launch's terms folder as used; return the other terms folders idle for a while."""
    folder = launch.files[0][0].parent
    os.utime(folder)
    return [path for path in folder.parent.iterdir()
            if path.is_dir() and path != folder and time.time() - path.stat().st_mtime > TERMS_IDLE_SECS]


def remove_terms(folder: Path) -> None:
    """Remove one terms folder of briefs and the harness files that embed them."""
    reg = load_definitions()
    for brief in folder.iterdir():
        for spec in reg.harnesses.values():
            for file in spec.files:
                if "{agent}" in file.path:
                    _host_path(_expand(file.path, {"agent": _agent(brief.stem, folder.name)})).unlink(missing_ok=True)
    shutil.rmtree(folder, ignore_errors=True)


def trust_workspace(launch: Launch, cwd: Path) -> bool:
    """Trust the launch folder before agy starts; return whether its settings changed.

    agy matches exact paths only, so a trusted parent does not cover new run folders. Without
    usable settings nothing is written and the pane's trust dialog is handled instead.
    """
    if launch.harness != "antigravity":
        return False
    path = _host_path(_ANTIGRAVITY_SETTINGS).resolve()
    try:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return False
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        trusted = settings.get("trustedWorkspaces", []) if isinstance(settings, dict) else None
        folder = str(cwd.resolve())
        if not isinstance(trusted, list) or folder in trusted:
            return False
        content = json.dumps({**settings, "trustedWorkspaces": [*trusted, folder]}, indent=2, ensure_ascii=False)
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as draft:
            draft.write(content + "\n")
        os.replace(draft.name, path)
        return True
    finally:
        os.close(directory)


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
    return [resolve(name, executor_ref=e.ref, registry=reg) for name, role in reg.roles.items() for e in role.executors]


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
    bindings = sub.add_parser("bindings", help="check or update model role selections")
    binding_commands = bindings.add_subparsers(dest="binding_command", required=True)
    binding_commands.add_parser("check", help="validate role bindings without checking installed files")
    set_roles = binding_commands.add_parser("set", help="atomically replace one or more roles' executor lists")
    set_roles.add_argument("role")
    set_roles.add_argument("executors", nargs="+")
    set_roles.add_argument("--and", dest="more", nargs="+", action="append", default=[], metavar="ROLE_OR_EXECUTOR",
                           help="additional ROLE EXECUTOR [EXECUTOR ...] update; repeatable")
    args = parser.parse_args(argv)
    try:
        if args.command == "bindings":
            from productforge import registry

            op = operation_root()
            if args.binding_command == "check":
                print(registry.load_registry(op_root=op).bindings.digest)
            else:
                updates = {args.role: args.executors}
                for role, *refs in args.more:
                    if role in updates or not refs:
                        raise ValueError(f"--and {role}: expected a distinct role followed by one or more executors")
                    updates[role] = refs
                before, after = registry.rebind_roles(op, updates)
                print(f"{before.digest} -> {after.digest}")
            return 0
        from productforge import mermaid

        reg = load_registry()
        if args.command == "check":
            problems = [p for launch in _all_launches(reg) for p in drift(launch)]
            try:
                mermaid.check_installation()
            except (OSError, RuntimeError) as error:
                problems.append(str(error))
            for name, role in reg.roles.items():
                print(f"{name}: {', '.join(e.ref for e in role.executors)} | use {', '.join(role.use)}")
            for name, role in reg.composite_roles.items():
                print(f"{name}: {role.ref} | internal roles {', '.join(role.internal_roles)}")
            for name, role in reg.api_roles.items():
                print(f"{name}: {role.api} {role.model}")
            for problem in dict.fromkeys(problems):
                print(f"drift: {problem}")
            return 1 if problems else 0
        if args.command == "install":
            print(f"installed Mermaid checker in {mermaid.install()}")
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
