"""Read acceptance criteria from immutable Specs revisions (stdlib only)."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import TypedDict

from productforge.config import validate_project_id

_ID = r"[1-9][0-9]*"
_REQ = re.compile(rf"## (REQ-({_ID})): (\S.*)")
_AC = re.compile(rf"- (AC-({_ID})-({_ID})): (\S.*)")
_VERIFY = re.compile(r" {2,}- Verify: (.*)")


class Criterion(TypedDict):
    id: str
    req: str
    text: str
    verify: str
    command: str | None
    expected: str


def _verification(value: str) -> tuple[str | None, str]:
    # Match only the leading code span: subsequent spans belong to expected.
    span = re.match(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)", value)
    if span:
        return span[2], value[span.end():].strip()
    return None, value


def parse_acceptance(files: list[tuple[str, bytes]]) -> dict[str, Criterion]:
    """Parse gate.py's Markdown grammar, rejecting ambiguous/incomplete records.

    File names are relative to spec/. Fenced examples cannot define criteria.
    Errors are reported together as ValueError; no criterion is silently lost.
    """
    criteria: dict[str, Criterion] = {}
    requirements: dict[str, list[str]] = {}
    problems: list[str] = []
    for name, content in files:
        if not name.endswith(".md"):
            continue
        try:
            lines = content.decode("utf-8").splitlines()
        except UnicodeDecodeError:
            problems.append(f"spec/{name}: Markdown must be UTF-8")
            continue
        requirement = criterion = None
        fence = None
        for number, line in enumerate(lines, 1):
            location = f"spec/{name}:{number}"
            marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
            if fence is not None:
                if (marker and marker[1][0] == fence[0]
                        and len(marker[1]) >= len(fence) and not marker[2].strip()):
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            match = _REQ.fullmatch(line)
            if match:
                requirement, criterion = match[1], None
                if requirement in requirements:
                    problems.append(f"{location}: duplicate {requirement}")
                else:
                    requirements[requirement] = []
                continue
            match = _AC.fullmatch(line)
            if match:
                criterion = match[1]
                if requirement != f"REQ-{match[2]}":
                    problems.append(f"{location}: {criterion} has no matching parent REQ")
                elif criterion in criteria:
                    problems.append(f"{location}: duplicate {criterion}")
                else:
                    requirements[requirement].append(criterion)
                    criteria[criterion] = Criterion(id=criterion, req=requirement, text=match[4],
                                                    verify="", command=None, expected="")
                continue
            match = _VERIFY.fullmatch(line)
            if match:
                if criterion not in criteria:
                    problems.append(f"{location}: Verify has no matching AC")
                elif criteria[criterion]["verify"]:
                    problems.append(f"{location}: duplicate Verify for {criterion}")
                elif not match[1].strip().strip("` "):
                    problems.append(f"{location}: empty Verify for {criterion}")
                else:
                    value = match[1].strip()
                    command, expected = _verification(value)
                    criteria[criterion].update(verify=value, command=command, expected=expected)
                continue
            if re.match(r"\s*#{1,6}\s*REQ-", line):
                problems.append(f"{location}: malformed REQ heading")
                requirement = criterion = None
            elif re.match(r"\s*[-*+]\s*AC-", line):
                problems.append(f"{location}: malformed AC")
                criterion = None
            elif re.match(r"\s*[-*+]\s*Verify\s*:", line):
                problems.append(f"{location}: malformed Verify")
            elif re.match(r"#{1,2}\s", line):
                requirement = criterion = None
            elif line and not line[0].isspace():
                criterion = None
        if fence is not None:
            problems.append(f"spec/{name}: unclosed code fence")
    if not requirements:
        problems.append("spec/: no requirements found")
    for requirement, children in requirements.items():
        if not children:
            problems.append(f"{requirement}: no acceptance criteria")
    for criterion, record in criteria.items():
        if not record["verify"]:
            problems.append(f"{criterion}: missing non-empty Verify")
    if problems:
        raise ValueError("\n".join(problems))
    return criteria


def requirement_sections(files: list[tuple[str, bytes]], req_ids: list[str]) -> dict[str, str]:
    """Select exact REQ Markdown, including line endings, in citation order.

    Like parse_acceptance, fenced examples do not define headings. A section
    ends at the next level-one/two heading outside a fence, or the file's end.
    """
    sections: dict[str, str] = {}
    requested = dict.fromkeys(req_ids)
    problems: list[str] = []
    for name, content in files:
        if not name.endswith(".md"):
            continue
        try:
            lines = content.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            problems.append(f"spec/{name}: Markdown must be UTF-8")
            continue
        requirement = None
        start = 0
        fence = None
        for index, raw_line in enumerate(lines):
            line = raw_line.rstrip("\r\n")
            marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
            if fence is not None:
                if (marker and marker[1][0] == fence[0]
                        and len(marker[1]) >= len(fence) and not marker[2].strip()):
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            if re.match(r"#{1,2}\s", line):
                if requirement is not None:
                    sections[requirement] = "".join(lines[start:index])
                    requirement = None
                match = _REQ.fullmatch(line)
                if match and match[1] in requested:
                    requirement, start = match[1], index
                    if requirement in sections:
                        problems.append(f"spec/{name}:{index + 1}: duplicate {requirement}")
        if requirement is not None:
            sections[requirement] = "".join(lines[start:])
        if fence is not None:
            problems.append(f"spec/{name}: unclosed code fence")
    missing = [req for req in requested if req not in sections]
    if missing:
        problems.append("Missing cited requirements: " + ", ".join(missing))
    if problems:
        raise ValueError("\n".join(problems))
    return {req: sections[req] for req in requested}


def load_spec_files(specs_repo: Path, sha: str, project: str) -> list[tuple[str, bytes]]:
    """Read Markdown blobs at an exact commit without consulting the checkout."""
    validate_project_id(project)
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        raise ValueError("sha: expected a full 40-hex commit SHA")

    def git(*args: str) -> bytes:
        result = subprocess.run(["git", "-C", str(specs_repo), *args],
                                stdin=subprocess.DEVNULL, capture_output=True, check=False)
        if result.returncode:
            raise ValueError("Cannot read Specs commit: " + result.stderr.decode("utf-8", errors="replace").strip())
        return result.stdout

    prefix = f"{project}/spec/"
    if git("show", "--no-patch", "--format=%H", sha).strip() != sha.lower().encode("ascii"):
        raise ValueError("sha: expected a commit object")
    entries = git("ls-tree", "-r", "-z", "--full-tree", sha, "--", prefix)
    files = []
    for entry in entries.split(b"\x00"):
        if not entry:
            continue
        metadata, raw_name = entry.split(b"\t", 1)
        name = raw_name.decode("utf-8")
        if not name.endswith(".md"):
            continue
        mode, kind, _oid = metadata.split()
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError(f"{name}: expected an ordinary Markdown file")
        files.append((name.removeprefix(prefix), git("show", f"{sha}:{name}")))
    if not files:
        raise ValueError(f"{prefix}: no Markdown files at {sha}")
    return sorted(files)


def cited(plan: dict, criteria: dict[str, Criterion]) -> dict[str, Criterion]:
    """Select every cited AC once, in plan order; report all missing IDs."""
    ids = dict.fromkeys(ac for task in plan["tasks"] for ac in task["ac"])
    missing = [ac for ac in ids if ac not in criteria]
    if missing:
        raise ValueError("Missing cited acceptance criteria: " + ", ".join(missing))
    return {ac: criteria[ac].copy() for ac in ids}
