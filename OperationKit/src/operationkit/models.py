r"""Validate an owner's model guide and rank already-admitted executors.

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
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .canonical import sha256

__all__ = ["Guide", "ExecutorProfile", "GuideError", "Selection", "parse", "load", "check_against", "select"]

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
