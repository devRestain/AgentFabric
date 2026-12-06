"""Temporal Activity implementations for ProductForge revision 2 SPEC workflows."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

from productforge import source_pin, spec_scope
from productforge.config import repo_root
from productforge.config import results_dir as state_results_dir
from productforge.config import run_dir as state_run_dir
from productforge.config import validate_project_id
from productforge.git_ops import (
    abort_merge,
    ensure_task_worktree,
    head_commit,
    merge_head,
    merge_task_branch,
    resolve_commit,
)
from productforge.hc_client import HcClient, make_pane_name, run_interactive_node
from productforge.models import SpecFeatureState
from productforge.schemas import _validate_writer_files, schema_json
from productforge.spec_feature_graph import (
    CommitFeatureSpecInput,
    CommitV2RecordsInput,
    CommitV2SpecInput,
    DetailActivityInput,
    EnsureFeatureWorktreeInput,
    IntegratedReviewActivityInput,
    MarkDirectionsInput,
    MergePassedFeaturesInput,
    OutlineActivityInput,
    OutlineCheckInput,
    PrepareCycleInput,
    ReadinessGateV2Input,
    RenderStatusInput,
    WriteCycleRecordInput,
    WriteQuestionsInput,
)

_FEATURE_ID_RE = re.compile(r"\A[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")

_KOREAN_SUMMARY_RULE = (
    'Set `"summary"` to Korean (한국어): 1–2 short sentences, at most 200 characters, '
    "for the owner reading a phone notice. Use plain words, no hashes, paths, or IDs."
)

_KOREAN_SPEC_RULE = (
    "Write all specification prose (`spec/index.md`, `spec/contracts.md`, `spec/ontology.md`, `spec/features/*.md`) "
    "in plain, friendly, easy-to-read Korean (한국어), keeping technical terms and proper nouns "
    "in their original form (with Korean definitions in `spec/ontology.md`). "
    "Keep gate markers in their exact form with Korean content: "
    "`## REQ-<n>: <제목>`, `- AC-<n>-<m>: <기준>`, `  - Verify: <검증 방법>`."
)


def _attempt() -> int:
    return activity.info().attempt if activity.in_activity() else 1


def _heartbeat(payload: dict[str, Any]) -> None:
    if activity.in_activity():
        activity.heartbeat(payload)


def _fail_fast(exc: Exception) -> None:
    if activity.in_activity():
        raise ApplicationError(str(exc), type=type(exc).__name__, non_retryable=True) from exc
    raise exc


def _validate_feature_id(feature: str) -> str:
    if not isinstance(feature, str) or not _FEATURE_ID_RE.fullmatch(feature):
        raise ValueError(
            f"Invalid feature id {feature!r}: must match {_FEATURE_ID_RE.pattern}"
        )
    return feature


def _load_specs_module() -> Any:
    import productforge.specs as specs_mod

    return specs_mod


def _load_status_module() -> Any:
    import productforge.status as status_mod

    return status_mod


def _load_gate_module() -> Any:
    import productforge.gate as gate_mod

    return gate_mod


async def _run_git(worktree: Path, *args: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(worktree),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_b, stderr_b = await proc.communicate()
    return proc.returncode or 0, stdout_b, stderr_b


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace").strip()


def _parse_porcelain_z(raw: bytes) -> list[str]:
    """Parse `git status --porcelain=v1 -z -uall` output into affected repo-relative paths."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    paths: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        status_xy = entry[:2].decode("ascii", errors="replace")
        paths.append(entry[3:].decode("utf-8", errors="surrogateescape"))
        if "R" in status_xy or "C" in status_xy:
            if idx < len(tokens) and tokens[idx]:
                paths.append(tokens[idx].decode("utf-8", errors="surrogateescape"))
            idx += 1
    return paths


