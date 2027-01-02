"""Pure packets for Cycle preparation, Manager allocation, and ordered feature dispatch."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from graphlib import CycleError, TopologicalSorter
import json
import re
from typing import Literal, NamedTuple, NotRequired, TypedDict

from productforge import records, spec_layout
from productforge.spec_layout import path_feature as _feature_path

NUMBER = r"[1-9][0-9]*"
FEATURE_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
DIRECTION_ID = rf"I-{NUMBER}-{NUMBER}"
ADJUST_DIRECTIVE_ID = rf"(?:D-{NUMBER}|{records.STORY_ID})/D{NUMBER}"
PREVIOUS_STATUSES = ("resolved", "partial", "unresolved", "obsolete")
DIRECTIVE_DONE = ("applied", "not_needed")
DIRECTIVE_STATUSES = (*DIRECTIVE_DONE, "not_applied", "deferred")
PREREQUISITE_FAILED = "prerequisite_failed"
USAGE_LIMITED = "usage_limited"  # also the matching Cycle stop reason
INTERRUPTED = "interrupted"  # a turn whose outcome stayed unknown; also the matching Cycle stop reason
DEFERRAL_CAUSES = ("dependency", "owner_decision", "limit")
WRITER_REFERENCE_FILE_BYTES = 128 * 1024
WRITER_REFERENCE_TOTAL_BYTES = 1024 * 1024


class Citation(TypedDict):
    path: str  # project-relative path, or the id of a supplied external reference
    heading: str


class Authority(Citation):
    kind: Literal["feature", "shared", "external"]


class Change(TypedDict):
    feature: str  # empty for shared edits; only the feature half goes to allocation
    requirement: str
    path: str
    action: str


class ReviewDirection(TypedDict):
    """Reviewer output; Cycle code assigns the id."""

    resolves: list[int]  # one-based finding numbers in the review that created the direction
    rule: str
    authority: Authority
    references: list[Citation]
    changes: list[Change]
    check: str
    needs_owner: bool
    question: str  # empty when needs_owner is false
    decided: NotRequired[str]  # choice, reason and alternative, or empty when settled by authority


class Direction(ReviewDirection):
    """Recorded direction."""

    id: str
    question_id: NotRequired[str]  # written by the Cycle after review, never by the reviewer


class InboxItem(TypedDict):
    id: str
    feature: str
    kind: Literal["question", "outline_proposal"]
    text: str


class Previous(TypedDict):
    id: str
    status: Literal["resolved", "partial", "unresolved", "obsolete"]
    note: str


class DirectionAnswer(TypedDict):
    question_id: str
    question: str
    answer: str
    adr: str
    decision: str


class AssignedDirection(Direction):
    affected_features: NotRequired[list[str]]
    answer: NotRequired[DirectionAnswer]


class OpenDirection(AssignedDirection):
    status: Literal["unresolved", "partial"]
    note: str
    outline: bool


class Assignment(TypedDict):
    feature: str
    goal: str
    directions: list[str]
    adjustments: list[str]
    after: NotRequired[list[str]]
    after_reason: NotRequired[str]
    defines: NotRequired[list[str]]  # shared names whose single definition this feature writes


class Deferral(TypedDict):
    item: str
    reason: str
    cause: NotRequired[str]


class SameCause(TypedDict):
    directions: list[str]  # two or more directions that describe one gap
    feature: str  # writes the one rule that settles them all


class Plan(TypedDict):
    assignments: list[Assignment]
    deferred: list[Deferral]
    summary: str
    same_cause: NotRequired[list[SameCause]]


class RecordedDeferral(Deferral):
    findings: NotRequired[list[dict]]  # required for a deferred feature; forbidden for I and D items


class ReferenceRequest(TypedDict):
    kind: Literal["feature", "spec", "contract"]
    path: NotRequired[str]  # project-relative path for spec; reference id for contract
    feature: NotRequired[str]  # feature selector, or earlier source for an exact spec path


class ResolvedReference(TypedDict):
    commit: str
    path: str
    blob: str


class WaveStep(NamedTuple):
    feature: str
    wave: int  # features of one wave run together, after every earlier wave
    predecessors: list[str]  # blockers only, in run order
    references: list[ReferenceRequest]


class RecordedPlan(TypedDict):
    same_cause: NotRequired[list[SameCause]]
    assignments: list[Assignment]
    deferred: list[RecordedDeferral]
    summary: str
    order: list[str]
    waves: list[list[str]]  # the same order, grouped by what runs together
    predecessors: dict[str, list[str]]
    references: dict[str, list[ReferenceRequest]]


class NameUse(TypedDict):
    at: str  # spec path and line
    text: str


SharedNames = Mapping[str, Mapping[str, NameUse]]  # undefined identifier -> using feature -> first use


class ReworkItems(TypedDict):
    directions: dict[str, OpenDirection]
    directives: dict[str, str]  # full <story-id>/D<k> (or legacy D-<n>/D<k>) id -> restated text
    own_items: dict[str, list[dict]]
    notes: NotRequired[dict[str, list[dict]]]  # low items of features that have no other open item
    directive_features: NotRequired[dict[str, list[str]]]  # features that an item names itself
    story_features: NotRequired[dict[str, list[str]]]  # whom a story concerns; not an assignment


def direction_id(cycle: int, position: int) -> str:
    """Give review promotion and C validation the same id for a one-based direction position."""
    return f"I-{cycle}-{position}"


def affected_features(direction: Direction | AssignedDirection, findings: Sequence[dict] = ()) -> list[str]:
    """Use explicit edits when present, otherwise map a question by the findings it resolves."""
    if "affected_features" in direction:
        return direction["affected_features"]
    if direction["changes"]:
        return sorted({change["feature"] for change in direction["changes"] if change["feature"]})
    return sorted({fid for n in direction["resolves"] if findings and (fid := findings[n - 1].get("feature"))})


def shared_path(path: str) -> bool:
    return spec_layout.is_shared_spec_path(path)


def outline_direction(direction: ReviewDirection) -> bool:
    return any(spec_layout.is_outline_path_or_legacy(change["path"]) for change in direction["changes"])


def split_directions(
    opened: Mapping[str, OpenDirection],
    *,
    answered_questions: Iterable[str] = (),
    layout: spec_layout.SpecLayout | None = None,
    feature_dirs: Mapping[str, str] | None = None,
) -> tuple[dict[str, OpenDirection], dict[str, OpenDirection]]:
    """Project the two edit sets without mutating the review's open directions."""
    shared, features = {}, {}
    answered = set(answered_questions)

    def _matches_feature_change(change: Change) -> bool:
        fid = change["feature"]
        if not fid:
            return False
        if layout is not None or feature_dirs:
            return _feature_path(change["path"], layout=layout, feature_dirs=feature_dirs) == fid
        return spec_layout.is_feature_spec_path(change["path"]) or spec_layout.legacy_feature_id(change["path"]) == fid

    for did, row in opened.items():
        if row["outline"] or (row["needs_owner"] and row.get("question_id") not in answered):
            continue
        if edits := [change for change in row["changes"] if shared_path(change["path"])]:
            shared[did] = {**row, "changes": edits}
        if edits := [change for change in row["changes"] if _matches_feature_change(change)]:
            features[did] = {**row, "changes": edits, "affected_features": sorted({edit["feature"] for edit in edits})}
        elif not row["changes"] and affected_features(row):
            features[did] = row
    return shared, features


