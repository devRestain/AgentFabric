"""Derive the revision 2 mode from read-only Specs records and supplied PR state.

BUILD is never derived: implementation needs an explicit owner request. The
parse_steering and parse_change readers serve the revision 1 workflows only.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys

from productforge.config import repo_root, validate_project_id
from productforge.gate import _text_scalar, spec_digest
from productforge.specs import (
    _enum, _front_matter, _utc, parse_cycles, parse_directions, parse_questions,
)


_ID = r"[1-9][0-9]*"
_PR_KEYS = {"state", "draft", "approved"}


def _sections(body: str, names: list[str]) -> dict[str, str]:
    headings = list(re.finditer(r"^## (.+)$", body, re.MULTILINE))
    if [match[1] for match in headings] != names or body[:headings[0].start()].strip():
        raise ValueError(f"expected body sections in order: {', '.join(names)}")
    return {
        match[1]: body[match.end():headings[index + 1].start() if index + 1 < len(headings) else len(body)].strip("\n")
        for index, match in enumerate(headings)
    }


def parse_steering(path: Path) -> dict:
    """Read a revision 1 steering record, preserving user words and directive text."""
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
    """Read a revision 1 lane 1/2 change record, requiring an applied record's delta."""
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


def _pr_state(spec_pr: dict | None) -> dict:
    if spec_pr is None:
        return {"state": "none", "draft": False, "approved": False, "merged_at": None}
    if (not isinstance(spec_pr, dict) or not _PR_KEYS <= set(spec_pr) <= _PR_KEYS | {"merged_at"}
            or spec_pr["state"] not in ("none", "open", "merged")
            or type(spec_pr["draft"]) is not bool or type(spec_pr["approved"]) is not bool):
        raise ValueError("spec_pr must contain state (none/open/merged), draft and approved (booleans), "
                         "and optionally merged_at")
    merged_at = spec_pr.get("merged_at")
    if merged_at is not None:
        if not isinstance(merged_at, str):
            raise ValueError("spec_pr.merged_at must be an ISO-8601 UTC datetime or null")
        merged_at = _utc(merged_at)
    return {**spec_pr, "merged_at": merged_at}


def _after(later: str, earlier: str) -> bool:
    return datetime.fromisoformat(later) > datetime.fromisoformat(earlier)


def derive_mode(specs_root: Path, project: str, *, spec_pr: dict | None = None) -> dict:
    """Apply the SPEC section 3 priority table to records and the current spec PR.

    specs_root is a Specs checkout holding <project>/. spec_pr describes the
    current spec PR; report 'merged' only while <project> matches main. An
    optional merged_at lets a merge newer than a park direction lift the park.
    Directions are ordered by D-<n>. Malformed records raise ValueError.
    """
    project_dir = Path(specs_root) / validate_project_id(project)
    if project_dir.is_symlink():
        raise ValueError("project must not be a symbolic link")
    pr = _pr_state(spec_pr)
    # Read every record first so a malformed one is never skipped by priority.
    directions = parse_directions(project_dir)
    cycles = parse_cycles(project_dir)
    questions = parse_questions(project_dir)
    spec = project_dir / "spec"
    index = spec / "index.md"
    if spec.is_symlink() or index.is_symlink():
        raise ValueError("spec/ and spec/index.md must not be symbolic links")

    approvals = [item for item in directions if item["kind"] == "outline_approve"]
    last_approval = approvals[-1] if approvals else None
    approved_n = last_approval["n"] if last_approval else 0
    # A revision recorded after the approval means the current outline is not approved.
    newer_revisions = [item for item in directions
                       if item["kind"] == "outline_revise" and item["n"] > approved_n]
    approval = None if newer_revisions else last_approval
    pending = [item for item in newer_revisions if item["status"] != "applied"]
    queued = [item for item in directions if item["kind"] == "adjust" and item["status"] == "queued"]
    latest = cycles[-1] if cycles else None
    under = latest if latest and approval and latest["outline_approval"] == approval["id"] else None

    def result(mode: str, action: str, *reasons: str) -> dict:
        return {"mode": mode, "next_action": action, "reasons": list(reasons),
                "cycle": latest["cycle"] if latest else None,
                "outline_approval": approval["id"] if approval else None,
                "pending_directions": [item["id"] for item in pending],
                "queued_adjustments": [item["id"] for item in queued]}

    switches = [item for item in directions if item["kind"] in ("park", "resume")]
    if switches and switches[-1]["kind"] == "park":
        park = switches[-1]
        newer_cycle = any(_after(cycle["date"], park["date"]) for cycle in cycles)
        newer_merge = (pr["state"] == "merged" and pr["merged_at"] is not None
                       and _after(pr["merged_at"], park["date"]))
        if not (newer_cycle or newer_merge):
            return result("PARKED", "resume_or_switch", f"{park['id']} parked the project")

    blocking = [item["id"] for item in questions if item["blocking"] and item["status"] == "open"]
    if blocking:
        return result("INTERVIEW", "interview", "Unanswered blocking questions: " + ", ".join(blocking))

    if not pending and not queued:
        if pr["state"] == "open" and not pr["draft"]:
            return result("PENDING", "wait_for_approval", "Spec PR is ready for review and not merged")
        if pr["state"] == "merged":
            return result("APPROVED", "wait_for_build_request",
                          "Spec PR is merged; BUILD requires an explicit owner request")

    if not index.exists():
        legacy = [name for name in ("levels", "steering") if (project_dir / name).exists()]
        reasons = ["No spec/index.md outline yet"]
        if legacy:
            reasons.append(f"Legacy revision 1 layout ({', '.join(name + '/' for name in legacy)}) "
                           "without spec/index.md")
        return result("INTAKE", "intake_or_outline", *reasons)

    outline_stop = (under is not None and under["decision"] == "stop" and under["stop_reason"] == "outline")
    if approval is None or outline_stop:
        if outline_stop:
            reason = f"C-{under['cycle']} stopped on an outline-level finding"
        elif pending:
            reason = "Unapplied outline revisions: " + ", ".join(item["id"] for item in pending)
        else:
            reason = "The current outline has no confirmed outline_approve"
        confirmed = bool(pending) and pending[-1]["status"] == "confirmed"
        return result("OUTLINE_REVIEW", "outline_round" if confirmed else "outline_review", reason)

    if queued:
        return result("CYCLE", "cycle", "Queued adjustments: " + ", ".join(item["id"] for item in queued))
    if under is None:
        return result("CYCLE", "cycle", f"No cycle has run under {approval['id']}")
    label = f"C-{under['cycle']}"
    if under["decision"] == "converged":
        if under["digest"] == spec_digest(project_dir):
            return result("READY", "mark_ready", f"{label} converged at the current spec/ digest")
        return result("CYCLE", "cycle", f"spec/ changed after {label} converged")
    if under["decision"] == "continue":
        return result("CYCLE", "cycle", f"{label} ended with continue")
    if under["stop_reason"] == "question":
        return result("CYCLE", "cycle", f"{label} stopped on questions that are no longer open")
    return result("HALTED", "report_halt", f"{label} stopped: {under['stop_reason']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.modes", description=__doc__)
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
