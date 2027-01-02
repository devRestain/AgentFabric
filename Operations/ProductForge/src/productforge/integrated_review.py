"""Integrated review activity implementation at a pinned Specs digest."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote

from operationkit.canonical import canonical
from productforge import gate, records, spec_admission, schemas, source_pin, spec_graph, spec_graph_inputs, spec_layout, spec_references, specs
from productforge import terms as project_terms
from productforge.config import final_run_id, operation_root, repo_root, validate_project_id
from productforge.config import results_dir as state_results_dir
from productforge.config import run_dir as state_run_dir
from productforge.git_ops import head_commit, is_ancestor, resolve_commit
from productforge.hc_client import HcClient, PaneFinishedWithoutResult, PaneOutputError, ProviderLimitError, run_interactive_node
from productforge.integration_plan import FEATURE_ID, affected_features, obsolete_directions, shared_path
from productforge.schemas import schema_json, validate_node_result
from productforge.spec_feature_graph import IntegratedReviewActivityInput, IntegratedReviewOutput
from productforge.spec_references import _publish_reference, stage_contract_references
from productforge.work_records import publish_json

_DIRECTION_REVIEW_CORE = ("summary", "verdict", "digest", "findings")
PARALLEL_PACKETS = 4
_ATX_HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(\S.*?)\s*$")


def _pinned_stories(worktree: Path, params: IntegratedReviewActivityInput) -> records.Records:
    data = records.Records.from_tree(spec_admission._ProjectTree(worktree, params.project, params.commit))
    if not params.pins:
        return data
    if data.review_stories() != params.pins.get("stories"):
        raise ValueError("The decision stories no longer match the review pin")
    for sid, expected in params.pins.get("tasks", {}).items():
        if sid not in data.stories or data.stories[sid].digest != expected:
            raise ValueError(f"{sid}: task text no longer matches the review pin")
    return data


async def _direction_review_files(worktree: Path, project: str, params: IntegratedReviewActivityInput) -> dict[str, bytes]:
    snapshot = gate._files(worktree / project / "spec")
    if gate._digest(snapshot) != params.digest:
        raise ValueError("Integration spec digest no longer matches the review digest")
    data = await asyncio.to_thread(_pinned_stories, worktree, params)
    chosen = set(params.pins.get("stories", {})) | set(params.pins.get("tasks", {}))
    chosen |= data.cited(text for _, text in snapshot)
    return {**{f"spec/{name}": text for name, text in snapshot},
            **{data.stories[sid].path: data.stories[sid].authored.encode() for sid in chosen}}


async def _review_answers(worktree: Path, params: IntegratedReviewActivityInput, files: dict[str, bytes]) -> dict:
    data = await asyncio.to_thread(_pinned_stories, worktree, params)
    answers = {}
    for row in params.directions.values():
        ident = row.get("question_id", "")
        if (story := data.stories.get(data.resolve(ident))) and story.words and story.status != "답-기다림":
            files[story.path] = story.authored.encode()
            answers[ident] = {"path": story.path}
    return answers


def _review_layout(files: Mapping[str, bytes]) -> spec_layout.SpecLayout | None:
    spec = {path.removeprefix("spec/"): raw for path, raw in files.items() if path.startswith("spec/")}
    if spec_layout.OUTLINE_PATH not in spec:
        return None
    return spec_layout.parse(spec)


def _review_features(files: Mapping[str, bytes]) -> set[str]:
    layout = _review_layout(files)
    return {feat.id for feat in layout.features} if layout is not None else set()


def _headings(data: bytes) -> set[str]:
    result = set()
    for _, line in specs._markdown(data.decode("utf-8").splitlines())[0]:
        if match := _ATX_HEADING.fullmatch(line):
            result.add(re.sub(r"[ \t]+#+$", "", match[1]))
    return result


# The Outline wins over a feature, so its owner question first offers to keep it. No other numbered choice may come earlier.
_KEEP_OUTLINE = re.compile(r"\A(?:(?!\b\d+\. ).)*?\b1\. Outline을 그대로 둡니다: \S", re.DOTALL)


def _validate_review_directions(
    result: dict, files: Mapping[str, bytes], features: set[str], external: set[str], earlier: set[str],
    *, inbox=(), final: bool = False, enforce_rulings: bool = False, layout: spec_layout.SpecLayout | None = None,
) -> None:
    """Check a schema-valid packet against the exact reviewed inputs, not the mutable checkout."""
    errors: list[str] = []
    headings: dict[str, set[str]] = {}
    resolved_layout = _review_layout(files) if layout is None else layout

    def _owner_of(path: str) -> str | None:
        if not path.startswith("spec/"):
            return None
        if resolved_layout is not None:
            return resolved_layout.feature_of_path(path)
        parts = path.removeprefix("spec/").split("/")
        return parts[1] if len(parts) >= 3 and parts[0] == spec_layout.FEATURES_DIR else None

    def cite(row: dict, where: str) -> None:
        path, heading = row["path"], row["heading"]
        if row.get("kind") == "external" or ("kind" not in row and re.fullmatch(FEATURE_ID, path)):
            if path not in external:
                errors.append(f"{where}.path: unsupplied external contract ID {path!r}")
        elif path not in files:
            errors.append(f"{where}.path: no pinned project file {path!r}")
        else:
            name = _owner_of(path)
            if name and name not in features:
                errors.append(f"{where}.path: {path!r} belongs to unmapped feature {name!r}")
            if heading:
                if path not in headings:
                    headings[path] = _headings(files[path]) if path.endswith(".md") else set()
                if heading not in headings[path]:
                    errors.append(f"{where}.heading: no heading {heading!r} in {path!r}")

    covered: set[int] = set()
    for n, row in enumerate(result["directions"], 1):
        where = f"directions[{n}]"
        covered.update(row["resolves"])
        if enforce_rulings:
            page_change = any(change["path"] == f"spec/{spec_layout.OUTLINE_PATH}" for change in row["changes"])
            if row["needs_owner"] != page_change:
                errors.append(f"{where}: ask the owner only for a change to spec/개요.md; name that path")
            if row["needs_owner"] and not _KEEP_OUTLINE.search(row["question"]):
                errors.append(f"{where}.question: number the choices and start them with "
                              "'1. Outline을 그대로 둡니다: <이 기능을 Outline에 맞추는 방법>'")
            if "decided" not in row or (row["needs_owner"] and row["decided"]):
                errors.append(f"{where}: supply decided, empty for an owner question or settled authority")
        if row["authority"]["path"]:  # the frozen schema allows an empty authority only for an owner question
            cite(row["authority"], f"{where}.authority")
        for i, ref in enumerate(row["references"], 1):
            cite(ref, f"{where}.references[{i}]")
        for i, change in enumerate(row["changes"], 1):
            target = f"{where}.changes[{i}]"
            path, feature = change["path"], change["feature"]
            if feature and feature not in features:
                errors.append(f"{target}.feature: unknown feature {feature!r}")
            if not path.startswith("spec/") or path not in files:
                errors.append(f"{target}.path: no reviewed spec file {path!r}")
            elif (owner := _owner_of(path) or "") != feature:
                errors.append(f"{target}.feature: expected {owner!r} for {path!r}, got {feature!r}")
            elif not owner and path != f"spec/{spec_layout.OUTLINE_PATH}" and not shared_path(path):
                errors.append(f"{target}.path: not a permitted shared spec path: {path!r}")

    for n, finding in enumerate(result["findings"], 1):
        if (not final or result["directions"]) and finding["severity"] in ("high", "medium") and n not in covered:
            errors.append(f"findings[{n}]: {finding['severity']} finding needs a direction or owner question citing {n}")
    rulings = result.get("inbox_rulings", [])
    ids = {row["id"] for row in rulings}
    if len(ids) != len(rulings) or ids != {row["id"] for row in inbox}:
        errors.append("inbox_rulings: rule exactly once on each supplied inbox ID")
    for row in rulings:
        if row["direction"] > len(result["directions"]) or bool(row["direction"]) == bool(row["reason"].strip()):
            errors.append(f"inbox_rulings: {row['id']} needs a valid direction position or a rejection reason")
        elif row["direction"] and row["reason"]:
            errors.append(f"inbox_rulings: {row['id']} needs an empty covered reason")
    reported = {row["id"] for row in result.get("previous", [])}
    if missing := sorted(earlier - reported):
        errors.append(f"previous: missing open directions: {', '.join(missing)}")
    if extra := sorted(reported - earlier):
        errors.append(f"previous: unexpected direction IDs: {', '.join(extra)}")
    if errors:
        raise ValueError("\n".join(errors))


def _selected_requirements_for_scope(
    project_dir: Path, scope: Mapping[str, Any]
) -> dict[str, dict[str, Any]]:
    """Extract selected requirement IDs and verify reasons for scoped integrated review."""
    layout = spec_layout.from_project_dir(project_dir)
    edited_by_fid: dict[str, list[str]] = {}
    # An overview or 기준 edit cannot be narrowed to one REQ, so all of the feature's REQs stay selected.
    unplaced: set[str] = set()
    for edit in scope["edits"]:
        rel = str(edit["path"]).removeprefix("spec/")
        fid = layout.feature_of_path(f"spec/{rel}")
        if fid is None:
            continue
        parsed = spec_layout.classify(rel)
        if parsed is not None and parsed.kind == "req" and parsed.req_id:
            bucket = edited_by_fid.setdefault(fid, [])
            if parsed.req_id not in bucket:
                bucket.append(parsed.req_id)
        else:
            unplaced.add(fid)

    selected: dict[str, dict[str, Any]] = {}
    for fid, reason in scope["verify"].items():
        all_reqs = [
            parsed.req_id
            for rpath in (layout.req_files(fid) if fid in layout.by_id else ())
            if (parsed := spec_layout.classify(rpath)) is not None and parsed.req_id
        ]
        edited_reqs = edited_by_fid.get(fid, [])
        selected[fid] = {
            "reason": reason,
            "selected_requirements": all_reqs if fid in unplaced else edited_reqs or all_reqs,
            "all_requirements": all_reqs,
        }
    return selected


def _recheck_nodes(base: spec_graph.Graph, head: spec_graph.Graph, recheck, base_stories, stories, staged=()) -> set[str] | None:
    """Current nodes to read although their text is the same: what the last failure points at and the users of an edited story.

    `staged` are the stories and contracts that every packet gets. Return None when the failure points at something that
    the reviewer would not have, so the whole specification has to be read.
    """
    def users(sid: str) -> set[str]:
        return {id for id, node in head.nodes.items() if re.search(rf"{sid}(?!\d)", unquote(node.text))}

    old, new = records.Records(base_stories).stories, records.Records(stories).stories
    result = {id for sid, story in new.items() if sid in old and (old[sid].digest, old[sid].status == "바뀜")
              != (story.digest, story.status == "바뀜") for id in users(sid)}
    for target in recheck:
        found = {id for id, node in head.nodes.items() if target in (id, node.path, f"spec/{node.path}")
                 or head.pointers.get(id, "").partition("/")[0] == target}
        if target.startswith(f"{records.DIRECTORY}/") and (match := re.search(records.STORY_ID, target)):
            found |= users(match[0])
        if target.startswith(f"{records.DIRECTORY}/") and target not in staged or not (
                found or target in staged or any(target in (id, node.path, f"spec/{node.path}") for id, node in base.nodes.items())):
            return None
        result |= found
    return result


def _evidence_stands(row: dict, head: spec_graph.Graph, changed: Mapping[str, str], contracts=(), targets=()) -> bool:
    """Whether every citation of an earlier `met` still names text that nobody has changed since.

    `contracts` are the staged excerpts with the same text as before; of those only `targets` may be cited by line.
    """
    for cite in row["evidence"]:
        path, heading, _ = cite.partition("#")
        ids = {cite} & head.nodes.keys() or {id for id, node in head.nodes.items() if path in (node.path, f"spec/{node.path}")}
        if ids & changed.keys() or not (ids or (path in contracts if heading else
                                                cite.rpartition(":")[0] in set(contracts) & set(targets))):
            return False
    return True


async def _assert_review_snapshot(worktree: Path, project: str, params: IntegratedReviewActivityInput) -> None:
    """Check the review file view and recorded intent pins before launch and adoption."""
    from productforge.spec_v2_activities import _fail_fast, _require_clean

    try:
        if await head_commit(worktree) != params.commit:
            raise ValueError("Integration HEAD no longer matches the review commit")
        actual_digest = gate.spec_digest(worktree / project)
        if actual_digest != params.digest:
            raise ValueError("Integration spec digest no longer matches the review digest")
        await _require_clean(worktree, f"{project}/spec", f"{project}/{records.DIRECTORY}")
        await asyncio.to_thread(_pinned_stories, worktree, params)
    except ValueError as exc:
        _fail_fast(exc)


def _page_item_text(files: Mapping[str, bytes], item: spec_graph.PageItem) -> str:
    raw = files.get(spec_layout.OUTLINE_PATH)
    if not raw:
        return ""
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if not (1 <= item.line <= len(lines)):
        return ""
    if item.table == spec_graph.DECISION:
        end = item.line
        while end < len(lines) and not re.match(r"^#{1,3}\s", lines[end]):
            end += 1
        return "\n".join(lines[item.line - 1:end])
    return lines[item.line - 1]


def _page_targets(base, head, changed, files):
    targets = {}
    base_items = (
        {item.key: _page_item_text(base._files, item) for item in spec_graph.page_items(base._files)}
        if base is not None else {}
    )
    for item in spec_graph.page_items(files):
        node_id = f"page:{item.key}"
        relevant: set[str] = set()
        if base is None or base_items.get(item.key) != _page_item_text(files, item):
            relevant.add(spec_layout.OUTLINE_PATH)
        for graph in (head, base) if base else (head,):
            linked: set[str] = set()
            if item.feature:
                fnode_id = f"feature:{item.feature}"
                if fnode_id in graph.nodes:
                    linked.add(fnode_id)
                linked.update(id for id, node in graph.nodes.items()
                              if node.feature == item.feature and node.kind in ("req", "rule"))
            else:
                # Chapter-scoped items (decisions, situations) track REQs citing that chapter.
                chapter_num = next(
                    (cnum for cnum, ch in graph.chapters.items() if ch.line <= item.line <= ch.end_line),
                    None,
                )
                if chapter_num is not None:
                    linked.update(
                        rid for rid, chs in graph.req_chapters.items()
                        if chapter_num in chs and rid in graph.nodes
                    )
            relevant.update(linked)
            visited = set()
            pending = list(linked)
            while pending:
                id = pending.pop()
                node = graph.nodes.get(id)
                if node is None or id in visited or node.kind not in ("req", "rule"):
                    continue
                visited.add(id)
                dependencies = node.links
                relevant.update(dependencies)
                relevant.update(user for user in graph.users(id) if graph.nodes[user].kind == "external")
                pending.extend(dependencies - visited)
        if ids := relevant & changed:
            targets[node_id] = ({"id": node_id, "table": item.table, "name": item.name, "feature": item.feature}, ids)
    return targets


def _cites_passage(cite: str, files: Mapping[str, bytes], documents: set[str]) -> bool:
    """Whether `path:line` names a line of text, not a heading or blank line, in a target document."""
    path, _, number = cite.rpartition(":")
    if path not in documents or not re.fullmatch(r"[1-9][0-9]{0,6}", number):
        return False
    lines = files[path].decode("utf-8").splitlines()
    text = lines[int(number) - 1] if int(number) <= len(lines) else ""
    return bool(text.strip()) and not _ATX_HEADING.fullmatch(text)


def _validate_items(result, targets, graph, files, *, target_documents=None):
    items = result["items"]
    if len(items) != len(targets) or {row["id"] for row in items} != targets.keys():
        raise ValueError("items: judge each assigned page ID exactly once")
    finding_ids = {row["requirement"] for row in result["findings"] if row["severity"] in ("high", "medium")}
    for row in items:
        id = row["id"]
        if row["status"] != "met" and id not in finding_ids:
            raise ValueError(f"{id}: partial or missing needs a high or medium finding citing the Outline item ID")
        if row["status"] == "met" and not row["evidence"] and targets[id]["table"] != "하지 않습니다":
            raise ValueError(f"{id}: a met item requires evidence")
        passages = {cite for cite in row["evidence"] if _cites_passage(cite, files, target_documents or set())}
        untouched = (graph.layout.untouched_target_features() if graph.layout is not None else set())
        needs_passage = (
            target_documents is not None
            and row["status"] == "met"
            and targets[id]["table"] == "기능"
            and (not targets[id]["feature"] or targets[id]["feature"] in untouched)
        )
        if needs_passage and not passages:
            raise ValueError(f"{id}: an untouched target feature marked met must cite path:line of a passage in a pinned target document")
        for cite in row["evidence"]:
            if cite in passages or cite in graph.nodes and graph.nodes[cite].kind == "req":
                continue
            path, _, heading = cite.partition("#")
            if not heading or path not in files or heading not in _headings(files[path]):
                raise ValueError(f"{id}: evidence {cite!r} must cite a current REQ ID or path#exact heading")


def _join_packets(parts):
    joined = {"summary": " ".join(dict.fromkeys(row["summary"] for row in parts)),
              "digest": parts[0]["digest"],
              "verdict": "fail" if any(row["verdict"] == "fail" for row in parts) else "pass",
              "findings": []}
    indexes = {}
    for part in parts:
        positions = {}
        for n, finding in enumerate(part["findings"], 1):
            key = canonical(finding)
            if key not in indexes:
                joined["findings"].append(finding)
                indexes[key] = len(joined["findings"])
            positions[n] = indexes[key]
        offset = len(joined.get("directions", []))
        if "directions" in part:
            joined.setdefault("directions", []).extend(
                {**row, "resolves": sorted({positions[n] for n in row["resolves"]})} for row in part["directions"])
        if "inbox_rulings" in part:
            joined.setdefault("inbox_rulings", []).extend(
                {**row, "direction": offset + row["direction"] if row["direction"] else 0} for row in part["inbox_rulings"])
        for key in ("previous", "items", "preservation"):
            if key in part:
                joined.setdefault(key, []).extend(part[key])
    if any(row.get("stop_reason") == "invalid_directions" for row in parts):
        joined.update(directions=[], stop_reason="invalid_directions",
                      rejection="; ".join(row["rejection"] for row in parts if "rejection" in row))
        joined.pop("previous", None)
        joined.pop("inbox_rulings", None)
    return joined


def _review_prompt(title, data, schema, result_path):
    return (f"# Task: {title}\n\n"
            "Follow the bound `pf-spec-macro-review` and `pf-spec-graph` skills.\n"
            f"\n## Task data\n```json\n{json.dumps(data, indent=2, ensure_ascii=False)}\n```\n"
            f"\n## Output: `{result_path}`\n```json\n{schema}\n```\n")


class _UnusablePacket(Exception):
    """A final packet stayed unusable; `result` is the Activity's answer."""

    def __init__(self, result):
        super().__init__(result["summary"])
        self.result = result