def review_packet(cycle: dict) -> dict:
    """Combine review findings and directions for replay, never rewriting the integrated result."""
    integrated = cycle["integrated"]
    if not (final := cycle.get("final")):
        return integrated
    offset = len(integrated["findings"])
    return {**integrated, "verdict": "fail" if final["verdict"] == "fail" else integrated["verdict"],
            "findings": [*integrated["findings"], *final["findings"]],
            "directions": [*integrated.get("directions", []), *(
                {**row, "resolves": [n + offset for n in row["resolves"]]} for row in final["directions"])]}


def final_baseline(cycles: Iterable[dict]) -> tuple[dict | None, dict]:
    """The last final review, passed or not, and what the next one takes over from it.

    Together the final reviews have read every node, so the next one reads what changed since, everything that the
    findings of this one point at (`recheck`: paths, node, story and contract IDs) and the Outline items that no review
    has judged met. `prior_items` keep the Cycle that judged them. A blocking finding that points at nothing leaves no
    baseline, so the next review reads everything.
    """
    record = max((row for row in cycles if row.get("final")), key=lambda row: row["cycle"], default=None)
    if record is None:
        return None, {}
    final = record["final"]
    carried = final.get("carried", {})
    recheck = {path for row in final["directions"] for path in
               (row["authority"]["path"], *(ref["path"] for ref in row["references"]), *(change["path"] for change in row["changes"]))
               if path}
    unmet = {row["id"] for row in final["items"] if row["status"] != "met"}
    directed = {n for row in final["directions"] for n in row["resolves"]}
    for n, finding in enumerate(final["findings"], 1):
        if finding["severity"] != "low":
            named = note_nodes(finding)
            if not (named or n in directed or finding["requirement"] in unmet):
                return None, {}
            recheck |= named
    return record, {
        "prior_items": [{**row, "cycle": carried.get(row["id"], record["cycle"])}
                        for row in final["items"] if row["status"] == "met"],
        "recheck": sorted(recheck),
    }


