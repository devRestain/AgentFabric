r"""Validate role bindings and rank already-admitted executors using a model guide.

The guide is UTF-8 Markdown. Free prose is allowed anywhere. Two level-2
sections are required; only the FIRST Markdown table in each is parsed:

- ``## Traits``: columns exactly ``trait | meaning``. Each trait is a unique
  lowercase identifier ``[a-z][a-z0-9-]*``; the meaning is non-empty.
- ``## Executors``: columns exactly ``executor | good_for | avoid_for | cost | note``.
  Each executor is a unique registry key ``<harness>:<model>:<effort>`` with
  non-empty parts. ``good_for`` and ``avoid_for`` are comma-separated traits
  from the Traits table (``-`` denotes an empty list), disjoint per row.
  ``cost`` is ``low``, ``medium`` or ``high``; ``note`` is free text (may be ``-``).

Table cells are trimmed. Surrounding backticks are allowed and stripped;
escaped pipes (``\|``) are supported. The digest is ``sha256:<hex>`` of the
exact UTF-8 text, including prose and original line endings. The Operation's
registry, not the guide, is the authority on which executors are allowed.

The optional owner-editable ``config/role-bindings.json`` is UTF-8 JSON, e.g.
``{"version":1,"roles":{"review":["harness:model:effort"]}}``. The top-level
keys are exactly ``version`` (integer 1) and ``roles``. Each model role maps
to a non-empty, ordered list of distinct executor keys, first as default.
Rebind writes sorted keys, two-space indentation and a trailing newline. The
``sha256:<hex>`` digest uses canonical JSON, independent of key order and whitespace.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from .canonical import canonical, sha256

__all__ = [
    "Guide", "ExecutorProfile", "GuideError", "Selection", "parse", "load", "check_against", "select",
    "Bindings", "BindingsError", "parse_bindings", "load_bindings", "check_bindings", "rebind", "resolve",
]

_COST_RANK = {"low": 0, "medium": 1, "high": 2}
_HEADERS = {
    "Traits": ["trait", "meaning"],
    "Executors": ["executor", "good_for", "avoid_for", "cost", "note"],
}


class GuideError(ValueError):
    """All validation problems found, in deterministic order."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))


@dataclass(frozen=True)
class ExecutorProfile:
    executor: str
    good_for: frozenset[str]
    avoid_for: frozenset[str]
    cost: str
    note: str


@dataclass(frozen=True)
class Guide:
    traits: dict[str, str]
    executors: tuple[ExecutorProfile, ...]
    digest: str


@dataclass(frozen=True)
class Selection:
    executor: str
    action: Literal["use", "wait"]
    score: int
    matched: tuple[str, ...]
    avoided: tuple[str, ...]
    reason: str


