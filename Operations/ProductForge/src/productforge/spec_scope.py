"""Pure cycle history, Detail scope and verification basis rules."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
import json
import re

from productforge.integration_plan import rejected_inbox, review_packet


def charges_cycle_allowance(*, bootstrap: bool, first_failed_final: bool = False, technical: bool = False) -> bool:
    return not (bootstrap or first_failed_final or technical)


def _final_budget_key(record: dict) -> str:
    return record["inputs"].get("slice", {}).get("slice_id") or record["outline_approval"]


def first_failed_finals(cycles: Iterable[dict]) -> dict[str, int]:
    first = {}
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        if record.get("final", {}).get("verdict") == "fail":
            first.setdefault(_final_budget_key(record), record["cycle"])
    return first


def cycle_budget_history(cycles: Iterable[dict], *, outline_approval: str,
                         adjustments: Sequence[str], slice_id: str = "") -> tuple[int, list[str]]:
    """Return consumed cycles and first attempts at queued adjustments since convergence."""
    cycles = list(cycles)
    first = first_failed_finals(cycles)
    consumed = 0
    attempted = set()
    for rec in sorted(cycles, key=lambda rec: rec["cycle"], reverse=True):
        if rec["outline_approval"] != outline_approval or _final_budget_key(rec) != (slice_id or outline_approval):
            continue
        if rec["decision"] == "converged":
            break
        if not attempted and charges_cycle_allowance(bootstrap=rec["inputs"].get("bootstrap", False),
                                                     first_failed_final=first.get(_final_budget_key(rec)) == rec["cycle"],
                                                     technical=rec.get("stop_reason") == "error"):
            consumed += 1
        attempted.update(rec["inputs"]["adjustments"])
    new = [did for did in adjustments if did not in attempted]
    return (0 if new else consumed), new


def summarize_prior_cycles(all_features: Sequence[str], cycles: Iterable[dict], *, outline_approval: str,
                           current_cycle: int) -> dict:
    """Replay passes in this approval; carry from the last integrated cycle globally."""
    feature_set = set(all_features)
    prior = sorted((rec for rec in cycles if rec["cycle"] < current_cycle), key=lambda rec: rec["cycle"])
    same_outline = [rec for rec in prior if rec["outline_approval"] == outline_approval]

    passes = {}
    for rec in same_outline:
        for fid in rec["detail"]["changed_features"]:
            passes.pop(fid, None)
        merged = set(rec["merged"])
        for fid, state in rec["features"].items():
            if fid not in feature_set:
                continue
            if state["result"] == "pass" and fid in merged:
                passes[fid] = {"cycle": rec["cycle"], "basis": state.get("basis", ""),
                               "final_commit": rec.get("final_commit", ""),
                               "verified_commit": state.get("verified_commit", "")}
            else:
                passes.pop(fid, None)
        for finding in review_packet(rec)["findings"]:
            if finding["level"] == "detail":
                passes.pop(finding["feature"], None)

    integrated_cycles = [rec for rec in prior if rec["integrated"]["verdict"] != "skipped"]
    carry = integrated_cycles[-1] if integrated_cycles else None
    carry_source = f"C-{carry['cycle']}" if carry is not None else ""
    carried_findings = []
    excluded_findings = 0
    if carry is not None:
        def carry_finding(fid: str, finding: dict) -> None:
            nonlocal excluded_findings
            if finding.get("level") == "outline" or (fid and fid not in feature_set):
                excluded_findings += 1
            else:
                # Preserve evidence and other review metadata needed by the next child.
                carried_findings.append({**finding, "feature": fid, "level": "detail"})

        features = carry["features"]
        for fid in [*all_features, *sorted(features.keys() - feature_set)]:
            state = features.get(fid)
            if state is not None and state["result"] != "pass":
                for finding in state["findings"]:
                    carry_finding(fid, finding)
        for finding in [*review_packet(carry)["findings"], *rejected_inbox(carry)]:
            carry_finding(finding["feature"], finding)

    return {
        "prior_pass_records": {fid: passes[fid] for fid in all_features if fid in passes},
        "carried_from": carry_source,
        "carried_findings": carried_findings,
        "excluded_findings": excluded_findings,
        "detail_done_before": any(not rec["detail"].get("skipped", False) for rec in integrated_cycles),
        "carry_source_questions": list(carry["questions"]) if carry is not None else [],
    }


def managed_scopes(plan: Mapping, assigned: Mapping[str, dict]) -> dict:
    """Only the Manager's assignments may edit; any missing current pass still needs a review."""
    valid = set(plan["valid_passed_features"])
    return {
        "detail_scope": [fid for fid in plan["all_features"] if fid in assigned],
        "detail_reasons": {fid: [row["goal"]] for fid, row in assigned.items()},
        "verify_scope": [fid for fid in plan["all_features"] if fid in assigned or fid not in valid],
    }