_NODE_ID = re.compile(rf"(?<![A-Za-z0-9-])(?:AC-(\d+)-\d+|(REQ-\d+|기준-\d+-\d+|X-\d+|feature:{FEATURE_ID}))(?!\d)"
                      r"|((?:개요|용어|외부-규칙)\.md)")


def note_nodes(note: Mapping) -> set[str]:
    """The specification nodes that a finding names."""
    return {match[2] or match[3] or f"REQ-{match[1]}" for match in _NODE_ID.finditer(f"{note['requirement']} {note['text']}")}


def open_notes(cycles: Iterable[dict]) -> list[dict]:
    """Low findings of the final reviews that still stand, each once.

    A later final review that read the whole specification, or a node that a note names, has judged the current text,
    so only what it reported itself remains.
    """
    notes: list[dict] = []
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        if final := record.get("final"):
            read = set(final["changed_nodes"])
            notes = [note for note in notes if final["base_commit"] and not note_nodes(note) & read]
            known = {(note["feature"], note["requirement"], note["text"]) for note in notes}
            notes.extend({**row, "cycle": record["cycle"]} for row in final["findings"]
                         if row["severity"] == "low" and (row["feature"], row["requirement"], row["text"]) not in known)
    return notes


def open_directions(cycles: Iterable[dict]) -> dict[str, OpenDirection]:
    """Replay C records across approvals for prepare, mode/status, and the next integrated review."""
    opened: dict[str, OpenDirection] = {}
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        review = review_packet(record)
        if review["verdict"] == "skipped":
            continue
        for previous in review.get("previous", []):
            did, status = previous["id"], previous["status"]
            if status in ("resolved", "obsolete"):
                opened.pop(did, None)
            elif did in opened:
                opened[did] = {**opened[did], "status": status, "note": previous["note"]}
        for direction in review.get("directions", []):
            outline = outline_direction(direction)
            opened[direction["id"]] = {**direction, "status": "unresolved", "note": "", "outline": outline,
                                       "affected_features": affected_features(direction, review["findings"])}
    return opened


def obsolete_directions(directions: Mapping[str, OpenDirection], paths: Iterable[str]) -> list[Previous]:
    """Compare open directions to prepare's pinned project paths; return closure rows for review and notices."""
    names = set(paths)
    closed: list[Previous] = []
    for did, direction in directions.items():
        authority = direction["authority"]
        cited = {change["path"] for change in direction["changes"]}
        if authority["kind"] != "external" and authority["path"]:
            cited.add(authority["path"])
        if missing := sorted(cited - names):
            closed.append({"id": did, "status": "obsolete", "note": "경로 삭제: " + ", ".join(missing)})
    return closed


def replaced_choices(adjustments: Iterable[dict]) -> set[str]:
    """Only '<I-ID> 대신' replaces a choice; an adjust can mention one that stays."""
    return {match[1] for row in adjustments if row["kind"] == "adjust" for text in row["directives"]
            for match in re.finditer(rf"(?<![\w-])({DIRECTION_ID}) 대신(?!\w)", text)}


def applied_replacements(cycles: Iterable[dict], adjustments: Iterable[dict]) -> set[str]:
    cycles = list(cycles)
    return replaced_choices({**row, "directives": [text for text in row["directives"]
                                                   if text.partition(": ")[0] in done]}
                            for row in adjustments if (done := performed_items(cycles, row)))


def performed_items(cycles: Iterable[dict], row: dict) -> set[str]:
    """Replay completed items, treating a legacy merged adjustment without item evidence conservatively."""
    keys = {text.partition(": ")[0] for text in row["directives"]}
    ids = {row["id"], *row.get("old", ())}
    done = set()
    for cycle in cycles:
        if "adjustments_status" not in cycle and ids.intersection(cycle.get("inputs", {}).get("adjustments", ())):
            return keys
        for ident in ids:
            state = cycle.get("adjustments_status", {}).get(ident, {})
            if "directives" in state:
                done.update(key for key, result in state["directives"].items() if result in DIRECTIVE_DONE)
            elif state.get("status") == "applied" or any(
                result == "applied" and fid in cycle.get("merged", ()) for fid, result in state.get("features", {}).items()
            ):
                return keys
    return done & keys


