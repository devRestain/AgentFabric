"""Provider nodes and trusted Activities of the per-feature spec loop (`spec_feature`).

Every provider node (`detail`, `find_fix`, `review`, `fix`) runs through
`run_interactive_node(..., check_files=False, slot=True)` with its own working folder
`<run_dir>/workspace/<node>_r<n>/` as the pane's cwd, which a trusted step builds from Git
objects. The folder is a context scope (the node's context window holds only this feature),
not a security boundary: the prompt tells the node to stay inside it.

```text
work/<fid>.md     the feature file (writable for detail/find_fix/fix, read-only for review)
ctx/              contracts.md, ontology.md, feature.json, directions.md, decisions.md,
                  findings.json, review.diff (only what the node needs)
source/<path>     the allowed evidence files at the pinned commit (only when `source` is given)
result/           the node's result JSON (the only other writable directory)
```

In the `layered` layout the feature is a directory, so `work/` is that whole tree
(`index.md`, `requirements.md`, `details/<name>.md`) and `ctx/contracts/` additionally holds the
shared-contract detail documents (`spec/contracts/*.md` other than `index.md`).

The folder holds no spec-level `index.md` or `map.md`, no other feature, no background, no brief,
no Git directory. After a writer node the trusted `v2_commit_feature_spec` Activity checks that
the writable directory holds exactly `work/<fid>.md` (layered: only the allowed names of the
feature tree), copies it into the child's own feature worktree and commits it.

In the `layered` layout the node that follows a writer (`find_fix`, `review`) also runs the outline
structure check on the base spec tree with this feature's committed directory in it. A failure the
base tree does not have is a `high` finding of kind `gate`: `find_fix` and `fix` must resolve it and
a review cannot pass while it remains.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Mapping
import hashlib
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from temporalio import activity

from productforge import executors as pf_executors
from productforge import provider_slots as pf_slots
from productforge import source_pin, spec_references, specs
from productforge.config import run_dir as state_run_dir
from productforge.config import validate_project_id
from productforge.git_ops import head_commit
from productforge.hc_client import HcClient, cleanup_pane, make_pane_name, run_interactive_node
from productforge.integration_plan import WRITER_REFERENCE_FILE_BYTES, WRITER_REFERENCE_TOTAL_BYTES
from productforge.models import SpecFeatureState
from productforge.schemas import load_and_validate_result, schema_json
from productforge.spec_feature_graph import (
    CommitFeatureSpecInput,
    FeatureSourceMapInput,
    _effective_review_budget,
    can_enter_fix,
    feature_scope_edits,
    feature_verify_reason,
    is_scoped,
    scope_mode,
)
from productforge.spec_v2_activities import (
    _KOREAN_SPEC_RULE,
    _KOREAN_SUMMARY_RULE,
    _attempt,
    _decode,
    _fail_fast,
    _ls_tree_entry,
    _normalize_questions,
    _parse_porcelain_z,
    _run_git,
    _validate_feature_id,
)

# Provider role of each node (names live in `config/executors.json`).
NODE_ROLES = {
    "detail": "spec_draft_full",
    "find_fix": "spec_feature_fixer",
    "feature_review": "spec_issue_review",
    "fix": "spec_feature_fixer",
}
MAX_FEATURE_BYTES = 2_000_000
DEFAULT_ISSUE_CAP = 10
IMPROVEMENT_OPENING = "이 cycle의 Detail은 과거 지적을 개선하기 위한 작업이다."
AC_GAP_REASON = "AC/Verify 보완"
_REQ_HEADING = re.compile(r"^##\s+(REQ-[1-9][0-9]*)\b", re.MULTILINE)
_DIRECTIVE_ID = re.compile(r"^D-[1-9][0-9]*/D[1-9][0-9]*$")
_FULL_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# Files every layered feature directory has; `details/<name>.md` is the only other allowed shape.
_LAYERED_REQUIRED = ("index.md", "requirements.md")
# Named in a layered refusal, so the graph words its finding for a directory and not for one file.
_LAYERED_ALLOWED = (*_LAYERED_REQUIRED, "details/<name>.md")
_REGULAR_GIT_MODES = ("100644", "100755")
# Marks the findings that code, not a reviewer, raises and re-checks.
_STRUCTURE_PREFIX = "Structure check: "
_LINE_NUMBER = re.compile(r"(\.md):[0-9]+")


# --- Pure helpers -------------------------------------------------------------------------


def apply_issue_cap(
    issues: list[dict[str, Any]], cap: int
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Keep every high, then mediums up to `cap` in reported order; drop lows.

    A cap never hides or converts an unresolved high: highs are kept even beyond the cap.
    Returns the kept issues (highs first, stable) and the dropped counts.
    """
    limit = cap if isinstance(cap, int) and cap > 0 else DEFAULT_ISSUE_CAP
    highs = [item for item in issues if item.get("severity") == "high"]
    mediums = [item for item in issues if item.get("severity") == "medium"]
    lows = [item for item in issues if item.get("severity") == "low"]
    room = max(0, limit - len(highs))
    kept_mediums = mediums[:room]
    dropped = {"low": len(lows), "medium": len(mediums) - len(kept_mediums)}
    return [*highs, *kept_mediums], dropped


