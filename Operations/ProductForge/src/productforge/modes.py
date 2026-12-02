"""Derive the specification mode from read-only Specs files and supplied PR state."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sys

from productforge.config import repo_root, validate_project_id, validate_workflow_id
from productforge.gate import _check_question, _files, _text_scalar


_ID = r"[1-9][0-9]*"


def _front_matter(path: Path, required: set[str], optional: frozenset[str] = frozenset()) -> tuple[dict, str]:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name}: expected an ordinary file")
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "---":
        raise ValueError(f"{path.name}: missing front matter opening ---")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError(f"{path.name}: missing front matter closing ---") from None
    fields = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
        if not match:
            raise ValueError(f"{path.name}: expected flat 'key: value' front matter")
        key, value = match.groups()
        if key not in required | optional or key in fields:
            raise ValueError(f"{path.name}: unknown or duplicate field {key}")
        fields[key] = value
    if required - fields.keys():
        raise ValueError(f"{path.name}: missing fields {', '.join(sorted(required - fields.keys()))}")
    return fields, "\n".join(lines[end + 1:])


def _enum(fields: dict, key: str, choices: set[str]) -> str:
    # Same scalar grammar as gate.py: a JSON-quoted value equals its unquoted text.
    fields[key] = _text_scalar(fields[key])
    if fields[key] not in choices:
        raise ValueError(f"{key} must be one of {', '.join(sorted(choices))}")
    return fields[key]


def _sections(body: str, names: list[str]) -> dict[str, str]:
    headings = list(re.finditer(r"^## (.+)$", body, re.MULTILINE))
    if [match[1] for match in headings] != names or body[:headings[0].start()].strip():
        raise ValueError(f"expected body sections in order: {', '.join(names)}")
    return {
        match[1]: body[match.end():headings[index + 1].start() if index + 1 < len(headings) else len(body)].strip("\n")
        for index, match in enumerate(headings)
    }


def _utc(value: str) -> str:
    value = _text_scalar(value)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)", value):
        raise ValueError("date must be an ISO-8601 UTC datetime")
    if datetime.fromisoformat(value).utcoffset() != timedelta(0):
        raise ValueError("date must be UTC")
    return value


def parse_level(path: Path) -> dict:
    """Read a finished level round record; STATUS.md is never execution state."""
    fields, _ = _front_matter(path, {"level", "result", "digest", "workflow_id", "date"})
    fields["level"] = int(_enum(fields, "level", {"0", "1", "2"}))
    _enum(fields, "result", {"ready", "budget_exhausted", "needs_human"})
    fields["digest"] = _text_scalar(fields["digest"])
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", fields["digest"]):
        raise ValueError("digest must be sha256:<64 lowercase hex digits>")
    fields["workflow_id"] = validate_workflow_id(_text_scalar(fields["workflow_id"]))
    fields["date"] = _utc(fields["date"])
    return fields


def parse_steering(path: Path) -> dict:
    """Read a Dialogue steering record, preserving user words and directive text."""
    fields, body = _front_matter(path, {"level", "next", "recorded_by", "date"})
    fields["level"] = int(_enum(fields, "level", {"0", "1", "2"}))
    _enum(fields, "next", {"advance", "repeat", "finish"})
    _enum(fields, "recorded_by", {"dialogue"})
    fields["date"] = _utc(fields["date"])
    sections = _sections(body, ["User words", "Directives"])
    if not sections["User words"].strip():
        raise ValueError("User words must be non-empty")
    directives = []
    seen = set()
    for line in sections["Directives"].splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(rf"- (D{_ID}): (\S.*)", line)
        if not match or match[1] in seen:
            raise ValueError("expected unique '- D<k>: <instruction>' directives")
        seen.add(match[1])
        directives.append({"id": match[1], "text": match[2]})
    if not directives:
        raise ValueError("Directives must be non-empty")
    return {**fields, "user_words": sections["User words"], "directives": directives}


def parse_change(path: Path) -> dict:
    """Read a lane 1/2 change record, requiring an applied record's delta."""
    fields, body = _front_matter(path, {"lane", "status", "requirements", "confirmed_by"})
    fields["lane"] = int(_enum(fields, "lane", {"1", "2"}))
    _enum(fields, "status", {"open", "applied"})
    _enum(fields, "confirmed_by", {"user"})
    requirements = [value.strip() for value in _text_scalar(fields["requirements"]).split(",")]
    if (any(not re.fullmatch(rf"REQ-{_ID}", value) for value in requirements)
            or len(set(requirements)) != len(requirements)):
        raise ValueError("requirements must be unique comma-separated REQ-<n> ids")
    sections = _sections(body, ["Request", "Lane", "Delta"])
    for name in ["Request", "Lane"] + (["Delta"] if fields["status"] == "applied" else []):
        if not sections[name].strip():
            raise ValueError(f"{name} must be non-empty")
    return {**fields, "requirements": requirements, "request": sections["Request"],
            "lane_reason": sections["Lane"], "delta": sections["Delta"]}