def carried_out_adjustments(cycles: Iterable[dict], directions: Iterable[dict]) -> list[dict]:
    cycles = list(cycles)
    result = []
    for row in directions:
        if row["kind"] != "adjust":
            continue
        if row["status"] == "applied":
            result.append(row)
        elif carried := performed_items(cycles, row):
            result.append({**row, "directives": [text for text in row["directives"] if text.partition(": ")[0] in carried]})
    return result


def pending_inbox(cycles: Iterable[dict]) -> list[InboxItem]:
    pending = {}
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        pending.update((row["id"], row) for row in record.get("inbox", ()))
        for row in record.get("inbox_rulings", ()):
            pending.pop(row["id"], None)
    return list(pending.values())


def cycle_inbox(cycle: int, pending: Sequence[InboxItem], outputs: Mapping[str, dict]) -> list[InboxItem]:
    rows = list(pending)
    seen = {(row["feature"], row["kind"], row["text"]) for row in rows}
    number = 0
    for fid, result in outputs.items():
        for kind, texts in (("question", (q["text"] for q in result["questions"])),
                            ("outline_proposal", result["outline_proposals"])):
            for text in texts:
                key = (fid, kind, text)
                if key not in seen:
                    seen.add(key)
                    number += 1
                    rows.append({"id": f"C{cycle}-inbox-{number}", "feature": fid, "kind": kind, "text": text})
    return rows


def rejected_inbox(cycle: dict) -> list[dict]:
    reasons = {row["id"]: row["reason"] for row in cycle.get("inbox_rulings", ()) if not row["direction"]}
    return [{"feature": row["feature"], "level": "detail", "severity": "low", "requirement": "none",
             "text": f"{row['text']} — 통합 검토 답변: {reasons[row['id']]}"}
            for row in cycle.get("inbox", ()) if row["id"] in reasons]


def latest_integrated_record(cycles: Iterable[dict]) -> dict | None:
    return max((row for row in cycles if row["integrated"]["verdict"] != "skipped"),
               key=lambda row: row["cycle"], default=None)


def is_bootstrap(cycles: Sequence[dict]) -> bool:
    """Only a failed legacy review in a project not yet using the protocol gets a free round."""
    latest = latest_integrated_record(cycles)
    return bool(latest and latest["integrated"]["verdict"] == "fail"
                and not any("directions" in row["integrated"] or row["inputs"].get("bootstrap")
                            or row.get("stop_reason") == "invalid_directions" for row in cycles))


def _covered_findings(direction: Direction, findings: Sequence[dict]) -> Iterable[int]:
    if any(shared_path(change["path"]) for change in direction["changes"]):
        return direction["resolves"]
    affected = affected_features(direction, findings)
    return (n for n in direction["resolves"] if findings[n - 1]["feature"] in ("", *affected))


def earlier_review_findings(cycles: Sequence[dict], *, obsolete_ids: Iterable[str] = ()) -> list[dict]:
    latest = latest_integrated_record(cycles)
    if latest is None:
        return []
    review = review_packet(latest)
    obsolete = set(obsolete_ids)
    findings = review["findings"]
    covered = set()
    for direction in review.get("directions", []):
        if direction["id"] not in obsolete:
            covered.update(_covered_findings(direction, findings))
    return [item for n, item in enumerate(findings, 1) if n not in covered]


def interrupted_features(cycle: Mapping) -> list[str]:
    return [fid for fid, row in cycle.get("features", {}).items() if row["result"] == INTERRUPTED]


def directive_progress(cycles: Iterable[dict]) -> dict[str, str]:
    """Replay C-record D statuses for prepare/finalize; completed directives stay completed."""
    progress: dict[str, str] = {}
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        for did, row in record.get("adjustments_status", {}).items():
            for key, status in row.get("directives", {}).items():
                item = f"{did}/{key}"
                if progress.get(item) not in DIRECTIVE_DONE:
                    progress[item] = status
    return progress


def open_adjust_directives(directions: Iterable[dict], cycles: Iterable[dict]) -> dict[str, str]:
    """Select unfinished directives from queued work-item stories for prepare and the Manager."""
    progress = directive_progress(cycles)
    result = {}
    for record in directions:
        if record["kind"] == "adjust" and record["status"] == "queued":
            for directive in record["directives"]:
                key, _, text = directive.partition(": ")
                item = f"{record['id']}/{key}"
                if progress.get(item) not in DIRECTIVE_DONE:
                    result[item] = text
    return result


