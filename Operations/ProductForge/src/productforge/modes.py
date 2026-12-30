"""Derive the revision 2 mode from read-only Specs records and supplied PR state.

BUILD progress is derived from a plan made after an explicit owner request.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

from productforge import records, registry, spec_admission, spec_layout, spec_scope
from productforge.config import repo_root, validate_project_id
from productforge.gate import spec_digest
from productforge.integration_plan import INTERRUPTED, USAGE_LIMITED, interrupted_features, open_directions
from productforge.source_pin import _git
from productforge.specs import _utc, final_review_gap, parse_cycles


_PR_KEYS = {"state", "draft", "approved"}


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


def derive_mode(specs_root: Path, project: str, *, spec_pr: dict | None = None, root: Path | None = None) -> dict:
    """Apply the SPEC section 3 priority table to records and the current spec PR.

    specs_root is a Specs checkout holding <project>/. spec_pr describes the
    current spec PR; report 'merged' only while <project> matches main. An
    optional merged_at lets a merge newer than a park direction lift the park.
    Malformed stories or approval rows raise ValueError.
    """
    project_dir = Path(specs_root) / validate_project_id(project)
    if project_dir.is_symlink():
        raise ValueError("project must not be a symbolic link")
    pr = _pr_state(spec_pr)
    # Read every record first so a malformed one is never skipped by priority.
    data = records.Records.from_dir(project_dir)
    directions = data.work_items()
    cycles = parse_cycles(project_dir)
    spec = project_dir / "spec"
    outline = spec / spec_layout.OUTLINE_PATH
    if spec.is_symlink() or outline.is_symlink() or (spec.is_dir() and any(p.is_symlink() for p in spec.rglob("*"))):
        raise ValueError("spec/ must not contain symbolic links")

    pin = _git(specs_root, "rev-parse", "--verify", "HEAD") if project_dir.exists() else None
    approval = None
    if pin and not pin.returncode:
        tree = spec_admission._ProjectTree(specs_root, project, pin.stdout.decode().strip(), missing_ok=True)
        try:
            approval = spec_admission.require_approved_outline(tree)
        except spec_admission.OutlineApprovalRequired:
            pass
    if approval and (not outline.is_file() or outline.read_bytes() != approval["outline"]):
        approval = None
    from productforge.slice_plan import pending_outlines

    pending = pending_outlines(directions)
    queued = data.queued()
    latest = cycles[-1] if cycles else None
    under = latest if latest and approval and data.resolve(latest["outline_approval"]) == approval["id"] else None

    def result(mode: str, action: str, *reasons: str) -> dict:
        return {"mode": mode, "next_action": action, "reasons": list(reasons),
                "cycle": latest["cycle"] if latest else None,
                "outline_approval": approval["id"] if approval else None,
                "pending_directions": [item["id"] for item in pending],
                "queued_adjustments": [item["id"] for item in queued]}

    switches = [row for row in data.approvals if row.kind in ("보류", "다시 시작")]
    if switches and switches[-1].kind == "보류":
        park = switches[-1]
        newer_cycle = any(_after(cycle["date"], park.date) for cycle in cycles)
        newer_merge = (pr["state"] == "merged" and pr["merged_at"] is not None and _after(pr["merged_at"], park.date))
        if not (newer_cycle or newer_merge):
            return result("PARKED", "resume_or_switch", f"{park.id}에서 프로젝트를 보류했습니다.")

    if blocking := data.blocking():
        return result("INTERVIEW", "interview", "답을 기다립니다: " + ", ".join(story.id for story in blocking))

    if not pending and not queued and (approval or not outline.exists()):
        if pr["state"] == "open" and not pr["draft"]:
            return result("PENDING", "wait_for_approval", "Spec PR is ready for review and not merged")
        if pr["state"] == "merged":
            from productforge import build_plan

            base = repo_root() if root is None else root
            if build_plan.latest(base, project):
                digest, plan = build_plan.load(base, project)
                progress = build_plan.progress(base, digest, plan)
                mode = (result("APPROVED", "wait_for_build_request", progress["reason"]) if progress["next_action"] == "done"
                        else result("BUILD", progress["next_action"], progress["reason"]))
                return dict(mode, build=progress)
            return result("APPROVED", "wait_for_build_request",
                          "Spec PR is merged; BUILD requires an explicit owner request")

    if not outline.exists():
        if any(item["status"] == "confirmed" and "slice_plan" in item for item in pending):
            return result("OUTLINE_REVIEW", "outline_round", "A confirmed slice can start without an existing outline")
        legacy = [name for name in ("levels", "steering") if (project_dir / name).exists()]
        reasons = ["No spec/개요.md outline yet"]
        if legacy:
            reasons.append(f"Legacy revision 1 layout ({', '.join(name + '/' for name in legacy)}) "
                           "without spec/개요.md")
        return result("INTAKE", "intake_or_outline", *reasons)

    outline_stop = (under is not None and under["decision"] == "stop" and under["stop_reason"] == "outline")
    page_kept = False
    if outline_stop and not under["detail"]["outline_proposals"]:
        # The owner answered without a page revision, so the approved page stays and the Cycle can go on.
        asked = {row.get("question_id") for row in open_directions(cycles).values() if row["outline"]}
        page_kept = bool(asked) and all((story := data.stories.get(data.resolve(ident))) and story.status != "답-기다림"
                                        for ident in asked)
    if approval is None or (outline_stop and not page_kept) or pending:
        if outline_stop:
            reason = f"C-{under['cycle']} stopped on an outline-level finding"
        elif pending:
            reason = "Unapplied outline revisions: " + ", ".join(item["id"] for item in pending)
        else:
            reason = "The current Outline has no confirmed approval"
        confirmed = bool(pending) and pending[-1]["status"] == "confirmed"
        return result("OUTLINE_REVIEW", "outline_round" if confirmed else "outline_review", reason)

    if page_kept:
        adjustments = [item["id"] for item in queued]
        consumed, _ = spec_scope.cycle_budget_history(cycles, outline_approval=approval["id"], adjustments=adjustments,
                                                      slice_id=under["inputs"].get("slice", {}).get("slice_id", ""))
        label = f"C-{under['cycle']}"
        if consumed >= registry.spec_cycle_allowance():
            return result("HALTED", "report_halt",
                          f"{label}의 질문에는 답했지만 남은 사이클이 없습니다. 새 수정 방향을 정하기 전에는 다시 실행하지 않습니다.")
        return result("CYCLE", "cycle", f"{label}의 질문에 답했고 Outline은 그대로입니다. "
                      "다음 통합 검토에서 기존 수정 방향을 다시 판단하고, 아직 필요한 수정은 새 방향으로 내야 반영됩니다.")
    if queued:
        return result("CYCLE", "cycle", "Queued adjustments: " + ", ".join(item["id"] for item in queued))
    if under is None:
        return result("CYCLE", "cycle", f"No cycle has run under {approval['id']}")
    label = f"C-{under['cycle']}"
    if under["decision"] == "converged":
        if gap := final_review_gap(under, spec_digest(project_dir), data.review_stories()):
            return result("CYCLE", "cycle", gap)
        if waiting_edits := data.pending_outline_edits():
            return result("OUTLINE_REVIEW", "outline_review",
                          "승인을 기다리는 개요 문장 수정이 있습니다: " + ", ".join(story.id for story in waiting_edits))
        return result("READY", "mark_ready", f"{label} converged at the current spec/ digest")
    if under["decision"] == "continue":
        return result("CYCLE", "cycle", f"{label} ended with continue")
    if under["stop_reason"] == "question":
        return result("CYCLE", "cycle", f"{label} stopped on questions that are no longer open")
    if under["stop_reason"] == USAGE_LIMITED:
        return result("CYCLE", "cycle", f"{label} stopped on a provider usage limit; check usage before starting again")
    if under["stop_reason"] == INTERRUPTED:
        return result("CYCLE", "cycle", f"{label} stopped because the run of {', '.join(interrupted_features(under))} broke off; "
                      "check the connection and the furnace before starting again")
    reason = under["stop_reason"]
    if reason == "invalid_directions":
        reason += " (integrated review did not produce valid directions; confirm any full-mode retry with the owner)"
    elif reason in ("final_review", "error"):
        return result("HALTED", "report_halt", f"{label}: {under['summary']}")
    return result("HALTED", "report_halt", f"{label} stopped: {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.modes", description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--specs-root", type=Path, default=repo_root() / "Vaults" / "Specs")
    parser.add_argument("--pr-json", type=Path)
    args = parser.parse_args(argv)
    try:
        pr = json.loads(args.pr_json.read_text(encoding="utf-8")) if args.pr_json else None
        result = derive_mode(args.specs_root, args.project, spec_pr=pr)
        # The Director runs this before acting, so live decisions return after a compaction or restart.
        data = records.Records.from_dir(args.specs_root / args.project)
        result["stories"] = [{"id": story.id, "title": story.title, "path": story.path}
                             for story in data.waiting()]
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as error:
        print(f"Mode derivation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
