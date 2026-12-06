"""Pure cycle history, Detail scope and verification basis rules."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
import json
import re


def summarize_prior_cycles(all_features: Sequence[str], cycles: Iterable[dict], *, outline_approval: str,
                           current_cycle: int, current_adjustments: Sequence[str] = ()) -> dict:
    """Replay passes and progress in this approval; carry from the last integrated cycle globally."""
    feature_set = set(all_features)
    prior = sorted((rec for rec in cycles if rec["cycle"] < current_cycle), key=lambda rec: rec["cycle"])
    same_outline = [rec for rec in prior if rec["outline_approval"] == outline_approval]

    prev_cycle = None
    cycles_in_budget = 1
    budget_open = not current_adjustments
    for rec in reversed(same_outline):
        if rec["decision"] == "converged":
            break
        if budget_open:
            cycles_in_budget += 1
            budget_open = not rec["inputs"]["adjustments"]
        if prev_cycle is None and rec["integrated"]["verdict"] != "skipped":
            prev_cycle = rec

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
        for finding in rec["integrated"]["findings"]:
            if finding["level"] == "detail":
                passes.pop(finding["feature"], None)

    prev_open_findings = 0
    if prev_cycle is not None:
        prev_open_findings = len(prev_cycle["integrated"]["findings"]) + sum(
            len(state["findings"]) for fid, state in prev_cycle["features"].items()
            if fid in feature_set and state["result"] != "pass"
        )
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
        for finding in carry["integrated"]["findings"]:
            carry_finding(finding["feature"], finding)

    return {
        "prior_passed_features": [fid for fid in all_features if fid in passes],
        "prior_pass_records": {fid: passes[fid] for fid in all_features if fid in passes},
        "has_prev_cycle": prev_cycle is not None,
        "carry_source": carry_source,
        "carried_from": carry_source,
        "carried_findings": carried_findings,
        "excluded_findings": excluded_findings,
        "detail_done_before": any(not rec["detail"].get("skipped", False) for rec in integrated_cycles),
        "prev_open_findings": prev_open_findings,
        "cycles_in_budget": cycles_in_budget,
        "carry_source_questions": list(carry["questions"]) if carry is not None else [],
    }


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


def compute_detail_scope(*, all_features: Iterable[str], requested: Iterable[str], detail_done_before: bool,
                         carried_findings: Iterable[dict], answered_map: Mapping[str, Sequence[str]],
                         ac_gap_features: Iterable[str], has_adjustments: bool) -> tuple[list[str], dict[str, list[str]]]:
    """Select Detail work in index order, recording primary and secondary reasons."""
    requested_set = set(requested)
    carried = {item.get("feature") for item in carried_findings}
    gaps = set(ac_gap_features)
    reasons = {}
    for fid in all_features:
        if requested_set and fid not in requested_set:
            continue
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


def basis_digest(*, feature_text: str, contracts_text: str, ontology_text: str,
                 decisions: dict[str, str], source_commit: str, evidence: list[str]) -> str:
    """Hash exact text, sorted ADR pins and the ordered allowed evidence list."""
    basis = [feature_text, contracts_text, ontology_text, sorted(decisions.items()), source_commit, evidence]
    framed = json.dumps(basis, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "sha256:" + sha256(framed).hexdigest()


def pass_is_valid(record: dict, *, current_basis: str,
                  prior_shared: tuple[str, str] | None = None,
                  current_shared: tuple[str, str] | None = None) -> bool:
    """Test a recorded pass; legacy records need comparable (contracts, ontology) text.

    Supply prior text from the pass's final commit (or its recovered legacy
    spec snapshot). Missing snapshots are not proof of an unchanged contract.
    Feature edits are checked separately by history replay and verify scope.
    """
    if record.get("basis"):
        return record["basis"] == current_basis
    return prior_shared is not None and prior_shared == current_shared


def compute_verify_scope(*, all_features: Sequence[str], requested: Iterable[str], detail_scope: Iterable[str],
                         changed_features: Iterable[str], carried_findings: Iterable[dict],
                         valid_passed: Iterable[str]) -> list[str]:
    """Verify all required changes; a request narrows only the not-yet-passed set."""
    not_passed = set(all_features) - set(valid_passed)
    requested_set = set(requested)
    if requested_set:
        not_passed &= requested_set
    carried = {item.get("feature") for item in carried_findings}
    verify = not_passed | set(detail_scope) | set(changed_features) | carried
    return [fid for fid in all_features if fid in verify]