def named_features(directions: Iterable[dict], features: Mapping[int, str], every: Iterable[str]) -> tuple[dict, dict]:
    """Resolve the features that adjustment items and their stories name, by Outline number."""
    items, stories = {}, {}
    for row in directions:
        if concerned := [features[n] for n in row["features"] if n in features]:
            stories[row["id"]] = concerned
        for key, numbers in row["directive_features"].items():
            if unknown := [n for n in numbers if n not in features]:
                raise ValueError(f"{row['id']} 할 일 {key[1:]}: 개요에 없는 기능 번호입니다: {', '.join(map(str, unknown))}")
            items[f"{row['id']}/{key}"] = [features[n] for n in numbers] or list(every)
    return items, stories


def delivered_stories(cycles: Iterable[dict], owner_records: records.Records) -> dict[str, set[str]]:
    """The stories that recorded Cycles carried, each with the features that were given an item of it."""
    result: dict[str, set[str]] = defaultdict(set)
    for cycle in cycles:
        for did, state in cycle.get("adjustments_status", {}).items():
            result[owner_records.resolve(did)].update(state["features"])
    return result


def adjustment_completed(direction: dict, progress: Mapping[str, str]) -> bool:
    """Tell finalize whether every directive in the owner D has a cumulative completed status."""
    return bool(direction["directives"]) and all(
        progress.get(f"{direction['id']}/{entry.partition(': ')[0]}") in DIRECTIVE_DONE
        for entry in direction["directives"]
    )


def _deduplicate(items: Iterable[dict]) -> list[dict]:
    seen: set[str] = set()
    result = []
    for item in items:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def carry_deferred_own_items(cycles: Sequence[dict], findings: Iterable[dict], *,
                             opened: Mapping[str, OpenDirection] | None = None,
                             current: Callable[[dict], bool] = lambda _item: True) -> list[dict]:
    """Carry deferred feature items that are still `current`, but let an open direction exclusively carry its own findings."""
    opened = open_directions(cycles) if opened is None else opened
    covered = []
    deferred: dict[str, list[dict]] = {}
    for record in sorted(cycles, key=lambda row: row["cycle"]):
        review = review_packet(record)
        for direction in review.get("directions", []):
            if direction["id"] not in opened:
                continue
            covered.extend(review["findings"][n - 1] for n in _covered_findings(direction, review["findings"]))
        if plan := record["inputs"].get("plan"):
            for row in plan["assignments"]:
                deferred.pop(row["feature"], None)
            for row in plan["deferred"]:
                if "findings" in row:
                    deferred[row["item"]] = row["findings"]
    return _deduplicate(item for item in [*findings, *(item for items in deferred.values() for item in items)]
                        if item not in covered and current(item))


def feature_own_items(features: Iterable[str], findings: Iterable[dict], *, ac_gaps: Iterable[str] = (),
                      answers: Iterable[dict] = ()) -> dict[str, list[dict]]:
    """Turn prepare's carried findings, AC gaps and unapplied mapped answers into per-feature Manager items."""
    groups: dict[str, list[dict]] = {feature: [] for feature in features}
    for item in findings:
        if item.get("feature") in groups and item.get("level") != "outline":
            groups[item["feature"]].append(item)
    for fid in ac_gaps:
        if fid in groups:
            groups[fid].append({"feature": fid, "severity": "medium", "level": "detail", "requirement": "none",
                                "text": "수용 기준 또는 검증 방법이 비어 있습니다."})
    for answer in answers:
        fid = answer["feature"]
        if fid in groups:
            groups[fid].append({**answer, "severity": "medium", "level": "detail",
                                "text": f"{answer['question']} 답변을 반영합니다."})
    return {fid: _deduplicate(items) for fid, items in groups.items() if items}


def open_rework_items(cycles: Iterable[dict], owner_directions: Iterable[dict], features: Iterable[str],
                      findings: Iterable[dict], *, ac_gaps: Iterable[str] = (), answers: Iterable[dict] = (),
                      opened: dict[str, OpenDirection] | None = None,
                      current: Callable[[dict], bool] = lambda _item: True) -> ReworkItems:
    """Assemble the allocation inputs for prepare/compose from records and prepared candidate items."""
    records = list(cycles)
    opened = open_directions(records) if opened is None else opened
    linked = {direction["question_id"] for rec in records for direction in review_packet(rec).get("directions", [])
              if "question_id" in direction}
    own = feature_own_items(features, carry_deferred_own_items(records, findings, opened=opened, current=current),
                            ac_gaps=ac_gaps, answers=(a for a in answers if a["question"] not in linked))
    return {"directions": opened, "directives": open_adjust_directives(owner_directions, records), "own_items": own}