def aggregate_adjustments(
    directives: dict[str, list[str]],
    reported: list[dict[str, Any]],
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """Per-direction status from per-directive reports; an unreported directive is not applied.

    `directives` maps each given `D-<n>` to its directive ids (`D-<n>/D<k>`). A direction is
    `not_applied` when any directive is, else `applied` when any was applied, else `not_needed`.
    """
    by_id = {str(item["directive"]): item for item in reported}
    entries: list[dict[str, str]] = []
    statuses: dict[str, str] = {}
    for d_id, ids in directives.items():
        own: list[str] = []
        for directive in ids or [f"{d_id}/D1"]:
            item = by_id.get(directive)
            if item is None:
                entries.append(
                    {"directive": directive, "status": "not_applied", "reason": "보고하지 않았습니다."}
                )
                own.append("not_applied")
            else:
                entries.append(
                    {
                        "directive": directive,
                        "status": str(item["status"]),
                        "reason": str(item["reason"]),
                    }
                )
                own.append(str(item["status"]))
        if "not_applied" in own:
            statuses[d_id] = "not_applied"
        elif "applied" in own:
            statuses[d_id] = "applied"
        else:
            statuses[d_id] = "not_needed"
    return statuses, entries


def feature_carried(findings: list[dict[str, Any]], fid: str) -> list[dict[str, Any]]:
    """Carried findings that concern this feature (or are not tied to any feature)."""
    return [
        dict(item)
        for item in findings
        if not item.get("feature") or str(item.get("feature")) == fid
    ]


def merge_unique(*groups: list[str]) -> list[str]:
    """Concatenate string lists, dropping duplicates and empty values, keeping first order."""
    seen: dict[str, None] = {}
    for group in groups:
        for item in group:
            if isinstance(item, str) and item.strip():
                seen.setdefault(item.strip(), None)
    return list(seen)


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_scope_plan(
    scope: Mapping[str, Any], *, feature: str = "", project: str = ""
) -> tuple[str, str]:
    """Validate an active scoped plan dict and return `(mode, base_commit)`."""
    mode = scope_mode({"scope": scope})
    if not mode:
        raise ValueError("scope plan must specify mode 'focused' or 'micro'")
    base_commit = scope.get("base_commit")
    if not isinstance(base_commit, str) or not _FULL_SHA_RE.fullmatch(base_commit):
        raise ValueError(f"scope.base_commit must be a 40-hex commit SHA, got {base_commit!r}")
    raw_edits = scope.get("edits", [])
    if raw_edits is not None and not isinstance(raw_edits, list):
        raise ValueError(f"scope.edits must be a list, got {type(raw_edits).__name__}")
    if feature:
        for item in feature_scope_edits(scope, feature, project):
            start = item.get("start")
            end = item.get("end")
            issue = item.get("issue")
            if type(start) is not int or type(end) is not int or start < 1 or end < start:
                raise ValueError(
                    f"Invalid scope edit line range for {feature!r}: start={start!r}, end={end!r}"
                )
            if not isinstance(issue, str) or not issue.strip():
                raise ValueError(f"Scope edit for {feature!r} requires a non-empty issue description")
    return mode, base_commit


def _check_text_scope(before: str, after: str, edits: list[dict[str, Any]]) -> None:
    """Invoke `spec_boundary.check_text_scope` on raw CR/LF-preserving text."""
    from productforge import spec_boundary

    spec_boundary.check_text_scope(before, after, edits)


def _scope_violation_commit_result(
    head_before: str, feature: str, detail: str, files: list[str] | None = None
) -> dict[str, Any]:
    return {
        "committed": False,
        "scope_violation": True,
        "violating_files": files or [f"{feature}.md"],
        "violation_detail": detail,
        "commit": head_before,
        "changed": False,
        "discarded": False,
    }


# --- Git object access (the workspace is built from objects, never from a working tree) --------


async def _git_show(wt: Path, rev: str, path: str) -> bytes | None:
    code, out, _ = await _run_git(wt, "show", f"{rev}:{path}")
    return out if code == 0 else None


async def _commit_exists(wt: Path, rev: str) -> bool:
    if not rev:
        return False
    code, _, _ = await _run_git(wt, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    return code == 0


def _text(data: bytes | None) -> str:
    return "" if data is None else data.decode("utf-8", errors="replace")


def _is_layered_feature_file(name: str) -> bool:
    """True for a feature-relative path a layered feature directory may hold."""
    if name in _LAYERED_REQUIRED:
        return True
    head, _, tail = name.partition("/")
    return head == "details" and tail.endswith(".md") and bool(specs.FEATURE_ID_RE.fullmatch(tail[:-3]))


async def _git_tree(wt: Path, rev: str, directory: str) -> list[tuple[str, str]]:
    """(mode, path relative to `directory`) of every entry below `directory/` at `rev`."""
    code, out, err = await _run_git(wt, "ls-tree", "-r", "-z", rev, "--", f"{directory}/")
    if code != 0:
        raise RuntimeError(f"git ls-tree {rev} failed in {wt}: {_decode(err)}")
    entries: list[tuple[str, str]] = []
    for raw in out.split(b"\x00"):
        if raw:
            info, name = raw.split(b"\t", 1)
            path = name.decode("utf-8", errors="surrogateescape")
            entries.append((info.split()[0].decode("ascii"), path[len(directory) + 1 :]))
    return entries


async def _layout_at(wt: Path, rev: str, project: str) -> str:
    names = [
        name
        for name in ("map.md", "contracts.md")
        if await _git_show(wt, rev, f"{project}/spec/{name}") is not None
    ]
    return specs.spec_layout_from_names(names)


async def _feature_tree(wt: Path, rev: str, project: str, fid: str) -> dict[str, bytes]:
    """The committed files of a layered feature directory, keyed by feature-relative path."""
    directory = f"{project}/spec/features/{fid}"
    files: dict[str, bytes] = {}
    for mode, name in await _git_tree(wt, rev, directory):
        if mode not in _REGULAR_GIT_MODES or not _is_layered_feature_file(name):
            raise ValueError(f"{directory}/{name} is not an allowed feature file at {rev[:12]}")
        content = await _git_show(wt, rev, f"{directory}/{name}")
        if content is None:
            raise RuntimeError(f"git show failed for {directory}/{name} at {rev[:12]}")
        files[name] = content
    missing = [name for name in _LAYERED_REQUIRED if name not in files]
    if missing:
        raise ValueError(f"{directory}/{missing[0]} does not exist at {rev[:12]}")
    return dict(sorted(files.items()))


async def _contract_details(wt: Path, rev: str, project: str) -> dict[str, str]:
    """`spec/contracts/<name>.md` other than `index.md`, keyed by file name."""
    directory = f"{project}/spec/contracts"
    documents: dict[str, str] = {}
    for mode, name in await _git_tree(wt, rev, directory):
        if name == "index.md" or not name.endswith(".md") or not specs.FEATURE_ID_RE.fullmatch(name[:-3]):
            continue
        if mode not in _REGULAR_GIT_MODES:
            raise ValueError(f"{directory}/{name} is not an ordinary file at {rev[:12]}")
        content = await _git_show(wt, rev, f"{directory}/{name}")
        if content is None:
            raise RuntimeError(f"git show failed for {directory}/{name} at {rev[:12]}")
        documents[name] = content.decode("utf-8")
    return documents


def _introduced_failures(before: list[str], after: list[str]) -> list[str]:
    """Failures of `after` beyond those of `before`; an edit that only moves a line adds none."""
    known = Counter(_LINE_NUMBER.sub(r"\1", failure) for failure in before)
    introduced: list[str] = []
    for failure in after:
        key = _LINE_NUMBER.sub(r"\1", failure)
        if known[key]:
            known[key] -= 1
        else:
            introduced.append(failure)
    return introduced


@dataclass
class FeatureContext:
    """Everything a node may see of the spec, read from Git objects."""

    project: str
    fid: str
    worktree: Path
    head: str
    band: tuple[int, int]
    summary: str
    feature_bytes: bytes
    feature_text: str
    contracts_text: str
    ontology_text: str
    requirements: list[str]
    layout: str = "legacy"
    # Layered only: the whole feature directory and the shared-contract detail documents.
    # `feature_bytes`/`feature_text` then hold `requirements.md`.
    tree: dict[str, bytes] = field(default_factory=dict)
    contract_details: dict[str, str] = field(default_factory=dict)

    @property
    def layered(self) -> bool:
        return self.layout == "layered"

    @property
    def rel(self) -> str:
        """Repo-relative path of the feature: one file, or a directory ending in `/` when layered."""
        return f"{self.project}/spec/{specs.feature_paths_prefix(self.layout, self.fid)}"

    @property
    def work_files(self) -> dict[str, bytes]:
        """What `work/` holds, keyed by path relative to it."""
        return self.tree if self.layered else {f"{self.fid}.md": self.feature_bytes}

    @property
    def band_label(self) -> str:
        return f"REQ-{self.band[0]}..REQ-{self.band[1]}"


async def load_context(state: SpecFeatureState) -> FeatureContext:
    """Read the feature file at HEAD and the approved shared inputs at the base commit."""
    project = validate_project_id(state["project"])
    fid = _validate_feature_id(state["feature"])
    wt = Path(state["worktree"])
    if not wt.is_dir():
        raise RuntimeError(f"Feature worktree does not exist: {wt}")
    base = str(state["base_commit"])
    head = await head_commit(wt)
    index_bytes = await _git_show(wt, base, f"{project}/spec/index.md")
    if index_bytes is None:
        raise ValueError(f"{project}/spec/index.md does not exist at base commit {base[:12]}")
    layout = await _layout_at(wt, base, project)
    contracts_bytes = (
        None
        if layout == "legacy"
        else await _git_show(wt, base, f"{project}/spec/{specs.contracts_path(layout)}")
    )
    ontology_bytes = await _git_show(wt, base, f"{project}/spec/ontology.md")
    tree: dict[str, bytes] = {}
    contract_details: dict[str, str] = {}
    if layout == "layered":
        tree = await _feature_tree(wt, head, project, fid)
        for content in tree.values():
            content.decode("utf-8")  # every file must be UTF-8 before a node may see it
        contract_details = await _contract_details(wt, base, project)
        feature_bytes: bytes | None = tree["requirements.md"]
    else:
        feature_bytes = await _git_show(wt, head, f"{project}/spec/features/{fid}.md")
    if feature_bytes is None:
        raise ValueError(f"{project}/spec/features/{fid}.md does not exist at {head[:12]}")
    index_text = index_bytes.decode("utf-8")
    map_path = specs.feature_map_path(layout)
    map_text = index_text
    if layout == "layered":
        map_text = (await _git_show(wt, base, f"{project}/spec/{map_path}") or b"").decode("utf-8")
    parsed = specs.parse_feature_map_text(map_text, layout)
    entry = next((item for item in parsed["features"] if item["id"] == fid), None)
    if entry is None:
        raise ValueError(f"Feature {fid!r} is not in the feature map of {project}/spec/{map_path}")
    shared = specs.shared_contracts_from_texts(
        index_text,
        None if contracts_bytes is None else contracts_bytes.decode("utf-8"),
        layout="layered" if layout == "layered" else None,
    )
    feature_text = feature_bytes.decode("utf-8")
    return FeatureContext(
        project=project,
        fid=fid,
        worktree=wt,
        head=head,
        band=(int(entry["band"][0]), int(entry["band"][1])),
        summary=str(entry["summary"]),
        feature_bytes=feature_bytes,
        feature_text=feature_text,
        contracts_text=str(shared["text"]),
        ontology_text=_text(ontology_bytes),
        requirements=list(dict.fromkeys(_REQ_HEADING.findall(feature_text))),
        layout=layout,
        tree=tree,
        contract_details=contract_details,
    )


async def structure_findings(ctx: FeatureContext, base: str, references=()) -> list[dict[str, Any]]:
    """Outline structure failures that the committed layered feature adds to the spec tree at `base`.

    The whole tree is checked, so a broken link in a document outside the feature (which no
    feature node sees) counts too. Flat layouts have no findings.
    """
    if not ctx.layered:
        return []
    directory = f"{ctx.project}/spec"
    before: dict[str, bytes] = {}
    for mode, name in await _git_tree(ctx.worktree, base, directory):
        if mode not in _REGULAR_GIT_MODES:
            continue
        content = await _git_show(ctx.worktree, base, f"{directory}/{name}")
        if content is None:
            raise RuntimeError(f"git show failed for {directory}/{name} at {base[:12]}")
        before[name] = content
    overlays = {}
    for ref in references:
        path = ref["path"]
        fid = specs.feature_of_spec_path(path.removeprefix("spec/")) if path.startswith("spec/") else None
        if not fid or fid == ctx.fid or ref["commit"] == base:
            continue
        content = await _git_show(ctx.worktree, ref["commit"], f"{ctx.project}/{path}")
        if content is None:
            raise ValueError(f"Missing verified reference: {path}")
        overlays.setdefault(fid, {})[path.removeprefix("spec/")] = content
    for fid, files in overlays.items():
        peer_prefix = specs.feature_paths_prefix(ctx.layout, fid)
        before = {name: raw for name, raw in before.items() if not name.startswith(peer_prefix)}
        before.update(files)
    prefix = specs.feature_paths_prefix(ctx.layout, ctx.fid)
    after = {name: raw for name, raw in before.items() if not name.startswith(prefix)}
    after.update({prefix + name: raw for name, raw in ctx.tree.items()})
    if after == before:
        return []
    findings: list[dict[str, Any]] = []
    for failure in _introduced_failures(
        specs._outline_failures(sorted(before.items())), specs._outline_failures(sorted(after.items()))
    ):
        outside = not failure.startswith(f"spec/{prefix}")
        note = (
            " (that document is outside your feature and cannot be edited here: restore the file "
            "name or the link in `work/` that it depends on)"
            if outside
            else ""
        )
        findings.append(
            {
                "severity": "high",
                "requirement": "none",
                "kind": "gate",
                "text": _STRUCTURE_PREFIX + failure.replace(f"spec/{prefix}", "work/") + note,
            }
        )
    return findings


def _reviewer_items(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier findings a reviewer verifies; code re-runs the structure check itself."""
    return [item for item in findings if not str(item.get("text", "")).startswith(_STRUCTURE_PREFIX)]


def format_adjust_context(
    project_dir: Path, direction_ids: list[str], *, only: set[str] | None = None,
) -> tuple[str, dict[str, list[str]]]:
    """Adjust directions (full text) and the directive ids each must report on."""
    if not direction_ids:
        return "(none)", {}
    all_dirs = {str(item["id"]): item for item in specs.parse_directions(project_dir)}
    sections: list[str] = []
    directive_ids: dict[str, list[str]] = {}
    for d_id in direction_ids:
        item = all_dirs.get(d_id)
        if item is None:
            raise ValueError(f"Direction {d_id!r} not found in {project_dir / 'directions'}")
        if item.get("kind") != "adjust":
            raise ValueError(f"Direction {d_id!r} has kind {item.get('kind')!r}, expected 'adjust'")
        lines = ([f"### {d_id}", "User words:", str(item.get("user_words", "")).strip(), "Directives:"]
                 if only is None else [f"### {d_id}: assigned directives only"])
        ids: list[str] = []
        for idx, raw in enumerate(item.get("directives", []), start=1):
            match = re.match(r"^(D[1-9][0-9]*):\s*(.*)$", str(raw).strip())
            label, body = (match.group(1), match.group(2).strip()) if match else (f"D{idx}", str(raw))
            item_id = f"{d_id}/{label}"
            if only is None or item_id in only:
                ids.append(item_id)
                lines.append(f"- {item_id}: {body}")
        if ids or only is None:
            directive_ids[d_id] = ids
            sections.append("\n".join(lines))
    if only is not None and only != {item for ids in directive_ids.values() for item in ids}:
        raise ValueError("Assigned directive missing from its owner record")
    return "\n\n".join(sections) or "(none)", directive_ids


def format_decisions_context(
    project_dir: Path, ids: list[str], band: tuple[int, int]
) -> str:
    """Mapped ADR/Q records plus accepted ADRs whose question lies in this feature's band."""
    questions = {str(item["id"]): item for item in specs.parse_questions(project_dir)}
    decisions = {str(item["id"]): item for item in specs.parse_decisions(project_dir)}

    def in_band(requirement: str) -> bool:
        match = re.fullmatch(r"REQ-([1-9][0-9]*)", requirement)
        return bool(match) and band[0] <= int(match.group(1)) <= band[1]

    wanted: list[str] = []
    for item in ids:
        if item not in wanted:
            wanted.append(item)
    for d_id, decision in decisions.items():
        question = questions.get(str(decision["source_question"]))
        if (
            decision["status"] == "accepted"
            and question is not None
            and in_band(str(question["requirement"]))
            and d_id not in wanted
        ):
            wanted.append(d_id)
    sections: list[str] = []
    for ref in wanted:
        if ref.startswith("ADR-"):
            decision = decisions.get(ref)
            if decision is None or decision["status"] != "accepted":
                continue
            question = questions[str(decision["source_question"])]
            # The working folder holds no decisions/ directory: carry the record's own text, never a pointer.
            lines = [
                f"### {ref} (answers {question['id']}, {question['requirement']})",
                f"Question: {question['text']}",
            ]
            if question["answer"]:
                lines.append(f"Owner answer: {question['answer']}")
            lines += [
                f"Decision context: {decision['context']}",
                f"Decision: {decision['decision']}",
                f"Consequences: {decision['consequences']}",
            ]
            sections.append("\n".join(lines))
        elif ref.startswith("Q-"):
            question = questions.get(ref)
            if question is None or question["status"] != "answered":
                continue
            sections.append(
                f"### {ref} ({question['requirement']})\n"
                f"Question: {question['text']}\nOwner answer: {question['answer']}"
            )
    return "\n\n".join(sections) or "(none)"


# --- Node workspace -----------------------------------------------------------------------


@dataclass(frozen=True)
class NodeWorkspace:
    """Paths of one provider node's working folder."""

    root: Path
    node: str
    round_num: int
    pane: str

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    @property
    def result_path(self) -> Path:
        return self.root / "result" / f"{self.node}_r{self.round_num}.json"


def node_workspace(
    workflow_id: str, node: str, round_num: int, *, root: Path | None = None
) -> NodeWorkspace:
    base = state_run_dir(workflow_id, root=root) / "workspace"
    return NodeWorkspace(
        root=base / f"{node}_r{round_num}",
        node=node,
        round_num=round_num,
        pane=make_pane_name(workflow_id, node, round_num),
    )


async def _needs_rebuild(ws: NodeWorkspace, hc: HcClient) -> bool:
    """Rebuild unless a valid result is already adoptable or a live pane still uses the workspace."""
    data, _ = load_and_validate_result(ws.node, ws.result_path)
    if data is not None:
        return False
    info = await hc.get(ws.pane)
    return not (info is not None and info.get("state") == "live" and ws.root.is_dir())


def _build_workspace(
    ws: NodeWorkspace,
    *,
    work_files: dict[str, bytes],
    files: dict[str, str],
    with_source: bool,
    layered: bool = False,
) -> None:
    if ws.root.exists():
        shutil.rmtree(ws.root)
    for name in ("work", "ctx", "result"):
        (ws.root / name).mkdir(parents=True)
    if layered:
        (ws.work_dir / "details").mkdir()
    for rel, raw in work_files.items():
        (ws.work_dir / rel).write_bytes(raw)
    for rel, text in files.items():
        target = ws.root / "ctx" / rel
        target.parent.mkdir(exist_ok=True)
        target.write_text(text, encoding="utf-8")
        if target.parent.name == "contracts" or rel == "task.json":
            target.chmod(0o444)
    if with_source:
        (ws.root / "source").mkdir()


def _source_files(ws: NodeWorkspace) -> list[str]:
    base = ws.root / "source"
    if not base.is_dir():
        return []
    return sorted(
        path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file() and not path.is_symlink()
    )


class ReferenceWorkspaceError(ValueError):
    """The planned evidence cannot be shown intact within the feature's bounds."""


def _check_task_state(ws: NodeWorkspace, state: SpecFeatureState) -> None:
    if state.get("goal") or state.get("review_only"):
        for path in (ws.root, ws.work_dir, ws.result_path, ws.root / "ctx/references", ws.root / "ctx/task.json",
                     review_pin_path(ws), review_pin_path(ws).with_suffix(".tmp")):
            if path.resolve() != path:
                raise ReferenceWorkspaceError("Feature task State must not traverse symlinks")


async def _stage_task_references(ws: NodeWorkspace, ctx: FeatureContext, state: SpecFeatureState) -> None:
    if not (state.get("goal") or state.get("review_only")):
        return
    root = ws.root / "ctx/references"
    root.mkdir()
    contracts = state.get("contract_references")
    items = {item["id"]: item for item in contracts["items"]} if contracts else {}
    external_paths = {item["path"] for item in items.values()}
    raw_pins = state.get("references", [])
    external = {pin["path"] for pin in raw_pins if contracts and pin["commit"] == contracts["commit"]
                and pin["path"] in external_paths}
    if external != external_paths:
        raise ReferenceWorkspaceError("Missing pinned contract reference")
    spec_pins = [pin for pin in raw_pins if not (contracts and pin["commit"] == contracts["commit"] and pin["path"] in external)]
    supplied = {pin["path"] for pin in spec_pins} | items.keys()
    for direction in state.get("directions", []):
        authority = direction["authority"]["path"]
        if authority and authority not in supplied:
            raise ReferenceWorkspaceError(f"Missing planned authority: {authority}")

    total = 0
    for ref in spec_pins:
        path, commit = ref["path"], ref["commit"]
        if (source_pin.clean_relpath(path) != path or ".git" in path.lower().split("/")
                or not (path.startswith("spec/") or (commit == state["base_commit"] and (
                    path == "brief.md" or re.fullmatch(r"(?:directions/D|decisions/ADR|questions/Q)-[1-9][0-9]*\.md", path))))
                or not _FULL_SHA_RE.fullmatch(commit)):
            raise ReferenceWorkspaceError(f"Invalid pinned spec reference: {path}")
        rel = f"{ctx.project}/{path}"
        entry = await _ls_tree_entry(ctx.worktree, commit, rel)
        if not entry or entry[0] not in _REGULAR_GIT_MODES or entry[1] != "blob" or entry[2] != ref["blob"]:
            raise ReferenceWorkspaceError(f"Reference does not match its pinned Git blob: {path}")
        code, size, _ = await _run_git(ctx.worktree, "cat-file", "-s", entry[2])
        if code:
            raise ReferenceWorkspaceError(f"Reference blob could not be read: {path}")
        total += int(size)
        if int(size) > WRITER_REFERENCE_FILE_BYTES or total > WRITER_REFERENCE_TOTAL_BYTES:
            raise ReferenceWorkspaceError(f"Assigned references exceed 128 KiB per file or 1 MiB total: {path}")
        raw = await _git_show(ctx.worktree, commit, rel)
        if raw is None:
            raise ReferenceWorkspaceError(f"Reference blob could not be read: {path}")
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        target.chmod(0o444)
    if contracts:
        from productforge.config import repo_root

        try:
            staged = await asyncio.to_thread(spec_references.stage_contract_references, repo_root(), contracts, root / "contracts")
        except ValueError as exc:
            raise ReferenceWorkspaceError(str(exc)) from exc
        total += sum(path.stat().st_size for path in staged.values())
        if total > WRITER_REFERENCE_TOTAL_BYTES:
            raise ReferenceWorkspaceError("Assigned references exceed 1 MiB total")


def _reference_failure(state: SpecFeatureState, exc: ReferenceWorkspaceError) -> dict:
    return {"status": "scope_violation", "verdict": "fail", "reviews": state["reviews"], "verified_commit": "",
            "summary": "배정된 참조를 정확히 준비할 수 없어 이 기능을 중단했습니다.",
            "findings": [*state.get("carried_findings", []), {"severity": "high", "requirement": "none", "text": str(exc)}]}


async def prepare_workspace(
    ws: NodeWorkspace,
    ctx: FeatureContext,
    state: SpecFeatureState,
    *,
    files: dict[str, str],
    hc: HcClient,
) -> list[str]:
    """Build (or keep) the node workspace and return the evidence files it holds."""
    _check_task_state(ws, state)
    source = dict(state.get("source") or {})
    expected = frozenset(state.get("evidence") or [])
    if await _needs_rebuild(ws, hc):
        await asyncio.to_thread(
            _build_workspace,
            ws,
            work_files=ctx.work_files,
            files=files,
            with_source=bool(source),
            layered=ctx.layered,
        )
        await _stage_task_references(ws, ctx, state)
        if source:
            try:
                await asyncio.to_thread(
                    source_pin.materialize_evidence,
                    source,
                    sorted(expected),
                    ws.root / "source",
                )
            except (ValueError, source_pin.SourceSnapshotError) as exc:
                _fail_fast(exc)
    if not source:
        return []
    actual = await asyncio.to_thread(_source_files, ws)
    if frozenset(actual) != expected:
        # Never attest to the selected set when staging/reconciliation gave the node a different one.
        _fail_fast(ValueError("Workspace source evidence does not match the admitted file set"))
    return actual


# --- Prompt building ----------------------------------------------------------------------


def source_section(state: SpecFeatureState, ws: NodeWorkspace, evidence: list[str]) -> str:
    """The "Target source (pinned)" prompt section; empty when no `source` is pinned."""
    source = state.get("source") or {}
    if not source:
        return ""
    listing = "\n".join(f"- `{item}`" for item in evidence) or "(no evidence file was allowed)"
    roots = ", ".join(f"`{item}`" for item in source.get("paths", []))
    return f"""## Target source (pinned)
- Pinned commit: `{str(source.get('commit', ''))[:12]}`; source roots: {roots}.
- The allowed evidence is copied read-only under `{ws.root}/source/<repo-relative path>`.
- Known evidence files (read these first; no other target-source file exists for you):
{listing}
- Judge claims about the target's current behavior only from these files, never from memory
  and never from a path outside `{ws.root}/source/`. Cite `path:line` as `evidence`.
- List every file you actually used in `"sources"` (repo-relative paths from the list above).
- If the evidence is not enough, put the extra repo-relative paths you would need in
  `"evidence_requests"`. A request never gives you access; keep going with what you have.
"""


def _overview(
    ws: NodeWorkspace,
    ctx: FeatureContext,
    *,
    writable: bool,
    ctx_files: list[str],
    has_source: bool,
    scoped: bool = False,
) -> str:
    if ctx.layered:
        return _layered_overview(
            ws, ctx, writable=writable, ctx_files=ctx_files, has_source=has_source, scoped=scoped
        )
    ctx_lines = "\n".join(f"- `{ws.root}/ctx/{name}`" for name in ctx_files)
    source_line = (
        f"\n- `{ws.root}/source/` target-source evidence (read-only)" if has_source else ""
    )
    return f"""## Working folder
Your working folder is `{ws.root}`. Read and edit only files inside this working folder. Do not
open other features, the Specs repository, Git history or other paths; everything you need is
here. Do not run git; do not launch subagents or extra terminals.
- `{ws.root}/work/{ctx.fid}.md` the feature specification ({"WRITABLE: the only file you may edit" if writable else "READ-ONLY"})
{ctx_lines}{source_line}
- `{ws.root}/result/` the ONLY other place you may write: the result JSON file named below
Feature `{ctx.fid}` owns `{ctx.band_label}` ({ctx.summary}). Every `## REQ-<n>` heading of the
file stays inside that band."""


def _layered_overview(
    ws: NodeWorkspace,
    ctx: FeatureContext,
    *,
    writable: bool,
    ctx_files: list[str],
    has_source: bool,
    scoped: bool,
) -> str:
    ctx_lines = "\n".join(f"- `{ws.root}/ctx/{name}`" for name in ctx_files)
    source_line = (
        f"\n- `{ws.root}/source/` target-source evidence (read-only)" if has_source else ""
    )
    listing = "\n".join(f"  - `{ws.root}/work/{name}`" for name in ctx.work_files)
    if not writable:
        access = "READ-ONLY"
        rules = ""
    elif scoped:
        access = "WRITABLE only at the admitted lines: no other file may change"
        rules = "\nCreate, rename and delete NO file in this scoped run."
    else:
        access = "WRITABLE: the only files you may edit"
        rules = """
You may create, rename or delete files ONLY as `work/details/<name>.md` (`<name>` is lowercase
kebab-case such as `result-format`; no subfolders). Never delete or rename `work/index.md` or
`work/requirements.md`. Leave no other file in `work/` (no notes, backups or temporary files):
one disallowed or empty file rejects your WHOLE edit."""
    return f"""## Working folder
Your working folder is `{ws.root}`. Read and edit only files inside this working folder. Do not
open other features, the Specs repository, Git history or other paths; everything you need is
here. Do not run git; do not launch subagents or extra terminals.
- `{ws.root}/work/` your feature directory ({access}):
{listing}{rules}
{ctx_lines}{source_line}
- `{ws.root}/result/` the ONLY other place you may write: the result JSON file named below
Links in `ctx/contracts.md` to `<name>.md` are the documents in `ctx/contracts/` (read-only).
A link in your feature that points outside the feature directory cannot be opened here; keep it
as it is.
Feature `{ctx.fid}` owns `{ctx.band_label}` ({ctx.summary}). Every `## REQ-<n>` heading lives in
`work/requirements.md` and stays inside that band; no other file has a `## REQ-` heading."""


_LAYER_RULES = """## Layers inside your feature
Your feature is a directory: `index.md` (L2 overview for the owner), `requirements.md`
(REQ/AC/Verify contract) and `details/<name>.md` (concrete facts). Keep each layer to its job:
- `requirements.md`: each AC you write or rewrite states one observable behavior in one or two
  sentences. Concrete values, formats, path lists, source citations, commits and long condition
  tables that you newly add go into `details/<name>.md` (one topic per file), linked from the AC
  or the REQ, also when you add them to an existing AC. Never drop a condition, exception or source.
- `index.md`: keep it consistent with the requirements in friendly, unhurried Korean, following the
  L2 rules (no IDs, paths, commits or numeric limits; one idea per sentence). Update it when the
  feature's behavior changes; otherwise leave it alone. It keeps its link to `requirements.md`.
- `details/`: precise and complete. Every `details/<name>.md` file must be linked from
  `requirements.md` or another `details/` file of this feature (creating new
  `details/<name>.md` files is allowed).
Existing text (what `requirements.md` already holds when you start) stays where it is, even in an
AC you rewrite. Move it into `details/` ONLY under an owner `adjust` directive applied in this run
that asks to separate layers (L3/L4); then move it verbatim or more precise and link it from the
AC or REQ it came from.
"""

_SCOPED_LAYER_RULES = """## Layers inside your feature
Your feature is a directory: `index.md` (L2 overview for the owner), `requirements.md`
(REQ/AC/Verify contract) and `details/<name>.md` (concrete facts). In this scoped run:
- Text you write inside an admitted range follows its file's layer: an AC states one observable
  behavior in one or two sentences; `index.md` is friendly, unhurried Korean without IDs, paths,
  commits or numeric limits; `details/` files are precise and complete.
- Move nothing between files and restructure nothing. Never drop a condition, exception or source.
- If an admitted change makes `index.md` or another file outside the admitted ranges inconsistent,
  leave that file unchanged and say so in `"summary"`.
"""

# Improvement Detail only: existing text changes layer when the owner asks, never on its own.
_LAYER_SEPARATION_RULE = """

### Separating layers (only when an owner adjustment asks)
When a queued owner adjustment (`adjust` direction) that you apply asks to separate layers
(L3/L4), moving text from `requirements.md` into `details/<name>.md` is allowed and is NOT a
forbidden re-structure, within what that directive covers:
- move the text verbatim or make it more precise; never drop a condition, exception or source;
- link each `details/` file from the AC or REQ the text came from;
- keep every `REQ-<n>` and `AC-<n>-<m>` with its `Verify:` in `requirements.md`.
Without such a directive the rule above stands: move no existing text into `details/`; the layer
rules apply only to the text you write or change for the listed work."""

_LAYERED_REVIEW_LINE = (
    "In layered features, check the layers. Two layer checks are advisory: \"one behavior per AC\" "
    "and \"concrete facts in `details/`\". Look at them only in text added or changed in this run "
    "(`ctx/run.diff`) and report them only as non-blocking `low` notes: never `medium` or `high`, "
    "never a reason to fail. Whether `index.md` still matches the requirements is advisory too: "
    "report a stale overview only as a non-blocking `low` note, never `medium` or `high`, never a "
    "reason to fail, and do not count it as a contradiction. The other rules still fail a review "
    "as before (unverifiable AC/Verify, contract or ontology violations, band errors, "
    "contradictions and the like). Also, readability of L1/L2 is advisory: report it only as a "
    "non-blocking note, never as a failing finding."
)

# find_fix fixes what it reports and drops lows, so the advisory layer checks are no issues there.
_LAYERED_FIND_LINE = (
    "In layered features, \"one behavior per AC\" and \"concrete facts in `details/`\" are "
    "advisory, for old and new text alike: report no `high` or `medium` issue only because AC text "
    "packs several behaviors or keeps concrete facts inline. Whether `index.md` still matches the "
    "requirements is advisory too: a stale overview is no `high` or `medium` issue and not a "
    "contradiction; mention it only as a non-blocking note in `\"summary\"`. Also, readability of "
    "L1/L2 is advisory: never report it as a failing finding."
)

_LAYERED_REVIEW_SCOPE = f"""## Layered feature
"The file" in this task means every file of the feature under `work/`: `index.md`,
`requirements.md` and `details/<name>.md`. `ctx/review.diff`, when present, covers all of them,
including added and removed files. The REQ/AC/Verify gate format applies to `requirements.md`.
Text moved between these files must keep every condition, exception and source.
{_LAYERED_REVIEW_LINE}
"""


_NO_SEPARATION_NOTE = (
    "No owner `adjust` directive was applied in this run: move NO existing text into `details/`, "
    "also when a finding or its `replacement` suggests it."
)


def separation_note(project_dir: Path, state: SpecFeatureState) -> str:
    """Which applied adjust directives could let a node after Detail move existing text."""
    applied = merge_unique(
        [
            str(item.get("directive", ""))
            for entry in state.get("node_log", [])
            if entry.get("node") == "detail"
            for item in entry.get("adjustments", [])
            if item.get("status") == "applied"
        ]
    )
    if not applied:
        return _NO_SEPARATION_NOTE
    text, _ = format_adjust_context(project_dir, merge_unique([item.split("/")[0] for item in applied]),
                                    only=set(applied) if state.get("goal") else None)
    return (
        f"Detail applied these owner `adjust` directives in this run: {', '.join(applied)}. Only if "
        "one of THOSE asks to separate layers (L3/L4) may you move existing text, within what it "
        "covers. Otherwise move none, also when a finding or its `replacement` suggests it."
        f"\n\n{text}"
    )


def _language_rules() -> str:
    return f"""## Language and Acceptance Format Rules (parsed by the readiness gate)
- {_KOREAN_SPEC_RULE}
- Every requirement MUST have `- AC-<n>-<m>: <기준>` bullets, each immediately followed by an
  indented `  - Verify: <검증 방법>` bullet (command in backticks with expected outcome, or
  observable behavior).
- Cite ADRs (`ADR-<n>`) and questions (`Q-<n>`) by ID as plain text only."""


def _result_rules(ws: NodeWorkspace, node: str, summary_role: str) -> str:
    return f"""## Result
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to
`{ws.result_path}` matching this exact JSON Schema:

```json
{schema_json(node)}
```

- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless a genuine product ambiguity blocks
  you; if `"needs_human": true`, include at least one blocking question with
  `"raised_by": "{summary_role}"`.
After writing the file(s), stop immediately and reply "Done.".
"""


def _task_rules(state: SpecFeatureState, *, review: bool = False) -> str:
    if state.get("review_only"):
        return ("\n## Review-only task\nRead `ctx/task.json` and check its carried own items even if the diff is empty. "
                "Perform one independent review; no edits or fix loop will follow.\n")
    if not state.get("goal"):
        return ""
    judgement = (
        " Judge each assigned direction's `check` against the references even when the diff is empty. "
        "Compare `ctx/run.diff` with the assignment; report any unassigned behavior change at least `medium`."
        if review else
        " Change nothing outside the assigned directions, directives and own items. Undo an unassigned edit if review found one."
    )
    return (
        "\n## Managed feature task (takes precedence over general role instructions)\n"
        "Read `ctx/task.json`; only the listed work is assigned. `ctx/references/` and `ctx/task.json` are read-only. "
        "Use the owner answer first, then the direction rule, verified predecessor text, base text, and the goal last. "
        "Where a direction's `answer` decides what its rule left open, follow the answer. If that direction has no "
        "listed edits, use the answer and its check to identify only the necessary edits within this feature. "
        "Match references exactly, distinguishing empty, omitted and null. Link to the owning spec path instead "
        "of restating its contract; never link to a workspace copy. Pinned project paths are under `ctx/references/`, "
        "and approved external excerpts are under `ctx/references/contracts/`. Follow no other feature paths."
        f"{judgement}\n"
    )


def build_detail_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    carried: list[dict[str, Any]],
    adjust_text: str,
    decisions_text: str,
    ac_gap: bool,
    evidence: list[str],
    ctx_files: list[str],
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
    verify_reason: str = "",
) -> str:
    adjust_block = (
        f"""## Queued owner adjustments (`adjust` directions, apply to this feature if relevant)
{adjust_text}

Report EVERY directive above in `"adjustments"` with `status`: `applied` (you changed the file
for it), `not_needed` (nothing to change here; say why) or `not_applied` (could not; say why).
"""
        if adjust_text != "(none)"
        else ""
    )
    if scoped_mode:
        admitted = list(scoped_edits or [])
        micro_note = (
            "\n- This is a single-shot `micro` edit followed by ONE independent review with no fix loop; "
            "make the admitted edit exact and complete."
            if scoped_mode == "micro"
            else ""
        )
        verify_block = (
            f"\n### Shared dependency context (read-only)\n{verify_reason}\n"
            if verify_reason
            else ""
        )
        target = (
            "the files under `work/` that their `path` names\n"
            f"(`spec/features/{ctx.fid}/<name>` is `work/<name>`)"
            if ctx.layered
            else f"`work/{ctx.fid}.md`"
        )
        task = f"""## Task: scoped `{scoped_mode}` edit (admitted plan items ONLY)
Apply ONLY the approved edits listed below to {target}.
- Edit ONLY inside the admitted 1-based inclusive line ranges (`start`..`end`, measured against the
  original base file at `scope.base_commit`). Code mechanically rejects any edit outside these
  ranges as a `scope_violation` before commit.
- Preserve existing `CR`/`LF` line endings byte-for-byte on untouched lines; make NO silent or
  unrelated edits.
- Do NOT hunt for new issues, do NOT rewrite untouched text, and do NOT fill unrelated AC/Verify
  gaps outside the admitted ranges.{micro_note}
- If fixing an admitted issue genuinely requires changes outside the admitted ranges or in shared
  contracts/ontology/index/other features, do NOT edit outside scope: report shared changes in
  `"outline_proposals"` (or set `"needs_human": true` with a blocking question if a product
  decision is required).

### Approved admitted edits (JSON)
```json
{_json(admitted)}
```
{verify_block}
Accepted decisions of this feature (binding; do not ask these again):
{decisions_text}"""
        return f"""# Task: Scoped Feature Detail ({ctx.project} / {ctx.fid}, Cycle {state['cycle']}, {scoped_mode})

You are acting as `spec_draft_full` (Detail writer) for ONE feature in a scoped `{scoped_mode}` run.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')), scoped=True)}
- If a change would need the feature list, REQ bands, shared contracts or terminology, do NOT
  write it: return it in `"outline_proposals"` (one sentence each).

{_SCOPED_LAYER_RULES + chr(10) if ctx.layered else ""}{task}

{adjust_block}{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "detail", "spec_draft_full")}"""

    reasons = [item for item in state.get("detail_reasons", []) if item]
    reason_text = "\n".join(f"- {item}" for item in reasons) or "- (none given)"
    if state.get("goal"):
        task = ("## Task: perform the assigned rework\n"
                "Use only the directions, adjust directives and own items in `ctx/task.json` (directive text is in "
                "`ctx/directions.md`). Verify own items against the current files; for every own item report "
                "`applied`, `already_resolved`, `obsolete` or `deferred` in `findings_status`. "
                "Accepted decisions are binding context only, not additional work:\n" + decisions_text)
        if ctx.layered:
            task += _LAYER_SEPARATION_RULE
    elif state.get("first_detail"):
        skeleton = "`requirements.md`" if ctx.layered else "The file"
        facts_home = (
            "in this feature's\n`details/<name>.md` files"
            if ctx.layered
            else "in this feature file"
        )
        task = f"""## Task: first Detail of this feature
{skeleton} is an outline skeleton (REQ headings with one intent line each). Write the behavior,
edge cases, boundary/error flows, `AC-<n>-<m>` and `Verify:` for every requirement of the
feature, from `ctx/contracts.md`, `ctx/ontology.md`, the accepted decisions and the directions
below. Facts about current implementation details (paths, versions, model names, default
values, value lists, test names) belong HERE, {facts_home}, with the source they come
from — never in shared contracts, which you cannot edit anyway."""
    else:
        primary = _json(carried) if carried else "[]"
        secondary = (
            "Some `REQ-<n>` here lack an `AC-<n>-<m>` or a non-empty `  - Verify:`: complete them "
            "(secondary work; do it without touching anything else)."
            if ac_gap
            else "(none)"
        )
        current = "files" if ctx.layered else "file"
        task = f"""## Task: improve the {current} against past findings
{IMPROVEMENT_OPENING}

Why this feature is in scope:
{reason_text}

### Primary work: past findings (JSON) and decisions
First check each finding against the CURRENT {current}: the outline or a merge may have changed the
text since the finding was made. Fix only findings that are still valid, with the minimal
change. Record every finding in `"findings_status"` (`applied`, `already_resolved`, `obsolete`
or `deferred`, with a short note).
```json
{primary}
```
Accepted decisions of this feature (apply the ones the {current} {"do" if ctx.layered else "does"} not yet reflect):
{decisions_text}

### Secondary work: AC/Verify gaps
{secondary}

Do NOT re-inspect, re-structure or rewrite anything that is not listed above."""
        if ctx.layered:
            task += _LAYER_SEPARATION_RULE
    decisions_block = (
        ""
        if not state.get("first_detail")
        else f"""## Accepted owner decisions (binding; do not ask these again)
{decisions_text}
"""
    )
    return f"""# Task: Feature Detail ({ctx.project} / {ctx.fid}, Cycle {state['cycle']})

You are acting as `spec_draft_full` (Detail writer) for ONE feature in ProductForge's
isolated feature loop.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}
- If a change would need the feature list, REQ bands, shared contracts or terminology, do NOT
  write it: return it in `"outline_proposals"` (one sentence each).

{_LAYER_RULES + chr(10) if ctx.layered else ""}{task}
{_task_rules(state)}
{adjust_block}{decisions_block}{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "detail", "spec_draft_full")}"""


def build_find_fix_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    carried: list[dict[str, Any]],
    decisions_text: str,
    evidence: list[str],
    ctx_files: list[str],
    move_note: str = _NO_SEPARATION_NOTE,
    structure: list[dict[str, Any]] | None = None,
) -> str:
    cap = int(state.get("issue_cap") or DEFAULT_ISSUE_CAP)
    subject = "feature files" if ctx.layered else "feature file"
    editable = "the files under `work/`" if ctx.layered else f"`work/{ctx.fid}.md`"
    layer_block = (
        f"{_LAYER_RULES}\n### Moving existing text in this node\n{move_note}\n\n{_LAYERED_FIND_LINE}\n\n"
        if ctx.layered
        else ""
    )
    structure_block = (
        f"""## Structure check failures (found by code in the current files; they block a pass)
Fix every one and report each as a `high` issue.
```json
{_json(structure)}
```

"""
        if structure
        else ""
    )
    return f"""# Task: Find and Fix Feature Issues ({ctx.project} / {ctx.fid}, Cycle {state['cycle']})

You are acting as `spec_feature_fixer`. In this ONE call you inspect the {subject}, report
what you find, and FIX it. You are the only node that searches for new issues; later a separate
reviewer judges your result.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')))}

{_task_rules(state)}{layer_block}{structure_block}## What to check
- Contradictions, missing flows, ambiguous behavior, boundary/error gaps, and untestable
  `AC-<n>-<m>` / `Verify:` criteria in the {subject}.
- Compliance with `ctx/contracts.md`, the terms of `ctx/ontology.md` and this feature's band.
- Findings carried over from earlier cycles (JSON; check they are still valid first):
```json
{_json(carried)}
```

## Issue rules (the code enforces them again)
- Report only `high` and `medium` issues. All highs are always reported; mediums fill the
  remaining places by impact up to {cap} issues in total; lows and pure style or readability
  remarks are dropped.
- Do not raise again what an accepted decision already settles or what is already resolved.
- Give each issue `id`, `severity`, `requirement` (`REQ-<n>` or `none`), `text`, `status` and,
  for claims about current behavior, `evidence` (`path:line`).
- Fix what you can with evidence IN THE SAME CALL, editing only {editable} with the
  smallest change; report such an issue with `"status": "fixed"`. Report an issue you cannot
  or must not fix on your own as `"status": "open"` and leave the text unchanged for it.
- If you find NO high or medium issue, change nothing: an edit without a reported issue is
  discarded.
- A genuine product decision belongs to the owner: set `"needs_human": true` with a blocking
  question instead of guessing.

## Accepted owner decisions (binding; do not ask these again)
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "find_fix", "spec_feature_fixer")}"""


_REVIEW_FULL = """## Review mode: FULL FILE
Judge the whole file: every `REQ-<n>` stays in the band and has complete behavior, exact
`- AC-<n>-<m>:` and concrete `  - Verify:` criteria, consistent with `ctx/contracts.md` and
`ctx/ontology.md`. The listed items below are what the previous steps claim to have handled;
verify them too."""

_REVIEW_DIFF = """## Review mode: DIFF
The file was already judged before. Judge ONLY:
1. whether each enumerated item is really resolved at the place it cites;
2. whether the changed hunks (`ctx/review.diff`, an exact `git diff` of the file; you cannot
   run git) created new defects: a contradiction, damaged markers, a REQ outside the band, a
   violation of `ctx/contracts.md`, or an AC that cannot be verified;
3. the gate format of the WHOLE file, mechanically: markers, REQ band, every requirement has
   AC and Verify;
4. on UNCHANGED text report no new medium/low finding. The one exception is an existing defect
   that breaks the readiness gate or a shared contract: report it as a `high` finding with
   `"kind": "preexisting_high"`."""

_REVIEW_SCOPED_DIFF = """## Review mode: SCOPED DIFF
This is a targeted independent review for a scoped run. Do NOT hunt for new issues on unchanged
text. Judge ONLY:
1. whether EVERY approved plan item below (and in `ctx/scope.json`) is satisfied in the current
   file — check every item EVEN IF `ctx/review.diff` is empty (`no change (empty diff)`);
2. whether the changed hunks (`ctx/review.diff`, an exact `git diff` from the prior verified
   baseline; you cannot run git) introduced regressions: contradictions, damaged markers, a REQ outside the
   band, violations of `ctx/contracts.md` or `ctx/ontology.md`, or unverifiable AC/Verify;
3. whether the file remains consistent with any stated shared dependency / verification reason
   below (and with `ctx/contracts.md` / `ctx/ontology.md`), even if the diff is empty;
4. the readiness-gate format of the WHOLE file, mechanically: exact `REQ`/`AC`/`Verify` markers,
   REQ band, and non-empty AC/Verify for every requirement;
5. outside-scope blockers: on unchanged text outside the admitted edit ranges, do NOT add new
   medium/low findings. If an outside-scope blocker breaks the readiness gate, a shared contract,
   or blocks a plan item/shared dependency, REPORT IT ONLY (as `high` with `"kind": "preexisting_high"`
   or `"gate"`, or `"needs_human": true` with a blocking question) — never expect edits outside the
   admitted scope."""


def build_review_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    mode: str,
    review_num: int,
    items: list[dict[str, Any]],
    items_label: str,
    decisions_text: str,
    diff_stat: str,
    evidence: list[str],
    ctx_files: list[str],
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
    verify_reason: str = "",
    review_only: bool = False,
) -> str:
    budget = _effective_review_budget(state)
    judged = "one feature" if ctx.layered else "one feature file"
    read_only = (
        "it and never pass your own fix: every file under `work/` is read-only for you; you write only the result."
        if ctx.layered
        else "it and never pass your own fix: the whole file is read-only for you; you write only the result."
    )
    location = "the files under `work/`" if ctx.layered else f"`work/{ctx.fid}.md`"
    layer_block = f"{_LAYERED_REVIEW_SCOPE}\n" if ctx.layered else ""
    diff_line = f"\n`ctx/review.diff`: {diff_stat}\n" if mode == "diff" else ""
    if scoped_mode:
        mode_block = (_REVIEW_SCOPED_DIFF if mode == "diff" else
                      "Review the entire selected feature against the approved intent and pinned evidence. "
                      "Check approved plan items as well. Do not review other features, request broader writes, "
                      "or treat missing required evidence as a pass.")
        notes: list[str] = []
        if review_only:
            notes.append(
                "- REVIEW-ONLY child: this feature has NO edit allowance and cannot enter `fix`. "
                "Report any failing check or outside-scope blocker as a finding without expecting edits."
            )
        if scoped_mode == "micro":
            notes.append(
                "- MICRO mode: single independent review with no fix loop; failures are reported "
                "directly and never broaden scope."
            )
        scope_notes = ("\n".join(notes) + "\n") if notes else ""
        verify_section = (
            f"\n## Shared dependency / verification reason\n{verify_reason}\n"
            if verify_reason
            else ""
        )
        boundary_section = (
            f"\n## Approved plan items (admitted scope boundary)\n```json\n{_json(list(scoped_edits or []))}\n```\n"
            if review_num > 1 and scoped_edits
            else ""
        )
        heading = f"# Task: Scoped Feature Specification Review ({ctx.project} / {ctx.fid}, Review {review_num}/{budget}, {scoped_mode})"
        return f"""{heading}

You are acting as `spec_issue_review`, the INDEPENDENT judge of {judged}. You never edit
{read_only}

{_overview(ws, ctx, writable=False, ctx_files=ctx_files, has_source=bool(state.get('source')))}

{layer_block}{mode_block}
{scope_notes}{diff_line}{verify_section}
## {items_label}
```json
{_json(items)}
```
{boundary_section}
## Verdict rules
- `"verdict": "pass"` ONLY when no `high` and no `medium` finding remains. `low` findings
  (readability, wording) never fail a review. Otherwise `"verdict": "fail"` with findings.
- Each finding: `severity`, `requirement` (`REQ-<n>`), `text`, and where possible `kind`
  (`unresolved` | `regression` | `preexisting_high` | `gate`), `evidence` (`path:line` in
  {location} or the pinned source), `expected` (the behavior the spec should state) and
  `replacement` (a replacement text a fixer may apply within admitted ranges only).
- Accepted decisions are binding; do not contradict or re-ask them:
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "feature_review", "spec_issue_review")}"""
    return f"""# Task: Feature Specification Review ({ctx.project} / {ctx.fid}, Review {review_num}/{budget})

You are acting as `spec_issue_review`, the INDEPENDENT judge of {judged}. You never edit
{read_only}

{_overview(ws, ctx, writable=False, ctx_files=ctx_files, has_source=bool(state.get('source')))}

{layer_block}{_REVIEW_DIFF if mode == "diff" else _REVIEW_FULL}
{diff_line}{_task_rules(state, review=True)}
## {items_label}
```json
{_json(items)}
```

## Verdict rules
- `"verdict": "pass"` ONLY when no `high` and no `medium` finding remains. `low` findings
  (readability, wording) never fail a review. Otherwise `"verdict": "fail"` with findings.
- Each finding: `severity`, `requirement` (`REQ-<n>`), `text`, and where possible `kind`
  (`unresolved` | `regression` | `preexisting_high` | `gate`), `evidence` (`path:line` in
  {location} or the pinned source), `expected` (the behavior the spec should state) and
  `replacement` (a replacement text a fixer may apply). Findings are the only thing the next
  fix step sees.
- Accepted decisions are binding; do not contradict or re-ask them:
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "feature_review", "spec_issue_review")}"""