def derive_mode(specs_root: Path, project: str, *, spec_pr: dict | None = None) -> dict:
    """Apply question, PR, steering and spec-round rules in that priority order.

    APPROVED never starts BUILD: implementation still requires a user request.
    Steering records are ordered by their numeric S-<n> filename, not dates.
    """
    project_dir = Path(specs_root) / validate_project_id(project)
    if project_dir.is_symlink():
        raise ValueError("project must not be a symbolic link")

    def result(mode: str, level: int | None, action: str, reason: str) -> dict:
        return {"mode": mode, "level": level, "next_action": action, "reasons": [reason]}

    questions = project_dir / "questions"
    blocking = []
    if questions.exists() or questions.is_symlink():
        for name, content in _files(questions):
            failures: list[str] = []
            _check_question(name, content, failures)
            if failures and all(": open blocking question (" in failure for failure in failures):
                blocking.append(name)
            elif failures:
                raise ValueError("; ".join(failures))
    if blocking:
        return result("INTERVIEW", None, "dialogue", "Unanswered blocking questions: " + ", ".join(blocking))

    pr = {"state": "none", "approved": False} if spec_pr is None else spec_pr
    if (not isinstance(pr, dict) or set(pr) != {"state", "approved"}
            or pr["state"] not in {"none", "open", "merged"} or type(pr["approved"]) is not bool):
        raise ValueError("spec_pr must contain state (none/open/merged) and approved (boolean)")
    if pr["state"] == "open" and not pr["approved"]:
        return result("PENDING", None, "wait_for_approval", "Spec PR is open without approval")
    if pr["state"] == "merged":
        return result("APPROVED", None, "wait_for_build_request", "Spec PR is merged; BUILD requires a user request")

    levels = []
    directory = project_dir / "levels"
    if directory.exists() or directory.is_symlink():
        for name, _ in _files(directory):
            match = re.fullmatch(r"L([012])\.md", name)
            if not match:
                raise ValueError("expected L0.md, L1.md or L2.md directly under levels/")
            record = parse_level(directory / name)
            if record["level"] != int(match[1]):
                raise ValueError("level must match its L<n>.md filename")
            levels.append(record)
    current = max(levels, key=lambda record: record["level"]) if levels else None
    steering = []
    directory = project_dir / "steering"
    if directory.exists() or directory.is_symlink():
        for name, _ in _files(directory):
            match = re.fullmatch(rf"S-({_ID})\.md", name)
            if not match:
                raise ValueError("expected S-<n>.md directly under steering/")
            steering.append((int(match[1]), parse_steering(directory / name)))
    steering.sort(key=lambda record: record[0])
    if current is None:
        return result("SPEC", 0, "spec_round", "No level record; start at level 0")
    level = current["level"]
    if (current["result"] == "ready" and level in {0, 1}
            and not any(record["level"] == level
                        and datetime.fromisoformat(record["date"]) > datetime.fromisoformat(current["date"])
                        for _, record in steering)):
        return result("STEER", level, "dialogue", f"Level {level} is ready without newer steering")
    if current["result"] == "ready" and level == 2:
        return result("SPEC", level, "macro_review_and_pr", "Level 2 is ready")
    if steering:
        last = steering[-1][1]
        if last["next"] == "finish":
            return result("SPEC", level, "macro_review_and_pr", "Last steering record requests finish")
        level = last["level"] + (last["next"] == "advance")
    return result("SPEC", level, "spec_round", f"Continue spec rounds at level {level}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--specs-root", type=Path, default=repo_root() / "Vaults" / "Specs")
    parser.add_argument("--pr-json", type=Path)
    args = parser.parse_args(argv)
    try:
        pr = json.loads(args.pr_json.read_text(encoding="utf-8")) if args.pr_json else None
        print(json.dumps(derive_mode(args.specs_root, args.project, spec_pr=pr), ensure_ascii=False))
        return 0
    except (OSError, ValueError) as error:
        print(f"Mode derivation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