def set_aside_notes(rework: ReworkItems, standing: Iterable[dict] = ()) -> ReworkItems:
    """Keep low findings from opening work by themselves; an assigned feature still receives them.

    `standing` are the open notes of earlier final reviews, which the last Cycle's own findings need not repeat.
    """
    own = {fid: list(items) for fid, items in rework["own_items"].items()}
    for note in standing:
        if (fid := note["feature"]) and (note["requirement"], note["text"]) not in {
                (item.get("requirement"), item["text"]) for item in own.get(fid, ())}:
            own.setdefault(fid, []).append({key: value for key, value in note.items() if key != "cycle"})
    rework = {**rework, "own_items": own}
    due = {fid for row in rework["directions"].values() for fid in affected_features(row)}
    notes = {fid: items for fid, items in rework["own_items"].items()
             if fid not in due and all(item.get("severity") == "low" for item in items)}
    return {**rework, "own_items": {fid: items for fid, items in rework["own_items"].items() if fid not in notes}, "notes": notes}


def same_cause_errors(plan: Mapping) -> list[str]:
    """Check the groups against the assignments of the same plan, live or recorded."""
    taken = {row["feature"]: set(row["directions"]) for row in plan["assignments"]}
    assigned = set().union(*taken.values()) if taken else set()
    errors: list[str] = []
    grouped: set[str] = set()
    waits: dict[str, set[str]] = defaultdict(set)
    for group in plan.get("same_cause", []):
        ids, writer = set(group["directions"]), group["feature"]
        name = ", ".join(group["directions"])
        if outside := sorted(ids - assigned):
            errors.append(f"same_cause {name}: group only directions assigned in this round, not {', '.join(outside)}")
        elif not ids & taken.get(writer, set()):
            errors.append(f"same_cause {name}: {writer} must be a feature assigned one of these directions")
        if ids & grouped:
            errors.append(f"same_cause {name}: a direction may be in only one group")
        grouped |= ids
        for fid, dids in taken.items():
            if fid != writer and dids & ids:
                waits[fid].add(writer)
    if _cyclic(waits):
        errors.append("same_cause: features must not wait for each other's rule; name one writer for these groups")
    return errors