def build_fix_prompt(
    *,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    state: SpecFeatureState,
    findings: list[dict[str, Any]],
    decisions_text: str,
    evidence: list[str],
    ctx_files: list[str],
    fix_round: int,
    scoped_mode: str = "",
    scoped_edits: list[dict[str, Any]] | None = None,
    move_note: str = _NO_SEPARATION_NOTE,
) -> str:
    layer_block = ""
    if ctx.layered:
        layer_block = (
            f"\n{_SCOPED_LAYER_RULES}"
            if scoped_mode
            else f"\n{_LAYER_RULES}\n### Moving existing text in this node\n{move_note}\n"
        )
    scope_block = ""
    if scoped_mode:
        scope_block = f"""
## Admitted edit scope (strict `{scoped_mode}` boundary)
- Edit ONLY inside the admitted 1-based inclusive line ranges below (measured cumulatively against
  the original base file at `scope.base_commit`, also in `ctx/scope.json`).
- Preserve existing `CR`/`LF` line endings byte-for-byte on untouched lines; make NO silent or
  unrelated edits. Code mechanically rejects any cumulative edit outside these ranges as a
  `scope_violation` before commit.
- Do NOT attempt to fix outside-scope blockers by editing outside the admitted ranges; leave
  untouched lines unchanged (or set `"needs_human": true` with a blocking question if an owner
  decision is required).
```json
{_json(list(scoped_edits or []))}
```
"""
    return f"""# Task: Fix Review Findings ({ctx.project} / {ctx.fid}, Fix {fix_round}/{state['review_budget']})

You are acting as `spec_feature_fixer`. Resolve ONLY the open reviewer findings below. Do not
look for new issues, do not improve anything else, and keep every change minimal: each finding
that carries a `replacement` may be applied as given when it is right.

{_overview(ws, ctx, writable=True, ctx_files=ctx_files, has_source=bool(state.get('source')), scoped=bool(scoped_mode))}
{layer_block}{scope_block}{_task_rules(state)}
## Open reviewer findings (the only work)
```json
{_json(findings)}
```

## Accepted owner decisions (binding; do not ask these again)
{decisions_text}

{source_section(state, ws, evidence)}
{_language_rules()}

{_result_rules(ws, "fix", "spec_feature_fixer")}
- List what you addressed in `"addressed"` (requirement or finding summaries)."""


