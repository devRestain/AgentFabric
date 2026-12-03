"""Time-skipping Temporal workflow, child-workflow, merge, conflict, batching, scope, and Replayer tests for revision 2."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.common import RetryPolicy
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

import productforge
import productforge.gate as gate
from productforge.activities import compute_spec_snapshot_activity
from productforge.git_ops import head_commit
from productforge.models import (
    SPEC_FEATURE_GRAPH_NAME,
    NotifyInput,
    SpecCycleInput,
    SpecFeatureState,
    SpecOutlineInput,
)
from productforge.spec_feature_graph import (
    DetailActivityInput,
    IntegratedReviewActivityInput,
    OutlineActivityInput,
    build_spec_feature_graph,
)
from productforge.spec_v2_activities import (
    commit_feature_spec_activity,
    commit_v2_records_activity,
    commit_v2_spec_activity,
    ensure_feature_worktree_activity,
    mark_directions_applied_activity,
    merge_passed_features_activity,
    outline_check_activity,
    prepare_spec_cycle_activity,
    readiness_gate_v2_activity,
    render_status_activity,
    write_cycle_record_activity,
    write_spec_questions_activity,
)
from productforge.spec_v2_workflows import (
    SpecCycleWorkflow,
    SpecFeatureWorkflow,
    SpecOutlineWorkflow,
)

TEST_ACTIVITY_METADATA: dict[str, Any] = {
    "execute_in": "activity",
    "start_to_close_timeout": timedelta(seconds=30),
    "heartbeat_timeout": timedelta(seconds=15),
    "retry_policy": RetryPolicy(maximum_attempts=3),
}

ALLOWED_V2_NODES = frozenset(
    {
        "outline",
        "outline_check",
        "outline_done",
        "detail",
        "feature_start",
        "find_issues",
        "revise",
        "review",
        "fix",
        "feature_done",
        "merge",
        "integrated_review",
        "readiness_gate",
        "cycle_done",
    }
)
ALLOWED_V2_STATUSES = frozenset(
    {
        "running",
        "needs_human",
        "ready",
        "outlined",
        "check_failed",
        "pass",
        "budget_exhausted",
        "scope_violation",
        "conflict",
        "continue",
        "converged",
        "stop",
    }
)
ALLOWED_FACT_KEYS = frozenset(
    {
        # Existing fact keys
        "open_high_issues",
        "questions",
        "commit",
        "findings",
        "digest",
        "gate_failures",
        "budget",
        "step",
        "steps",
        "elapsed_min",
        "level",
        "round",
        "segment",
        "tasks_done",
        "tasks_total",
        "checks_passed",
        "checks_total",
        "ac_met",
        "ac_total",
        "conflicts",
        # New revision 2 fact keys (impl.md section 3)
        "cycle",
        "features_total",
        "features_run",
        "features_passed",
        "features_exhausted",
        "merged",
        "review",
        "review_budget",
        "decision",
        "stop_reason",
        "failures",
        "feature",
    }
)
FEATURE_NODES = frozenset({"find_issues", "revise", "review", "fix", "feature_done"})


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _init_specs_project(
    root_tmp: Path,
    project: str = "demo",
    features: list[str] | None = None,
) -> tuple[Path, Path]:
    """Create a Vaults/Specs repo + linked `<project>` integration checkout."""
    features = features or ["auth", "search", "billing"]
    specs_repo = root_tmp / "Vaults" / "Specs"
    specs_repo.mkdir(parents=True, exist_ok=True)
    _git(specs_repo, "init", "-b", "main")
    _git(specs_repo, "config", "user.name", "Test Author")
    _git(specs_repo, "config", "user.email", "test@example.invalid")
    (specs_repo / "AGENTS.md").write_text("# Specs\n", encoding="utf-8")
    _git(specs_repo, "add", "--", "AGENTS.md")
    _git(specs_repo, "commit", "-m", "init main")

    integration_wt = root_tmp / "Tmp" / "worktrees" / "Vaults" / "Specs" / project
    integration_wt.parent.mkdir(parents=True, exist_ok=True)
    _git(specs_repo, "worktree", "add", "-b", project, str(integration_wt), "main")

    proj = integration_wt / project
    (proj / "spec" / "features").mkdir(parents=True)
    (proj / "directions").mkdir(parents=True)
    (proj / "brief.md").write_text("# 개요\n데모 프로젝트 브리프입니다.\n", encoding="utf-8")

    rows = []
    for idx, fid in enumerate(features, start=1):
        lo = idx * 100
        hi = lo + 99
        rows.append(
            f"| `{fid}` | [features/{fid}.md](features/{fid}.md) | REQ-{lo}..REQ-{hi} | {fid} 설명 |"
        )
        (proj / "spec" / "features" / f"{fid}.md").write_text(
            f"# {fid}\n\n## REQ-{lo}: {fid} 기본 요구사항\n- AC-{lo}-1: 정상 동작한다.\n  - Verify: `true`\n",
            encoding="utf-8",
        )

    (proj / "spec" / "index.md").write_text(
        f"# {project}\n\n[용어](ontology.md)\n\n## 기능 지도\n\n"
        "| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n\n## 공유 계약\n\n공통 오류 규칙을 따릅니다.\n",
        encoding="utf-8",
    )
    (proj / "spec" / "ontology.md").write_text(
        "# 용어\n\n## 용어\n- 항목: 기본 단위\n\n## 관계\n- 기능은 항목을 사용합니다.\n",
        encoding="utf-8",
    )
    (proj / "directions" / "D-1.md").write_text(
        "---\nkind: outline_revise\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-04T00:00:00Z\n---\n"
        "## User words\n기능을 정리해 주세요.\n\n## Directives\n- D1: 기능 지도를 정리한다.\n",
        encoding="utf-8",
    )
    (proj / "directions" / "D-2.md").write_text(
        "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-04T00:01:00Z\n---\n"
        "## User words\n개요 승인합니다.\n\n## Directives\n",
        encoding="utf-8",
    )
    (proj / "directions" / "D-3.md").write_text(
        "---\nkind: adjust\nstatus: queued\nrecorded_by: blacksmith\ndate: 2026-12-04T00:02:00Z\n---\n"
        "## User words\n경계 조건을 보완해 주세요.\n\n## Directives\n- D1: 빈 입력 기준을 추가한다.\n",
        encoding="utf-8",
    )

    to_add = [
        f"{project}/brief.md",
        f"{project}/spec/index.md",
        f"{project}/spec/ontology.md",
        f"{project}/directions/D-1.md",
        f"{project}/directions/D-2.md",
        f"{project}/directions/D-3.md",
        *[f"{project}/spec/features/{fid}.md" for fid in features],
    ]
    _git(integration_wt, "add", "--", *to_add)
    _git(integration_wt, "commit", "-m", "init project")
    return specs_repo, integration_wt


def _install_w1_doubles(
    monkeypatch: pytest.MonkeyPatch,
    features: list[str],
    *,
    outline_failures_seq: list[list[str]] | None = None,
    gate_failures: list[str] | None = None,
) -> dict[str, Any]:
    """Install contract-faithful W1 doubles (`specs`, `status`, `gate.check_v2`) per impl.md §2."""
    state: dict[str, Any] = {
        "outline_check_calls": 0,
        "status_renders": [],
        "marked_directions": [],
        "gate_calls": [],
    }
    specs_mod = types.ModuleType("productforge.specs")

    def parse_index(project_dir: Path) -> dict[str, Any]:
        return {
            "title": project_dir.name,
            "features": [
                {
                    "id": fid,
                    "file": f"features/{fid}.md",
                    "band": [idx * 100, idx * 100 + 99],
                    "summary": f"{fid} 설명",
                }
                for idx, fid in enumerate(features, start=1)
            ],
        }

    def outline_check(project_dir: Path) -> list[str]:
        idx = state["outline_check_calls"]
        state["outline_check_calls"] += 1
        if outline_failures_seq is None:
            return []
        if idx < len(outline_failures_seq):
            return list(outline_failures_seq[idx])
        return list(outline_failures_seq[-1])

    def parse_directions(project_dir: Path) -> list[dict[str, Any]]:
        d_dir = project_dir / "directions"
        if not d_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(d_dir.glob("D-*.md"), key=lambda p: int(p.stem.split("-")[1])):
            text = path.read_text(encoding="utf-8")
            parts = text.split("---", 2)
            fields: dict[str, str] = {}
            for line in parts[1].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    fields[k.strip()] = v.strip()
            out.append(
                {
                    "id": path.stem,
                    "n": int(path.stem.split("-")[1]),
                    "kind": fields["kind"],
                    "status": fields["status"],
                    "recorded_by": fields.get("recorded_by", "blacksmith"),
                    "date": fields.get("date", ""),
                    "user_words": "",
                    "directives": [],
                }
            )
        return out

    def set_direction_status(path: Path, status: str) -> None:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        new_lines = [
            f"status: {status}" if line.startswith("status:") else line for line in lines
        ]
        path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        state["marked_directions"].append((path.stem, status))

    def render_cycle_record(record: dict[str, Any], *, date: str) -> str:
        # Strict validation matching W1's render_cycle_record (impl.md §1 & §9).
        expected_top = {
            "cycle",
            "workflow_id",
            "base_commit",
            "outline_approval",
            "inputs",
            "detail",
            "features",
            "merged",
            "integrated",
            "gate",
            "questions",
            "decision",
            "stop_reason",
            "summary",
        }
        assert set(record.keys()) - {"final_commit"} == expected_top, f"Unexpected cycle record keys: {set(record.keys())}"
        assert len(record["base_commit"]) == 40 and all(c in "0123456789abcdef" for c in record["base_commit"])
        assert set(record["inputs"].keys()) == {"carried_from", "findings", "adjustments"}
        assert set(record["detail"].keys()) == {"commit", "changed_features", "outline_proposals"}
        assert set(record["integrated"].keys()) == {"verdict", "digest", "findings"}
        assert record["integrated"]["verdict"] in {"pass", "fail", "skipped"}
        for finding in record["integrated"]["findings"]:
            assert set(finding.keys()) == {"level", "feature", "requirement", "severity", "text"}
        for fid, frec in record["features"].items():
            assert set(frec.keys()) == {"result", "reviews", "findings", "branch", "commit", "workflow_id"}
            for finding in frec["findings"]:
                assert set(finding.keys()) == {"severity", "requirement", "text"}
        assert set(record["gate"].keys()) == {"ready", "failures"}
        for q_id in record["questions"]:
            assert isinstance(q_id, str) and q_id.startswith("Q-") and q_id[2:].isdigit()
        if record["decision"] == "stop":
            assert record["stop_reason"] in {"outline", "question", "no_progress", "cycle_budget", "error"}
        else:
            assert record["stop_reason"] == ""

        digest = str((record.get("integrated") or {}).get("digest", ""))
        fm = (
            "---\n"
            f"cycle: {record['cycle']}\n"
            f"workflow_id: {record['workflow_id']}\n"
            f"date: {date}\n"
            f"base_commit: {record['base_commit']}\n"
            f"outline_approval: {record['outline_approval']}\n"
            f"decision: {record['decision']}\n"
            f"stop_reason: {json.dumps(record['stop_reason'])}\n"
            f"digest: {json.dumps(digest)}\n"
            "---\n"
        )
        body = (
            "## 요약\n\n"
            f"{record['summary']}\n\n"
            "## 기록\n"
            "```json\n"
            + json.dumps(record, indent=2, ensure_ascii=False)
            + "\n```\n"
        )
        return fm + body

    def parse_cycle_text(text: str) -> dict[str, Any]:
        parts = text.split("---", 2)
        fm: dict[str, str] = {}
        for line in parts[1].strip().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip().strip('"')
        start = text.index("```json\n") + len("```json\n")
        end = text.index("\n```", start)
        rec = json.loads(text[start:end])
        return {**rec, "date": fm.get("date", ""), "digest": fm.get("digest", "")}

    def parse_cycles(project_dir: Path) -> list[dict[str, Any]]:
        c_dir = project_dir / "cycles"
        if not c_dir.is_dir():
            return []
        paths = sorted(c_dir.glob("C-*.md"), key=lambda p: int(p.stem.split("-")[1]))
        return [parse_cycle_text(p.read_text(encoding="utf-8")) for p in paths]

    def next_number(project_dir: Path, kind: str) -> int:
        folder = {"D": "directions", "Q": "questions", "ADR": "decisions", "C": "cycles"}[kind]
        target = project_dir / folder
        if not target.is_dir():
            return 1
        nums = [
            int(p.stem.split("-")[1])
            for p in target.glob(f"{kind}-*.md")
            if p.stem.split("-")[1].isdigit()
        ]
        return (max(nums) + 1) if nums else 1

    def write_question(project_dir: Path, question: dict[str, Any], n: int) -> Path:
        q_dir = project_dir / "questions"
        q_dir.mkdir(parents=True, exist_ok=True)
        path = q_dir / f"Q-{n}.md"
        blocking = "true" if question.get("blocking", True) else "false"
        path.write_text(
            "---\n"
            f"blocking: {blocking}\n"
            f"requirement: {question['requirement']}\n"
            f"raised_by: {question.get('raised_by', 'productforge')}\n"
            "status: open\n"
            "answer: null\n"
            "---\n"
            f"{question['text']}\n",
            encoding="utf-8",
        )
        return path

    specs_mod.parse_index = parse_index  # type: ignore[attr-defined]
    specs_mod.outline_check = outline_check  # type: ignore[attr-defined]
    specs_mod.parse_directions = parse_directions  # type: ignore[attr-defined]
    specs_mod.set_direction_status = set_direction_status  # type: ignore[attr-defined]
    specs_mod.render_cycle_record = render_cycle_record  # type: ignore[attr-defined]
    specs_mod.parse_cycle_text = parse_cycle_text  # type: ignore[attr-defined]
    specs_mod.parse_cycles = parse_cycles  # type: ignore[attr-defined]
    specs_mod.next_number = next_number  # type: ignore[attr-defined]
    specs_mod.write_question = write_question  # type: ignore[attr-defined]

    status_mod = types.ModuleType("productforge.status")

    def render_status(
        project_dir: Path,
        *,
        source_commit: str,
        observed_at: str,
        pr: dict[str, Any] | None = None,
    ) -> str:
        state["status_renders"].append(
            {"project": project_dir.name, "source_commit": source_commit, "observed_at": observed_at}
        )
        return (
            "<!-- generated summary, not an authority -->\n"
            f"# {project_dir.name} 상태\n"
            f"- commit: {source_commit}\n"
            f"- observed_at: {observed_at}\n"
            "## 재개 지점\n다음 작업을 진행합니다.\n"
        )

    status_mod.render = render_status  # type: ignore[attr-defined]

    def check_v2(
        project_dir: Path,
        *,
        integrated: dict[str, Any] | None,
        feature_results: dict[str, str],
        open_high_issues: int,
        outline_approved: bool,
    ) -> dict[str, Any]:
        digest = gate.spec_digest(project_dir)
        state["gate_calls"].append(
            {
                "integrated": integrated,
                "feature_results": dict(feature_results),
                "open_high_issues": open_high_issues,
                "outline_approved": outline_approved,
                "digest": digest,
            }
        )
        failures: list[str] = list(gate_failures or [])
        if not outline_approved:
            failures.append("outline not approved")
        if open_high_issues > 0:
            failures.append(f"{open_high_issues} open high issues")
        for fid in features:
            if feature_results.get(fid) != "pass":
                failures.append(f"feature {fid} not passed ({feature_results.get(fid)})")
        if not isinstance(integrated, dict) or integrated.get("verdict") != "pass" or integrated.get("digest") != digest:
            failures.append("integrated review did not pass at current digest")
        q_dir = project_dir / "questions"
        if q_dir.is_dir():
            for qfile in q_dir.glob("Q-*.md"):
                txt = qfile.read_text(encoding="utf-8")
                if "blocking: true" in txt and "status: open" in txt:
                    failures.append(f"open blocking question {qfile.name}")
        return {"ready": not failures, "failures": failures, "digest": digest}

    monkeypatch.setitem(sys.modules, "productforge.specs", specs_mod)
    monkeypatch.setitem(sys.modules, "productforge.status", status_mod)
    monkeypatch.setattr(productforge, "specs", specs_mod, raising=False)
    monkeypatch.setattr(productforge, "status", status_mod, raising=False)
    monkeypatch.setattr(gate, "check_v2", check_v2, raising=False)
    return state


def _make_recording_notify(notices: list[NotifyInput]):
    count_facts = {
        "cycle",
        "features_total",
        "features_run",
        "features_passed",
        "features_exhausted",
        "merged",
        "conflicts",
        "review",
        "review_budget",
        "findings",
        "failures",
        "gate_failures",
        "open_high_issues",
        "questions",
        "step",
        "steps",
        "round",
        "budget",
        "elapsed_min",
    }
    cycle_and_feature_nodes = {
        "detail",
        "feature_start",
        "find_issues",
        "revise",
        "review",
        "fix",
        "feature_done",
        "merge",
        "integrated_review",
        "readiness_gate",
        "cycle_done",
    }

    @activity.defn(name="notify")
    async def mock_notify(notice: NotifyInput) -> dict[str, Any]:
        assert notice.node in ALLOWED_V2_NODES, f"Unexpected node {notice.node!r}"
        assert notice.phase in ("start", "end")
        assert notice.status in ALLOWED_V2_STATUSES, f"Unexpected status {notice.status!r}"
        unknown_facts = set(notice.facts) - ALLOWED_FACT_KEYS
        assert not unknown_facts, f"Unlisted fact keys in {notice.node}: {unknown_facts}"
        step, steps = notice.facts["step"], notice.facts["steps"]
        assert type(step) is int and type(steps) is int and 1 <= step <= steps <= 6
        assert type(notice.facts["elapsed_min"]) is int and notice.facts["elapsed_min"] >= 0
        for key in count_facts & set(notice.facts):
            assert type(notice.facts[key]) is int, f"Fact {key!r} must be int, got {notice.facts[key]!r}"
        if notice.node in cycle_and_feature_nodes:
            assert "cycle" in notice.facts, f"Cycle/feature notice {notice.node} missing 'cycle' fact"
        if notice.node == "feature_start":
            assert notice.phase == "end", "feature_start must be emitted with phase='end'"
        if notice.node == "cycle_done":
            assert notice.verdict in {"pass", "fail", "skipped"}
        if notice.node in FEATURE_NODES:
            assert notice.thread != "", f"Feature node {notice.node} must set thread=<fid>"
            assert notice.thread == notice.facts.get("feature")
        else:
            assert notice.thread == "", f"Non-feature node {notice.node} must use main channel thread=''"
        notices.append(notice)
        return {"notice_id": notice.notice_id, "outcome": "delivered"}

    return mock_notify


@pytest_asyncio.fixture(scope="module")
async def temporal_env():
    async with await WorkflowEnvironment.start_time_skipping() as env:
        yield env


# --- SpecOutlineWorkflow tests ---


@pytest.mark.asyncio
async def test_outline_happy_path_marks_directions_writes_status_and_replays(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, wt = _init_specs_project(tmp_path, features=["auth", "search"])
    w1 = _install_w1_doubles(monkeypatch, ["auth", "search"])
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_outline")
    async def mock_outline(params: OutlineActivityInput) -> dict[str, Any]:
        assert params.attempt == 1
        assert params.directions == ["D-1"]
        (Path(params.worktree) / params.project / "spec" / "index.md").write_text(
            "# demo\n\n[용어](ontology.md)\n\n## 기능 지도\nupdated\n\n## 공유 계약\n계약\n",
            encoding="utf-8",
        )
        return {
            "files": ["demo/spec/index.md"],
            "summary": "개요를 최신 지시에 맞춰 정리했습니다.",
            "needs_human": False,
            "questions": [],
            "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "반영됨"}],
            "proposals": ["인증 토큰 만료 정책 추후 검토"],
        }

    tq = "tq-v2-outline-happy"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecOutlineWorkflow],
        activities=[
            _make_recording_notify(notices),
            mock_outline,
            commit_v2_spec_activity,
            outline_check_activity,
            mark_directions_applied_activity,
            render_status_activity,
            commit_v2_records_activity,
            write_spec_questions_activity,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            "SpecOutlineWorkflow",
            {
                "project": "demo",
                "worktree": str(wt),
                "round": 1,
                "directions": ["D-1"],
            },
            id="pf-demo-outline-1",
            task_queue=tq,
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result["status"] == "outlined"
    assert result["failures"] == []
    assert result["questions"] == []
    assert result["proposals"] == ["인증 토큰 만료 정책 추후 검토"]
    assert result["commit"] == await head_commit(wt)
    assert w1["outline_check_calls"] == 1
    assert w1["marked_directions"] == [("D-1", "applied")]
    assert "status: applied" in (wt / "demo" / "directions" / "D-1.md").read_text(encoding="utf-8")
    assert (wt / "demo" / "STATUS.md").is_file()
    assert len(w1["status_renders"]) == 1
    assert w1["status_renders"][0]["observed_at"].endswith("Z")
    assert _git(wt, "status", "--porcelain") == ""

    assert [(n.node, n.phase, n.status, n.thread) for n in notices] == [
        ("outline", "start", "running", ""),
        ("outline", "end", "running", ""),
        ("outline_check", "start", "running", ""),
        ("outline_check", "end", "pass", ""),
        ("outline_done", "end", "outlined", ""),
    ]
    assert len({n.notice_id for n in notices}) == len(notices)
    assert not any(ev.HasField("workflow_task_failed_event_attributes") for ev in history.events)
    await Replayer(workflows=[SpecOutlineWorkflow]).replay_workflow(
        WorkflowHistory.from_json(handle.id, history.to_json())
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("second_pass", [True, False])
async def test_outline_check_failure_triggers_one_corrective_write_then_pass_or_fail(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    second_pass: bool,
) -> None:
    _, wt = _init_specs_project(tmp_path, features=["auth"])
    failures_seq = [["broken link in index.md"], [] if second_pass else ["still broken link"]]
    w1 = _install_w1_doubles(monkeypatch, ["auth"], outline_failures_seq=failures_seq)
    notices: list[NotifyInput] = []
    attempts_seen: list[tuple[int, list[str]]] = []

    @activity.defn(name="v2_outline")
    async def mock_outline(params: OutlineActivityInput) -> dict[str, Any]:
        attempts_seen.append((params.attempt, list(params.prior_failures)))
        (Path(params.worktree) / params.project / "spec" / "index.md").write_text(
            f"# demo attempt {params.attempt}\n", encoding="utf-8"
        )
        return {
            "files": ["demo/spec/index.md"],
            "summary": f"개요 {params.attempt}차 작성을 마쳤습니다.",
            "needs_human": False,
            "questions": [],
            "directives_applied": [{"directive": "D-1/D1", "applied": True, "note": "수정"}],
            "proposals": [],
        }

    tq = f"tq-v2-outline-corr-{second_pass}"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecOutlineWorkflow],
        activities=[
            _make_recording_notify(notices),
            mock_outline,
            commit_v2_spec_activity,
            outline_check_activity,
            mark_directions_applied_activity,
            render_status_activity,
            commit_v2_records_activity,
            write_spec_questions_activity,
        ],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecOutlineWorkflow.run,
            SpecOutlineInput(project="demo", worktree=str(wt), round=2, directions=["D-1"]),
            id=f"pf-demo-outline-corr-{second_pass}",
            task_queue=tq,
        )

    assert attempts_seen == [(1, []), (2, ["broken link in index.md"])]
    assert w1["outline_check_calls"] == 2
    assert len({n.notice_id for n in notices}) == len(notices)
    if second_pass:
        assert result["status"] == "outlined"
        assert result["failures"] == []
        assert w1["marked_directions"] == [("D-1", "applied")]
        assert notices[-1].status == "outlined"
    else:
        assert result["status"] == "check_failed"
        assert result["failures"] == ["still broken link"]
        assert w1["marked_directions"] == []
        assert "status: confirmed" in (wt / "demo" / "directions" / "D-1.md").read_text(encoding="utf-8")
        assert notices[-1].status == "check_failed"


@pytest.mark.asyncio
async def test_outline_needs_human_writes_questions_and_leaves_directions_unapplied(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, wt = _init_specs_project(tmp_path, features=["auth"])
    w1 = _install_w1_doubles(monkeypatch, ["auth"])
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_outline")
    async def mock_outline(params: OutlineActivityInput) -> dict[str, Any]:
        return {
            "files": [],
            "summary": "핵심 인증 방식 결정이 필요합니다.",
            "needs_human": True,
            "questions": [
                {
                    "requirement": "none",
                    "text": "세션과 토큰 중 어느 방식을 쓰시겠습니까?",
                    "blocking": True,
                    "raised_by": "spec_draft_full",
                }
            ],
            "directives_applied": [],
            "proposals": [],
        }

    tq = "tq-v2-outline-human"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecOutlineWorkflow],
        activities=[
            _make_recording_notify(notices),
            mock_outline,
            commit_v2_spec_activity,
            outline_check_activity,
            mark_directions_applied_activity,
            render_status_activity,
            commit_v2_records_activity,
            write_spec_questions_activity,
        ],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecOutlineWorkflow.run,
            SpecOutlineInput(project="demo", worktree=str(wt), round=1, directions=["D-1"]),
            id="pf-demo-outline-human",
            task_queue=tq,
        )

    assert result["status"] == "needs_human"
    assert result["questions"] == ["Q-1"]
    assert w1["outline_check_calls"] == 0
    assert w1["marked_directions"] == []
    assert (wt / "demo" / "questions" / "Q-1.md").is_file()
    assert "requirement: none" in (wt / "demo" / "questions" / "Q-1.md").read_text(encoding="utf-8")
    assert _git(wt, "status", "--porcelain") == ""
    assert notices[-1].status == "needs_human"


# --- SpecCycleWorkflow + SpecFeatureWorkflow tests ---


@pytest.mark.asyncio
async def test_cycle_three_features_pass_exhausted_needs_human_passed_only_merge_and_threads(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = ["auth", "search", "billing"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []
    node_calls: dict[str, list[str]] = {fid: [] for fid in features}
    active_children = {"now": 0, "peak": 0}
    child_ids_seen: dict[str, str] = {}

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        for fid in params.batch_features:
            p = Path(params.worktree) / params.project / "spec" / "features" / f"{fid}.md"
            p.write_text(p.read_text(encoding="utf-8") + "\n<!-- detailed -->\n", encoding="utf-8")
        return {
            "files": [f"demo/spec/features/{fid}.md" for fid in params.batch_features],
            "summary": "세 기능의 상세 인수 기준을 작성했습니다.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        child_ids_seen[fid] = state["workflow_id"]
        active_children["now"] += 1
        active_children["peak"] = max(active_children["peak"], active_children["now"])
        await asyncio.sleep(0.05)
        node_calls[fid].append("find_issues")
        if fid == "billing":
            active_children["now"] -= 1
            return {
                "issues": [
                    {
                        "id": "ISS-1",
                        "severity": "high",
                        "requirement": "REQ-300",
                        "text": "환불 기한 정책이 필요합니다.",
                        "needs_human": True,
                    }
                ],
                "summary": "결제 기능에서 사용자 결정이 필요합니다.",
                "needs_human": True,
                "questions": [
                    {
                        "requirement": "REQ-300",
                        "text": "환불 기한 정책이 필요합니다.",
                        "blocking": True,
                        "raised_by": "spec_issue_finder",
                    }
                ],
            }
        return {"issues": [], "summary": "문제 탐색을 마쳤습니다.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        node_calls[fid].append("revise")
        fpath = Path(state["worktree"]) / state["project"] / "spec" / "features" / f"{fid}.md"
        fpath.write_text(
            fpath.read_text(encoding="utf-8") + f"\n<!-- revised {fid} -->\n",
            encoding="utf-8",
        )
        return {
            "files": [f"{state['project']}/spec/features/{fid}.md"],
            "addressed": [],
            "summary": "기능 문서를 보완했습니다.",
            "needs_human": False,
            "questions": [],
        }

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        rev_num = int(state["reviews"]) + 1
        node_calls[fid].append(f"review-{rev_num}")
        if fid == "auth":
            active_children["now"] -= 1
            return {
                "reviews": rev_num,
                "verdict": "pass",
                "findings": [],
                "summary": "인증 기능 검토를 통과했습니다.",
                "needs_human": False,
                "questions": [],
            }
        # search fails all 5 reviews -> budget_exhausted
        if rev_num == state["review_budget"]:
            active_children["now"] -= 1
        return {
            "reviews": rev_num,
            "verdict": "fail",
            "findings": [
                {
                    "severity": "high",
                    "requirement": "REQ-200",
                    "text": f"검색 오류 기준 부족 ({rev_num})",
                }
            ],
            "summary": "검색 기준 보완이 더 필요합니다.",
            "needs_human": False,
            "questions": [],
        }

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        node_calls[fid].append(f"fix-{state['reviews']}")
        fpath = Path(state["worktree"]) / state["project"] / "spec" / "features" / f"{fid}.md"
        fpath.write_text(
            fpath.read_text(encoding="utf-8") + f"\n<!-- fix {state['reviews']} -->\n",
            encoding="utf-8",
        )
        return {
            "files": [f"{state['project']}/spec/features/{fid}.md"],
            "addressed": ["REQ-200"],
            "summary": "검토 지적을 수정했습니다.",
            "needs_human": False,
            "questions": [],
        }

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        assert params.merged == ["auth"]
        return {
            "verdict": "fail",
            "digest": params.digest,
            "findings": [
                {
                    "level": "detail",
                    "feature": "search",
                    "severity": "high",
                    "requirement": "REQ-200",
                    "text": "검색 기능 미병합 상태입니다.",
                }
            ],
            "summary": "미병합 기능 보완이 필요합니다.",
        }

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-cycle-3feat"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=1,
                outline_approval="D-2",
                adjustments=["D-3"],
                max_parallel=2,
                review_budget=5,
            ),
            id="pf-demo-cycle-1",
            task_queue=tq,
        )

    # Deterministic child IDs and bounded max_parallel=2 concurrency.
    assert child_ids_seen == {
        "auth": "pf-demo-cycle-1-f-auth",
        "search": "pf-demo-cycle-1-f-search",
        "billing": "pf-demo-cycle-1-f-billing",
    }
    assert active_children["peak"] <= 2

    # find_issues ran ONCE per feature; search ran 5 reviews + 4 fixes -> budget_exhausted.
    assert node_calls["auth"] == ["find_issues", "revise", "review-1"]
    assert node_calls["search"] == [
        "find_issues",
        "revise",
        "review-1",
        "fix-1",
        "review-2",
        "fix-2",
        "review-3",
        "fix-3",
        "review-4",
        "fix-4",
        "review-5",
    ]
    assert node_calls["billing"] == ["find_issues"]

    # Passed-only merge: auth merged, search & billing NOT merged (worktrees preserved).
    assert result["merged"] == ["auth"]
    assert result["features"]["auth"]["result"] == "pass"
    assert result["features"]["auth"]["reviews"] == 1
    assert result["features"]["search"]["result"] == "budget_exhausted"
    assert result["features"]["search"]["reviews"] == 5
    assert result["features"]["billing"]["result"] == "needs_human"
    assert result["features"]["billing"]["reviews"] == 0
    assert "<!-- revised auth -->" in (wt / "demo" / "spec" / "features" / "auth.md").read_text(encoding="utf-8")
    assert "<!-- revised search -->" not in (wt / "demo" / "spec" / "features" / "search.md").read_text(encoding="utf-8")
    assert (tmp_path / "Tmp" / "worktrees" / "Vaults" / "Specs" / "wt" / "demo" / "search-c1").is_dir()
    assert (tmp_path / "Tmp" / "worktrees" / "Vaults" / "Specs" / "wt" / "demo" / "billing-c1").is_dir()

    # Blocking question serialized before gating -> stop with stop_reason == "question".
    assert result["questions"] == ["Q-1"]
    assert (wt / "demo" / "questions" / "Q-1.md").is_file()
    assert result["decision"] == "stop"
    assert result["stop_reason"] == "question"
    assert (wt / "demo" / "cycles" / "C-1.md").is_file()
    assert (wt / "demo" / "STATUS.md").is_file()
    assert "status: applied" in (wt / "demo" / "directions" / "D-3.md").read_text(encoding="utf-8")
    assert _git(wt, "status", "--porcelain") == ""

    # Notices: main channel uses thread="", feature_start has features_run=3, feature notices use thread=<fid>.
    feature_start_notices = [n for n in notices if n.node == "feature_start"]
    assert len(feature_start_notices) == 1
    assert feature_start_notices[0].phase == "end"
    assert feature_start_notices[0].thread == ""
    assert feature_start_notices[0].facts["features_run"] == 3
    assert notices[-1].node == "cycle_done"
    assert notices[-1].verdict == "fail"
    for fid in features:
        fid_notices = [n for n in notices if n.thread == fid]
        assert any(n.node == "feature_done" for n in fid_notices)
        assert all(n.node in FEATURE_NODES for n in fid_notices)
    assert len({n.notice_id for n in notices}) == len(notices)


@pytest.mark.asyncio
async def test_cycle_converged_commits_records_outside_spec_and_replays(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = ["auth", "search"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        for fid in params.batch_features:
            p = Path(params.worktree) / params.project / "spec" / "features" / f"{fid}.md"
            p.write_text(p.read_text(encoding="utf-8") + "\n- AC-extra\n", encoding="utf-8")
        return {
            "files": [f"demo/spec/features/{fid}.md" for fid in params.batch_features],
            "summary": "상세 명세를 작성했습니다.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        p = Path(state["worktree"]) / state["project"] / "spec" / "features" / f"{state['feature']}.md"
        p.write_text(
            f"# {state['feature']}\n\n## REQ-100: {state['feature']}\n- AC-100-1: 동작함\n  - Verify: `true`\n",
            encoding="utf-8",
        )
        return {
            "files": [f"{state['project']}/spec/features/{state['feature']}.md"],
            "addressed": [],
            "summary": "보완 완료.",
            "needs_human": False,
            "questions": [],
        }

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {
            "verdict": "pass",
            "findings": [],
            "summary": "검토를 통과했습니다.",
            "needs_human": False,
            "questions": [],
        }

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {
            "verdict": "pass",
            "digest": params.digest,
            "findings": [],
            "summary": "통합 명세가 모든 요구를 충족합니다.",
        }

    def make_graph():
        return build_spec_feature_graph(
            find_issues_fn=find_issues_fn,
            revise_fn=revise_fn,
            review_fn=review_fn,
            fix_fn=fix_fn,
            activity_metadata=TEST_ACTIVITY_METADATA,
        )

    tq = "tq-v2-cycle-converged"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: make_graph()})],
    ):
        handle = await temporal_env.client.start_workflow(
            "SpecCycleWorkflow",
            {
                "project": "demo",
                "worktree": str(wt),
                "specs_repo": str(specs_repo),
                "cycle": 1,
                "outline_approval": "D-2",
            },
            id="pf-demo-conv-1",
            task_queue=tq,
        )
        result = await handle.result()
        parent_history = await handle.fetch_history()
        child_history = await temporal_env.client.get_workflow_handle(
            "pf-demo-conv-1-f-auth"
        ).fetch_history()

    assert result["decision"] == "converged"
    assert result["stop_reason"] == ""
    assert result["merged"] == ["auth", "search"]
    assert result["gate"] == {"ready": True, "failures": []}
    # Record commit outside spec/ must never change spec_digest!
    assert result["integrated"]["digest"] == gate.spec_digest(wt / "demo")
    assert notices[-1].node == "cycle_done"
    assert notices[-1].status == "converged"
    assert _git(wt, "status", "--porcelain") == ""

    assert not any(ev.HasField("workflow_task_failed_event_attributes") for ev in parent_history.events)
    assert not any(ev.HasField("workflow_task_failed_event_attributes") for ev in child_history.events)
    await Replayer(workflows=[SpecCycleWorkflow]).replay_workflow(
        WorkflowHistory.from_json(handle.id, parent_history.to_json())
    )
    await Replayer(
        workflows=[SpecFeatureWorkflow],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: make_graph()})],
    ).replay_workflow(
        WorkflowHistory.from_json("pf-demo-conv-1-f-auth", child_history.to_json())
    )


@pytest.mark.asyncio
async def test_cycle_merge_conflict_aborts_cleanly_merges_others_and_records_conflict(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = ["auth", "search"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        return {
            "files": [],
            "summary": "상세 작성 완료.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        fpath = Path(state["worktree"]) / state["project"] / "spec" / "features" / f"{fid}.md"
        fpath.write_text(f"# {fid}\n\n## REQ-100: branch version {fid}\n", encoding="utf-8")
        if fid == "auth":
            # Introduce a conflicting commit directly on the integration branch so auth conflicts on merge!
            int_file = wt / "demo" / "spec" / "features" / "auth.md"
            int_file.write_text("# auth\n\n## REQ-100: integration conflicting version\n", encoding="utf-8")
            _git(wt, "add", "--", "demo/spec/features/auth.md")
            _git(wt, "commit", "-m", "conflicting integration edit")
        return {
            "files": [f"demo/spec/features/{fid}.md"],
            "addressed": [],
            "summary": "보완 완료.",
            "needs_human": False,
            "questions": [],
        }

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "summary": "통과.", "needs_human": False, "questions": []}

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {
            "verdict": "fail",
            "digest": params.digest,
            "findings": [],
            "summary": "병합 충돌이 남아 있습니다.",
        }

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-cycle-conflict"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        result = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=1,
                outline_approval="D-2",
                max_parallel=1,
            ),
            id="pf-demo-conflict-1",
            task_queue=tq,
        )

    # auth conflicted (aborted cleanly, kept branch), search still merged!
    assert result["merged"] == ["search"]
    assert result["features"]["auth"]["result"] == "conflict"
    assert result["features"]["search"]["result"] == "pass"
    assert _git(wt, "status", "--porcelain") == ""
    assert not (wt / ".git" / "MERGE_HEAD").exists()
    merge_end = [n for n in notices if n.node == "merge" and n.phase == "end"][0]
    assert merge_end.status == "conflict"
    assert merge_end.facts["conflicts"] == 1
    assert merge_end.facts["merged"] == 1


@pytest.mark.asyncio
async def test_cycle_integrated_outline_finding_and_detail_outline_proposal_stop_outline(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case A: Opus integrated review returns an outline-level finding -> stop outline.
    features = ["auth"]
    specs_repo, wt = _init_specs_project(tmp_path / "case-a", features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        return {"files": [], "summary": "상세 작성.", "needs_human": False, "questions": [], "outline_proposals": []}

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "summary": "통과.", "needs_human": False, "questions": []}

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated_outline(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {
            "verdict": "fail",
            "digest": params.digest,
            "findings": [
                {
                    "level": "outline",
                    "feature": "",
                    "severity": "high",
                    "requirement": "shared-contract",
                    "text": "공유 인증 토큰 형식을 개요에서 다시 정의해야 합니다.",
                }
            ],
            "summary": "개요의 공유 계약 수정이 필요합니다.",
        }

    def make_graph():
        return build_spec_feature_graph(
            find_issues_fn=find_issues_fn,
            revise_fn=revise_fn,
            review_fn=review_fn,
            fix_fn=fix_fn,
            activity_metadata=TEST_ACTIVITY_METADATA,
        )

    tq_a = "tq-v2-outline-stop-a"
    async with Worker(
        temporal_env.client,
        task_queue=tq_a,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated_outline,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: make_graph()})],
    ):
        res_a = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=1,
                outline_approval="D-2",
            ),
            id="pf-demo-outline-stop-a",
            task_queue=tq_a,
        )

    assert res_a["decision"] == "stop"
    assert res_a["stop_reason"] == "outline"
    assert notices[-1].node == "cycle_done"
    assert notices[-1].facts["stop_reason"] == "outline"

    # Case B: Detail returns outline_proposals -> skips features, merge, integrated review -> stop outline.
    specs_repo_b, wt_b = _init_specs_project(tmp_path / "case-b", features=features)
    _install_w1_doubles(monkeypatch, features)
    notices_b: list[NotifyInput] = []
    integrated_called = {"n": 0}

    @activity.defn(name="v2_detail")
    async def mock_detail_prop(params: DetailActivityInput) -> dict[str, Any]:
        return {
            "files": [],
            "summary": "공유 계약 확장이 필요해 개요 제안을 올립니다.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": ["공유 에러 코드 표에 429 추가 필요"],
        }

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated_should_not_run(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        integrated_called["n"] += 1
        return {"verdict": "pass", "digest": params.digest, "findings": [], "summary": "불리면 안 됨."}

    tq_b = "tq-v2-outline-stop-b"
    async with Worker(
        temporal_env.client,
        task_queue=tq_b,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices_b),
            prepare_spec_cycle_activity,
            mock_detail_prop,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated_should_not_run,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: make_graph()})],
    ):
        res_b = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt_b),
                specs_repo=str(specs_repo_b),
                cycle=1,
                outline_approval="D-2",
            ),
            id="pf-demo-outline-stop-b",
            task_queue=tq_b,
        )

    assert integrated_called["n"] == 0
    assert res_b["integrated"]["verdict"] == "skipped"
    assert res_b["features"] == {}
    assert res_b["decision"] == "stop"
    assert res_b["stop_reason"] == "outline"
    assert notices_b[-1].node == "cycle_done"
    assert notices_b[-1].verdict == "skipped"


@pytest.mark.asyncio
async def test_cycle_no_progress_and_cycle_budget_stops(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = ["auth", "search"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    base_sha = await head_commit(wt)

    # Seed C-1 where auth passed & merged, search was budget_exhausted with 2 findings -> continue.
    import productforge.specs as specs_mod

    c1_record = {
        "cycle": 1,
        "workflow_id": "pf-demo-c1",
        "base_commit": base_sha,
        "outline_approval": "D-2",
        "inputs": {"carried_from": "", "findings": [], "adjustments": []},
        "detail": {"commit": base_sha, "changed_features": ["auth", "search"], "outline_proposals": []},
        "features": {
            "auth": {
                "result": "pass",
                "reviews": 1,
                "findings": [],
                "branch": "wt/demo/auth-c1",
                "commit": base_sha,
                "workflow_id": "pf-demo-c1-f-auth",
            },
            "search": {
                "result": "budget_exhausted",
                "reviews": 5,
                "findings": [
                    {"severity": "high", "requirement": "REQ-200", "text": "F1"},
                    {"severity": "high", "requirement": "REQ-201", "text": "F2"},
                ],
                "branch": "wt/demo/search-c1",
                "commit": base_sha,
                "workflow_id": "pf-demo-c1-f-search",
            },
        },
        "merged": ["auth"],
        "integrated": {"verdict": "fail", "digest": gate.spec_digest(wt / "demo"), "findings": []},
        "gate": {"ready": False, "failures": ["search not passed"]},
        "questions": [],
        "decision": "continue",
        "stop_reason": "",
        "summary": "1차 사이클 완료.",
    }
    (wt / "demo" / "cycles").mkdir(parents=True, exist_ok=True)
    (wt / "demo" / "cycles" / "C-1.md").write_text(
        specs_mod.render_cycle_record(c1_record, date="2026-12-04T00:10:00Z"),
        encoding="utf-8",
    )
    _git(wt, "add", "--", "demo/cycles/C-1.md")
    _git(wt, "commit", "-m", "seed C-1")

    finding_counts = {"search": 2}
    features_invoked: list[str] = []
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        return {"files": [], "summary": "보완.", "needs_human": False, "questions": [], "outline_proposals": []}

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        features_invoked.append(state["feature"])
        return {"issues": [], "summary": "문제 탐색.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        n = finding_counts["search"]
        if n == 0:
            return {
                "verdict": "pass",
                "findings": [],
                "summary": "검색 기능 검토를 통과했습니다.",
                "needs_human": False,
                "questions": [],
            }
        return {
            "verdict": "fail",
            "findings": [
                {"severity": "high", "requirement": f"REQ-20{i}", "text": f"open {i}"}
                for i in range(n)
            ],
            "summary": "아직 미해결.",
            "needs_human": False,
            "questions": [],
        }

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {"verdict": "fail", "digest": params.digest, "findings": [], "summary": "통합 대기."}

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-progress-budget"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        # Subcase 1: Cycle 2 still has 2 findings on search and 0 newly passed -> stop no_progress!
        res_np = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=2,
                outline_approval="D-2",
                review_budget=1,
                cycle_budget=4,
            ),
            id="pf-demo-c2-noprogress",
            task_queue=tq,
        )
        assert features_invoked == ["search"]  # auth already passed -> not re-run!
        assert res_np["decision"] == "stop"
        assert res_np["stop_reason"] == "no_progress"
        assert res_np["inputs"]["carried_from"] == "C-1"

        # Subcase 2: Cycle 3 reduces search findings from 2 -> 1 (progress!) with budget=4 -> continue!
        finding_counts["search"] = 1
        res_cont = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=3,
                outline_approval="D-2",
                review_budget=1,
                cycle_budget=4,
            ),
            id="pf-demo-c3-continue",
            task_queue=tq,
        )
        assert res_cont["decision"] == "continue"
        assert res_cont["stop_reason"] == ""
        assert res_cont["inputs"]["carried_from"] == "C-2"

        # Subcase 3: Cycle 4 passes search (newly_passed={'search'}, not no_progress),
        # while integrated fails and hits cycle_budget=4 -> stop cycle_budget!
        finding_counts["search"] = 0
        res_cb = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=4,
                outline_approval="D-2",
                review_budget=1,
                cycle_budget=4,
            ),
            id="pf-demo-c4-budget",
            task_queue=tq,
        )
        assert res_cb["decision"] == "stop"
        assert res_cb["stop_reason"] == "cycle_budget"
        assert res_cb["merged"] == ["search"]


@pytest.mark.asyncio
async def test_cycle_budget_resets_from_last_cycle_consuming_adjust_direction(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """impl.md §9.2: cycle budget counts cycles since the last cycle consuming an adjust (inclusive)."""
    features = ["auth"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    base_sha = await head_commit(wt)

    import productforge.specs as specs_mod

    # Seed C-1, C-2, C-3 without adjustments (C-3 hit cycle_budget=3 with 5 open findings).
    (wt / "demo" / "cycles").mkdir(parents=True, exist_ok=True)
    for c_num, open_n in ((1, 7), (2, 6), (3, 5)):
        rec = {
            "cycle": c_num,
            "workflow_id": f"pf-demo-c{c_num}",
            "base_commit": base_sha,
            "outline_approval": "D-2",
            "inputs": {"carried_from": f"C-{c_num - 1}" if c_num > 1 else "", "findings": [], "adjustments": []},
            "detail": {"commit": base_sha, "changed_features": ["auth"], "outline_proposals": []},
            "features": {
                "auth": {
                    "result": "budget_exhausted",
                    "reviews": 1,
                    "findings": [
                        {"severity": "high", "requirement": f"REQ-10{i}", "text": f"f{i}"}
                        for i in range(open_n)
                    ],
                    "branch": f"wt/demo/auth-c{c_num}",
                    "commit": base_sha,
                    "workflow_id": f"pf-demo-c{c_num}-f-auth",
                }
            },
            "merged": [],
            "integrated": {"verdict": "fail", "digest": gate.spec_digest(wt / "demo"), "findings": []},
            "gate": {"ready": False, "failures": ["auth not passed"]},
            "questions": [],
            "decision": "stop" if c_num == 3 else "continue",
            "stop_reason": "cycle_budget" if c_num == 3 else "",
            "summary": f"{c_num}차 완료.",
        }
        (wt / "demo" / "cycles" / f"C-{c_num}.md").write_text(
            specs_mod.render_cycle_record(rec, date=f"2026-12-04T00:0{c_num}:00Z"),
            encoding="utf-8",
        )
    _git(wt, "add", "--", "demo/cycles/C-1.md", "demo/cycles/C-2.md", "demo/cycles/C-3.md")
    _git(wt, "commit", "-m", "seed 3 cycles")

    open_count = {"n": 4}
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        return {"files": [], "summary": "보완.", "needs_human": False, "questions": [], "outline_proposals": []}

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"issues": [], "summary": "탐색.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "보완.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {
            "verdict": "fail",
            "findings": [
                {"severity": "high", "requirement": f"REQ-10{i}", "text": f"f{i}"}
                for i in range(open_count["n"])
            ],
            "summary": "미해결.",
            "needs_human": False,
            "questions": [],
        }

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {"verdict": "fail", "digest": params.digest, "findings": [], "summary": "미통과."}

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-budget-adjust-reset"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        # Cycle 4 consumes adjust D-3 -> budget resets to 1/3 -> continue!
        open_count["n"] = 4
        c4 = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=4,
                outline_approval="D-2",
                adjustments=["D-3"],
                review_budget=1,
                cycle_budget=3,
            ),
            id="pf-demo-adj-c4",
            task_queue=tq,
        )
        assert c4["decision"] == "continue"
        assert c4["inputs"]["adjustments"] == ["D-3"]

        # Cycle 5 (no adjust) -> budget is 2/3 (C-4, C-5) -> continue!
        open_count["n"] = 3
        c5 = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=5,
                outline_approval="D-2",
                review_budget=1,
                cycle_budget=3,
            ),
            id="pf-demo-adj-c5",
            task_queue=tq,
        )
        assert c5["decision"] == "continue"

        # Cycle 6 (no adjust) -> budget reaches 3/3 (C-4, C-5, C-6) -> stop cycle_budget!
        open_count["n"] = 2
        c6 = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=6,
                outline_approval="D-2",
                review_budget=1,
                cycle_budget=3,
            ),
            id="pf-demo-adj-c6",
            task_queue=tq,
        )
        assert c6["decision"] == "stop"
        assert c6["stop_reason"] == "cycle_budget"


@pytest.mark.asyncio
async def test_cycle_approved_spec_detail_change_restricts_features_and_resets_budget_after_convergence(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = ["auth", "search"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    base_sha = await head_commit(wt)

    import productforge.specs as specs_mod

    # Seed C-1, C-2, C-3 where C-3 converged (filling prior budget=3 under D-2).
    (wt / "demo" / "cycles").mkdir(parents=True, exist_ok=True)
    for c_num in (1, 2, 3):
        rec = {
            "cycle": c_num,
            "workflow_id": f"pf-demo-c{c_num}",
            "base_commit": base_sha,
            "outline_approval": "D-2",
            "inputs": {"carried_from": f"C-{c_num - 1}" if c_num > 1 else "", "findings": [], "adjustments": []},
            "detail": {"commit": base_sha, "changed_features": features, "outline_proposals": []},
            "features": {
                fid: {
                    "result": "pass",
                    "reviews": 1,
                    "findings": [],
                    "branch": f"wt/demo/{fid}-c{c_num}",
                    "commit": base_sha,
                    "workflow_id": f"pf-demo-c{c_num}-f-{fid}",
                }
                for fid in features
            },
            "merged": list(features),
            "integrated": {"verdict": "pass" if c_num == 3 else "fail", "digest": gate.spec_digest(wt / "demo"), "findings": []},
            "gate": {"ready": c_num == 3, "failures": [] if c_num == 3 else ["not ready"]},
            "questions": [],
            "decision": "converged" if c_num == 3 else "continue",
            "stop_reason": "",
            "summary": f"{c_num}차 완료.",
        }
        (wt / "demo" / "cycles" / f"C-{c_num}.md").write_text(
            specs_mod.render_cycle_record(rec, date=f"2026-12-04T00:0{c_num}:00Z"),
            encoding="utf-8",
        )
    _git(wt, "add", "--", "demo/cycles/C-1.md", "demo/cycles/C-2.md", "demo/cycles/C-3.md")
    _git(wt, "commit", "-m", "seed converged cycles")

    ran_features: list[str] = []
    notices: list[NotifyInput] = []

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        assert params.batch_features == ["search"]
        p = Path(params.worktree) / params.project / "spec" / "features" / "search.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n<!-- adjusted -->\n", encoding="utf-8")
        return {
            "files": ["demo/spec/features/search.md"],
            "summary": "검색 조정 사항을 반영했습니다.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        ran_features.append(state["feature"])
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "summary": "통과.", "needs_human": False, "questions": []}

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {"verdict": "pass", "digest": params.digest, "findings": [], "summary": "조정 명세 통과."}

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-detail-change"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        res = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=4,
                outline_approval="D-2",
                adjustments=["D-3"],
                features=["search"],
                cycle_budget=3,
            ),
            id="pf-demo-detail-change-4",
            task_queue=tq,
        )

    # Only search ran; auth retained its passed state for gate.check_v2 -> converged!
    assert ran_features == ["search"]
    assert res["decision"] == "converged"
    assert res["merged"] == ["search"]
    assert res["inputs"]["carried_from"] == ""  # reset after C-3 converged!


@pytest.mark.asyncio
async def test_cycle_detail_batches_sequentially_above_eight_features(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    features = [f"feat-{i}" for i in range(1, 11)]  # 10 features (>8)
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []
    batch_log: list[tuple[int, int, list[str]]] = []
    detail_active = {"now": 0, "peak": 0}

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        detail_active["now"] += 1
        detail_active["peak"] = max(detail_active["peak"], detail_active["now"])
        batch_log.append((params.batch_index, params.total_batches, list(params.batch_features)))
        await asyncio.sleep(0.02)
        detail_active["now"] -= 1
        return {
            "files": [],
            "summary": f"배치 {params.batch_index} 완료.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"verdict": "pass", "findings": [], "summary": "통과.", "needs_human": False, "questions": []}

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        return {"files": [], "addressed": [], "summary": "수정 없음.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {"verdict": "pass", "digest": params.digest, "findings": [], "summary": "통과."}

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = "tq-v2-detail-batch"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        res = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=1,
                outline_approval="D-2",
                detail_batch=8,
                max_parallel=4,
            ),
            id="pf-demo-batch-1",
            task_queue=tq,
        )

    assert detail_active["peak"] == 1  # strictly sequential batches
    assert batch_log == [
        (1, 2, [f"feat-{i}" for i in range(1, 9)]),
        (2, 2, ["feat-9", "feat-10"]),
    ]
    assert res["decision"] == "converged"
    assert len(res["merged"]) == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("violate_in", ["revise", "fix"])
async def test_cycle_feature_scope_violation_fails_immediately_without_merging(
    temporal_env: WorkflowEnvironment,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    violate_in: str,
) -> None:
    features = ["auth", "search"]
    specs_repo, wt = _init_specs_project(tmp_path, features=features)
    _install_w1_doubles(monkeypatch, features)
    notices: list[NotifyInput] = []
    calls: dict[str, list[str]] = {fid: [] for fid in features}

    @activity.defn(name="v2_detail")
    async def mock_detail(params: DetailActivityInput) -> dict[str, Any]:
        return {"files": [], "summary": "상세 작성.", "needs_human": False, "questions": [], "outline_proposals": []}

    async def find_issues_fn(state: SpecFeatureState) -> dict[str, Any]:
        calls[state["feature"]].append("find_issues")
        return {"issues": [], "summary": "문제 없음.", "needs_human": False}

    async def revise_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        calls[fid].append("revise")
        if fid == "search" and violate_in == "revise":
            # Tamper with index.md outside search's single-file scope!
            (Path(state["worktree"]) / state["project"] / "spec" / "index.md").write_text(
                "# illegal edit\n", encoding="utf-8"
            )
            return {"files": ["demo/spec/index.md"], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}
        p = Path(state["worktree"]) / state["project"] / "spec" / "features" / f"{fid}.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n<!-- ok -->\n", encoding="utf-8")
        return {"files": [f"demo/spec/features/{fid}.md"], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}

    async def review_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        calls[fid].append("review")
        if fid == "search" and violate_in == "fix":
            return {
                "verdict": "fail",
                "findings": [{"severity": "high", "requirement": "REQ-200", "text": "fix needed"}],
                "summary": "보완 필요.",
                "needs_human": False,
                "questions": [],
            }
        return {"verdict": "pass", "findings": [], "summary": "통과.", "needs_human": False, "questions": []}

    async def fix_fn(state: SpecFeatureState) -> dict[str, Any]:
        fid = state["feature"]
        calls[fid].append("fix")
        # Tamper with auth.md from search's worktree!
        (Path(state["worktree"]) / state["project"] / "spec" / "features" / "auth.md").write_text(
            "# illegal cross-feature edit\n", encoding="utf-8"
        )
        return {"files": ["demo/spec/features/search.md"], "addressed": [], "summary": "수정.", "needs_human": False, "questions": []}

    @activity.defn(name="v2_integrated_review")
    async def mock_integrated(params: IntegratedReviewActivityInput) -> dict[str, Any]:
        return {"verdict": "fail", "digest": params.digest, "findings": [], "summary": "범위 위반 기능 미병합."}

    g = build_spec_feature_graph(
        find_issues_fn=find_issues_fn,
        revise_fn=revise_fn,
        review_fn=review_fn,
        fix_fn=fix_fn,
        activity_metadata=TEST_ACTIVITY_METADATA,
    )
    tq = f"tq-v2-scope-{violate_in}"
    async with Worker(
        temporal_env.client,
        task_queue=tq,
        workflows=[SpecCycleWorkflow, SpecFeatureWorkflow],
        activities=[
            _make_recording_notify(notices),
            prepare_spec_cycle_activity,
            mock_detail,
            commit_v2_spec_activity,
            mark_directions_applied_activity,
            ensure_feature_worktree_activity,
            commit_feature_spec_activity,
            merge_passed_features_activity,
            write_spec_questions_activity,
            compute_spec_snapshot_activity,
            mock_integrated,
            readiness_gate_v2_activity,
            write_cycle_record_activity,
            render_status_activity,
            commit_v2_records_activity,
        ],
        plugins=[LangGraphPlugin(graphs={SPEC_FEATURE_GRAPH_NAME: g})],
    ):
        res = await temporal_env.client.execute_workflow(
            SpecCycleWorkflow.run,
            SpecCycleInput(
                project="demo",
                worktree=str(wt),
                specs_repo=str(specs_repo),
                cycle=1,
                outline_approval="D-2",
            ),
            id=f"pf-demo-scope-{violate_in}",
            task_queue=tq,
        )

    assert res["features"]["auth"]["result"] == "pass"
    assert res["features"]["search"]["result"] == "scope_violation"
    assert res["merged"] == ["auth"]
    if violate_in == "revise":
        assert calls["search"] == ["find_issues", "revise"]  # never reached review!
    else:
        assert calls["search"] == ["find_issues", "revise", "review", "fix"]  # failed immediately after fix!

    search_done = [n for n in notices if n.thread == "search" and n.node == "feature_done"][0]
    assert search_done.status == "scope_violation"
    assert "# illegal" not in (wt / "demo" / "spec" / "index.md").read_text(encoding="utf-8")
    assert "# illegal" not in (wt / "demo" / "spec" / "features" / "auth.md").read_text(encoding="utf-8")