def validate_plan(plan: object, rework: ReworkItems, features: Sequence[str], *,
                  answered_questions: Iterable[str] = (), shared_names: SharedNames = {}) -> list[str]:
    """Return deterministic refusal messages to the Manager's one corrective turn; empty means valid."""
    from productforge.schemas import validate_plan_shape

    try:
        validate_plan_shape(plan)
    except ValueError as error:
        return [str(error)]

    errors: list[str] = []
    directions, directives, own = rework["directions"], rework["directives"], rework["own_items"]
    known, answered = set(features), set(answered_questions)
    assigned: set[str] = set()
    taken: dict[str, set[str]] = defaultdict(set)
    deferred: set[str] = set()
    for row in plan["assignments"]:
        fid = row["feature"]
        if fid not in known:
            errors.append(f"{fid}: unknown assigned feature")
        if fid in assigned:
            errors.append(f"{fid}: duplicate assignment")
        assigned.add(fid)
        if not (row["directions"] or row["adjustments"] or own.get(fid) or row.get("defines")):
            errors.append(f"{fid}: assignment has no open rework items")
        for item in [*row["directions"], *row["adjustments"]]:
            taken[item].add(fid)
            if item not in directions and item not in directives:
                errors.append(f"{fid}: unknown or closed item {item}")
    definer: dict[str, str] = {}
    later = {row["feature"]: set(row.get("after", [])) - {row["feature"]} for row in plan["assignments"]}
    for row in plan["assignments"]:
        fid = row["feature"]
        for predecessor in row.get("after", []):
            if predecessor == fid or predecessor not in assigned:
                errors.append(f"{fid}: after must name another assigned feature, not {predecessor}")
        if bool(row.get("after")) != bool(row.get("after_reason")):
            errors.append(f"{fid}: give after_reason exactly when after names a feature")
        for name in row.get("defines", []):
            if name not in shared_names:
                errors.append(f"{fid}: {name!r} is not a listed shared name")
            elif name in definer:
                errors.append(f"{name!r}: only one feature may define it, not {definer[name]} and {fid}")
            definer.setdefault(name, fid)
    if _cyclic(later):
        errors.append("after must not form a cycle")
    for row in plan["deferred"]:
        item = row["item"]
        if item in deferred:
            errors.append(f"{item}: duplicate deferral")
        if "cause" not in row:
            errors.append(f"{item}: give the deferral cause, one of {', '.join(DEFERRAL_CAUSES)}")
        if item not in directions and item not in directives and not own.get(item):
            errors.append(f"{item}: no open item to defer")
        if item in taken or item in assigned:
            errors.append(f"{item}: cannot be assigned and deferred")
        deferred.add(item)
    errors.extend(same_cause_errors(plan))
    for did, direction in sorted(directions.items()):
        if did in deferred:
            continue
        if did not in taken:
            errors.append(f"{did}: must assign the whole direction or defer it")
            continue
        expected = set(affected_features(direction))
        if direction["outline"]:
            errors.append(f"{did}: outline direction cannot be assigned")
        elif not expected:
            errors.append(f"{did}: direction without affected features cannot be assigned")
        if direction["needs_owner"] and direction.get("question_id") not in answered:
            errors.append(f"{did}: owner question must be answered before assignment")
        if taken[did] != expected:
            errors.append(f"{did}: assign to exactly these affected features: {', '.join(sorted(expected)) or '(none)'}")
    for item in sorted(directives.keys() - taken.keys() - deferred):
        errors.append(f"{item}: must assign the directive or defer it")
    for item, named in rework.get("directive_features", {}).items():
        if item in taken and taken[item] != set(named):
            errors.append(f"{item}: assign to exactly the features it names, or defer it: {', '.join(named)}")
    for fid in sorted(own.keys() - assigned - deferred):
        errors.append(f"{fid}: must assign the feature or defer its own items")
    return errors


def _cyclic(links: Mapping[str, Iterable[str]]) -> bool:
    try:
        TopologicalSorter(links).prepare()
    except CycleError:
        return True
    return False