async def _parallel_packets(bundles, review_packet):
    """Review up to four packets at once and keep their order; after a failure, begin no other packet."""
    pending = iter(enumerate(bundles))
    results, failures = [None] * len(bundles), {}

    async def worker():
        while not failures and (job := next(pending, None)) is not None:
            i, packet = job
            try:
                results[i] = await review_packet(i, packet)
            except Exception as error:
                failures[i] = error

    await asyncio.gather(*(worker() for _ in range(min(PARALLEL_PACKETS, len(bundles)))))
    if failures:
        # Report an uncertain failure first, and a limit last because the caller then starts a new Activity.
        raise failures[min(failures, key=lambda i: (isinstance(failures[i], ProviderLimitError),
                                                    isinstance(failures[i], _UnusablePacket), i))]
    return results


async def run_integrated_review(
    params: IntegratedReviewActivityInput, *, hc: HcClient | None = None, root: Path | None = None,
) -> IntegratedReviewOutput:
    """Review one immutable snapshot in read-only graph packets, then join their evidence."""
    from productforge.spec_v2_activities import (
        _pinned_source, _preservation_path, _require_clean, _validate_raw_scope,
    )

    project, worktree = validate_project_id(params.project), Path(params.worktree)
    root = repo_root() if root is None else root
    final = params.final_review
    # The final reviewer's paths do not lead to earlier review results.
    run_id = final_run_id(params.workflow_id) if final else params.workflow_id
    r_dir = state_run_dir(run_id, root=root)
    res_dir = state_results_dir(run_id, root=root)
    scope = {} if final else _validate_raw_scope(params.scope)
    sliced = params.slice_context
    loop = not (final or scope)
    node = "final_review" if final else "scoped_integrated_review" if scope else "integrated_review"
    title = ("Final Specification Review" if final else "Scoped Integrated Specification Review" if scope
             else "Integrated Specification Review")
    await _assert_review_snapshot(worktree, project, params)
    if scope and (await resolve_commit(worktree, scope["base_commit"]) != scope["base_commit"]
                  or not await is_ancestor(worktree, scope["base_commit"], params.commit)):
        raise ValueError("Review does not descend from the exact scope base commit")
    files = await _direction_review_files(worktree, project, params)
    review_layout = _review_layout(files)
    features = {feat.id for feat in review_layout.features}
    answers = await _review_answers(worktree, params, files) if loop and params.directions else {}
    spec = {path.removeprefix("spec/"): raw for path, raw in files.items() if path.startswith("spec/")}
    story_files = spec_graph_inputs.committed_stories(worktree, project, params.commit)
    head = (await asyncio.to_thread(spec_graph_inputs.inputs, spec, story_files, project,
                                    params.contract_references, root=root)).build()
    base = None
    base_contracts = None
    base_commit = "" if final and params.full_read else params.base_commit
    prior_items = {row["id"]: row for row in params.prior_items} if final and base_commit else {}
    if base_commit:
        old, old_adrs = await asyncio.to_thread(spec_graph_inputs.committed, worktree, project, base_commit)
        if params.base_contract_commit:
            base_contracts = await asyncio.to_thread(spec_references.pin_contract_references, root, project,
                                                      commit=params.base_contract_commit)
        base = (await asyncio.to_thread(spec_graph_inputs.inputs, old, old_adrs, project, base_contracts, root=root)).build()
        recheck = await asyncio.to_thread(_recheck_nodes, base, head, params.recheck if final else (), old_adrs, story_files,
                                          {*files, *(row["id"] for row in (params.contract_references or {}).get("items", ()))})
        if recheck is None:
            base, base_contracts, base_commit, prior_items, recheck = None, None, "", {}, set()
    changed = spec_graph.changed(base, head) if base is not None else dict.fromkeys(head.nodes, "added")
    previous_contracts, same_contracts = {}, set()
    if base is not None and (final or base_contracts != params.contract_references):
        async def excerpts(pin):
            return (await asyncio.to_thread(spec_references._pinned_files, root, pin, project=project)) if pin else {}

        before, current = await excerpts(base_contracts), await excerpts(params.contract_references)
        same_contracts = {f"contracts/{name}" for id, (name, _) in current.items() if before.get(id) == current[id]}
        edited = {id for id in before.keys() | current.keys() if before.get(id) != current.get(id)}
        if edited:
            # Mark 외부-규칙.md and affected X rows when pinned contract excerpts change.
            for graph in (base, head):
                for id, gnode in graph.nodes.items():
                    if gnode.path == spec_layout.EXTERNAL_PATH:
                        changed.setdefault(id, "changed")
            if sliced and final:
                changed.setdefault(spec_layout.OUTLINE_PATH, "changed")
            previous_contracts = {id: before[id] for id in edited & before.keys()}
    if base is not None:
        for id in sorted(recheck):
            changed.setdefault(id, "recheck")
    if scope:
        changed = {id: status for id, status in changed.items()
                   if not (feat := (head.nodes.get(id) or base.nodes[id]).feature) or feat in scope["verify"]}
    size = json.loads((operation_root() / "config/spec-review.json").read_bytes())["packet_max_chars"]
    if type(size) is not int or size < 1:
        raise ValueError("packet_max_chars must be a positive integer")
    bundles = spec_graph.bundle(base, head, changed, max_chars=size)
    targets = _page_targets(base, head, changed.keys(), spec) if final else {}
    carried = {}
    if final and base is not None:
        prefix = sliced["plan"]["source"]["component_root"] + "/" if sliced else None
        line_cited = {f"contracts/{current[row['id']][0]}" for row in (params.contract_references or {}).get("items", ())
                      if prefix and row["path"].startswith(prefix)}
        for item in spec_graph.page_items(spec):
            if (id := f"page:{item.key}") in targets:
                continue
            if (id in prior_items and changed.get(spec_layout.OUTLINE_PATH) in (None, "recheck")
                    and _evidence_stands(prior_items[id], head, changed, same_contracts, line_cited)):
                carried[id] = prior_items[id]
            else:  # never judged met, or something that the judgement rests on may have changed
                targets[id] = ({"id": id, "table": item.table, "name": item.name, "feature": item.feature}, set())
    scope_data = ({**scope, "selected_requirements": _selected_requirements_for_scope(worktree / project, scope)}
                  if scope else {})
    if sliced:
        slice_plan, manifest, pins = sliced["plan"], sliced["manifest"], sliced["pins"]
        source = await asyncio.to_thread(source_pin.slice_source, slice_plan, params.source)
        if (scope or not await is_ancestor(worktree, pins["specs_commit"], params.commit)
                or pins["plan_blob"] != params.pins["tasks"].get(pins["direction_id"])):
            raise ValueError("Slice integration review is not bound to the approved plan")
    elif not final:
        source, source_snapshot = await _pinned_source(params.source, project=project, root=root)

    def feature_packet(features):
        return next((i for i, packet in enumerate(bundles) if set(features) & set(packet.features)), 0)

    # Which changed nodes a feature with an unconfirmed pass reads; empty when only a decision or a cited chapter changed.
    words = {id for id, gnode in head.nodes.items() if gnode.path == spec_layout.TERMS_PATH}
    rechecks = {fid: ({gnode.id for gnode in spec_graph.feature_dependencies(head, fid)} | words) & changed.keys()
                for fid in params.rechecks}

    pinned = {**params.pins.get("stories", {}), **params.pins.get("tasks", {})}
    cited_stories = sorted(path for path in files if path.startswith(f"{records.DIRECTORY}/")
                           and re.search(records.STORY_ID, path)[0] not in pinned and path not in {row["path"] for row in answers.values()})
    terms = await asyncio.to_thread(project_terms.read, worktree, project, params.terms_commit or params.commit)

    async def review_packet(i, packet):
        name = node if len(bundles) == 1 else f"{node}-part-{i + 1}"
        cwd = r_dir / f"{name.replace('_', '-')}-{params.cycle}"
        result_path = res_dir / f"{name}_r{params.cycle}.json"
        core_path = result_path.with_suffix(".direction-core.json")
        for path in (cwd, result_path, core_path, r_dir / "launches.jsonl", r_dir / "prompts" / f"{name}_r{params.cycle}.md"):
            if path.resolve() != path or path.is_relative_to(worktree.resolve()):
                raise ValueError("Review workspace must be outside the Specs checkout and not traverse symlinks")
        inputs = {**{path: text.encode() for path, text in packet.files.items()},
                  **{path: raw for path, raw in files.items() if not path.startswith("spec/")},
                  **{f"before-contracts/{name}": raw for name, raw in previous_contracts.values()}}
        for path, raw in inputs.items():
            path = cwd / path
            if path.resolve() != path:
                raise ValueError("Review workspace cannot traverse symlinks")
            path.parent.mkdir(parents=True, exist_ok=True)
            _publish_reference(path, raw)
        contracts = (await asyncio.to_thread(stage_contract_references, root, params.contract_references, cwd / "contracts")
                     if params.contract_references else {})
        item_evidence = ({**files, **{str(path.relative_to(cwd)): path.read_bytes()
                                     for path in contracts.values() if path.suffix == ".md"}} if final else {})
        data = {"project": project, "reviewed_commit": params.commit, "digest": params.digest,
                "base_commit": base_commit, "scope": "changed" if base is not None else "full",
                "packet": f"{i + 1}/{len(bundles)}", "features": packet.features,
                "nodes": {id: changed[id] for id in packet.ids}, "outline": "outline.md", "index": "nodes.tsv",
                "full_index": "all-nodes.tsv",
                "intent_pins": params.pins,
                "cited_stories": cited_stories,
                "external_contracts": {id: str(path.relative_to(cwd)) for id, path in contracts.items()},
                "earlier_contract_text": {id: f"before-contracts/{name}" for id, (name, _) in previous_contracts.items()}}
        assigned = {id: row for id, (row, ids) in targets.items()
                    if i == next((j for j, part in enumerate(bundles) if ids.intersection(part.ids)), 0)}
        earlier = {id: row for id, row in params.directions.items()
                   if loop and i == feature_packet(affected_features(row))}
        inbox = [row for row in params.inbox if loop and i == feature_packet([row["feature"]])]
        target_documents = None
        if final:
            data.update(items=list(assigned.values()), decided=params.decided)
            if base is not None and (sources := [path for path in params.recheck if path.startswith(f"{records.DIRECTORY}/")
                                                 or path in contracts]):
                data["recheck_sources"] = sources
            if sliced:
                prefix = slice_plan["source"]["component_root"] + "/"
                target_documents = {str(contracts[row["id"]].relative_to(cwd))
                                    for row in (params.contract_references or {}).get("items", [])
                                    if row["path"].startswith(prefix) and contracts[row["id"]].suffix == ".md"}
                data["target_documents"] = sorted(target_documents)
        else:
            data.update(cycle=params.cycle, scoped_target=scope_data, merged=params.merged,
                        assessment_context=params.assessment_context,
                        feature_results={fid: row for fid, row in params.feature_summary.items()
                                         if not scope or fid in scope["verify"]})
            if loop:
                data.update(open_directions=earlier, owner_can_supersede=[id for id in params.owner_can_supersede if id in earlier],
                            owner_answers=answers, goals=params.goals, inbox=inbox,
                            earlier_findings=[row for row in params.earlier_findings
                                              if i == feature_packet([row["feature"]])])
            if not sliced and source:
                data["source"] = {"snapshot": str(source_snapshot), "commit": source["commit"], "paths": source["paths"]}
            if rows := {fid: sorted(ids & set(packet.ids)) for fid, ids in rechecks.items()
                        if ids & set(packet.ids) or (not ids and i == feature_packet([fid]))}:
                data["rechecks"] = rows
        if sliced:
            evidence_dir = cwd / "evidence"
            await asyncio.to_thread(source_pin.stage_slice_evidence, source, manifest, evidence_dir)
            data.update(slice=sliced, preservation_obligations=list(enumerate(slice_plan["preserve"], 1)) if i == 0 else [],
                        evidence_directory="evidence")

        def check_staged():
            expected = set(inputs) | {str(path.relative_to(cwd)) for path in contracts.values()}
            if sliced:
                expected.update(f"evidence/{path}" for path in manifest)
            if {str(path.relative_to(cwd)) for path in cwd.rglob("*") if not path.is_dir()} != expected:
                raise ValueError("Unexpected files in review workspace")

        check_staged()

        def review_core(raw):
            if not isinstance(raw, dict):
                raise ValueError("Expected a JSON object for the review")
            core = {key: raw[key] for key in _DIRECTION_REVIEW_CORE if key in raw}
            validator = schemas.result_validator.set(None)
            try:
                validate_node_result("scoped_integrated_review", core, expected_digest=params.digest)
            finally:
                schemas.result_validator.reset(validator)
            core["findings"] = [{**row, "feature": row["feature"] if row["feature"] in features else ""}
                                for row in core["findings"]]
            return core

        def validate(raw):
            token = schemas.result_validator.set(None)
            try:
                core = review_core(raw)
                try:
                    validate_node_result(node, raw, expected_digest=params.digest)
                    if loop or final:
                        _validate_review_directions({**raw, **core}, files, features, set(contracts), set(earlier),
                                                    inbox=inbox, final=final, enforce_rulings=True, layout=review_layout)
                    if final:
                        _validate_items(raw, assigned, head, item_evidence, target_documents=target_documents)
                        acceptable = (not raw["directions"] and all(row["status"] == "met" for row in raw["items"])
                                      and all(row["severity"] == "low" for row in raw["findings"])
                                      and all(row["status"] == "supported" for row in raw.get("preservation", [])))
                        if (raw["verdict"] == "pass") != acceptable:
                            raise ValueError("Final verdict must match item statuses, blocking findings and directions")
                    if sliced:
                        expected = slice_plan["preserve"] if i == 0 else []
                        reported = raw.get("preservation")
                        if reported is None or [row["obligation"] for row in reported] != list(range(1, len(expected) + 1)):
                            raise ValueError("Integrated review must judge exactly the admitted preservation obligations")
                        for item, row in zip(expected, reported):
                            path = _preservation_path(item["evidence"], source, manifest)
                            if row["path"] != path or not 1 <= row["line"] <= manifest[path]["lines"]:
                                raise ValueError("Integrated review preservation citation is outside the approved evidence")
                        if any(row["status"] != "supported" for row in reported) and (
                                raw["verdict"] != "fail" or all(row["severity"] == "low" for row in raw["findings"])):
                            raise ValueError("Missing or failed preservation evidence cannot pass integration review; "
                                             "report it as a high or medium finding")
                    elif "preservation" in raw:
                        raise ValueError("Preservation is only reported for an admitted slice")
                except ValueError:
                    if loop and not core_path.exists():
                        publish_json(core_path, canonical(core))
                    raise
            finally:
                schemas.result_validator.reset(token)

        async def review(name, result_path):
            result = await run_interactive_node(
                role="spec_macro_review", node=name, prompt=_review_prompt(title, data, schema_json(node), result_path),
                result_path=result_path, workflow_id=params.workflow_id, round_num=params.cycle, cwd=cwd, run_dir=r_dir,
                project=project, expected_digest=params.digest, hc=hc, slot=True, slot_root=root,
                executor_ref=params.executor_ref, role_bindings=params.role_bindings, terms=terms,
            )
            validate(result)
            return result

        hook = schemas.result_validator.set(validate)
        try:
            result = await review(name, result_path)
        except (PaneOutputError, PaneFinishedWithoutResult) as error:
            if final:
                # An unusable packet says nothing about the spec: ask one more fresh pane.
                retry = f"{name}-retry"
                try:
                    result = await review(retry, res_dir / f"{retry}_r{params.cycle}.json")
                except (PaneOutputError, PaneFinishedWithoutResult) as retry_error:
                    detail = retry_error.validation_error if isinstance(retry_error, PaneOutputError) else str(retry_error)
                    raise _UnusablePacket({
                        "summary": f"최종 검토 결과를 두 번 모두 확인할 수 없었습니다: {detail.splitlines()[0]}",
                        "verdict": "fail", "digest": params.digest, "findings": [], "stop_reason": "error"}) from retry_error
            elif isinstance(error, PaneFinishedWithoutResult) or not core_path.is_file():
                raise
            else:
                try:
                    core = review_core(json.loads(result_path.read_bytes()))
                except (OSError, ValueError, TypeError, RecursionError):
                    core = review_core(json.loads(core_path.read_bytes()))
                result = {**core, "directions": [], "verdict": "fail", "stop_reason": "invalid_directions",
                          "rejection": " ".join(error.validation_error.split())[:1000]}
        finally:
            schemas.result_validator.reset(hook)
        if loop and (result["directions"] or any(row["status"] in ("partial", "unresolved") for row in result.get("previous", ()))):
            result["verdict"] = "fail"
        elif not final and not result.get("stop_reason") and all(row["severity"] == "low" for row in result["findings"]):
            result["verdict"] = "pass"  # notes alone leave nothing to repair, so a failure could never be resolved
        if loop or final:
            result = {**result, "findings": [{**row, "feature": row["feature"] if row["feature"] in features else ""}
                                             for row in result["findings"]]}
        check_staged()
        for path, raw in inputs.items():
            _publish_reference(cwd / path, raw)
        if contracts:
            await asyncio.to_thread(stage_contract_references, root, params.contract_references, cwd / "contracts")
        if sliced:
            await asyncio.to_thread(source_pin.stage_slice_evidence, source, manifest, evidence_dir)
        return result

    try:
        packets = await _parallel_packets(bundles, review_packet)
    except _UnusablePacket as error:
        return error.result
    await _assert_review_snapshot(worktree, project, params)
    if answers:
        await _require_clean(worktree, *(f"{project}/{row['path']}" for row in answers.values()))
    joined = _join_packets(packets)
    if final:
        if carried:
            joined["items"] = [*joined["items"], *({key: value for key, value in row.items() if key != "cycle"}
                                                   for row in carried.values())]
            joined["carried"] = {id: row["cycle"] for id, row in carried.items()}
        return {**joined, "terms": terms.digest, "base_commit": base_commit, "changed_nodes": sorted(changed),
                **({"slice": sliced["pins"]} if sliced else {})}
    removed = [row["id"] for row in obsolete_directions(params.directions, files)] if loop else []
    return {**joined, "terms": terms.digest, "pins": params.pins, **({"slice": sliced["pins"]} if sliced else {}),
            **({"removed_directions": removed} if removed else {})}