def pending_answer_ids(cycles: Sequence[dict]) -> list[str]:
    """Carry historical questions until a passing Detail reflects their observed answers."""
    raised: dict[str, None] = {}
    applied = set()
    for rec in cycles:
        raised.update(dict.fromkeys(rec["questions"]))
        for answer in rec["inputs"].get("answered", []):
            fid = answer["feature"]
            if fid in rec["merged"] and rec["features"][fid].get("detail_ran"):
                applied.add(answer["question"])
    return [qid for qid in raised if qid not in applied]


def map_answered_questions(question_ids: Iterable[str], questions: Iterable[dict], decisions: Iterable[dict],
                           bands: Mapping[str, Sequence[int]]) -> tuple[dict[str, list[str]], list[dict]]:
    """Map answered carry-source questions via {feature_id: (low, high)} REQ bands.

    The second result records every accepted answer, with an empty feature when
    it cannot be mapped and an empty ADR when it has only a question answer.
    """
    by_question = {item["id"]: item for item in questions}
    accepted = defaultdict(list)
    for item in decisions:
        if item["status"] == "accepted":
            accepted[item["source_question"]].append(item["id"])

    mapped: dict[str, list[str]] = {}
    answers = []
    for qid in dict.fromkeys(question_ids):
        question = by_question.get(qid)
        adrs = accepted[qid]
        if question is None or (question["status"] != "answered" and not adrs):
            continue
        requirement = question["requirement"]
        match = re.fullmatch(r"REQ-([1-9][0-9]*)", requirement)
        fid = ""
        if match:
            number = int(match[1])
            fid = next((key for key, (low, high) in bands.items() if low <= number <= high), "")
        for adr in adrs or [""]:
            if fid:
                mapped.setdefault(fid, []).append(f"{adr} 반영" if adr else f"{qid} 답변 반영")
            answers.append({"question": qid, "requirement": requirement, "feature": fid, "adr": adr})
    return mapped, answers


def compute_detail_scope(*, all_features: Iterable[str], detail_done_before: bool,
                         carried_findings: Iterable[dict], answered_map: Mapping[str, Sequence[str]],
                         ac_gap_features: Iterable[str], has_adjustments: bool) -> tuple[list[str], dict[str, list[str]]]:
    """Select Detail work in index order, recording primary and secondary reasons."""
    carried = {item.get("feature") for item in carried_findings}
    gaps = set(ac_gap_features)
    reasons = {}
    for fid in all_features:
        if not detail_done_before:
            reasons[fid] = ["첫 상세 작성"]
            continue
        why = []
        if fid in carried:
            why.append("이전 지적 반영")
        why.extend(answered_map.get(fid, ()))
        if has_adjustments:
            why.append("대기 중인 조정 반영")
        if fid in gaps:
            why.append("AC/Verify 보완")
        if why:
            reasons[fid] = why
    return list(reasons), reasons