# --- Provider node runner -----------------------------------------------------------------


def _admitted_executor(state: SpecFeatureState, role: str) -> str | None:
    bindings = state.get("role_bindings")
    return bindings[role][0] if bindings is not None else None



# --- Review pin: a result is only adoptable for the exact inputs it was launched with ------


def review_pin(
    ctx: FeatureContext,
    *,
    mode: str,
    diff_base: str,
    files: dict[str, str],
    extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    """The reviewed HEAD and a digest of everything the reviewer is shown."""
    payload: dict[str, Any] = {
        "feature": (
            {name: raw.decode("utf-8") for name, raw in ctx.tree.items()}
            if ctx.layered
            else ctx.feature_text
        ),
        "mode": mode,
        "diff_base": diff_base,
        "ctx": files,
    }
    if extra:
        payload["extra"] = extra
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return {"head": ctx.head, "digest": "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()}


def review_pin_path(ws: NodeWorkspace) -> Path:
    """Trusted record beside (never inside) the working folder."""
    return ws.root.parent / f"{ws.node}_r{ws.round_num}.pin.json"


def _read_pin(path: Path) -> dict[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


async def bind_review_pin(ws: NodeWorkspace, pin: dict[str, str], *, harness: str, hc: HcClient, root: Path | None) -> bool:
    """Record `pin` before launch; drop any result, pane or workspace left by a different pin.

    Returns True when stale leftovers were discarded so the node relaunches from scratch.
    A leftover without a pin record cannot be proven to belong to these inputs and is dropped too.
    """
    path = review_pin_path(ws)
    if _read_pin(path) == pin:
        return False
    stale = ws.root.exists() or ws.result_path.exists() or await hc.get(ws.pane) is not None
    if stale:
        await cleanup_pane(hc, ws.pane)
        pf_slots.release_slot(harness, ws.pane, root=root)
        await asyncio.to_thread(shutil.rmtree, ws.root, True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pin, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return stale


async def _run_node(
    state: SpecFeatureState,
    ctx: FeatureContext,
    ws: NodeWorkspace,
    *,
    node: str,
    prompt: str,
    hc: HcClient,
    root: Path | None,
) -> dict[str, Any]:
    role = NODE_ROLES[node]
    return await run_interactive_node(
        role=role,
        node=node,
        prompt=prompt,
        result_path=ws.result_path,
        workflow_id=state["workflow_id"],
        round_num=ws.round_num,
        cwd=ws.root,
        run_dir=state_run_dir(state["workflow_id"], root=root),
        project=ctx.project,
        hc=hc,
        check_files=False,
        slot=True,
        slot_root=root,
        executor_ref=_admitted_executor(state, role),
        role_bindings=state.get("role_bindings"),
    )


def _log_entry(
    state: SpecFeatureState, ws: NodeWorkspace, node: str, role: str, **extra: Any
) -> dict[str, Any]:
    return {
        "node": node,
        "role": role,
        "round": ws.round_num,
        "pane": ws.pane,
        "attempt": _attempt(),
        "result_path": str(ws.result_path),
        **extra,
    }


def _ctx_file_names(files: dict[str, str]) -> list[str]:
    return sorted(files)


def _base_files(ctx: FeatureContext, state: SpecFeatureState) -> dict[str, str]:
    files = {
        "contracts.md": ctx.contracts_text,
        "feature.json": _json(
            {
                "id": ctx.fid,
                "band": ctx.band_label,
                "summary": ctx.summary,
                "requirements": ctx.requirements,
                "reasons": list(state.get("detail_reasons", [])),
            }
        ),
    }
    if ctx.ontology_text.strip():
        files["ontology.md"] = ctx.ontology_text
    for name, text in ctx.contract_details.items():
        files[f"contracts/{name}"] = text
    if state.get("goal") or state.get("review_only"):
        directives = list(state.get("directives", []))
        files["task.json"] = _json({"goal": state.get("goal", ""), "review_only": bool(state.get("review_only")),
                                    "directions": state.get("directions", []), "directives": directives,
                                    "own_items": state.get("carried_findings", []), "base_commit": state["base_commit"],
                                    "references": state.get("references", []),
                                    **({"contract_references": state["contract_references"]} if state.get("contract_references") else {})})
        if directives:
            files["directions.md"], _ = format_adjust_context(
                ctx.worktree / ctx.project, list(state.get("adjustments", [])), only=set(directives),
            )
    return files


def _questions_after(
    state: SpecFeatureState, res: dict[str, Any], role: str
) -> list[dict[str, Any]]:
    return [*state.get("questions", []), *_normalize_questions(res.get("questions", []), role)]


def _used_sources(res: dict[str, Any], given: list[str]) -> list[str]:
    allowed = set(given)
    return [item for item in merge_unique(list(res.get("sources", []))) if item in allowed]


# --- The four nodes -----------------------------------------------------------------------


async def run_feature_detail(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Detail one feature (`spec_draft_full`): first write-up, improvement mode, or scoped edit."""
    try:
        ctx = await load_context(state)
        project_dir = ctx.worktree / ctx.project
        adjust_text, directive_ids = format_adjust_context(project_dir, list(state.get("adjustments", [])),
                                                          only=set(state.get("directives", [])) if state.get("goal") else None)
        decisions_text = format_decisions_context(project_dir, list(state.get("decisions", [])), ctx.band)
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        verify_reason = ""
        if scoped_mode:
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
            if not scoped_edits:
                raise ValueError(f"Scoped detail for {ctx.fid!r} has no admitted edits")
            verify_reason = feature_verify_reason(state["scope"], ctx.fid)
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "detail", 1, root=root)
    if scoped_mode:
        carried: list[dict[str, Any]] = []
        ac_gap = False
        files = {
            **_base_files(ctx, state),
            "directions.md": adjust_text,
            "decisions.md": decisions_text,
            "scope.json": _json(
                {
                    "mode": scoped_mode,
                    "base_commit": scope_base,
                    "edits": scoped_edits,
                    "verify_reason": verify_reason,
                }
            ),
        }
    else:
        carried = feature_carried(list(state.get("carried_findings", [])), ctx.fid)
        ac_gap = specs.feature_text_has_ac_gap(ctx.feature_text) or any(
            AC_GAP_REASON in reason for reason in state.get("detail_reasons", [])
        )
        files = {
            **_base_files(ctx, state),
            "directions.md": adjust_text,
            "decisions.md": decisions_text,
            "findings.json": _json(carried),
        }
    try:
        evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    except ReferenceWorkspaceError as exc:
        return _reference_failure(state, exc)
    prompt = build_detail_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        carried=carried,
        adjust_text=adjust_text,
        decisions_text=decisions_text,
        ac_gap=ac_gap,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
        verify_reason=verify_reason,
    )
    res = await _run_node(state, ctx, ws, node="detail", prompt=prompt, hc=hc_client, root=root)
    adjustment_status, adjustment_entries = aggregate_adjustments(
        directive_ids, list(res.get("adjustments", []))
    )
    findings_status = [
        {
            "feature": ctx.fid,
            "requirement": str(item["requirement"]),
            "status": str(item["status"]),
            "note": str(item["note"]),
        }
        for item in res.get("findings_status", [])
    ]
    proposals = merge_unique(list(res.get("outline_proposals", [])))
    return {
        "workspace": str(ws.root),
        "discard_edit": False,
        "detail_ran": True,
        "detail_summary": str(res["summary"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_draft_full"),
        "outline_proposals": proposals,
        "findings_status": findings_status,
        "adjustment_status": adjustment_status,
        "adjustment_reasons": {item["directive"]: item["reason"] for item in adjustment_entries},
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "detail",
                "spec_draft_full",
                needs_human=bool(res["needs_human"]),
                outline_proposals=len(proposals),
                adjustments=adjustment_entries,
            ),
        ],
    }


async def feature_detail_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `detail`."""
    return await run_feature_detail(state)


async def run_feature_find_fix(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Find issues once and fix them in the same call (`spec_feature_fixer`)."""
    try:
        if is_scoped(state) or state.get("review_only") or (state.get("goal") and state.get("review_baseline")):
            raise ValueError("find_fix is not permitted for this feature task")
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
        move_note = separation_note(ctx.worktree / ctx.project, state) if ctx.layered else ""
    except ValueError as exc:
        _fail_fast(exc)
        raise
    structure = await structure_findings(ctx, str(state["base_commit"]), state.get("references", ()))
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "find_fix", 1, root=root)
    carried = feature_carried(list(state.get("carried_findings", [])), ctx.fid)
    files = {
        **_base_files(ctx, state),
        "decisions.md": decisions_text,
        "findings.json": _json([*structure, *carried]),
    }
    try:
        evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    except ReferenceWorkspaceError as exc:
        return _reference_failure(state, exc)
    prompt = build_find_fix_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        carried=carried,
        decisions_text=decisions_text,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        move_note=move_note,
        structure=structure,
    )
    res = await _run_node(state, ctx, ws, node="find_fix", prompt=prompt, hc=hc_client, root=root)
    reported = list(res["issues"])
    issues, dropped = apply_issue_cap(reported, int(state.get("issue_cap") or DEFAULT_ISSUE_CAP))
    return {
        "workspace": str(ws.root),
        "issues": issues,
        # With no high/medium issue the node must not edit: the commit step discards an edit.
        "discard_edit": not issues,
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_feature_fixer"),
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "find_fix",
                "spec_feature_fixer",
                issue_count=len(issues),
                reported=len(reported),
                dropped=dropped,
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }


async def feature_find_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `find_fix`."""
    return await run_feature_find_fix(state)


async def _build_review_diff(
    ctx: FeatureContext, diff_base: str
) -> tuple[str, str] | None:
    """Return (diff text with workspace paths, short stat) or None when it cannot be computed."""
    if not await _commit_exists(ctx.worktree, diff_base):
        return None
    # A layered feature is a directory: show added and removed files in full, whatever Git config says.
    options = ["--no-renames"] if ctx.layered else []
    code, out, _ = await _run_git(
        ctx.worktree, "diff", "--no-color", "--no-ext-diff", *options, diff_base, ctx.head, "--", ctx.rel
    )
    if code != 0:
        return None
    text = _decode_diff(out).replace(ctx.rel, "work/" if ctx.layered else f"work/{ctx.fid}.md")
    added = sum(1 for line in text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in text.splitlines() if line.startswith("-") and not line.startswith("---"))
    stat_line = f"+{added} -{removed} lines" if text.strip() else "no change (empty diff)"
    return text, stat_line


def _decode_diff(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


async def run_feature_review(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Judge the committed HEAD in full-file, diff, or scoped diff mode (`spec_issue_review`, read-only)."""
    review_num = int(state["reviews"]) + 1
    try:
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        verify_reason = ""
        if scoped_mode:
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
            verify_reason = feature_verify_reason(state["scope"], ctx.fid)
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "feature_review", review_num, root=root)

    mode = "full"
    diff_text = ""
    diff_stat = ""
    review_only = False
    if scoped_mode:
        first_full = review_num == 1 and state.get("first_scoped_review", False)
        diff_base = "" if first_full else str(state.get("review_baseline") or scope_base)
        if not first_full:
            computed = await _build_review_diff(ctx, diff_base)
            if computed is None:
                _fail_fast(ValueError(f"Scoped review baseline {diff_base!r} is unavailable"))
            mode = "diff"
            diff_text, diff_stat = computed
        review_only = not scoped_edits
        items = scoped_edits if review_num == 1 else _reviewer_items(state.get("findings", []))
        items_label = (
            "Approved plan items for this feature (verify each even if the diff is empty)"
            if review_num == 1
            else "Open findings of your previous review (verify each at its place)"
        )
        files = {
            **_base_files(ctx, state),
            "decisions.md": decisions_text,
            "findings.json": _json(items),
            "scope.json": _json(
                {
                    "mode": scoped_mode,
                    "base_commit": scope_base,
                    "review_only": review_only,
                    "review_baseline": diff_base,
                    "can_fix": can_enter_fix(state),
                    "edits": scoped_edits,
                    "verify_reason": verify_reason,
                }
            ),
            **({"review.diff": diff_text} if mode == "diff" else {}),
        }
    else:
        diff_base = str(state.get("diff_base", ""))
        if diff_base:
            computed = await _build_review_diff(ctx, diff_base)
            if computed is not None:
                mode = "diff"
                diff_text, diff_stat = computed
        items = (
            list(state.get("issues", [])) if review_num == 1 else _reviewer_items(state.get("findings", []))
        )
        items_label = (
            "Issues reported and handled by the find+fix step (verify each at its place)"
            if review_num == 1
            else "Open findings of your previous review (verify each at its place)"
        )
        files = {
            **_base_files(ctx, state),
            "decisions.md": decisions_text,
            "findings.json": _json(items),
        }
        if mode == "diff":
            files["review.diff"] = diff_text
    if review_num == 1 and (state.get("goal") or state.get("review_only")):
        items = [*state.get("carried_findings", []), *items]
        items_label = "Assigned own items and reported issues (verify each against the current files)"
        files["findings.json"] = _json(items)
    if ctx.layered or state.get("goal"):
        # The layer and assignment checks cover only what this run added or changed.
        this_run = await _build_review_diff(ctx, str(state["base_commit"]))
        if this_run is None:
            _fail_fast(ValueError(f"Run base commit {state['base_commit']!r} cannot be diffed"))
        files["run.diff"] = this_run[0]
    pin_extra = (
        {"source": dict(state.get("source") or {}), "evidence": list(state.get("evidence") or [])}
        if scoped_mode and state.get("source")
        else None
    )
    pin = review_pin(ctx, mode=mode, diff_base=diff_base, files=files, extra=pin_extra)
    role = NODE_ROLES["feature_review"]
    executor_ref = _admitted_executor(state, role)
    if executor_ref is None:
        executor_ref = pf_executors.select(pf_executors.load_registry().roles[role]).ref
    try:
        _check_task_state(ws, state)
        await bind_review_pin(ws, pin, harness=executor_ref.split(":", 1)[0], hc=hc_client, root=root)
        evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    except ReferenceWorkspaceError as exc:
        return _reference_failure(state, exc)
    prompt = build_review_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        mode=mode,
        review_num=review_num,
        items=items,
        items_label=items_label,
        decisions_text=decisions_text,
        diff_stat=diff_stat,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
        verify_reason=verify_reason,
        review_only=review_only,
    )
    res = await _run_node(state, ctx, ws, node="feature_review", prompt=prompt, hc=hc_client, root=root)
    structure = await structure_findings(ctx, str(state["base_commit"]), state.get("references", ()))
    verdict = "fail" if structure else str(res["verdict"])
    findings = [*res["findings"], *structure]
    summary = (
        f"문서 구조 검사에서 {len(structure)}건이 실패해 통과하지 않았습니다."
        if structure
        else str(res["summary"])
    )

    questions = _questions_after(state, res, "spec_issue_review")
    update: dict[str, Any] = {
        "workspace": str(ws.root),
        "reviews": review_num,
        "verdict": verdict,
        "findings": findings,
        "summary": summary,
        "needs_human": bool(res["needs_human"]),
        "questions": questions,
        "reviewed_commit": pin["head"],
        "review_modes": [*state.get("review_modes", []), mode],
        # The commit the loop's full review examined is the base of every later diff.
        "diff_base": pin["head"] if mode == "full" else diff_base,
        "verified_commit": pin["head"] if verdict == "pass" else "",
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "review",
                "spec_issue_review",
                mode=mode,
                verdict=verdict,
                finding_count=len(findings),
                reviewed_commit=pin["head"],
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }
    # The review's `work/` stays unchanged except `result/`; tampering is still a violation.
    touched = _review_tampered(ws, ctx)
    if touched:
        update["status"] = "scope_violation"
        update["verdict"] = "fail"
        update["verified_commit"] = ""
        update["findings"] = [
            *update["findings"],
            {
                "severity": "high",
                "requirement": "none",
                "text": f"Scope violation in review: the read-only workspace changed: {', '.join(touched)}",
            },
        ]
        update["summary"] = "검토 중 읽기 전용 작업 공간이 바뀌어 범위 위반으로 중단했습니다."
    return update


def _review_tampered(ws: NodeWorkspace, ctx: FeatureContext) -> list[str]:
    """Names in the review `work/` directory that differ from the committed file(s)."""
    if ctx.layered:
        found, violations = _inspect_work_tree(ws.work_dir)
        changed = [
            name for name in sorted({*found, *ctx.tree}) if found.get(name) != ctx.tree.get(name)
        ]
        return merge_unique(violations, changed)
    names = sorted(entry.name for entry in os.scandir(ws.work_dir)) if ws.work_dir.is_dir() else []
    bad = [name for name in names if name != f"{ctx.fid}.md"]
    target = ws.work_dir / f"{ctx.fid}.md"
    try:
        same = target.read_bytes() == ctx.feature_bytes and not target.is_symlink()
    except OSError:
        same = False
    if not same:
        bad.append(f"{ctx.fid}.md")
    return bad


async def feature_review_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `review`."""
    return await run_feature_review(state)


async def run_feature_fix(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Fix only the open reviewer findings (`spec_feature_fixer`)."""
    fix_round = max(1, int(state["reviews"]))
    try:
        if state.get("review_only"):
            raise ValueError("fix is not permitted in a review-only task")
        ctx = await load_context(state)
        decisions_text = format_decisions_context(
            ctx.worktree / ctx.project, list(state.get("decisions", [])), ctx.band
        )
        scoped_mode = scope_mode(state)
        scoped_edits: list[dict[str, Any]] = []
        scope_base = ""
        if scoped_mode:
            if not can_enter_fix(state):
                raise ValueError(
                    f"fix is not permitted for {ctx.fid!r} in {scoped_mode} scope without edit allowance"
                )
            scoped_mode, scope_base = _validate_scope_plan(
                state["scope"], feature=ctx.fid, project=ctx.project
            )
            scoped_edits = feature_scope_edits(state["scope"], ctx.fid, ctx.project)
        move_note = separation_note(ctx.worktree / ctx.project, state) if ctx.layered else ""
    except ValueError as exc:
        _fail_fast(exc)
        raise
    hc_client = hc or HcClient()
    ws = node_workspace(state["workflow_id"], "fix", fix_round, root=root)
    findings = list(state.get("findings", []))
    files = {
        **_base_files(ctx, state),
        "decisions.md": decisions_text,
        "findings.json": _json(findings),
    }
    if scoped_mode:
        files["scope.json"] = _json(
            {
                "mode": scoped_mode,
                "base_commit": scope_base,
                "edits": scoped_edits,
            }
        )
    try:
        evidence = await prepare_workspace(ws, ctx, state, files=files, hc=hc_client)
    except ReferenceWorkspaceError as exc:
        return _reference_failure(state, exc)
    prompt = build_fix_prompt(
        ctx=ctx,
        ws=ws,
        state=state,
        findings=findings,
        decisions_text=decisions_text,
        evidence=evidence,
        ctx_files=_ctx_file_names(files),
        fix_round=fix_round,
        scoped_mode=scoped_mode,
        scoped_edits=scoped_edits,
        move_note=move_note,
    )
    res = await _run_node(state, ctx, ws, node="fix", prompt=prompt, hc=hc_client, root=root)
    return {
        "workspace": str(ws.root),
        "discard_edit": False,
        "addressed": list(res.get("addressed", [])),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _questions_after(state, res, "spec_feature_fixer"),
        "sources": merge_unique(list(state.get("sources", [])), _used_sources(res, evidence)),
        "evidence_requests": merge_unique(
            list(state.get("evidence_requests", [])), list(res.get("evidence_requests", []))
        ),
        "results_dir": str(ws.result_path.parent),
        "node_log": [
            *state.get("node_log", []),
            _log_entry(
                state,
                ws,
                "fix",
                "spec_feature_fixer",
                files=[f"{ctx.rel}"],
                addressed=list(res.get("addressed", [])),
                needs_human=bool(res["needs_human"]),
            ),
        ],
    }


async def feature_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `fix`."""
    return await run_feature_fix(state)


# --- Trusted copy-back and commit ---------------------------------------------------------


def _read_work_file(path: Path, name: str) -> tuple[bytes | None, str]:
    """Return (content, "") for an acceptable Markdown file, else (None, violation)."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        return None, f"{name} (not a regular file)"
    if info.st_size > MAX_FEATURE_BYTES:
        return None, f"{name} (larger than {MAX_FEATURE_BYTES} bytes)"
    content = path.read_bytes()
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None, f"{name} (not UTF-8)"
    if not text.strip():
        return None, f"{name} (empty)"
    return content, ""


def _inspect_work_dir(work: Path, fid: str) -> tuple[bytes | None, list[str]]:
    """Return (content of work/<fid>.md or None, violations) without following symlinks."""
    expected = f"{fid}.md"
    if work.is_symlink() or not work.is_dir():
        return None, [str(work.name) + "/"]
    names = sorted(entry.name for entry in os.scandir(work))
    violations = [name for name in names if name != expected]
    if expected not in names:
        violations.append(f"{expected} (missing)")
        return None, violations
    content, violation = _read_work_file(work / expected, expected)
    if violation:
        violations.append(violation)
    return content, violations


def _inspect_work_tree(work: Path) -> tuple[dict[str, bytes], list[str]]:
    """Layered `work/`: (allowed files by relative path, violations) without following symlinks."""
    if work.is_symlink() or not work.is_dir():
        return {}, [str(work.name) + "/"]
    entries: list[tuple[str, Path]] = []
    for entry in os.scandir(work):
        if entry.name == "details" and entry.is_dir(follow_symlinks=False):
            entries.extend((f"details/{child.name}", Path(child.path)) for child in os.scandir(entry.path))
        else:
            entries.append((entry.name, Path(entry.path)))
    files: dict[str, bytes] = {}
    violations: list[str] = []
    for name, path in sorted(entries):
        if not _is_layered_feature_file(name):
            violations.append(name)
            continue
        content, violation = _read_work_file(path, name)
        if violation:
            violations.append(violation)
        else:
            assert content is not None
            files[name] = content
    seen = {name for name, _ in entries}
    violations.extend(f"{name} (missing)" for name in _LAYERED_REQUIRED if name not in seen)
    return files, violations


def _write_atomic(path: Path, content: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


def _apply_feature_tree(directory: Path, files: dict[str, bytes]) -> None:
    """Make the worktree's feature directory hold exactly `files` (idempotent)."""
    details = directory / "details"
    for path in (directory.parent.parent, directory.parent, directory, details):
        if path.is_symlink():
            raise RuntimeError(f"Feature worktree path is a symbolic link: {path}")
    existing = [path for path in directory.iterdir() if path != details]
    if details.is_dir():
        existing.extend(details.iterdir())
    for path in existing:
        # Git does not see an empty directory, so one may linger; it holds nothing to remove.
        if path.is_dir() and not path.is_symlink():
            continue
        if path.relative_to(directory).as_posix() not in files:
            path.unlink()
    for name, content in files.items():
        target = directory / name
        target.parent.mkdir(exist_ok=True)
        if target.is_symlink() or not target.is_file() or target.read_bytes() != content:
            _write_atomic(target, content)


async def _check_tree_scope(
    wt: Path,
    project: str,
    feature: str,
    scope: Mapping[str, Any],
    files: dict[str, bytes],
) -> tuple[list[str], str]:
    """Layered scoped check against `scope.base_commit`: (violating files, detail)."""
    _, scope_base = _validate_scope_plan(scope, feature=feature, project=project)
    if not await _commit_exists(wt, scope_base):
        raise ValueError(f"Scope base_commit does not exist in {wt}: {scope_base}")
    base = await _feature_tree(wt, scope_base, project, feature)
    prefix = f"spec/{specs.feature_paths_prefix('layered', feature)}"
    edits: dict[str, list[dict[str, Any]]] = {}
    for item in feature_scope_edits(scope, feature, project):
        path = str(item["path"]).removeprefix(f"{project}/")
        if not path.startswith(prefix) or path[len(prefix) :] not in base:
            raise ValueError(f"{path} does not exist at scope base_commit {scope_base[:12]}")
        edits.setdefault(path[len(prefix) :], []).append(item)
    for name in sorted({*base, *files}):
        before, after = base.get(name), files.get(name)
        if before is None or after is None:
            return [name], f"{name} was {'created' if before is None else 'removed'} in a scoped run"
        if name not in edits:
            if before != after:
                return [name], f"no admitted edits for {name}"
            continue
        try:
            _check_text_scope(before.decode("utf-8"), after.decode("utf-8"), edits[name])
        except ValueError as exc:
            return [name], f"{name}: {exc}"
    return [], ""


async def _commit_feature_tree(
    wt: Path,
    project: str,
    feature: str,
    *,
    message: str,
    workspace: Path,
    discard: bool,
    scope: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Layered copy-back: only `spec/features/<fid>/` may be written, added to or deleted from."""
    directory = f"{project}/spec/features/{feature}"
    head_before = await head_commit(wt)
    unchanged: dict[str, Any] = {
        "committed": False,
        "scope_violation": False,
        "violating_files": [],
        "commit": head_before,
        "changed": False,
        "discarded": False,
    }

    files, violations = await asyncio.to_thread(_inspect_work_tree, workspace / "work")
    allowed = {"allowed_paths": list(_LAYERED_ALLOWED)}
    if violations:
        return {**unchanged, **allowed, "scope_violation": True, "violating_files": violations}

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    # Dirty allowed feature files are an interrupted earlier copy; anything else is foreign.
    stray = sorted(
        path
        for path in _parse_porcelain_z(status_raw)
        if not (path.startswith(f"{directory}/") and _is_layered_feature_file(path[len(directory) + 1 :]))
    )
    if stray:
        raise RuntimeError(f"Feature worktree {wt} has unexpected changes: {', '.join(stray)}")

    if scope:
        violating, detail = await _check_tree_scope(wt, project, feature, scope, files)
        if violating:
            return {**_scope_violation_commit_result(head_before, feature, detail, violating), **allowed}

    changed = await _feature_tree(wt, head_before, project, feature) != files
    if discard or not changed:
        return {**unchanged, "changed": changed, "discarded": discard and changed}

    await asyncio.to_thread(_apply_feature_tree, wt / directory, files)
    # `-A` stages deletions too; the status check above limits what the directory can contribute.
    code, out, err = await _run_git(wt, "add", "-A", "--", directory)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
    commit = await head_commit(wt)
    if await _feature_tree(wt, commit, project, feature) != files:
        raise RuntimeError(f"Committed {directory}/ differs from the node's work/ in {wt}")
    return {
        **unchanged,
        "committed": True,
        "commit": commit,
        "changed": True,
        "sha256": _sha(_json({name: _sha(raw) for name, raw in sorted(files.items())}).encode("utf-8")),
    }


async def commit_feature_spec_changes(
    worktree: str | Path,
    project: str,
    feature: str,
    *,
    node: str,
    cycle: int,
    round_num: int = 0,
    workspace: str | Path,
    discard: bool = False,
    scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify the writable directory, copy `work/<fid>.md` into the feature worktree and commit.

    When HEAD of the feature worktree is `layered`, `work/` is the whole feature directory and
    files under `spec/features/<fid>/` are written, added and deleted to match it.

    In scoped runs (`focused` / `micro`), also mechanically validates the cumulative staged text
    against the Git blob at `scope['base_commit']` via `spec_boundary.check_text_scope` BEFORE
    copying to the feature worktree or committing, preserving exact CR/LF bytes with no silent edits.

    `discard` checks scope but copies nothing (a find+fix edit without a reported issue). A
    retry after a crash is idempotent: an identical file produces no second commit.
    """
    validate_project_id(project)
    _validate_feature_id(feature)
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Feature worktree does not exist: {wt}")
    rel = f"{project}/spec/features/{feature}.md"
    head_before = await head_commit(wt)
    message = f"spec({project}): {node} {feature} c{cycle}" + (f" r{round_num}" if round_num else "")
    if await _layout_at(wt, head_before, project) == "layered":
        return await _commit_feature_tree(
            wt,
            project,
            feature,
            message=message,
            workspace=Path(workspace),
            discard=discard,
            scope=scope,
        )

    content, violations = await asyncio.to_thread(_inspect_work_dir, Path(workspace) / "work", feature)
    if violations:
        return {
            "committed": False,
            "scope_violation": True,
            "violating_files": violations,
            "commit": head_before,
            "changed": False,
            "discarded": False,
        }

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    stray = sorted(path for path in _parse_porcelain_z(status_raw) if path != rel)
    if stray:
        raise RuntimeError(f"Feature worktree {wt} has unexpected changes: {', '.join(stray)}")

    assert content is not None
    if scope:
        _, scope_base = _validate_scope_plan(scope, feature=feature, project=project)
        if not await _commit_exists(wt, scope_base):
            raise ValueError(f"Scope base_commit does not exist in {wt}: {scope_base}")
        base_bytes = await _git_show(wt, scope_base, rel)
        if base_bytes is None:
            raise ValueError(f"{rel} does not exist at scope base_commit {scope_base[:12]}")
        try:
            before_text = base_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"{rel} at scope base_commit {scope_base[:12]} is not valid UTF-8"
            ) from exc
        after_text = content.decode("utf-8")
        edits_for_path = feature_scope_edits(scope, feature, project)
        if not edits_for_path and content != base_bytes:
            return _scope_violation_commit_result(
                head_before, feature, f"no admitted edits for {feature}.md"
            )
        try:
            _check_text_scope(before_text, after_text, edits_for_path)
        except ValueError as exc:
            return _scope_violation_commit_result(head_before, feature, str(exc))

    current = await _git_show(wt, "HEAD", rel)
    changed = current != content
    if discard:
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": head_before,
            "changed": changed,
            "discarded": changed,
        }
    if not changed:
        # Nothing new; clean up an interrupted earlier copy of identical content.
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": head_before,
            "changed": False,
            "discarded": False,
        }

    await asyncio.to_thread(_write_atomic, wt / rel, content)
    code, out, err = await _run_git(wt, "add", "--", rel)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
    return {
        "committed": True,
        "scope_violation": False,
        "violating_files": [],
        "commit": await head_commit(wt),
        "changed": True,
        "discarded": False,
        "sha256": _sha(content),
    }


@activity.defn(name="v2_commit_feature_spec")
async def commit_feature_spec_activity(params: CommitFeatureSpecInput) -> dict[str, Any]:
    """Temporal Activity: copy back one node's feature file(s) and commit."""
    try:
        return await commit_feature_spec_changes(
            params.worktree,
            params.project,
            params.feature,
            node=params.node,
            cycle=params.cycle,
            round_num=params.round,
            workspace=params.workspace,
            discard=params.discard,
            scope=params.scope,
        )
    except ValueError as exc:
        _fail_fast(exc)
        raise


@activity.defn(name="v2_update_feature_source_map")
async def update_feature_source_map_activity(params: FeatureSourceMapInput) -> dict[str, Any]:
    """Temporal Activity: refresh the feature's source map with the files the nodes used."""
    try:
        record = await asyncio.to_thread(
            source_pin.update_source_map,
            params.project,
            params.feature,
            params.source,
            params.used_paths,
            updated_by=params.updated_by,
        )
    except (ValueError, source_pin.SourceSnapshotError) as exc:
        _fail_fast(exc)
        raise
    return {"paths": len(record.get("paths", []))}