def _sections(text: str, problems: list[str]) -> dict[str, list[tuple[int, str]]]:
    sections: dict[str, list[tuple[int, str]]] = {}
    current: list[tuple[int, str]] | None = None
    fence = ""
    lines = re.split(r"\r\n?|\n", text.removeprefix("\ufeff"))
    for number, line in enumerate(lines, 1):
        marker = re.fullmatch(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            line = ""  # A code fence also ends any preceding table.
        heading = re.fullmatch(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)", line)
        if heading and len(heading[1]) <= 2:
            current = None
            name = re.sub(r"[ \t]+#+$", "", (heading[2] or "").rstrip())
            if heading[1] == "##" and name in _HEADERS:
                if name in sections:
                    problems.append(f"line {number}: duplicate ## {name} section")
                else:
                    current = sections[name] = []
        elif current is not None:
            current.append((number, "" if heading else line))
    return sections


def _cells(line: str) -> list[str] | None:
    # Capture real separators separately from escaped pipes and backslashes.
    parts = re.split(r"(\\[\\|]|\|)", line.strip())
    if "|" not in parts[1::2]:
        return None
    cells = [parts[0]]
    for token, text in zip(parts[1::2], parts[2::2]):
        if token == "|":
            cells.append(text)
        else:
            cells[-1] += ("|" if token == r"\|" else token) + text
    start = 1 if not cells[0] else 0
    end = -1 if not cells[-1] else len(cells)
    return [cell.strip() for cell in cells[start:end]]


def _value(cell: str) -> str:
    span = re.fullmatch(r"(`+)(?!`)(.*?)(?<!`)\1", cell)
    if span and span[1] not in re.findall(r"`+", span[2]):
        return span[2].strip()
    return cell


def _rows(
    sections: dict[str, list[tuple[int, str]]], name: str, problems: list[str],
) -> Iterable[tuple[str, list[str]]]:
    if name not in sections:
        problems.append(f"missing ## {name} section")
        return
    columns = _HEADERS[name]
    lines = iter(sections[name])
    header = None
    for number, line in lines:
        cells = _cells(line)
        if header and cells and all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            where = f"## {name} line {number - 1}"
            if [_value(cell) for cell in header] != columns:
                problems.append(f"{where}: expected columns {' | '.join(columns)}")
                return
            if len(cells) != len(columns):
                problems.append(f"## {name} line {number}: delimiter must match the header width")
            break
        header = cells
    else:
        problems.append(f"## {name}: missing Markdown table")
        return

    for number, line in lines:
        cells = _cells(line)
        if cells is None:
            break
        where = f"## {name} line {number}"
        if len(cells) != len(columns):
            problems.append(f"{where}: expected {len(columns)} cells, found {len(cells)}")
        else:
            yield where, [_value(cell) for cell in cells]


def parse(text: str) -> Guide:
    """Parse a guide or raise GuideError with all discovered problems."""
    problems: list[str] = []
    sections = _sections(text, problems)
    traits: dict[str, str] = {}
    for where, (trait, meaning) in _rows(sections, "Traits", problems):
        if not re.fullmatch(r"[a-z][a-z0-9-]*", trait):
            problems.append(f"{where}: invalid trait identifier {trait!r}")
        if trait in traits:
            problems.append(f"{where}: duplicate trait {trait!r}")
        if not meaning:
            problems.append(f"{where}: meaning must not be empty")
        traits[trait] = meaning

    profiles = []
    seen = set()
    for where, (executor, good, avoid, cost, note) in _rows(sections, "Executors", problems):
        if not re.fullmatch(r"[^\s:]+:[^\s:]+:[^\s:]+", executor):
            problems.append(f"{where}: invalid executor key {executor!r}; expected <harness>:<model>:<effort>")
        if executor in seen:
            problems.append(f"{where}: duplicate executor {executor!r}")
        seen.add(executor)
        good_for = frozenset() if good == "-" else frozenset(item.strip() for item in good.split(","))
        avoid_for = frozenset() if avoid == "-" else frozenset(item.strip() for item in avoid.split(","))
        for field, refs in (("good_for", good_for), ("avoid_for", avoid_for)):
            problems.extend(f"{where}: {field} references unknown trait {trait!r}"
                            for trait in sorted(refs - traits.keys()))
        if overlap := good_for & avoid_for:
            problems.append(f"{where}: good_for and avoid_for overlap: {', '.join(sorted(overlap))}")
        if cost not in _COST_RANK:
            problems.append(f"{where}: invalid cost {cost!r}; expected low, medium or high")
        profiles.append(ExecutorProfile(executor, good_for, avoid_for, cost, note))

    if problems:
        raise GuideError(problems)
    return Guide(traits, tuple(profiles), "sha256:" + sha256(text.encode("utf-8")))


def load(path: str | Path) -> Guide:
    """Read an explicit UTF-8 path without normalizing its line endings."""
    with Path(path).open(encoding="utf-8", newline="") as source:
        return parse(source.read())


def check_against(guide: Guide, executors: Iterable[str]) -> list[str]:
    """Check guide coverage against the Operation's union of candidates."""
    allowed = set(executors)
    rows = Counter(profile.executor for profile in guide.executors)
    return [
        *(f"missing guide row for registry executor {key!r}" for key in sorted(allowed - rows.keys())),
        *(f"guide executor {key!r} is not in the registry candidates" for key in sorted(rows.keys() - allowed)),
        *(f"duplicate guide rows for executor {key!r}" for key, count in sorted(rows.items()) if count > 1),
    ]


def select(
    guide: Guide, *, candidates: Sequence[str], traits: Iterable[str], decisions: Mapping[str, str],
) -> Selection:
    """Rank with already-thresholded traits; only an explicit allow permits use.

    Raise GuideError if there are no candidates, a candidate has no guide row,
    or a supplied task trait is undeclared. Missing decisions are unknown.
    """
    active = frozenset(traits)
    profiles = {profile.executor: profile for profile in guide.executors}
    problems = [f"unknown task trait {trait!r}" for trait in sorted(active - guide.traits.keys())]
    problems.extend(f"missing guide row for candidate {key!r}" for key in sorted(set(candidates) - profiles.keys()))
    if not candidates:
        problems.append("no executor candidates")
    if problems:
        raise GuideError(problems)

    def rank(key: str) -> tuple[bool, int, int]:
        profile = profiles[key]
        score = len(profile.good_for & active) - 2 * len(profile.avoid_for & active)
        return decisions.get(key) == "allow", score, -_COST_RANK[profile.cost]

    # max keeps the first candidate on ties, preserving the supplied order.
    chosen = max(candidates, key=rank)
    usable, score, _ = rank(chosen)
    profile = profiles[chosen]
    reason = "Best fit among allowed candidates" if usable else "No candidate is allowed; best fit for recheck"
    return Selection(chosen, "use" if usable else "wait", score,
                     tuple(sorted(profile.good_for & active)), tuple(sorted(profile.avoid_for & active)),
                     f"{reason} (score {score}, cost {profile.cost}).")


_ROLE_NAME = re.compile(r"[^\s\x00-\x1f\x7f\ud800-\udfff]+")
_EXECUTOR_PART = r"[^\s:\x00-\x1f\x7f\ud800-\udfff]+"
_EXECUTOR_KEY = re.compile(rf"{_EXECUTOR_PART}(?::{_EXECUTOR_PART}){{2}}")


class BindingsError(ValueError):
    """All discovered binding validation problems."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("\n".join(self.problems))


@dataclass(frozen=True)
class Bindings:
    """A binding snapshot with the default executor first in each tuple."""

    roles: Mapping[str, tuple[str, ...]]
    digest: str


def _binding_problems(
    entries: Mapping[str, object], *, roles: Iterable[str] | None = None,
    admitted: Iterable[str] | None = None, guide: Guide | None = None,
    guide_roles: Iterable[str] | None = None,
) -> list[str]:
    expected = None if roles is None else set(roles)
    allowed = None if admitted is None else set(admitted)
    profiled = None if guide is None else {profile.executor for profile in guide.executors}
    scoped = None if guide is None or guide_roles is None else set(guide_roles)
    problems = []
    for role, refs in entries.items():
        where = f"role {role!r}"
        required_profiles = profiled if scoped is None or role in scoped else None
        if not isinstance(role, str) or not _ROLE_NAME.fullmatch(role):
            problems.append(f"{where}: invalid role name")
        if expected is not None and role not in expected:
            problems.append(f"{where}: unknown model role")
        if not isinstance(refs, Sequence) or isinstance(refs, (str, bytes, bytearray)) or not refs:
            problems.append(f"{where}: expected a non-empty executor list")
            continue
        seen = set()
        for index, ref in enumerate(refs):
            if isinstance(ref, str):
                if ref in seen:
                    problems.append(f"{where}: duplicate executor {ref!r}")
                    continue
                seen.add(ref)
            if not isinstance(ref, str) or not _EXECUTOR_KEY.fullmatch(ref):
                problems.append(f"{where}[{index}]: invalid executor key {ref!r}; expected <harness>:<model>:<effort>")
                continue
            if allowed is not None and ref not in allowed:
                problems.append(f"{where}: executor {ref!r} is not admitted")
            if required_profiles is not None and ref not in required_profiles:
                problems.append(f"{where}: executor {ref!r} is not profiled in the guide")
    if expected is not None:
        problems.extend(f"unbound model role {role!r}" for role in sorted(expected - entries.keys()))
    if scoped is not None:
        problems.extend(f"guide role {role!r} is not bound" for role in sorted(scoped - entries.keys()))
    return problems


def _pack_bindings(entries: Mapping[str, Sequence[str]]) -> Bindings:
    roles = {role: tuple(refs) for role, refs in entries.items()}
    data = canonical({"version": 1, "roles": roles})
    return Bindings(MappingProxyType(roles), "sha256:" + sha256(data))


def parse_bindings(text: str) -> Bindings:
    """Parse version 1 JSON or raise BindingsError for invalid file grammar."""
    problems: list[str] = []

    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result = {}
        for key, value in pairs:
            if key in result:
                problems.append(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        raw = json.loads(text, object_pairs_hook=unique_object)
    except (ValueError, RecursionError) as error:
        raise BindingsError([f"invalid bindings JSON: {error}"]) from error
    if not isinstance(raw, dict):
        raise BindingsError(["bindings must be a JSON object"])
    if raw.keys() != {"version", "roles"}:
        problems.append("bindings must have exactly the keys 'version' and 'roles'")
    if type(raw.get("version")) is not int or raw["version"] != 1:
        problems.append("bindings version must be the integer 1")
    entries = raw.get("roles")
    if not isinstance(entries, dict):
        problems.append("bindings roles must be a JSON object")
    else:
        problems.extend(_binding_problems(entries))
    if problems:
        raise BindingsError(problems)
    return _pack_bindings(entries)


def load_bindings(path: str | Path) -> Bindings:
    """Read role bindings from an explicit UTF-8 path."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise BindingsError([f"invalid bindings UTF-8: {error}"]) from error
    return parse_bindings(text)


def check_bindings(
    bindings: Bindings, *, roles: Iterable[str], admitted: Iterable[str], guide: Guide | None = None,
    guide_roles: Iterable[str] | None = None,
) -> list[str]:
    """Report problems against the Operation's roles and admitted executor keys.

    If a guide is supplied, require profiles for all roles unless guide_roles
    limits coverage to a subset. Admission checks still apply to every role.
    """
    return _binding_problems(bindings.roles, roles=roles, admitted=admitted, guide=guide, guide_roles=guide_roles)


def rebind(
    path: str | Path, updates: Mapping[str, Sequence[str]], *, roles: Iterable[str],
    admitted: Iterable[str], guide: Guide | None = None, guide_roles: Iterable[str] | None = None,
    validate: Callable[[Bindings], Iterable[str]] | None = None,
) -> tuple[Bindings, Bindings]:
    """Validate all updates together and return the before and after snapshots.

    Apply the same checks as check_bindings, then reject any problems that
    validate(after) reports before writing. Replace the resolved file atomically;
    a directory sync error can surface after the replacement is visible.
    """
    path = Path(path).resolve(strict=True)
    before = load_bindings(path)
    entries = {**before.roles, **updates}
    if problems := _binding_problems(entries, roles=roles, admitted=admitted, guide=guide, guide_roles=guide_roles):
        raise BindingsError(problems)
    after = _pack_bindings(entries)
    if validate is not None and (problems := list(validate(after))):
        raise BindingsError(problems)
    data = json.dumps({"version": 1, "roles": dict(after.roles)}, ensure_ascii=False, sort_keys=True, indent=2)
    mode = stat.S_IMODE(path.stat().st_mode)
    file = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False)
    temporary = Path(file.name)
    try:
        with file:
            file.write((data + "\n").encode("utf-8"))
            file.flush()
            os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.replace(temporary, path)
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)
    return before, after


def resolve(bindings: Bindings, role: str) -> tuple[str, ...]:
    """Return executor keys in default-first order, or raise KeyError if unbound."""
    return bindings.roles[role]