def _normalize_questions(
    raw_questions: list[dict[str, Any]],
    default_role: str,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in raw_questions:
        normalized.append(
            {
                "requirement": str(item["requirement"]),
                "text": str(item["text"]),
                "blocking": bool(item["blocking"]),
                "raised_by": str(item.get("raised_by") or default_role),
            }
        )
    return normalized


def _read_optional_file(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return ""


def _resolve_brief_text(worktree: Path, project: str, brief: str) -> str:
    if brief:
        brief_path = Path(brief)
        if not brief_path.is_file():
            raise FileNotFoundError(f"Brief file does not exist: {brief_path}")
        return brief_path.read_text(encoding="utf-8")
    default_brief = worktree / project / "brief.md"
    if default_brief.is_file():
        return default_brief.read_text(encoding="utf-8")
    return ""


def _format_directions_context(
    project_dir: Path,
    direction_ids: list[str],
    *,
    expected_kind: str,
    expected_status: str | None = None,
) -> str:
    if not direction_ids:
        return "(none)"
    specs = _load_specs_module()
    all_dirs = {str(item["id"]): item for item in specs.parse_directions(project_dir)}
    sections: list[str] = []
    for d_id in direction_ids:
        item = all_dirs.get(d_id)
        if item is None:
            raise ValueError(f"Direction {d_id!r} not found in {project_dir / 'directions'}")
        if item.get("kind") != expected_kind:
            raise ValueError(
                f"Direction {d_id!r} has kind {item.get('kind')!r}, expected {expected_kind!r}"
            )
        if expected_status is not None and item.get("status") != expected_status:
            raise ValueError(f"Direction {d_id!r} must be {expected_status!r}")
        directives = list(item.get("directives", []))
        lines = [
            f"### {d_id} (status: {item.get('status')})",
            "User words:",
            str(item.get("user_words", "")).strip(),
            "Directives:",
        ]
        for idx, raw_directive in enumerate(directives, start=1):
            raw_str = str(raw_directive).strip()
            match = re.match(r"^(D[1-9][0-9]*):\s*(.*)$", raw_str)
            if match:
                q_id = f"{d_id}/{match.group(1)}"
                body_text = match.group(2).strip()
            else:
                q_id = f"{d_id}/D{idx}"
                body_text = raw_str
            lines.append(f"- {q_id}: {body_text}")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def _format_decisions_context(project_dir: Path) -> str:
    """Accepted owner answers, so a resumed node applies them instead of asking again."""
    if not (project_dir / "decisions").is_dir():
        return "(none)"
    specs = _load_specs_module()
    questions = {str(item["id"]): item for item in specs.parse_questions(project_dir)}
    sections: list[str] = []
    for decision in specs.parse_decisions(project_dir):
        if decision["status"] != "accepted":
            continue
        question = questions[str(decision["source_question"])]
        sections.append(
            f"### {decision['id']} (`{project_dir.name}/decisions/{decision['id']}.md`, "
            f"answers {question['id']}, {question['requirement']})\n"
            f"Question: {question['text']}\n"
            f"Owner answer: {question['answer'] or '(see the decision record)'}"
        )
    return "\n\n".join(sections) or "(none)"


def _extract_feature_from_path(project: str, rel_path: str) -> str | None:
    prefix = f"{project}/spec/features/"
    if not rel_path.startswith(prefix) or not rel_path.endswith(".md"):
        return None
    rest = rel_path[len(prefix):]
    if "/" in rest:
        return None
    fid = rest[:-3]
    return fid if _FEATURE_ID_RE.fullmatch(fid) else None


async def _diff_changed_features(
    worktree: Path,
    project: str,
    base_commit: str,
    head: str,
) -> list[str]:
    if not base_commit:
        return []
    code, raw, err = await _run_git(
        worktree, "diff", "--no-renames", "--name-only", "-z",
        base_commit, head, "--", f"{project}/spec/features/"
    )
    if code != 0:
        raise RuntimeError(
            f"git diff {base_commit}..{head} failed in {worktree}: {_decode(err)}"
        )
    features: set[str] = set()
    for tok in raw.split(b"\x00"):
        if not tok:
            continue
        rel = tok.decode("utf-8", errors="surrogateescape")
        fid = _extract_feature_from_path(project, rel)
        if fid is not None:
            features.add(fid)
    return sorted(features)


def feature_worktree_path(
    specs_repo: str | Path,
    project: str,
    feature: str,
    cycle: int,
) -> tuple[str, Path]:
    """Derive deterministic feature task branch and worktree path under Tmp/worktrees/Vaults/Specs/."""
    validate_project_id(project)
    _validate_feature_id(feature)
    if type(cycle) is not int or cycle < 1:
        raise ValueError(f"cycle must be a positive integer, got {cycle!r}")
    branch = f"wt/{project}/{feature}-c{cycle}"
    specs_p = Path(specs_repo).resolve()
    if specs_p.name == "Specs" and specs_p.parent.name == "Vaults":
        base = specs_p.parents[1]
    else:
        base = specs_p.parent
    wt_path = base / "Tmp" / "worktrees" / "Vaults" / "Specs" / branch
    return branch, wt_path


# --- Git commit & worktree helpers (reconcile-before-retry) ---


async def commit_v2_spec_changes(
    worktree: str | Path,
    project: str,
    *,
    mode: str,
    node: str,
    round_num: int,
    base_commit: str = "",
    previous_cycle_commit: str = "",
) -> dict[str, Any]:
    """Verify v2 writer scope (`outline`: spec/**, `detail`: spec/features/*.md) and commit."""
    validate_project_id(project)
    if mode not in ("outline", "detail"):
        raise ValueError(f"Unsupported v2 spec commit mode: {mode!r}")
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Specs worktree does not exist: {wt}")

    code, out, err = await _run_git(wt, "rev-parse", "--show-toplevel")
    if code != 0:
        raise RuntimeError(f"Not a Git worktree: {wt}: {_decode(err) or _decode(out)}")

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")

    changed_paths = _parse_porcelain_z(status_raw)
    if mode == "outline":
        allowed_desc = f"{project}/spec/"
        out_of_scope = [p for p in changed_paths if not p.startswith(f"{project}/spec/")]
    else:
        allowed_desc = f"{project}/spec/features/*.md"
        out_of_scope = [
            p for p in changed_paths if _extract_feature_from_path(project, p) is None
        ]
    if out_of_scope:
        raise RuntimeError(
            f"Writer node {node} modified paths outside {allowed_desc}: {sorted(set(out_of_scope))}"
        )

    spec_paths = sorted(set(changed_paths))
    committed = False
    staged_files: list[str] = []
    if spec_paths:
        code, out, err = await _run_git(wt, "add", "--", *spec_paths)
        if code != 0:
            raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
        code, staged_raw, err = await _run_git(
            wt, "diff", "--cached", "--name-only", "-z", "--", *spec_paths
        )
        if code != 0:
            raise RuntimeError(f"git diff --cached failed in {wt}: {_decode(err)}")
        staged_files = sorted(
            tok.decode("utf-8", errors="surrogateescape")
            for tok in staged_raw.split(b"\x00")
            if tok
        )
        if staged_files:
            tag = f"r{round_num}" if mode == "outline" else f"c{round_num}"
            message = f"spec({project}): {node} {tag}"
            code, out, err = await _run_git(wt, "commit", "-m", message)
            if code != 0:
                raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
            committed = True

    commit_sha = await head_commit(wt)
    if base_commit:
        changed_features = await _diff_changed_features(wt, project, base_commit, commit_sha)
    else:
        changed_features = sorted(
            {
                fid
                for path in staged_files
                if (fid := _extract_feature_from_path(project, path)) is not None
            }
        )
    if previous_cycle_commit and previous_cycle_commit != base_commit:
        unrecorded_changes = await _diff_changed_features(wt, project, previous_cycle_commit, commit_sha)
        changed_features = sorted(set(changed_features) | set(unrecorded_changes))
    return {
        "committed": committed,
        "commit": commit_sha,
        "files": staged_files,
        "changed_features": changed_features,
    }


async def commit_feature_spec_changes(
    worktree: str | Path,
    project: str,
    feature: str,
    *,
    node: str,
    cycle: int,
    round_num: int,
    declared_files: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """Commit `<project>/spec/features/<fid>.md` or report a scope violation without committing."""
    validate_project_id(project)
    _validate_feature_id(feature)
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Feature worktree does not exist: {wt}")

    wt_resolved = wt.resolve()
    allowed_path = f"{project}/spec/features/{feature}.md"

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    changed_paths = _parse_porcelain_z(status_raw)

    violations: set[str] = {p for p in changed_paths if p != allowed_path}
    for raw_file in declared_files:
        candidate = Path(raw_file)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (wt_resolved / candidate).resolve()
        )
        try:
            rel = resolved.relative_to(wt_resolved).as_posix()
        except ValueError:
            violations.add(str(raw_file))
            continue
        if rel != allowed_path:
            violations.add(rel)

    if violations:
        return {
            "committed": False,
            "scope_violation": True,
            "violating_files": sorted(violations),
            "commit": await head_commit(wt),
            "files": [],
        }

    if not changed_paths:
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": await head_commit(wt),
            "files": [],
        }

    code, out, err = await _run_git(wt, "add", "--", allowed_path)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
    code, staged_raw, err = await _run_git(
        wt, "diff", "--cached", "--name-only", "-z", "--", allowed_path
    )
    if code != 0:
        raise RuntimeError(f"git diff --cached failed in {wt}: {_decode(err)}")
    staged_files = sorted(
        tok.decode("utf-8", errors="surrogateescape")
        for tok in staged_raw.split(b"\x00")
        if tok
    )
    if not staged_files:
        return {
            "committed": False,
            "scope_violation": False,
            "violating_files": [],
            "commit": await head_commit(wt),
            "files": [],
        }

    message = f"spec({project}/{feature}): {node} c{cycle} r{round_num}"
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
    return {
        "committed": True,
        "scope_violation": False,
        "violating_files": [],
        "commit": await head_commit(wt),
        "files": staged_files,
    }


def _is_allowed_record_path(project: str, rel_path: str) -> bool:
    if rel_path == f"{project}/STATUS.md":
        return True
    allowed_dirs = (
        f"{project}/directions/",
        f"{project}/cycles/",
        f"{project}/questions/",
        f"{project}/decisions/",
    )
    return any(rel_path.startswith(prefix) for prefix in allowed_dirs)


async def commit_v2_record_changes(
    worktree: str | Path,
    project: str,
    *,
    label: str,
    round_num: int,
) -> dict[str, Any]:
    """Commit only non-`spec/` records (`cycles/`, `directions/`, `questions/`, `decisions/`, `STATUS.md`)."""
    validate_project_id(project)
    wt = Path(worktree)
    if not wt.is_dir():
        raise RuntimeError(f"Specs worktree does not exist: {wt}")

    code, status_raw, err = await _run_git(wt, "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(f"git status failed in {wt}: {_decode(err)}")
    changed_paths = _parse_porcelain_z(status_raw)
    disallowed = [p for p in changed_paths if not _is_allowed_record_path(project, p)]
    if disallowed:
        raise RuntimeError(
            f"Record commit for {project} found disallowed modified paths "
            f"(must stay outside {project}/spec/): {sorted(set(disallowed))}"
        )

    record_paths = sorted(set(changed_paths))
    if not record_paths:
        return {"committed": False, "commit": await head_commit(wt), "files": []}

    code, out, err = await _run_git(wt, "add", "--", *record_paths)
    if code != 0:
        raise RuntimeError(f"git add failed in {wt}: {_decode(err) or _decode(out)}")
    code, staged_raw, err = await _run_git(
        wt, "diff", "--cached", "--name-only", "-z", "--", *record_paths
    )
    if code != 0:
        raise RuntimeError(f"git diff --cached failed in {wt}: {_decode(err)}")
    staged_files = sorted(
        tok.decode("utf-8", errors="surrogateescape")
        for tok in staged_raw.split(b"\x00")
        if tok
    )
    if not staged_files:
        return {"committed": False, "commit": await head_commit(wt), "files": []}

    message = f"spec({project}): {label} {round_num}"
    code, out, err = await _run_git(wt, "commit", "-m", message)
    if code != 0:
        raise RuntimeError(f"git commit failed in {wt}: {_decode(err) or _decode(out)}")
    return {"committed": True, "commit": await head_commit(wt), "files": staged_files}


# --- Cycle history & question helpers ---


def _open_blocking_questions_on_disk(project_dir: Path) -> list[str]:
    """Return sorted Q-ids of open blocking questions currently in `<project>/questions/`."""
    q_dir = project_dir / "questions"
    if not q_dir.is_dir():
        return []
    open_ids: list[str] = []
    for path in sorted(q_dir.glob("Q-*.md")):
        if not re.fullmatch(r"Q-[1-9][0-9]*\.md", path.name):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0] != "---":
            continue
        try:
            end = lines.index("---", 1)
        except ValueError:
            continue
        fields: dict[str, str] = {}
        for line in lines[1:end]:
            if ":" in line:
                key, val = line.split(":", 1)
                fields[key.strip()] = val.strip()
        if fields.get("blocking") == "true" and fields.get("status") == "open":
            open_ids.append(path.stem)
    return open_ids


def _existing_open_question_signatures(project_dir: Path) -> dict[tuple[str, str, bool, str], str]:
    """Map (requirement, raised_by, blocking, body_text) -> Q-id for idempotent question writes."""
    q_dir = project_dir / "questions"
    if not q_dir.is_dir():
        return {}
    found: dict[tuple[str, str, bool, str], str] = {}
    for path in sorted(q_dir.glob("Q-*.md")):
        if not re.fullmatch(r"Q-[1-9][0-9]*\.md", path.name):
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0] != "---":
            continue
        try:
            end = lines.index("---", 1)
        except ValueError:
            continue
        fields: dict[str, str] = {}
        for line in lines[1:end]:
            if ":" in line:
                key, val = line.split(":", 1)
                fields[key.strip()] = val.strip().strip('"').strip("'")
        if fields.get("status") != "open":
            continue
        body = "\n".join(lines[end + 1 :]).strip()
        sig = (
            fields.get("requirement", ""),
            fields.get("raised_by", ""),
            fields.get("blocking") == "true",
            body,
        )
        found[sig] = path.stem
    return found