def derive_waves(
    plan: Plan,
    directions: Mapping[str, Direction],
    features: Sequence[str],
    shared_names: SharedNames = {},
    *,
    layout: spec_layout.SpecLayout | None = None,
    feature_dirs: Mapping[str, str] | None = None,
) -> list[WaveStep]:
    """Group a checked plan into waves that run one after another, with blockers and reference selectors.

    A feature waits only for text that changes in this Cycle: a direction's authority file that an assigned
    direction edits in another feature, or a feature the Manager named in `after`. A name that no 기준 defines
    yet waits for its definer, or keeps its users apart when there is none. Directions with the same cause wait for
    the feature that writes their one rule. Other citations do not wait;
    the integrated review reads the merged result.
    """
    rows = {row["feature"]: row for row in plan["assignments"]}
    index = {fid: i for i, fid in enumerate(features)}
    blocking: dict[str, set[str]] = {fid: set() for fid in rows}
    after = {fid: set(row.get("after", [])) & rows.keys() - {fid} for fid, row in rows.items()}
    apart: dict[str, set[str]] = {fid: set() for fid in rows}
    references: dict[str, set[tuple[str, str]]] = defaultdict(set)
    votes: Counter[str] = Counter()

    def owner_of(path: str) -> str | None:
        return _feature_path(path, layout=layout, feature_dirs=feature_dirs)

    taken = {did for row in rows.values() for did in row["directions"]}
    changing = {change["path"] for did in taken for change in directions[did]["changes"]}
    votes.update(owner for did in taken if (owner := owner_of(directions[did]["authority"]["path"])) in rows)
    for fid, row in rows.items():
        for did in row["directions"]:
            direction = directions[did]
            authority = direction["authority"]
            citations = [("contract" if authority["kind"] == "external" else "spec", authority["path"])]
            citations.extend(("contract" if re.fullmatch(FEATURE_ID, ref["path"]) else "spec", ref["path"])
                             for ref in direction["references"])
            references[fid].update((kind, path) for kind, path in citations if path)
            owner = owner_of(authority["path"])
            if owner in rows and owner != fid and authority["path"] in changing:
                blocking[fid].add(owner)
    definer = {name: fid for fid, row in rows.items() for name in row.get("defines", [])}
    for name, uses in shared_names.items():
        users = rows.keys() & uses.keys()
        if first := definer.get(name):
            votes[first] += bool(users - {first})
            for fid in users - {first}:
                after[fid].add(first)
        else:
            for fid in users:
                apart[fid] |= users - {fid}

    writers: dict[str, set[str]] = defaultdict(set)  # never broken: a consumer without the verified rule does not run
    for group in plan.get("same_cause", []):
        for fid, row in rows.items():
            if fid != group["feature"] and set(row["directions"]) & set(group["directions"]):
                writers[fid].add(group["feature"])
                blocking[fid].add(group["feature"])
                # The files of the one rule come first, whatever else of that feature still fits.
                references[fid].update(("spec", change["path"]) for did in group["directions"]
                                       for change in directions[did]["changes"] if change["feature"] == group["feature"])

    def waited_for(fid: str, done: Iterable[str]) -> set[str]:
        seen: set[str] = set()
        todo = [fid]
        while todo:
            new = (after[node := todo.pop()] | blocking[node]) - set(done) - seen
            seen |= new
            todo.extend(new)
        return seen

    waves: dict[str, int] = {}
    while len(waves) < len(rows):
        left = sorted(rows.keys() - waves.keys(), key=lambda fid: (-votes[fid], index[fid]))
        if not (free := [fid for fid in left if not (after[fid] | blocking[fid]) - waves.keys()]):
            # Some features wait for each other. Only one of them may go early, never a feature that waits for them.
            reach = {fid: waited_for(fid, waves.keys()) for fid in left}
            circle = [fid for fid in left if all(fid in reach[peer] for peer in reach[fid])]
            free = [min(circle, key=lambda fid: (len(writers[fid] - waves.keys()), len(after[fid] - waves.keys()),
                                                 len(blocking[fid] - waves.keys())))]
        fid = free[0]
        waves[fid] = 1 + max((waves[peer] for peer in (after[fid] | blocking[fid] | apart[fid]) & waves.keys()), default=0)
    order = sorted(rows, key=lambda fid: (waves[fid], -votes[fid], index[fid]))

    result: list[WaveStep] = []
    for fid in order:
        earlier = [peer for peer in order if waves[peer] < waves[fid]]
        refs: list[ReferenceRequest] = [{"kind": "feature", "feature": peer} for peer in earlier
                                        if peer in after[fid] | blocking[fid] | apart[fid]]
        for kind, path in sorted(references[fid]):
            owner = owner_of(path)
            refs.append({"kind": kind, "path": path, **({"feature": owner} if owner in earlier else {})})
        result.append(WaveStep(fid, waves[fid], [peer for peer in earlier if peer in blocking[fid]], refs))
    return result


def feature_label(feature_dirs: Mapping[str, str], fid: str) -> str:
    """The number and Korean name the owner knows, from the feature's folder name."""
    return feature_dirs[fid].rsplit("/", 1)[-1].replace("-", " ") if fid in feature_dirs else fid


def wave_groups(steps: Iterable[WaveStep]) -> list[list[str]]:
    groups: dict[int, list[str]] = defaultdict(list)
    for step in steps:
        groups[step.wave].append(step.feature)
    return [groups[wave] for wave in sorted(groups)]


def wave_graph(groups: Sequence[Sequence[str]], source: str, sink: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return the extra (node, kind) rows and the links that run groups of nodes one after another.

    Only a start or task node may fork, so a closed wave opens the next one through a task without a handler.
    """
    extra, links = [], []
    for number, group in enumerate(groups, 1):
        links.extend((source, node) for node in group)
        if number == len(groups):
            links.extend((node, sink) for node in group)
        elif len(group) == 1:
            [source] = group
        else:
            done = f"wave{number}.done"
            extra.append((done, "join"))
            links.extend((node, done) for node in group)
            source = done
            if len(groups[number]) > 1:
                source = f"wave{number + 1}.open"
                extra.append((source, "task"))
                links.append((done, source))
    return extra, links


def record_plan(plan: Plan, waves: Iterable[WaveStep], own_items: Mapping[str, list[dict]]) -> RecordedPlan:
    """Build the C-record/State plan from checked Manager output and compose-time selectors."""
    steps = list(waves)
    return {**plan, "order": [row.feature for row in steps], "waves": wave_groups(steps),
            "predecessors": {row.feature: row.predecessors for row in steps},
            "references": {row.feature: row.references for row in steps},
            "deferred": [{**row, **({"findings": own_items[row["item"]]} if row["item"] in own_items else {})}
                         for row in plan["deferred"]]}