def basis_digest(*, feature_basis: bytes, decisions: Mapping[str, str], source_commit: str,
                 evidence: Iterable[str]) -> str:
    """Hash the exact feature graph basis, mapped decisions, source and evidence membership."""
    inputs = [sorted(decisions.items()), source_commit, sorted(set(evidence))]
    digest = sha256(b"spec-pass-graph-v1\0")
    digest.update(len(feature_basis).to_bytes(8, "big"))
    digest.update(feature_basis)
    digest.update(json.dumps(inputs, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def replay_historical_passes(all_features: Sequence[str], cycles: Iterable[dict]) -> dict[str, dict[str, dict]]:
    """Replay genuinely passing merged passes across all outline approvals.

    Returns ``valid_candidates`` (invalidated by subsequent failures, unmerged
    detail changes, or integrated detail-level findings) separately from
    ``merged_baselines`` (latest passing merged commit record per feature,
    retained as a historical diff baseline even if a later cycle flagged a
    detail finding or failed to merge).
    """
    feature_set = set(all_features)
    prior = sorted(cycles, key=lambda rec: rec["cycle"])
    valid_candidates: dict[str, dict] = {}
    merged_baselines: dict[str, dict] = {}
    for rec in prior:
        for fid in rec["detail"]["changed_features"]:
            valid_candidates.pop(fid, None)
        merged = set(rec["merged"])
        for fid, state in rec["features"].items():
            if fid not in feature_set:
                continue
            if state["result"] == "pass" and fid in merged:
                entry = {
                    "cycle": rec["cycle"],
                    "outline_approval": rec.get("outline_approval", ""),
                    "basis": state.get("basis", ""),
                    "base_commit": rec.get("base_commit", ""),
                    "final_commit": rec.get("final_commit", ""),
                    "verified_commit": state.get("verified_commit", ""),
                }
                valid_candidates[fid] = entry
                merged_baselines[fid] = entry
            else:
                valid_candidates.pop(fid, None)
        for finding in review_packet(rec)["findings"]:
            if finding["level"] == "detail":
                valid_candidates.pop(finding["feature"], None)
    return {
        "valid_candidates": {fid: valid_candidates[fid] for fid in all_features if fid in valid_candidates},
        "merged_baselines": {fid: merged_baselines[fid] for fid in all_features if fid in merged_baselines},
    }


def compute_scoped_cycle_plan(*, all_features: Sequence[str], verify_map: Mapping[str, str],
                              edit_features: set[str], edit_issues_by_feature: Mapping[str, Sequence[str]],
                              ac_gap_features: Sequence[str], carried_findings: Sequence[dict],
                              changed_features: Iterable[str], answered_map: Mapping[str, Sequence[str]],
                              valid_passed: Iterable[str], reached_features: Iterable[str] | None = None) -> dict:
    """Compute scopes and gaps; a slice alone limits gap accounting to its approved reach."""
    verify_scope = [fid for fid in all_features if fid in verify_map]
    verify_set = set(verify_scope)
    detail_scope = [fid for fid in all_features if fid in edit_features]
    detail_reasons = {fid: [str(issue) for issue in (edit_issues_by_feature[fid] if reached_features is None
                                                   else edit_issues_by_feature.get(fid, ()))] for fid in detail_scope}
    reached = None if reached_features is None else set(reached_features)
    if reached is not None and (edit_features | verify_set) - reached:
        raise ValueError("slice Cycle reach must contain all admitted edits and reviews")
    relevant = set(all_features) if reached is None else reached
    valid_set = set(valid_passed)
    changed_set = set(changed_features)
    carried_feature_set = {str(item.get("feature") or "") for item in carried_findings if item.get("feature")}
    scope_gaps = {
        "ac_gaps": [fid for fid in ac_gap_features if (reached is None or fid in relevant) and fid not in edit_features],
        "carried_findings": [fid for fid in all_features if fid in relevant & carried_feature_set and fid not in verify_set],
        "answered": [fid for fid in all_features if fid in relevant and fid in answered_map and fid not in edit_features],
        "changed_features": [fid for fid in all_features if fid in relevant & changed_set and fid not in verify_set],
        # A preservation-only feature is not a pass obligation; the selected
        # reviews themselves are enforced by the scoped readiness gate.
        "unpassed_features": [fid for fid in all_features if fid not in verify_set and fid not in valid_set]
        if reached is None else [],
    }
    if reached is not None and any(not finding.get("feature") for finding in carried_findings):
        scope_gaps["carried_findings"].append("")  # unclassified findings cannot be ruled out
    return {
        "detail_scope": detail_scope,
        "detail_reasons": detail_reasons,
        "verify_scope": verify_scope,
        "scope_gaps": scope_gaps,
    }


def compute_verify_scope(*, all_features: Sequence[str], detail_scope: Iterable[str],
                         changed_features: Iterable[str], carried_findings: Iterable[dict],
                         valid_passed: Iterable[str]) -> list[str]:
    """Verify changes and every feature without a reusable pass."""
    not_passed = set(all_features) - set(valid_passed)
    carried = {item.get("feature") for item in carried_findings}
    verify = not_passed | set(detail_scope) | set(changed_features) | carried
    return [fid for fid in all_features if fid in verify]