async def _pinned_source(
    source: dict[str, Any], *, project: str, root: Path,
) -> tuple[dict[str, Any], Path | None]:
    try:
        normalized = await asyncio.to_thread(source_pin.validate_source, source)
        if not normalized:
            return {}, None
        snapshot = await asyncio.to_thread(
            source_pin.ensure_source_snapshot, normalized, project=project, root=root,
        )
    except (ValueError, source_pin.SourceSnapshotError) as exc:
        raise ApplicationError(str(exc), type=type(exc).__name__, non_retryable=True) from exc
    return normalized, snapshot


def _source_context(source: dict[str, Any], snapshot: Path | None) -> str:
    if not snapshot:
        return ""
    return (
        "\n## Target source (pinned)\n"
        f"- Read-only snapshot root: `{snapshot}`\n"
        f"- Commit: `{source['commit']}`\n"
        f"- Allowed repository-relative paths: {json.dumps(source['paths'], ensure_ascii=False)}\n"
        "- Read existing behavior only from the allowed paths within this snapshot. "
        "Do not read the primary checkout, follow links outside the snapshot, or edit the snapshot. "
        "Open the cited files first and look further only when necessary.\n"
    )


_OUTLINE_AUTHORING_RULES = """### A. Length targets by reading layer (editorial goals, not mechanical checks)
- Must read — `spec/index.md`: at most 6–8k characters. Goal in 3–5 sentences; at most 7 items each in and out of scope; main flow at most 5 steps with one diagram. If there are many features, show 3–5 groups before the feature map or in scope. Use at most 7 design choices, and no identifiers other than proper names and feature IDs in the human prose.
- Skim — `spec/contracts.md`: at most 10–15 rules and roughly 3–4k characters.
- Skim — `spec/ontology.md`: only terms used by multiple features or liable to misreading (at most 20–25, one sentence each). Keep `## 관계` to at most 10 lines or one diagram; roughly 3k characters overall.
- Read selectively — new or not-yet-detailed feature skeletons only: 1–2 sentences of purpose, 3–5 lines of main flow, one intent line under each REQ, no bullets under REQs, roughly 1k characters per feature and preferably at most 8 REQs. Aim for about 25k characters total for a new 16-feature project.
- Never shrink, summarize or delete existing AC/Verify or remove bullets from an already detailed feature file. The skeleton targets do not apply to any file with existing AC or Verify.

### B. Leave implementation details to Detail
- In newly written text, apart from required document links, omit implementation file paths, versions and pins, model names, numeric defaults, exhaustive value lists, test names and existing implementation minutiae unless the owner chose the exact value in the brief, directions or an accepted ADR. Detail records these facts with sources.

### C. Shared contracts
- Keep only cross-feature rules here; put rules local to a feature in that feature's file. Use one sentence, one owner feature and a list of related features per rule: `- **<규칙 이름>**: <규칙 한 문장>. 소유: <fid>. 관련: <fid>, <fid>.`
- With absolute words such as “all”, “always”, “never” or “only”, state known exceptions or say the owning feature defines exceptions and detailed conditions. For legacy layouts apply this form to shared-contract sentences and ontology definitions written or revised in this round only. Do not rewrite untouched sentences in bulk.

### D. Design choices (`## 설계 선택` in `spec/index.md`)
- Record only non-blocking choices you made that the brief and directions did not settle: 0–7 items, each with the option chosen, the alternative, a one-line reason and the affected features. Write `없음` if there are none. Keep this rationale after approval. Return blocking ambiguities as `needs_human` with a blocking question instead.

### E. Readable Korean
- Keep tables and lists within the targets in A. Shorten by removing out-of-layer information, not by compressing conditions and exceptions into dense noun phrases.
"""


def _outline_layout_rule(project_dir: Path) -> str:
    index = _read_optional_file(project_dir / "spec/index.md")
    if re.search(r"^## 공유 계약\s*$", index, re.MULTILINE) and not (project_dir / "spec/contracts.md").exists():
        return (
            "- This is a legacy outline. By default, keep `## 공유 계약` only in `spec/index.md`, "
            "preserve its existing section numbers and titles, and do not create `spec/contracts.md`. "
            "Migrate only when a confirmed `outline_revise` directive explicitly requests migration. "
            "Then move the section with its existing numbers and titles to `spec/contracts.md`, give that "
            "file a `# <제목>` first line, link it from `index.md`, and remove the section from `index.md`. "
            "Leave old feature references to the following Detail cycle; flag in `proposals` that those "
            "features will need edits and re-verification.\n"
        )
    return (
        "- Use the split layout (also for all new projects): `spec/contracts.md` must begin with "
        "`# <제목>` and contain a non-empty `## 공유 계약`. Link `contracts.md` from `spec/index.md`; "
        "do not put a `## 공유 계약` section in `index.md`.\n"
    )


def _last_evidence_requests(project_dir: Path) -> str:
    cycles = _load_specs_module().parse_cycles(project_dir)
    if not cycles:
        return ""
    requests = {
        fid: record["evidence_requests"]
        for fid, record in cycles[-1]["features"].items()
        if record.get("evidence_requests")
    }
    if not requests:
        return ""
    return (
        "\n## Feature evidence requests recorded in the last cycle\n"
        "These are requests, not access grants. Use only the pinned source paths, if supplied.\n"
        f"{json.dumps(requests, indent=2, ensure_ascii=False)}\n"
    )


# --- Provider node implementations ---


async def run_outline(
    params: OutlineActivityInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run the outline writer (`spec_draft_full`) to create or revise the L0 outline."""
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    project_dir = worktree / project
    resolved_root = repo_root() if root is None else root
    source, snapshot = await _pinned_source(params.source, project=project, root=resolved_root)
    brief_text = _resolve_brief_text(worktree, project, params.brief)
    directions_text = _format_directions_context(
        project_dir, list(params.directions), expected_kind="outline_revise", expected_status="confirmed"
    )

    node_name = "outline" if params.attempt <= 1 else "outline-fix"
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / f"{node_name}_r{params.round}.json"

    failures_section = ""
    if params.prior_failures:
        failures_section = (
            "\n## Mechanical Outline Check Failures to Fix (EVERY failure must be resolved)\n"
            + "\n".join(f"- {failure}" for failure in params.prior_failures)
            + "\n"
        )

    brief_section = brief_text if brief_text else "(no brief.md; preserve and revise the existing outline)"
    sources_rule = (
        '- In optional `"sources"`, report every pinned file used, grouped by feature ID, as repository-relative paths.\n'
        if source else ""
    )

    prompt = f"""# Task: Write or Revise Outline ({project}, Round {params.round}, Attempt {params.attempt})

You are acting as `spec_draft_full` in ProductForge's revision 2 `SpecOutlineWorkflow`.

## Scope and Constraints
- Worktree: `{worktree}`
- Project: `{project}`
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- In `{worktree}`, edit ONLY files under `{worktree}/{project}/spec/` (`spec/index.md`, `spec/contracts.md` where applicable, `spec/ontology.md`, `spec/features/<fid>.md`).
- NEVER write files under `{project}/questions/`, `{project}/decisions/`, `{project}/directions/`, `{project}/cycles/`, `{project}/STATUS.md`, or anywhere outside `{project}/spec/`.
- The ONLY file you may write outside `{worktree}/{project}/spec/` is the JSON result file at `{result_path}`.

## Language and Spec Format Rules
- {_KOREAN_SPEC_RULE}
- `{project}/spec/index.md`:
  - First line `# <제목>`.
  - Required section `## 기능 지도` containing exactly one Markdown table with header columns `기능 | 파일 | REQ 대역 | 설명` in that exact order.
  - One row per feature: `` | `<fid>` | [features/<fid>.md](features/<fid>.md) | REQ-<lo>..REQ-<hi> | <한 줄 설명> | ``.
  - Feature IDs match `^[a-z][a-z0-9]*(-[a-z0-9]+)*$`, unique; REQ bands pairwise disjoint (`1 <= lo <= hi`).
  - Link to `ontology.md` and every `features/<fid>.md` file with relative Markdown links.
- No `## REQ-` headings inside `index.md`, `contracts.md` or `ontology.md`.
{_outline_layout_rule(project_dir)}- `{project}/spec/ontology.md`:
  - Required non-empty sections `## 용어` and `## 관계`.
- `{project}/spec/features/<fid>.md`:
  - First line `# <제목>` and AT LEAST ONE `## REQ-<n>: <제목>` heading strictly inside the feature's assigned REQ band.
- Cite ADRs (`ADR-<n>`) and questions (`Q-<n>`) by ID as plain text only; all relative Markdown links must stay strictly inside `spec/`.

{_OUTLINE_AUTHORING_RULES}
{failures_section}
## Confirmed Outline Revision Directions (report per-directive application)
{directions_text}

## Brief Content
{brief_section}

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(project_dir)}
{_source_context(source, snapshot)}{_last_evidence_requests(project_dir)}
## Deliverables
1. Write or revise the index, the shared contracts in the applicable layout, the ontology, and the affected feature files under `{worktree}/{project}/spec/`. Preserve existing detail.
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("outline")}
```

- List every written file in `"files"` relative to the worktree (e.g. `"{project}/spec/index.md"`).
- Report each directive from the confirmed directions in `"directives_applied"` (`directive`, `applied`, `note`).
- Put any non-blocking design proposals or follow-up ideas in `"proposals"` (empty list if none).
{sources_rule}- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless a genuine product ambiguity blocks outlining; if `"needs_human": true`, include at least one question with `"requirement"` matching `REQ-<n>` or `"none"`, `"blocking": true`, and `"raised_by": "spec_draft_full"`.
After writing the spec files and `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_draft_full",
        node=node_name,
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.round,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
        slot=True,
        slot_root=resolved_root,
    )
    _validate_writer_files(node_name, res, worktree, project)
    sources = res.get("sources", {}) if source else {}
    for fid, paths in sources.items():
        _validate_feature_id(fid)
        if (project_dir / "spec/features" / f"{fid}.md").is_file():
            await asyncio.to_thread(
                source_pin.update_source_map, project, fid, source, paths,
                updated_by=f"{params.workflow_id}:{node_name}", root=resolved_root,
            )
    return {
        "files": list(res["files"]),
        "sources": sources,
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _normalize_questions(res.get("questions", []), "spec_draft_full"),
        "directives_applied": list(res.get("directives_applied", [])),
        "proposals": list(res.get("proposals", [])),
        "results_dir": str(res_dir),
    }


@activity.defn(name="v2_outline")
async def outline_activity(params: OutlineActivityInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for the revision 2 outline writer."""
    try:
        return await run_outline(params)
    except (ValueError, FileNotFoundError) as exc:
        _fail_fast(exc)
        raise  # pragma: no cover


async def run_detail(
    params: DetailActivityInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run one sequential batch of the Detail writer (`spec_draft_full`)."""
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    project_dir = worktree / project
    specs = _load_specs_module()
    index = specs.parse_index(project_dir)
    features_by_id = {str(f["id"]): f for f in index["features"]}

    batch_lines: list[str] = []
    for fid in params.batch_features:
        meta = features_by_id.get(fid)
        if meta is None:
            raise ValueError(f"Unknown feature {fid!r} in index for project {project}")
        lo, hi = meta["band"]
        batch_lines.append(
            f"- `{fid}` -> `{project}/spec/features/{fid}.md` (REQ-{lo}..REQ-{hi}): {meta.get('summary', '')}"
        )

    adjustments_text = _format_directions_context(
        project_dir, list(params.adjustments), expected_kind="adjust"
    )
    carried_json = json.dumps(params.carried_findings, indent=2, ensure_ascii=False)
    node_name = "detail" if params.total_batches <= 1 else f"detail-b{params.batch_index}"
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / f"{node_name}_r{params.cycle}.json"

    brief_text = _read_optional_file(project_dir / "brief.md")
    index_text = _read_optional_file(project_dir / "spec" / "index.md")
    ontology_text = _read_optional_file(project_dir / "spec" / "ontology.md")

    prompt = f"""# Task: Write Feature Detail ({project}, Cycle {params.cycle}, Batch {params.batch_index}/{params.total_batches})

You are acting as `spec_draft_full` (Detail writer) in ProductForge's revision 2 `SpecCycleWorkflow`.

## Scope and Constraints
- Worktree: `{worktree}`
- Project: `{project}`
- Outline approval in force: `{params.outline_approval}`
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- STRICT WRITE SCOPE: Edit ONLY feature files under `{worktree}/{project}/spec/features/*.md` for the assigned batch below.
- NEVER edit `{project}/spec/index.md`, `{project}/spec/ontology.md`, `{project}/questions/`, `{project}/decisions/`, `{project}/directions/`, `{project}/cycles/`, or `{project}/STATUS.md`.
- If a change requires editing the feature list, REQ bands, shared contracts, `spec/index.md`, or `spec/ontology.md`, DO NOT edit those shared files — return the request in `"outline_proposals"`.
- The ONLY file you may write outside `{worktree}/{project}/spec/features/*.md` is the JSON result file at `{result_path}`.

## Language and Acceptance Format Rules (parsed by readiness gate)
- {_KOREAN_SPEC_RULE}
- Keep every requirement heading inside its feature's REQ band as `## REQ-<n>: <제목>`.
- Every requirement MUST have `- AC-<n>-<m>: <기준>` bullets, each immediately followed by an indented `  - Verify: <검증 방법>` bullet (command in backticks with expected outcome, or observable behavior).
- Never create question files; return blocking questions in JSON `"questions"` with `"requirement"` matching `REQ-<n>` or `"none"`.
- Cite ADRs (`ADR-<n>`) and questions (`Q-<n>`) by ID as plain text only; all relative Markdown links must stay inside `spec/`.

## Assigned Features in This Batch ({params.batch_index}/{params.total_batches})
{chr(10).join(batch_lines)}

## Carried Findings from Previous Cycle
```json
{carried_json}
```

## Queued Owner Adjustments (`adjust` directions)
{adjustments_text}

## Shared Reference (`spec/index.md`, READ-ONLY)
{index_text}

## Ontology (`spec/ontology.md`, READ-ONLY)
{ontology_text}

## Brief (READ-ONLY)
{brief_text or "(none)"}

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(project_dir)}

## Deliverables
1. Detail behavior, edge cases, `AC-<n>-<m>`, and `Verify:` for the assigned feature files under `{worktree}/{project}/spec/features/*.md` (applying carried findings and queued adjustments when present).
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("detail")}
```

- List every modified feature file in `"files"` relative to the worktree (must be `{project}/spec/features/<fid>.md`).
- Put any required shared-contract/ontology/feature-map change into `"outline_proposals"` (empty list if none).
- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless a genuine product ambiguity blocks detailing; if `"needs_human": true`, include at least one blocking question with `"raised_by": "spec_draft_full"`.
After writing the feature file(s) and `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_draft_full",
        node=node_name,
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.cycle,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    _validate_writer_files(node_name, res, worktree, project)
    return {
        "files": list(res["files"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": _normalize_questions(res.get("questions", []), "spec_draft_full"),
        "outline_proposals": list(res.get("outline_proposals", [])),
        "results_dir": str(res_dir),
    }


@activity.defn(name="v2_detail")
async def detail_activity(params: DetailActivityInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for one sequential Detail batch."""
    return await run_detail(params)


async def run_feature_issues(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Inspect one feature file once via `spec_issue_finder` (pi GPT-6.2 Sol high)."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    feature = _validate_feature_id(state["feature"])
    worktree = Path(state["worktree"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / "feature_issues_r1.json"

    carried_json = json.dumps(state.get("carried_findings", []), indent=2, ensure_ascii=False)
    feature_rel = f"{project}/spec/features/{feature}.md"

    prompt = f"""# Task: Find Feature Specification Issues ({project} / {feature}, Cycle {state["cycle"]})

You are acting as `spec_issue_finder` in ProductForge's revision 2 `spec_feature` workflow.

## Scope and Constraints
- Feature worktree (READ-ONLY): `{worktree}`
- Target feature file to inspect: `{worktree}/{feature_rel}`
- Read-only context: `{worktree}/{project}/spec/index.md`, `{worktree}/{project}/spec/ontology.md`, `{worktree}/{project}/brief.md` (if present).
- Do NOT edit any files in `{worktree}`. Do NOT write question files.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Carried Findings from Previous Cycle
```json
{carried_json}
```

## What to Check
- Contradictions, missing flows, ambiguous behavior, boundary/error gaps, or untestable/unverifiable `AC-<n>-<m>` / `Verify:` criteria in `{feature_rel}`.
- Compliance with shared contracts in `spec/index.md`, terminology in `spec/ontology.md`, and this feature's assigned REQ band.
- {_KOREAN_SPEC_RULE} Report hard-to-read prose as low-severity findings.

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(worktree / project)}

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("feature_issues")}
```

- Assign each issue an `"id"` (e.g. `"ISS-1"`), `"severity"` (`"high"`, `"medium"`, or `"low"`), `"requirement"` (`"REQ-<n>"` or `"none"`), `"text"`, and `"needs_human"`.
- Set `"needs_human": true` ONLY if a product decision genuinely requires human input.
- {_KOREAN_SUMMARY_RULE}
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_issue_finder",
        node="feature_issues",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=1,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    issues = list(res["issues"])
    human_questions = [
        {
            "requirement": str(item["requirement"]),
            "text": str(item["text"]),
            "blocking": True,
            "raised_by": "spec_issue_finder",
        }
        for item in issues
        if item.get("needs_human")
    ]
    needs_human = bool(human_questions)
    entry = {
        "node": "find_issues",
        "role": "spec_issue_finder",
        "round": 1,
        "pane": make_pane_name(wf_id, "feature_issues", 1),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "issue_count": len(issues),
        "needs_human": needs_human,
    }
    return {
        "issues": issues,
        "summary": str(res["summary"]),
        "needs_human": needs_human,
        "questions": [*state.get("questions", []), *human_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def feature_find_issues_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `find_issues`."""
    return await run_feature_issues(state)


async def run_feature_revise(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Revise one feature file after `find_issues` using `spec_draft_detail` (Neon medium)."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    feature = _validate_feature_id(state["feature"])
    worktree = Path(state["worktree"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / "feature_revise_r1.json"

    feature_rel = f"{project}/spec/features/{feature}.md"
    issues_json = json.dumps(state.get("issues", []), indent=2, ensure_ascii=False)
    carried_json = json.dumps(state.get("carried_findings", []), indent=2, ensure_ascii=False)

    prompt = f"""# Task: Revise Feature Specification ({project} / {feature}, Cycle {state["cycle"]})

You are acting as `spec_draft_detail` revising `{worktree}/{feature_rel}` to resolve the issues found.

## Scope and Constraints
- Feature worktree: `{worktree}`
- STRICT SINGLE-FILE WRITE SCOPE: Edit ONLY `{worktree}/{feature_rel}`.
- Any edit to any other file in `{worktree}` (including `spec/index.md`, `spec/ontology.md`, other feature files, or `questions/`) immediately fails this feature as a scope violation!
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- The ONLY file you may write outside `{worktree}/{feature_rel}` is the JSON result file at `{result_path}`.

## Language and Acceptance Format Rules
- {_KOREAN_SPEC_RULE}
- Keep every `## REQ-<n>: <제목>` inside this feature's assigned REQ band, with `- AC-<n>-<m>: <기준>` and indented `  - Verify: <검증 방법>`.

## Issues from Issue Finder
```json
{issues_json}
```

## Carried Findings from Previous Cycle
```json
{carried_json}
```

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(worktree / project)}

## Deliverables
1. Update `{worktree}/{feature_rel}` to address all issues cleanly while staying strictly within this file.
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("feature_revise")}
```

- List `["{feature_rel}"]` in `"files"` when modified (or `[]` if no edits were needed), and list addressed issue IDs in `"addressed"`.
- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless human input is strictly required; if `"needs_human": true`, include at least one blocking question with `"raised_by": "spec_draft_detail"`.
After writing `{feature_rel}` and `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_draft_detail",
        node="feature_revise",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=1,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    new_questions = _normalize_questions(res.get("questions", []), "spec_draft_detail")
    entry = {
        "node": "revise",
        "role": "spec_draft_detail",
        "round": 1,
        "pane": make_pane_name(wf_id, "feature_revise", 1),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "files": list(res["files"]),
        "addressed": list(res["addressed"]),
        "needs_human": bool(res["needs_human"]),
    }
    return {
        "files": list(res["files"]),
        "addressed": list(res["addressed"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def feature_revise_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `revise`."""
    return await run_feature_revise(state)


async def run_feature_review(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Review one feature file via `spec_issue_review` (Claude Code Sonnet 5.5 high)."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    feature = _validate_feature_id(state["feature"])
    worktree = Path(state["worktree"])
    review_num = int(state["reviews"]) + 1
    budget = int(state["review_budget"])
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"feature_review_r{review_num}.json"

    feature_rel = f"{project}/spec/features/{feature}.md"
    prior_label = "Issues Raised by Issue Finder" if review_num == 1 else "Findings from Prior Review"
    prior_items = state.get("issues", []) if review_num == 1 else state.get("findings", [])
    prior_json = json.dumps(prior_items, indent=2, ensure_ascii=False)
    addressed_json = json.dumps(state.get("addressed", []), indent=2, ensure_ascii=False)

    prompt = f"""# Task: Feature Specification Review ({project} / {feature}, Review {review_num}/{budget})

You are acting as `spec_issue_review` verifying `{worktree}/{feature_rel}` after edits.

## Scope and Constraints
- Feature worktree (READ-ONLY): `{worktree}`
- Target feature file: `{worktree}/{feature_rel}`
- Read-only context: `{worktree}/{project}/spec/index.md`, `{worktree}/{project}/spec/ontology.md`, `{worktree}/{project}/brief.md` (if present).
- Do NOT edit any files in `{worktree}`. Do NOT write question files.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## {prior_label}
```json
{prior_json}
```

## Items Claimed Addressed
```json
{addressed_json}
```

## Review Criteria
- Every `REQ-<n>` stays inside this feature's REQ band, has complete behavior, exact `- AC-<n>-<m>: <기준>`, and concrete `  - Verify: <검증 방법>` criteria.
- Consistent with `spec/index.md` shared contracts and `spec/ontology.md` terms.
- {_KOREAN_SPEC_RULE} Report hard-to-read Korean prose as `"low"` severity findings (do not fail review solely for readability unless meaning is ambiguous).

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(worktree / project)}

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("feature_review")}
```

- Use `"verdict": "pass"` ONLY when no high-severity issues remain and all requirements/AC/Verify criteria are complete and testable; otherwise use `"verdict": "fail"` with concrete `"findings"`.
- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless a genuine ambiguity requires human input (if `"needs_human": true`, include at least one blocking question with `"raised_by": "spec_issue_review"`).
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_issue_review",
        node="feature_review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=review_num,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    findings = list(res["findings"])
    needs_human = bool(res["needs_human"])
    new_questions = _normalize_questions(res.get("questions", []), "spec_issue_review")
    entry = {
        "node": "review",
        "role": "spec_issue_review",
        "round": review_num,
        "pane": make_pane_name(wf_id, "feature_review", review_num),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "verdict": str(res["verdict"]),
        "finding_count": len(findings),
        "needs_human": needs_human,
    }
    return {
        "reviews": review_num,
        "verdict": str(res["verdict"]),
        "findings": findings,
        "summary": str(res["summary"]),
        "needs_human": needs_human,
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def feature_review_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `review`."""
    return await run_feature_review(state)


async def run_feature_fix(
    state: SpecFeatureState,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Fix one feature file from Sonnet review findings only via `spec_draft_detail`."""
    wf_id = state["workflow_id"]
    project = validate_project_id(state["project"])
    feature = _validate_feature_id(state["feature"])
    worktree = Path(state["worktree"])
    fix_round = max(1, int(state["reviews"]))
    r_dir = state_run_dir(wf_id, root=root)
    res_dir = state_results_dir(wf_id, root=root)
    result_path = res_dir / f"fix_r{fix_round}.json"

    feature_rel = f"{project}/spec/features/{feature}.md"
    findings_json = json.dumps(state.get("findings", []), indent=2, ensure_ascii=False)

    prompt = f"""# Task: Fix Feature Review Findings ({project} / {feature}, Fix {fix_round}/{state["review_budget"]})

You are acting as `spec_draft_detail` fixing `{worktree}/{feature_rel}` based strictly on the reviewer findings below.

## Scope and Constraints
- Feature worktree: `{worktree}`
- STRICT SINGLE-FILE WRITE SCOPE: Edit ONLY `{worktree}/{feature_rel}`.
- Any edit to any other file in `{worktree}` immediately fails this feature as a scope violation!
- Do NOT run git commands, do NOT launch subagents or extra terminals.
- The ONLY file you may write outside `{worktree}/{feature_rel}` is the JSON result file at `{result_path}`.

## Language and Acceptance Format Rules
- {_KOREAN_SPEC_RULE}
- Keep every `## REQ-<n>: <제목>` inside this feature's REQ band, with `- AC-<n>-<m>: <기준>` and indented `  - Verify: <검증 방법>`.

## Reviewer Findings to Fix (Sonnet findings only)
```json
{findings_json}
```

## Accepted Owner Decisions (binding; do not ask these again)
{_format_decisions_context(worktree / project)}

## Deliverables
1. Update `{worktree}/{feature_rel}` to resolve every finding cleanly.
2. Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("fix")}
```

- List `["{feature_rel}"]` in `"files"` when modified (or `[]` if no edits were needed), and list addressed requirement/finding summaries in `"addressed"`.
- {_KOREAN_SUMMARY_RULE}
- Set `"needs_human": false` and `"questions": []` unless human input is strictly required; if `"needs_human": true`, include at least one blocking question with `"raised_by": "spec_draft_detail"`.
After writing `{feature_rel}` and `{result_path}`, stop immediately and reply "Done.".
"""

    res = await run_interactive_node(
        role="spec_draft_detail",
        node="fix",
        prompt=prompt,
        result_path=result_path,
        workflow_id=wf_id,
        round_num=fix_round,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        hc=hc,
    )
    new_questions = _normalize_questions(res.get("questions", []), "spec_draft_detail")
    entry = {
        "node": "fix",
        "role": "spec_draft_detail",
        "round": fix_round,
        "pane": make_pane_name(wf_id, "fix", fix_round),
        "attempt": _attempt(),
        "result_path": str(result_path),
        "files": list(res["files"]),
        "addressed": list(res["addressed"]),
        "needs_human": bool(res["needs_human"]),
    }
    return {
        "files": list(res["files"]),
        "addressed": list(res["addressed"]),
        "summary": str(res["summary"]),
        "needs_human": bool(res["needs_human"]),
        "questions": [*state.get("questions", []), *new_questions],
        "results_dir": str(res_dir),
        "node_log": [*state.get("node_log", []), entry],
    }


async def feature_fix_node(state: SpecFeatureState) -> dict[str, Any]:
    """LangGraph activity node for `spec_feature` `fix`."""
    return await run_feature_fix(state)


async def run_integrated_review(
    params: IntegratedReviewActivityInput,
    *,
    hc: HcClient | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Run the Opus integrated review (`spec_macro_review`) at the exact integrated `spec/` digest."""
    project = validate_project_id(params.project)
    worktree = Path(params.worktree)
    r_dir = state_run_dir(params.workflow_id, root=root)
    res_dir = state_results_dir(params.workflow_id, root=root)
    result_path = res_dir / f"integrated_review_r{params.cycle}.json"

    resolved_root = repo_root() if root is None else root
    source, source_snapshot = await _pinned_source(params.source, project=project, root=resolved_root)
    contracts_path = _load_specs_module().shared_contracts(worktree / project)["path"]
    contracts_label = ("`spec/contracts.md`" if contracts_path == "spec/contracts.md"
                       else "the legacy `## 공유 계약` section of `spec/index.md`")
    await _assert_review_snapshot(worktree, project, params)
    feature_summary_json = json.dumps(params.feature_summary, indent=2, ensure_ascii=False)
    pins_json = json.dumps(params.pins, indent=2, ensure_ascii=False)
    merged_text = ", ".join(params.merged) if params.merged else "(none)"

    prompt = f"""# Task: Integrated Specification Review ({project}, Cycle {params.cycle})

You are acting as `spec_macro_review` reviewing the integrated specification for `{project}` at its exact SHA-256 digest.

## Scope and Constraints
- Integration worktree (READ-ONLY): `{worktree}`
- Project directory to inspect: `{worktree}/{project}/` (`spec/` and only the brief, confirmed directions and accepted ADRs identified below)
- Commit SHA: `{params.commit}`
- Exact spec digest: `{params.digest}`
- Features merged this cycle: {merged_text}
- Do NOT edit any files in `{worktree}`.
- The ONLY file you may write is the JSON result file at `{result_path}`.
- Do NOT run git commands, do NOT launch subagents or extra terminals.

## Pinned Intent Records
`outline_approval` identifies the owner's approval. `outline_commit` and `outline_digest` pin the approved outline; `brief`, `directions` and `decisions` pin the exact brief, confirmed directions and accepted ADR blobs for this review. Read the corresponding files, not prior pane transcripts, summaries, or session history.
```json
{pins_json}
```
{_source_context(source, source_snapshot)}
## Cycle Feature Verification Summary
```json
{feature_summary_json}
```

## What to Check
- Intent satisfaction against the pinned `brief.md`, confirmed directions and accepted ADRs, `spec/index.md` (including `## 설계 선택`), {contracts_label}, and `spec/ontology.md`.
- Cross-feature contradictions, shared-contract drift, missing cross-feature flows, and REQ/AC/Verify completeness.
- Tag EVERY finding with `"level"`:
  - `"detail"`: fixable inside `spec/features/<fid>.md` in the next cycle without altering shared contracts, ontology, or feature list.
  - `"outline"`: requires changing the feature list, REQ bands, shared contracts ({contracts_label}), or `spec/ontology.md` (stops cycles for owner outline review).
- Tag `"feature"` with the affected feature ID (or `""` for shared/cross-cutting outline findings).
- {_KOREAN_SPEC_RULE} Report hard-to-read prose as `"low"` severity findings.

## Deliverables
Write ONLY ONE valid JSON object (no markdown fences, no commentary) to `{result_path}` matching this exact JSON Schema:

```json
{schema_json("integrated_review")}
```

- `"digest"` MUST echo this exact string: `"{params.digest}"`.
- {_KOREAN_SUMMARY_RULE}
- Use `"verdict": "pass"` ONLY when intent is satisfied with no cross-feature conflicts or open high-severity issues; otherwise `"verdict": "fail"` with concrete `"findings"`.
After writing `{result_path}`, stop immediately and reply "Done.".
"""

    result = await run_interactive_node(
        role="spec_macro_review",
        node="integrated_review",
        prompt=prompt,
        result_path=result_path,
        workflow_id=params.workflow_id,
        round_num=params.cycle,
        cwd=worktree,
        run_dir=r_dir,
        project=project,
        expected_digest=params.digest,
        hc=hc,
        slot=True,
        slot_root=resolved_root,
    )
    await _assert_review_snapshot(worktree, project, params)
    return {**result, "pins": params.pins}


@activity.defn(name="v2_integrated_review")
async def integrated_review_activity(params: IntegratedReviewActivityInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for the Opus integrated review."""
    return await run_integrated_review(params)


# --- Mechanical Activities (Git, W1 specs/status/gate bridges) ---


@activity.defn(name="v2_outline_check")
async def outline_check_activity(params: OutlineCheckInput) -> dict[str, Any]:
    """Run mechanical `specs.outline_check` against `<worktree>/<project>`."""
    project = validate_project_id(params.project)
    specs = _load_specs_module()
    failures = list(specs.outline_check(Path(params.worktree) / project))
    return {"passed": not failures, "failures": failures}


@activity.defn(name="v2_commit_spec")
async def commit_v2_spec_activity(params: CommitV2SpecInput) -> dict[str, Any]:
    """Commit outline or detail spec changes with scope enforcement."""
    return await commit_v2_spec_changes(
        params.worktree,
        params.project,
        mode=params.mode,
        node=params.node,
        round_num=params.round,
        base_commit=params.base_commit,
        previous_cycle_commit=params.previous_cycle_commit,
    )


@activity.defn(name="v2_commit_feature_spec")
async def commit_feature_spec_activity(params: CommitFeatureSpecInput) -> dict[str, Any]:
    """Commit one feature file in its task worktree, reporting scope violations cleanly."""
    return await commit_feature_spec_changes(
        params.worktree,
        params.project,
        params.feature,
        node=params.node,
        cycle=params.cycle,
        round_num=params.round,
        declared_files=params.declared_files,
    )


@activity.defn(name="v2_mark_directions_applied")
async def mark_directions_applied_activity(params: MarkDirectionsInput) -> dict[str, Any]:
    """Mark consumed directions with `params.status` (default `applied`) via `specs.set_direction_status`."""
    project = validate_project_id(params.project)
    if not params.directions:
        return {"updated": []}
    project_dir = Path(params.worktree) / project
    specs = _load_specs_module()
    updated: list[str] = []
    for d_id in params.directions:
        path = project_dir / "directions" / f"{d_id}.md"
        specs.set_direction_status(path, params.status)
        updated.append(d_id)
    return {"updated": updated}


@activity.defn(name="v2_render_status")
async def render_status_activity(params: RenderStatusInput) -> dict[str, Any]:
    """Regenerate and write `<project>/STATUS.md` via `status.render`."""
    project = validate_project_id(params.project)
    project_dir = Path(params.worktree) / project
    status_mod = _load_status_module()
    rendered = str(
        status_mod.render(
            project_dir,
            source_commit=params.source_commit,
            observed_at=params.observed_at,
            pr=params.pr,
        )
    )
    status_path = project_dir / "STATUS.md"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(rendered, encoding="utf-8")
    return {"path": f"{project}/STATUS.md", "bytes": len(rendered.encode("utf-8"))}


@activity.defn(name="v2_commit_records")
async def commit_v2_records_activity(params: CommitV2RecordsInput) -> dict[str, Any]:
    """Commit record files outside `<project>/spec/`."""
    return await commit_v2_record_changes(
        params.worktree,
        params.project,
        label=params.label,
        round_num=params.round,
    )


async def _require_clean(worktree: Path, *paths: str) -> None:
    code, raw, err = await _run_git(worktree, "status", "--porcelain=v1", "-z", "-uall", "--", *paths)
    if code:
        raise RuntimeError(f"git status failed in {worktree}: {_decode(err)}")
    if raw:
        raise ValueError(f"Pinned inputs have uncommitted changes: {_parse_porcelain_z(raw)}")


async def _introduced_at(worktree: Path, base: str, path: str) -> str:
    code, out, err = await _run_git(worktree, "log", "-1", "--format=%H", "--diff-filter=A", base, "--", path)
    if code:
        raise RuntimeError(f"git log for {path} failed in {worktree}: {_decode(err)}")
    return _decode(out)


async def _git_blob(worktree: Path, commit: str, path: str) -> bytes | None:
    code, out, _ = await _run_git(worktree, "cat-file", "blob", f"{commit}:{path}")
    return None if code else out


async def _blob_id(worktree: Path, commit: str, path: str) -> str:
    code, out, _ = await _run_git(worktree, "rev-parse", "--verify", f"{commit}:{path}")
    return "" if code else _decode(out)


async def _spec_digest_at(worktree: Path, project: str, commit: str) -> str:
    prefix = f"{project}/spec/"
    code, raw, err = await _run_git(worktree, "ls-tree", "-r", "-z", commit, "--", prefix)
    if code:
        raise RuntimeError(f"git ls-tree {commit} failed in {worktree}: {_decode(err)}")
    files = []
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        info, name = entry.split(b"\t", 1)
        path = name.decode("utf-8")
        if info.split()[0] not in (b"100644", b"100755"):
            raise ValueError(f"{path}: expected an ordinary file at outline approval")
        data = await _git_blob(worktree, commit, path)
        if data is None:
            raise ValueError(f"{path}: missing at outline approval")
        files.append((path.removeprefix(prefix), data))
    if not files:
        raise ValueError(f"No spec files at outline approval {commit}")
    return _load_gate_module()._digest(sorted(files))


async def _shared_at(worktree: Path, project: str, commit: str) -> tuple[str, str] | None:
    index = await _git_blob(worktree, commit, f"{project}/spec/index.md")
    contracts = await _git_blob(worktree, commit, f"{project}/spec/contracts.md")
    ontology = await _git_blob(worktree, commit, f"{project}/spec/ontology.md")
    if index is None or ontology is None:
        return None
    try:
        shared = _load_specs_module().shared_contracts_from_texts(
            index.decode("utf-8"), contracts.decode("utf-8") if contracts is not None else None,
        )
        return shared["text"], ontology.decode("utf-8")
    except ValueError:
        return None


async def _assert_review_snapshot(worktree: Path, project: str, params: IntegratedReviewActivityInput) -> None:
    """Check the review file view and recorded intent pins before launch and adoption."""
    try:
        if await head_commit(worktree) != params.commit:
            raise ValueError("Integration HEAD no longer matches the review commit")
        actual_digest = _load_gate_module().spec_digest(worktree / project)
        if actual_digest != params.digest:
            raise ValueError("Integration spec digest no longer matches the review digest")
        pins = params.pins
        paths = {
            f"{project}/brief.md": pins["brief"],
            **{f"{project}/directions/{did}.md": blob for did, blob in pins["directions"].items()},
            **{f"{project}/decisions/{aid}.md": blob for aid, blob in pins["decisions"].items()},
        } if pins else {}
        await _require_clean(worktree, f"{project}/spec", *paths)
        for path, expected in paths.items():
            if await _blob_id(worktree, params.commit, path) != expected:
                raise ValueError(f"{path}: intent blob no longer matches the review pin")
    except ValueError as exc:
        _fail_fast(exc)


async def prepare_spec_cycle(params: PrepareCycleInput, *, root: Path | None = None) -> dict[str, Any]:
    """Pin admitted inputs, carry project history, and compute ordered Detail and verify scopes."""
    try:
        project = validate_project_id(params.project)
        wt = Path(params.worktree)
        if not wt.is_dir():
            raise FileNotFoundError(f"Specs worktree does not exist: {wt}")
        project_dir = wt / project
        resolved_root = repo_root() if root is None else root
        source, _ = await _pinned_source(params.source, project=project, root=resolved_root)
        await _require_clean(wt, *(f"{project}/{name}" for name in (
            "spec", "brief.md", "directions", "decisions", "questions", "cycles",
        )))
        base_commit = await head_commit(wt)
        specs = _load_specs_module()
        index = specs.parse_index(project_dir)
        all_features = [str(f["id"]) for f in index["features"]]
        if not all_features:
            raise ValueError(f"Project {project!r} spec/index.md lists no features")

        requested_features = list(params.features)
        unknown = [fid for fid in requested_features if fid not in set(all_features)]
        if unknown:
            raise ValueError(f"Requested unknown feature(s): {unknown}")

        directions = list(specs.parse_directions(project_dir))
        approve_rec = next(
            (
                d
                for d in directions
                if str(d.get("id")) == params.outline_approval
                and d.get("kind") == "outline_approve"
                and d.get("status") == "confirmed"
            ),
            None,
        )
        outline_approved = approve_rec is not None
        if approve_rec is not None:
            approve_n = int(approve_rec.get("n", 0))
            # Same rule as `modes`: any later revision, applied or not, needs a new approval.
            newer_revise = any(
                d.get("kind") == "outline_revise" and int(d.get("n", 0)) > approve_n
                for d in directions
            )
            if newer_revise:
                outline_approved = False

        queued = {d["id"] for d in directions if d["kind"] == "adjust" and d["status"] == "queued"}
        adjustments = list(dict.fromkeys(params.adjustments))
        if any(did not in queued for did in adjustments):
            raise ValueError("Cycle adjustments must name queued adjust directions")
        cycles = [rec for rec in specs.parse_cycles(project_dir) if rec["cycle"] < params.cycle]
        # A still-queued partial adjust is retried, not a new cycle-budget grant.
        attempted = set()
        for rec in reversed(cycles):
            if rec["outline_approval"] != params.outline_approval:
                continue
            if rec["decision"] == "converged":
                break
            attempted.update(rec["inputs"]["adjustments"])
        new_adjustments = [did for did in adjustments if did not in attempted]
        history = spec_scope.summarize_prior_cycles(
            all_features, cycles, outline_approval=params.outline_approval,
            current_cycle=params.cycle, current_adjustments=new_adjustments,
        )

        async def cycle_tip(record: dict[str, Any]) -> str:
            # Older records omit the post-merge pin. Their Git introduction contains that spec tree.
            return record.get("final_commit", "") or await _introduced_at(
                wt, base_commit, f"{project}/cycles/C-{record['cycle']}.md",
            )

        previous_tip = await cycle_tip(cycles[-1]) if cycles else ""
        changed = set(await _diff_changed_features(wt, project, previous_tip, base_commit))
        bands = {feature["id"]: feature["band"] for feature in index["features"]}
        questions = specs.parse_questions(project_dir)
        decisions = [adr for adr in specs.parse_decisions(project_dir) if adr["status"] == "accepted"]
        answered_map, answered = spec_scope.map_answered_questions(
            history["carry_source_questions"], questions, decisions, bands,
        )
        detail_scope, detail_reasons = spec_scope.compute_detail_scope(
            all_features=all_features, requested=requested_features,
            detail_done_before=history["detail_done_before"], carried_findings=history["carried_findings"],
            answered_map=answered_map, ac_gap_features=specs.feature_ac_gaps(project_dir),
            has_adjustments=bool(adjustments),
        )

        outline_commit = await _introduced_at(wt, base_commit, f"{project}/directions/{params.outline_approval}.md") if approve_rec else ""
        if approve_rec and not outline_commit:
            raise ValueError(f"Cannot recover the approval commit of {params.outline_approval}")
        pins = {
            "outline_approval": params.outline_approval,
            "outline_commit": outline_commit,
            "outline_digest": await _spec_digest_at(wt, project, outline_commit) if outline_commit else "",
            "brief": await _blob_id(wt, base_commit, f"{project}/brief.md"),
            "directions": {
                d["id"]: await _blob_id(wt, base_commit, f"{project}/directions/{d['id']}.md")
                for d in directions if d["status"] in ("confirmed", "applied") or d["id"] in adjustments
            },
            "decisions": {
                adr["id"]: await _blob_id(wt, base_commit, f"{project}/decisions/{adr['id']}.md")
                for adr in decisions
            },
        }
        # All accepted mapped ADRs affect the basis, not just answers from the carry cycle.
        _, mapped_adrs = spec_scope.map_answered_questions(
            (adr["source_question"] for adr in decisions), questions, decisions, bands,
        )
        feature_decisions: dict[str, list[str]] = {fid: [] for fid in all_features}
        decision_blobs: dict[str, dict[str, str]] = {fid: {} for fid in all_features}
        for answer in [*mapped_adrs, *answered]:
            fid, adr = answer["feature"], answer["adr"]
            if not fid:
                continue
            if adr:
                decision_blobs[fid][adr] = pins["decisions"][adr]
            decision_id = adr or answer["question"]
            if decision_id not in feature_decisions[fid]:
                feature_decisions[fid].append(decision_id)

        current_shared = (
            specs.shared_contracts(project_dir)["text"],
            (project_dir / "spec/ontology.md").read_bytes().decode("utf-8"),
        )
        evidence: dict[str, list[str]] = {}
        valid_passed: list[str] = []
        review_baselines: dict[str, str] = {}
        shared_history: dict[str, tuple[str, str] | None] = {}
        cycles_by_number = {rec["cycle"]: rec for rec in cycles}
        for fid in all_features:
            text = (project_dir / "spec/features" / f"{fid}.md").read_bytes().decode("utf-8")
            evidence[fid] = await asyncio.to_thread(
                source_pin.allowed_evidence, project, fid, source, feature_text=text,
                carried_findings=history["carried_findings"], root=resolved_root,
            ) if source else []
            prior = history["prior_pass_records"].get(fid)
            if not prior:
                continue
            prior_shared = None
            if not prior["basis"]:
                tip = await cycle_tip(cycles_by_number[prior["cycle"]])
                if tip and tip not in shared_history:
                    shared_history[tip] = await _shared_at(wt, project, tip)
                prior_shared = shared_history.get(tip)
            digest = spec_scope.basis_digest(
                feature_text=text, contracts_text=current_shared[0], ontology_text=current_shared[1],
                decisions=decision_blobs[fid], source_commit=source.get("commit", ""), evidence=evidence[fid],
            )
            if spec_scope.pass_is_valid(prior, current_basis=digest, prior_shared=prior_shared,
                                        current_shared=current_shared):
                valid_passed.append(fid)
                review_baselines[fid] = prior["verified_commit"]

        return {
            **history,
            "base_commit": base_commit,
            "all_features": all_features,
            "outline_approved": outline_approved,
            "existing_open_blocking_questions": _open_blocking_questions_on_disk(project_dir),
            "source": source,
            "pins": pins,
            "answered": answered,
            "adjustments": adjustments,
            "new_adjustments": new_adjustments,
            "changed_features": [fid for fid in all_features if fid in changed],
            "detail_scope": detail_scope,
            "detail_reasons": detail_reasons,
            "verify_scope": spec_scope.compute_verify_scope(
                all_features=all_features, requested=requested_features, detail_scope=detail_scope,
                changed_features=changed, carried_findings=history["carried_findings"], valid_passed=valid_passed,
            ),
            "valid_passed_features": valid_passed,
            "review_baselines": review_baselines,
            "feature_decisions": feature_decisions,
            "decision_blobs": decision_blobs,
            "evidence": evidence,
        }
    except (ValueError, KeyError, FileNotFoundError) as exc:
        _fail_fast(exc)
        raise  # pragma: no cover


@activity.defn(name="v2_prepare_cycle")
async def prepare_spec_cycle_activity(params: PrepareCycleInput) -> dict[str, Any]:
    """Temporal Activity entrypoint for preparing cycle inputs from `Vaults/Specs`."""
    return await prepare_spec_cycle(params)


@activity.defn(name="v2_ensure_feature_worktree")
async def ensure_feature_worktree_activity(
    params: EnsureFeatureWorktreeInput,
) -> dict[str, Any]:
    """Create or reconcile `<Tmp/worktrees/Vaults/Specs/wt/<project>/<fid>-c<n>>`."""
    branch, wt_path = feature_worktree_path(
        params.specs_repo, params.project, params.feature, params.cycle
    )
    return await ensure_task_worktree(
        repo=params.specs_repo,
        branch=branch,
        worktree=wt_path,
        base_commit=params.base_commit,
    )


@activity.defn(name="v2_merge_passed_features")
async def merge_passed_features_activity(
    params: MergePassedFeaturesInput,
) -> dict[str, Any]:
    """Merge exact verified SHAs in the parent's index order; keep rejected drafts."""
    project = validate_project_id(params.project)
    wt = Path(params.worktree)
    merged: list[str] = []
    conflicts: dict[str, list[str]] = {}
    bases: dict[str, str] = {}
    shared = None
    for idx, cand in enumerate(params.candidates, start=1):
        fid = _validate_feature_id(cand["feature"])
        branch = cand["branch"]
        verified = cand.get("verified_commit", "")
        _heartbeat({"stage": "merge", "feature": fid, "index": idx, "total": len(params.candidates)})
        if not re.fullmatch(r"[0-9a-f]{40}", verified):
            conflicts[fid] = ["Missing exact verified commit; refusing merge"]
            continue
        tip = await resolve_commit(wt, f"refs/heads/{branch}")
        if tip != verified:
            # A previous attempt may have left this candidate's conflicted merge pending.
            if await merge_head(wt) == verified:
                await abort_merge(wt)
            conflicts[fid] = [f"Branch tip moved after verification: expected {verified}, found {tip or 'missing'}"]
            continue
        basis = ""
        if params.base_commit:
            if shared is None:
                shared = await _shared_at(wt, project, params.base_commit)
                if shared is None:
                    raise ValueError("Unable to recover shared inputs at cycle base")
            text = await _git_blob(wt, verified, f"{project}/spec/features/{fid}.md")
            if text is None:
                conflicts[fid] = ["Verified commit does not contain the feature file"]
                continue
            basis = spec_scope.basis_digest(
                feature_text=text.decode("utf-8"), contracts_text=shared[0], ontology_text=shared[1],
                decisions=params.decisions.get(fid, {}), source_commit=params.source_commit,
                evidence=params.evidence.get(fid, []),
            )
        msg = f"spec({project}): merge {fid} c{params.cycle}"
        # Never merge by branch name, even if its ref moves after the check above.
        res = await merge_task_branch(wt, verified, message=msg)
        if res["merged"]:
            merged.append(fid)
            bases[fid] = basis
        else:
            conflicted_files = list(res.get("conflicted_files", []))
            await abort_merge(wt)
            conflicts[fid] = conflicted_files

    return {"merged": merged, "conflicts": conflicts, "bases": bases, "commit": await head_commit(wt)}


@activity.defn(name="v2_write_questions")
async def write_spec_questions_activity(params: WriteQuestionsInput) -> dict[str, Any]:
    """Serialize returned questions to `questions/Q-<n>.md` idempotently before gating."""
    project = validate_project_id(params.project)
    project_dir = Path(params.worktree) / project
    specs = _load_specs_module()
    existing = _existing_open_question_signatures(project_dir)

    written_ids: list[str] = []
    has_blocking = False
    for raw in params.questions:
        q = {
            "requirement": str(raw["requirement"]),
            "text": str(raw["text"]).strip(),
            "blocking": bool(raw.get("blocking", True)),
            "raised_by": str(raw.get("raised_by") or "productforge"),
        }
        if q["blocking"]:
            has_blocking = True
        sig = (q["requirement"], q["raised_by"], q["blocking"], q["text"])
        if sig in existing:
            q_id = existing[sig]
        else:
            n = int(specs.next_number(project_dir, "Q"))
            specs.write_question(project_dir, q, n)
            q_id = f"Q-{n}"
            existing[sig] = q_id
        if q_id not in written_ids:
            written_ids.append(q_id)

    return {"question_ids": written_ids, "has_blocking": has_blocking}


@activity.defn(name="v2_readiness_gate")
async def readiness_gate_v2_activity(params: ReadinessGateV2Input) -> dict[str, Any]:
    """Run `gate.check_v2` on the integrated `spec/` snapshot."""
    project = validate_project_id(params.project)
    project_dir = Path(params.worktree) / project
    gate = _load_gate_module()
    res = gate.check_v2(
        project_dir,
        integrated=params.integrated,
        feature_results=dict(params.feature_results),
        open_high_issues=int(params.open_high_issues),
        outline_approved=bool(params.outline_approved),
    )
    return {
        "ready": bool(res["ready"]),
        "failures": list(res["failures"]),
        "digest": str(res.get("digest", "")),
    }


@activity.defn(name="v2_write_cycle_record")
async def write_cycle_record_activity(params: WriteCycleRecordInput) -> dict[str, Any]:
    """Render and write `<project>/cycles/C-<n>.md` via `specs.render_cycle_record`."""
    project = validate_project_id(params.project)
    project_dir = Path(params.worktree) / project
    specs = _load_specs_module()
    rendered = str(specs.render_cycle_record(dict(params.record), date=params.date))
    cycle_path = project_dir / "cycles" / f"C-{params.cycle}.md"
    cycle_path.parent.mkdir(parents=True, exist_ok=True)
    cycle_path.write_text(rendered, encoding="utf-8")
    return {"path": f"{project}/cycles/C-{params.cycle}.md"}
