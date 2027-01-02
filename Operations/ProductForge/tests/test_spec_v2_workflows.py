"""Offline Timeline tests for the parent Cycle and its exact child contract."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from operationkit import core, work
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.converter import DataConverter
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.langgraph import LangGraphPlugin
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from productforge import config, gate, modes, registry, spec_layout, spec_scope, specs, work_records
from productforge.activities import compute_spec_snapshot_activity
from productforge.models import NotifyInput, SpecFeatureInput, WorkRunInput
from productforge.spec_admission import OutlineApprovalRequired, criterion_rows
from productforge.spec_cycle_method import _declared_scope_targets, _managed_adjustment_status, _project_child_scope, _review_progress
from productforge.spec_feature_graph import (
    SPEC_CYCLE_COMPOSE_ACTIVITY,
    ComposeSpecCycleInput,
    EnsureFeatureWorktreeInput,
    IntegratedReviewActivityInput,
    MergePassedFeaturesInput,
    PrepareCycleInput,
)
from productforge.spec_v2_activities import (
    commit_v2_records_activity,
    ensure_feature_worktree_activity,
    feature_reference_tree_activity,
    mark_directions_applied_activity,
    merge_passed_features_activity,
    prepare_spec_cycle,
    prepare_cycle_worktrees_activity,
    prepare_spec_cycle_activity,
    readiness_gate_v2_activity,
    render_status_activity,
    write_cycle_record_activity,
    write_spec_questions_activity,
)
from productforge.work_methods import SPEC_CAPABILITIES
from productforge.work_workflow import WorkRunWorkflow
from spec_tree import spec_tree, write_spec
import record_tree as fixtures
from stub_feature_workflow import StubFeatureWorkflow


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def put(directory: Path, path: str, text: str) -> Path:
    file = directory / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def commit(directory: Path, *paths: str) -> str:
    git(directory, "add", "--", *paths)
    git(directory, "commit", "-m", "fixture update")
    return git(directory, "rev-parse", "HEAD")


def direction(directory: Path, did: str, kind: str, status: str) -> None:
    from test_specs import direction as put_direction

    path = put_direction(directory / "demo", int(did.rsplit("-", 1)[1]), kind, status, date="2026-12-06T00:00:00Z")
    commit(directory, str(path.relative_to(directory)))


def project(root: Path, features: list[str], *, approval: str = "승인-2") -> Path:
    repo = root / "Specs"
    repo.mkdir()
    git(repo, "init", "-b", "demo")
    git(repo, "config", "user.name", "Test Author")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    write_spec(repo / "demo", spec_tree({
        fid: (i * 100, i * 100 + 99, f"# REQ-{i * 100}: 기본 요구\n- AC-{i * 100}-1: 정상입니다.\n  - Verify: 테스트\n")
        for i, fid in enumerate(features, 1)}))
    fixtures.story(repo / "demo", 0, situation="간단한 데모입니다.")
    commit(repo, "demo/spec", "demo/결정")
    if approval:
        direction(repo, approval, "outline_approve", "confirmed")
    return repo


class StubFeatures:
    def __init__(self) -> None:
        self.inputs: list[SpecFeatureInput] = []
        self.result: dict[str, str] = {}
        self.result_by_cycle: dict[int, dict[str, str]] = {}
        self.crash: set[str] = set()
        self.skip_edits: set[str] = set()
        self.move_tip: set[str] = set()
        self.required_overlap = 0
        self.hold = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.active = self.peak = 0

    @activity.defn(name="stub_feature_step")
    async def run(self, params: SpecFeatureInput) -> dict[str, Any]:
        self.inputs.append(params)
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.started.set()
        try:
            if self.hold:
                await self.release.wait()
            if self.required_overlap:
                if self.active >= self.required_overlap:
                    self.release.set()
                await asyncio.wait_for(self.release.wait(), timeout=5)
            fid = params.feature
            if fid in self.crash:
                raise ApplicationError("fixture child failed", non_retryable=True)
            worktree = Path(params.worktree)
            layout = spec_layout.from_project_dir(worktree / params.project)
            text_path = f"{params.project}/spec/{layout.req_files(fid)[0]}"
            findings = []
            questions = []
            proposals = []
            result = self.result_by_cycle.get(params.cycle, {}).get(fid, self.result.get(fid, "pass"))
            if params.blocked_by:
                result = "prerequisite_failed"
                findings = params.carried_findings
            if fid not in self.skip_edits and not (params.review_only or params.blocked_by):
                old = (worktree / text_path).read_text(encoding="utf-8")
                draft = old + f"\n기능 {fid} 초안 (사이클 {params.cycle})\n"
                put(worktree, text_path, draft)
                reviewed = commit(worktree, text_path)
                if fid in self.move_tip:
                    put(worktree, text_path, draft + "검토 이후 변경\n")
                    commit(worktree, text_path)
            else:
                reviewed = params.base_commit
            if result == "needs_human":
                questions = [{"text": "어느 방식인가요?", "requirement": "none", "blocking": True}]
            if result == "outline_proposal":
                proposals = ["공유 계약을 확장해야 합니다."]
            if result == "budget_exhausted":
                findings = [{"severity": "medium", "text": "판정 기준이 모호합니다.", "requirement": "none"}]
            return {
                "feature": fid, "status": result, "result": result, "reviews": 1,
                "findings": findings, "questions": questions, "branch": params.branch,
                "worktree": params.worktree, "commit": reviewed, "workflow_id": activity.info().workflow_id,
                "summary": "검토했습니다.", "results_dir": "", "verified_commit": reviewed if result == "pass" else "",
                "detail_ran": params.run_detail and not params.blocked_by,
                "detail_summary": "검토했습니다.", "findings_status": [],
                **({"references": params.references} if params.references else {}),
                **({"directive_status": dict.fromkeys(params.directives, "applied")} if params.directives else {}),
                "outline_proposals": proposals,
                "adjustments": {did: "not_needed" if fid in self.skip_edits else "applied" for did in params.adjustments},
                "review_modes": ["diff" if params.review_baseline and not params.run_detail else "full"],
                "sources": [], "evidence_requests": [],
            }
        finally:
            self.active -= 1


PARENT_ACTIVITIES = [
    compute_spec_snapshot_activity, commit_v2_records_activity, ensure_feature_worktree_activity, feature_reference_tree_activity,
    mark_directions_applied_activity, merge_passed_features_activity, prepare_cycle_worktrees_activity,
    readiness_gate_v2_activity, render_status_activity, write_cycle_record_activity, write_spec_questions_activity,
]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def temporal_env():
    kwargs = {}
    if binary := shutil.which("temporal-test-server"):
        kwargs["test_server_existing_path"] = binary
    async with await WorkflowEnvironment.start_time_skipping(**kwargs) as env:
        yield env


class CycleHarness:
    def __init__(self, env, repo: Path, queue: str):
        self.env = env
        self.repo = repo
        self.queue = queue
        self.child = StubFeatures()
        self.reviews: list[IntegratedReviewActivityInput] = []
        self.finals: list[IntegratedReviewActivityInput] = []
        self.final_results: dict[int, dict] = {}
        self.notices: list[NotifyInput] = []
        self.integrated_findings: list[dict] = []
        self.integrated_findings_by_cycle: dict[int, list[dict]] = {}
        self.review_extensions: dict[int, dict] = {}
        self.manager: list[ComposeSpecCycleInput] = []
        self.allocations: dict[int, dict] = {}
        self.wrong_digest = False
        self.contract = work_records.load_core(config.operation_root().parents[1])
        self.definition = registry.resolve_team("spec", SPEC_CAPABILITIES, method_id="spec_cycle")
        self.admissions = {}
        self.sources = {}
        self.records = {}
        self.prepare_errors = []
        self.usage_requests = []
        self.usage = lambda _index, refs: dict.fromkeys(refs, {"kind": "allow"})

    @activity.defn(name="load_work_admission")
    async def load(self, params: WorkRunInput) -> dict:
        return self.admissions[params.work_id]

    @activity.defn(name="work_branch_lock")
    async def lock(self, params: dict) -> bool:
        return True  # Project locking is exercised separately against actual Admission.

    @activity.defn(name="work_integration_head")
    async def integration_head(self, params: dict) -> str:
        return params["target_base"]

    @activity.defn(name="write_work_state")
    async def state(self, params: dict) -> dict:
        rows = self.records.setdefault(params["work_id"], {})
        refs = {}
        for kind, record in params["records"]:
            work_records.validate_record(kind, record, self.contract)
            rows.setdefault(kind, []).append(record)
            refs[kind] = f"{kind}/{len(rows[kind])}.json"
        return refs

    @activity.defn(name="observe_usage")
    async def observe(self, refs: dict) -> dict:
        self.usage_requests.append(refs)
        return {"decisions": self.usage(len(self.usage_requests), refs)}

    @activity.defn(name="write_work_usage")
    async def write_usage(self, params: dict) -> dict:
        return work_records.artifact_reference(f"usage.n{params['index']}", "r1", b"{}")

    @activity.defn(name="v2_prepare_cycle")
    async def prepare(self, params: PrepareCycleInput) -> dict:
        # Older source-pin tests still exercise the domain inputs; source overrides
        # are not draft fields in the current Work method.
        source = self.sources.get(activity.info().workflow_id)
        try:
            return await prepare_spec_cycle_activity(replace(params, source=source) if source else params)
        except ApplicationError as error:
            self.prepare_errors.append(error)
            raise

    def work_activities(self) -> list:
        return [self.load, self.lock, self.integration_head, self.state, self.observe, self.write_usage, self.prepare]

    @activity.defn(name="notify")
    async def notice(self, params: NotifyInput) -> dict[str, str]:
        self.notices.append(params)
        return {"outcome": "delivered"}

    @activity.defn(name="v2_integrated_review")
    async def review(self, params: IntegratedReviewActivityInput) -> dict:
        from stub_spec_review import final_pass

        assert params.digest == gate.spec_digest(self.repo / "demo")
        if params.final_review:
            self.finals.append(params)
            return {**final_pass(params.digest, base_commit="" if params.full_read else params.base_commit),
                    **self.final_results.get(params.cycle, {})}
        self.reviews.append(params)
        findings = self.integrated_findings_by_cycle.get(params.cycle, self.integrated_findings)
        return {"digest": "sha256:" + "0" * 64 if self.wrong_digest else params.digest,
                "verdict": "fail" if findings or params.inbox else "pass",
                "findings": findings, "pins": params.pins, "summary": "통합 검토를 마쳤습니다.",
                **({"directions": [], "previous": [], "inbox_rulings": [
                    {"id": row["id"], "direction": 0, "reason": "승인된 방식을 명세에서 확인해 주세요."} for row in params.inbox
                ]} if params.inbox else {}), **self.review_extensions.get(params.cycle, {})}

    @activity.defn(name=SPEC_CYCLE_COMPOSE_ACTIVITY)
    async def compose(self, params: ComposeSpecCycleInput) -> dict:
        self.manager.append(params)
        return self.allocations[params.cycle]

    def worker(self) -> Worker:
        return Worker(self.env.client, task_queue=self.queue, workflows=[WorkRunWorkflow, StubFeatureWorkflow],
                      activities=[*PARENT_ACTIVITIES, *self.work_activities(), self.notice, self.review, self.child.run, self.compose],
                      plugins=[LangGraphPlugin(graphs={})])

    def params(self, number: int, *, outline_approval="승인-2", scope=None, source=None, segments=1, **kwargs) -> WorkRunInput:
        serial = int(core.core_digest(self.queue).split(":")[1][:10], 16) + number
        work_id = f"pf.demo.b{serial}"
        method_inputs = {"cycle": number, "outline_approval": outline_approval, "scope": scope or {}, **kwargs}
        pins = work_records.live_pins(self.contract)
        features = list(scope["verify"]) if scope else [f.id for f in specs.parse_index(self.repo / "demo").features]
        draft = {"objective": "Verify the specification", "target_kind": "team", "target_name": "spec",
                 "acceptance_criteria": criterion_rows("spec_cycle", features)}
        if not scope:
            draft["continuation_policy"] = {"max_segments": segments, "max_repeated_gap_assessments": 1,
                                            "max_profile_invocations": 4096}
        spec = work.admit_draft(draft, work_id=work_id, work_spec_revision=1, owner_operation_id="productforge",
                               admission_receipt_id=f"{work_id}.admission", pins=pins)
        self.admissions[work_id] = {
            "spec": spec, "definition": self.definition, "pins": pins, "limits": dict(self.contract.limits),
            "project": "demo", "target": {"integration_worktree": str(self.repo)}, "reroute_order": [],
            "target_base": git(self.repo, "rev-parse", "HEAD"), "receipt_digest": core.core_digest(spec),
            "context": {"method_inputs": method_inputs, "specs_repo": str(self.repo)},
        }
        self.sources[f"{self.queue}-c{number}"] = source
        return WorkRunInput(work_id, 1)

    async def cycle(self, number: int, **kwargs) -> dict:
        result = await self.env.client.execute_workflow(
            WorkRunWorkflow.run, self.params(number, **kwargs), id=f"{self.queue}-c{number}", task_queue=self.queue)
        if "cycle_summary" in result:
            on_disk = specs.parse_cycles(self.repo / "demo")[-1]
            domain = {**result, "questions": result["question_ids"], "summary": result["cycle_summary"]}
            assert all(domain[k] == v for k, v in on_disk.items() if k not in ("date", "digest"))
            assert git(self.repo, "status", "--porcelain") == ""
        return result


@pytest.mark.asyncio(loop_scope="module")
async def test_focused_final_failure_returns_after_one_review_without_widening(temporal_env, tmp_path):
    repo = project(tmp_path, ["search"])
    harness = CycleHarness(temporal_env, repo, "focused-final-failure")
    async with harness.worker():
        first = await harness.cycle(1)
        harness.final_results[2] = {"verdict": "fail", "summary": "검색 동작의 근거가 부족합니다."}
        scope = {"base_commit": git(repo, "rev-parse", "HEAD"), "mode": "focused", "edits": [],
                 "verify": {"search": "검색이 현재 기준을 충족하는지 확인합니다."}}
        second = await harness.cycle(2, scope=scope, final_scope="full")
    assert first["decision"] == "converged"
    assert second["segments"] == 1 and second["stop_reason"] == "final_review"
    assert second["integrated"]["verdict"] == "pass" and not second["gate"]["ready"]
    assert "전체 사이클을 승인해 주세요" in second["cycle_summary"]
    assert [call.cycle for call in harness.finals] == [1, 2] and harness.finals[1].full_read


@pytest.mark.asyncio(loop_scope="module")
async def test_first_detail_caps_eight_children_at_four_and_merges_in_index_order(temporal_env, tmp_path):
    features = ["hotel", "golf", "fox", "echo", "delta", "charlie", "beta", "alpha"]
    repo = project(tmp_path, features)
    approval_commit = git(repo, "rev-parse", "HEAD")
    approval_digest = gate.spec_digest(repo / "demo")
    harness = CycleHarness(temporal_env, repo, "cycle-eight")
    harness.child.required_overlap = 4
    async with harness.worker():
        result = await harness.cycle(1, issue_cap=7)
    assert harness.child.peak == 4
    assert all(p.first_detail and p.run_detail and p.issue_cap == 7 for p in harness.child.inputs)
    assert all(p.base_commit == result["base_commit"] and Path(p.worktree) != repo for p in harness.child.inputs)
    assert result["detail"]["scope"] == features
    assert result["detail"]["changed_features"] == features
    assert result["detail"]["commit"] == result["base_commit"]
    assert result["merged"] == features
    merges = git(repo, "log", "--first-parent", "--merges", "--reverse", "--format=%P", f"{approval_commit}..HEAD")
    assert [line.split()[1] for line in merges.splitlines()] == [result["features"][f]["verified_commit"] for f in features]
    assert all(result["features"][f]["basis"].startswith("sha256:") for f in features)
    assert result["gate"]["ready"] and result["decision"] == "converged"
    assert specs.outline_check(repo / "demo") == []
    assert result["integrated"]["pins"] == harness.reviews[0].pins == {
        "outline_approval": "승인-2", "outline_commit": approval_commit, "outline_digest": approval_digest,
        "stories": {}, "tasks": {},
    }
    rows = harness.records[result["work_id"]]
    graph = rows["GraphSpec"][0]
    assert len(graph["node_ids"]) == 3 + len(features) and graph["start_node_id"] == "prepare"
    assert {r["node_id"]: r["node_kind"] for r in rows["GraphNode"]} == {
        "prepare": "start", "merge": "join", "snapshot": "decision", **{f"feature.{fid}": "task" for fid in features},
    }
    assert all(row["selection_authority"] == "operation_fixed" for row in rows["GraphAssignment"])
    assert rows["GraphCheckpoint"][0]["checkpoint_digest"] == harness.reviews[0].assessment_context["checkpoint_digest"]
    child_ids = {row["workflow_id"] for row in result["features"].values()}
    intents = {row["effect_id"]: row for row in rows["ExecutionIntent"] if row["effect_id"] in child_ids}
    receipts = {row["effect_id"]: row for row in rows["ExecutionReceipt"] if row["effect_id"] in child_ids}
    assert intents.keys() == receipts.keys() == child_ids
    assert all(receipt["outcome"] == "succeeded" and receipt["content_digest"] == intents[eid]["content_digest"]
               for eid, receipt in receipts.items())
    history = await temporal_env.client.get_workflow_handle("cycle-eight-c1").fetch_history()
    started = [event.start_child_workflow_execution_initiated_event_attributes.workflow_id for event in history.events
               if event.HasField("start_child_workflow_execution_initiated_event_attributes")]
    assert len(started) == len(child_ids) and set(started) == child_ids
    legacy_children = {p.feature: asdict(p) for p in harness.child.inputs}
    for event in history.events:
        if event.HasField("start_child_workflow_execution_initiated_event_attributes"):
            attributes = event.start_child_workflow_execution_initiated_event_attributes
            [payload] = await DataConverter.default.decode(attributes.input.payloads)
            expected = legacy_children[payload["feature"]]
            for key in ("slice_rows", "review_only", "goal", "directives", "directions", "references",
                        "contract_references", "graph_contract_references", "blocked_by", "defines", "defined_elsewhere",
                        "same_cause", "started_from"):
                del expected[key]
            assert payload == expected
        if event.HasField("activity_task_scheduled_event_attributes"):
            attributes = event.activity_task_scheduled_event_attributes
            if attributes.activity_type.name == "v2_prepare_cycle":
                [payload] = await DataConverter.default.decode(attributes.input.payloads)
                assert payload == {"worktree": str(repo), "project": "demo", "cycle": 1, "outline_approval": "승인-2",
                                   "adjustments": [], "source": {}, "scope": {}}
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(history)


def test_managed_directive_status_retains_prior_completion_and_uses_only_merged_reports():
    plan = {
        "allocation": {"deferred": [{"item": "결정-003/D3", "reason": "다음 사이클"}]},
        "directive_progress": {"결정-003/D1": "not_needed"},
        "managed_assignments": {"auth": {"adjustments": ["결정-003/D2"]}},
        "owner_adjustments": [{"id": "결정-003", "directives": ["D1: 하나", "D2: 둘", "D3: 셋"]}],
    }
    features = {"auth": {"detail_ran": True}}
    outputs = {"auth": {"directive_status": {"결정-003/D2": "applied"}}}
    first = _managed_adjustment_status(plan, features, outputs, set())["결정-003"]
    assert first == {"status": "queued", "features": {"auth": "not_applied"},
                     "directives": {"D1": "not_needed", "D2": "not_applied", "D3": "deferred"}}
    second = _managed_adjustment_status(plan, features, outputs, {"auth"})["결정-003"]
    assert second["directives"]["D2"] == "applied"
    plan["directive_progress"] = {f"결정-003/{did}": status for did, status in second["directives"].items()}
    plan["managed_assignments"] = {"auth": {"adjustments": ["결정-003/D3"]}}
    plan["allocation"]["deferred"] = []
    outputs["auth"]["directive_status"] = {"결정-003/D3": "applied"}
    final = _managed_adjustment_status(plan, features, outputs, {"auth"})["결정-003"]
    assert final == {"status": "applied", "features": {"auth": "applied"},
                     "directives": {"D1": "not_needed", "D2": "applied", "D3": "applied"}}


def test_managed_review_closes_deferred_resolved_directions_and_keeps_invalid_results_open():
    old = {"id": "I-1-1", "status": "partial", "note": "기존 기록"}
    plan = {"open_directions": {old["id"]: old}, "obsolete_directions": [],
            "allocation": {"deferred": [{"item": old["id"], "reason": "다음 사이클"}]}}
    integrated = {"verdict": "pass"}
    review = {"directions": [], "previous": [{**old, "status": "resolved"}]}
    assert _review_progress(plan, review, integrated, [], 2) == (set(), False, False)
    assert integrated == {"verdict": "pass", "directions": [], "previous": review["previous"]}
    invalid = {"stop_reason": "invalid_directions"}
    assert _review_progress(plan, invalid, integrated, [], 2) == ({old["id"]}, False, True)
    assert integrated["directions"] == [] and integrated["previous"] == [old]
    plan["owner_can_supersede"] = [old["id"]]
    retired = {**old, "status": "obsolete", "note": "새 개요가 대체했습니다."}
    reviewed = {"verdict": "pass", "directions": [], "previous": [retired]}
    integrated = {"verdict": "pass"}
    assert _review_progress(plan, reviewed, integrated, [], 2) == (set(), False, False)
    assert integrated == reviewed

    plan["managed_assignments"] = {fid: {"directions": [old["id"]]} for fid in ("auth", "search")}
    plan["allocation"]["deferred"] = []
    partial = {**old, "note": "인증 부분을 수정했습니다."}
    assert _review_progress(plan, {"previous": [partial]}, integrated, ["auth"], 2) == ({old["id"]}, False, False)
    assert integrated["previous"] == [partial]


def managed_direction(*, question=""):
    return {"resolves": [1], "rule": "빈 값은 빈 목록이다.",
            "authority": {"kind": "feature", "path": "spec/기능/2-auth/REQ-200-기본-요구.md", "heading": "REQ-200: 기본 요구"},
            "references": [], "check": "두 기능이 같은 값을 명시한다.",
            "changes": [{"feature": fid, "requirement": req, "path": f"spec/기능/{idx}-{fid}/REQ-{req.removeprefix('REQ-')}-기본-요구.md",
                         "action": "규칙과 일치시킨다."} for idx, fid, req in [(2, "auth", "REQ-200"), (1, "search", "REQ-100")]],
            "needs_owner": bool(question), "question": question}


@pytest.mark.asyncio(loop_scope="module")
async def test_a_shared_adjust_runs_in_parallel_and_the_named_definer_goes_first(temporal_env, tmp_path):
    repo = project(tmp_path, ["search", "auth", "audit", "export", "sync"])
    harness = CycleHarness(temporal_env, repo, "parallel-rework")
    finding = {"severity": "medium", "level": "detail", "feature": "audit", "requirement": "REQ-300", "text": "값이 다릅니다."}
    harness.integrated_findings_by_cycle = {1: [finding], 2: [finding]}
    alone = managed_direction()
    alone["authority"]["path"] = "spec/기능/3-audit/REQ-300-기본-요구.md"
    alone["changes"] = [{**alone["changes"][0], "feature": "audit", "requirement": "REQ-300", "path": alone["authority"]["path"]}]
    harness.review_extensions = {2: {"directions": [alone]}, 3: {"directions": [], "previous": [
        {"id": "I-2-1", "status": "resolved", "note": "재검토"}]}}
    async with harness.worker():
        await harness.cycle(1)
        layout = spec_layout.from_project_dir(repo / "demo")
        paths = []
        for name, users in {"shared_state": ("search", "auth"), "late_state": ("export", "sync")}.items():
            for fid in users:
                path = f"demo/spec/{layout.req_files(fid)[0]}"
                put(repo, path, (repo / path).read_text() + f"\n`{name}` 값을 읽는다.\n")
                paths.append(path)
        commit(repo, *paths)
        direction(repo, "결정-003", "adjust", "queued")
        shared = ["결정-003/D1"]
        harness.allocations[3] = {"plan": {"assignments": [
            {"feature": "search", "goal": "정의를 따릅니다.", "directions": [], "adjustments": shared},
            {"feature": "auth", "goal": "값을 정의합니다.", "directions": [], "adjustments": shared, "defines": ["shared_state"]},
            {"feature": "audit", "goal": "따로 고칩니다.", "directions": ["I-2-1"], "adjustments": shared},
        ], "deferred": [{"item": fid, "reason": "다음에 정리합니다.", "cause": "limit"} for fid in ("export", "sync")],
            "summary": "세 기능에 나눴습니다."}}
        await harness.cycle(2, mode="full", segments=2, adjustments=["결정-003"])
    [compose] = harness.manager
    assert {name: sorted(uses) for name, uses in compose.shared_names.items()} == {
        "shared_state": ["auth", "search"], "late_state": ["export", "sync"]}
    assert compose.shared_names["shared_state"]["auth"]["text"] == "`shared_state` 값을 읽는다."
    children = {child.feature: child for child in harness.child.inputs if child.cycle == 3}
    assert set(children) == {"search", "auth", "audit"}  # no review for deferred features that cannot pass
    assert children["auth"].defines == ["shared_state"] and not children["auth"].defined_elsewhere
    assert children["search"].defined_elsewhere == {"shared_state": "auth"} and not children["search"].defines
    record = specs.parse_cycles(repo / "demo")[-1]
    assert record["inputs"]["plan"]["waves"] == [["auth", "audit"], ["search"]]
    assert record["inputs"]["plan"]["references"]["search"][0] == {"kind": "feature", "feature": "auth"}
    assert all(row["kind"] != "feature" for row in record["inputs"]["plan"]["references"]["audit"]) and record["decision"] != "converged"
    links = {(row["source_node_id"], row["target_node_id"]) for row in list(harness.records.values())[-1]["GraphEdge"]}
    assert {("prepare", "feature.auth"), ("prepare", "feature.audit"), ("feature.auth", "wave1.done"),
            ("feature.audit", "wave1.done"), ("wave1.done", "feature.search")} <= links


@pytest.mark.asyncio(loop_scope="module")
async def test_features_of_a_later_wave_run_together_after_the_whole_wave_before(temporal_env, tmp_path):
    repo = project(tmp_path, ["search", "auth", "audit", "export"])
    harness = CycleHarness(temporal_env, repo, "waves")
    finding = {"severity": "medium", "level": "detail", "feature": "audit", "requirement": "REQ-300", "text": "값이 다릅니다."}
    harness.integrated_findings_by_cycle = {1: [finding], 2: [finding]}
    alone = managed_direction()
    alone["authority"]["path"] = "spec/기능/3-audit/REQ-300-기본-요구.md"
    alone["changes"] = [{**alone["changes"][0], "feature": "audit", "requirement": "REQ-300", "path": alone["authority"]["path"]}]
    harness.review_extensions = {2: {"directions": [alone]}, 3: {"directions": [], "previous": [
        {"id": "I-2-1", "status": "resolved", "note": "재검토"}]}}
    async with harness.worker():
        await harness.cycle(1)
        direction(repo, "결정-003", "adjust", "queued")
        later = {"after": ["auth", "audit"], "after_reason": "두 기능이 바꾸는 값을 읽어야 합니다."}
        harness.allocations[3] = {"plan": {"assignments": [
            {"feature": fid, "goal": "값을 맞춥니다.", "directions": ["I-2-1"] if fid == "audit" else [], "adjustments": ["결정-003/D1"],
             **(later if fid in ("search", "export") else {})} for fid in ("search", "auth", "audit", "export")],
            "deferred": [], "summary": "네 기능에 나눴습니다."}}
        await harness.cycle(2, mode="full", segments=2, adjustments=["결정-003"])
    record = specs.parse_cycles(repo / "demo")[-1]
    assert record["inputs"]["plan"]["waves"] == [["audit", "auth"], ["search", "export"]]
    assert set(record["merged"]) == {"search", "auth", "audit", "export"}
    started = [child.feature for child in harness.child.inputs if child.cycle == 3]
    assert set(started[:2]) == {"auth", "audit"} and set(started[2:]) == {"search", "export"}
    graph = list(harness.records.values())[-1]
    links = {(row["source_node_id"], row["target_node_id"]) for row in graph["GraphEdge"]}
    assert {("wave1.done", "wave2.open"), ("wave2.open", "feature.search"), ("wave2.open", "feature.export")} <= links
    orders = [json.loads(row.detail)["waves"] for row in harness.notices if row.node == "compose"]
    assert orders[0] == [["1 search", "2 auth", "3 audit", "4 export"]]  # the first Cycle needs no Manager
    assert orders[-1] == [["2 auth", "3 audit"], ["1 search", "4 export"]]
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(
        await temporal_env.client.get_workflow_handle(f"{harness.queue}-c2").fetch_history())


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("producer_passes", [True, False])
async def test_bootstrap_and_managed_chain_dispatch_exact_verified_refs(temporal_env, tmp_path, producer_passes):
    repo = project(tmp_path, ["search", "auth"])
    harness = CycleHarness(temporal_env, repo, f"managed-chain-{producer_passes}")
    finding = {"severity": "medium", "level": "detail", "feature": "search", "requirement": "REQ-100",
               "text": "값이 일치하지 않습니다."}
    own = {**finding, "severity": "low", "text": "기능 자체 검증도 남았습니다."}
    harness.integrated_findings_by_cycle = {1: [finding], 2: [finding, own]}
    harness.review_extensions = {2: {"directions": [managed_direction()]},
                                 3: {"directions": [], "previous": [{"id": "I-2-1",
                                       "status": "resolved" if producer_passes else "unresolved", "note": "재검토"}]}}
    async with harness.worker():
        await harness.cycle(1)
        direction(repo, "결정-003", "adjust", "queued")
        harness.allocations[3] = {"plan": {
            "assignments": [{"feature": fid, "goal": "규칙을 맞춥니다.", "directions": ["I-2-1"],
                             "adjustments": ["결정-003/D1"] if fid == "auth" else []} for fid in ["search", "auth"]],
            "deferred": [], "summary": "기준 기능부터 수정합니다.",
        }}
        if not producer_passes:
            harness.child.result_by_cycle[3] = {"auth": "budget_exhausted"}
        result = await harness.cycle(2, mode="full", segments=2, adjustments=["결정-003"])
    assert result["outcome"] == ("complete" if producer_passes else "return_to_director")
    _, bootstrap, final = specs.parse_cycles(repo / "demo")
    assert bootstrap["inputs"]["bootstrap"] and bootstrap["inputs"]["adjustments"] == []
    assert bootstrap["detail"]["skipped"] and bootstrap["integrated"]["directions"][0]["id"] == "I-2-1"
    [only] = [child for child in harness.child.inputs if child.cycle == 2]
    assert only.feature == "search" and only.review_only and not only.run_detail and only.carried_findings == [finding]
    [compose] = harness.manager
    assert compose.cycle == 3 and compose.remaining_segments == 1
    assert compose.role_bindings == {"spec_manager": harness.definition["role_bindings"]["spec_manager"]}
    assert any(set(row) == {harness.definition["method_manager_executor_id"]} for row in harness.usage_requests)
    producer, consumer = [child for child in harness.child.inputs if child.cycle == 3]
    assert (producer.feature, consumer.feature) == ("auth", "search")
    assert producer.directives == ["결정-003/D1"] and not consumer.directives and not consumer.adjustments
    assert final["inputs"]["plan"]["order"] == ["auth", "search"]
    assert final["inputs"]["adjustments"] == ["결정-003"]
    if producer_passes:
        sha = final["features"]["auth"]["verified_commit"]
        path = "spec/기능/2-auth/REQ-200-기본-요구.md"
        assert {"commit": sha, "path": path, "blob": git(repo, "rev-parse", f"{sha}:demo/{path}")} in consumer.references
        assert final["features"]["search"]["references"] == consumer.references and not consumer.blocked_by
        assert final["merged"] == ["auth", "search"] and final["decision"] == "converged"
        assert final["adjustments_status"]["결정-003"]["directives"] == {"D1": "applied"}
    else:
        assert final["features"]["search"]["result"] == "prerequisite_failed"
        assert final["features"]["search"]["findings"] == consumer.carried_findings == [own]
        assert consumer.blocked_by == ["auth"] and not consumer.references and not final["merged"]
        assert final["integrated"]["previous"][0]["status"] == "unresolved" and final["stop_reason"] == "no_progress"
        assert final["adjustments_status"]["결정-003"]["directives"] == {"D1": "not_applied"}
    [notice] = [n for n in harness.notices if n.node == "cycle_done" and n.round == 3]
    detail = json.loads(notice.detail)
    assert detail["plan"] == final["inputs"]["plan"] and detail["open_directions"] == int(not producer_passes)
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(
        await temporal_env.client.get_workflow_handle(f"{harness.queue}-c2").fetch_history())


@pytest.mark.asyncio(loop_scope="module")
async def test_integrated_direction_writes_q_and_stops_without_manager(temporal_env, tmp_path):
    repo = project(tmp_path, ["search", "auth"])
    harness = CycleHarness(temporal_env, repo, "managed-owner-question")
    harness.integrated_findings = [{"severity": "medium", "level": "detail", "feature": "search",
                                   "requirement": "REQ-100", "text": "어느 값인가요?"}]
    harness.review_extensions[1] = {"directions": [managed_direction(question="어느 값으로 할까요?")]}
    async with harness.worker():
        result = await harness.cycle(1, mode="full", segments=2)
    assert result["outcome"] == "return_to_director" and result["stop_reason"] == "question"
    assert result["integrated"]["directions"][0]["question_id"] == "결정-001"
    [question] = fixtures.records.Records.from_dir(repo / "demo").blocking()
    assert question.blocking and question.sections["질문"].strip() == "어느 값으로 할까요?"
    assert not harness.manager and all(p.first_detail and p.run_detail for p in harness.child.inputs)


@pytest.mark.asyncio(loop_scope="module")
async def test_later_empty_detail_still_verifies_changed_and_unpassed_and_rejects_digest_mismatch(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search", "billing"])
    harness = CycleHarness(temporal_env, repo, "cycle-empty-detail")
    harness.child.result["billing"] = "budget_exhausted"
    harness.child.skip_edits.add("billing")
    async with harness.worker():
        first = await harness.cycle(1)
        assert first["merged"] == ["auth", "search"]
        assert first["features"]["billing"]["findings"]
        # Model an old non-pass record with no open findings, so the next cycle has no Detail scope.
        old = specs.parse_cycles(repo / "demo")[-1]
        old["features"]["billing"]["findings"] = []
        put(repo, "demo/cycles/C-1.md", specs.render_cycle_record(old, date=old["date"]))
        search = "demo/spec/기능/2-search/REQ-200-기본-요구.md"
        put(repo, search, (repo / search).read_text() + "\n개요를 수정했습니다.\n")
        commit(repo, search, "demo/cycles/C-1.md")
        harness.child.inputs.clear()
        harness.child.result.clear()
        harness.wrong_digest = True
        second = await harness.cycle(2)
    assert second["detail"]["skipped"] and second["detail"]["scope"] == []
    assert second["detail"]["changed_features"] == ["search"]
    assert second["merged"] == ["search", "billing"]
    assert all(not p.run_detail and not p.first_detail for p in harness.child.inputs)
    assert {p.feature for p in harness.child.inputs} == {"billing", "search"}
    assert not second["gate"]["ready"] and any("digest" in f for f in second["gate"]["failures"])
    assert any(n.status == "skipped" and not n.thread for n in harness.notices)


@pytest.mark.asyncio(loop_scope="module")
async def test_selective_merge_refuses_moved_tip_and_keeps_partial_adjustment_queued(temporal_env, tmp_path):
    features = ["auth", "search", "billing", "help", "alerts", "mobile"]
    repo = project(tmp_path, features)
    direction(repo, "결정-003", "adjust", "queued")
    harness = CycleHarness(temporal_env, repo, "cycle-selective")
    harness.child.result = {"search": "budget_exhausted", "billing": "needs_human", "help": "outline_proposal",
                            "alerts": "scope_violation"}
    harness.child.move_tip.add("mobile")
    async with harness.worker():
        result = await harness.cycle(1, adjustments=["결정-003"])
    assert result["merged"] == ["auth"]
    assert [result["features"][fid]["result"] for fid in features] == [
        "pass", "budget_exhausted", "needs_human", "outline_proposal", "scope_violation", "conflict"]
    assert "tip moved after verification" in result["features"]["mobile"]["findings"][0]["text"].lower()
    assert result["detail"]["changed_features"] == ["auth"]
    assert result["question_ids"] == [] and result["integrated"]["verdict"] == "fail"
    assert {row["kind"] for row in result["inbox"]} == {"question", "outline_proposal"}
    assert all(not row["direction"] for row in result["inbox_rulings"])
    assert result["adjustments_status"]["결정-003"]["status"] == "queued"
    assert result["adjustments_status"]["결정-003"]["features"]["auth"] == "applied"
    assert fixtures.records.Records.from_dir(repo / "demo").work_items()[-1]["status"] == "queued"
    layout = spec_layout.from_project_dir(repo / "demo")
    for fid in features[1:]:
        assert "초안" not in (repo / f"demo/spec/{layout.req_files(fid)[0]}").read_text()
        assert git(repo, "rev-parse", result["features"][fid]["branch"])
    prep = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 2, "승인-2", ["결정-003"]))
    assert prep["new_adjustments"] == []


@pytest.mark.asyncio(loop_scope="module")
async def test_unlinked_shared_edit_reuses_passes_and_applies_complete_adjust(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-basis")
    harness.child.skip_edits.update(["auth", "search"])
    async with harness.worker():
        first = await harness.cycle(1)
        assert first["merged"] == ["auth", "search"]
        # Edit an Outline opening sentence outside cited chapters and re-approve: basis stays unchanged, passes reuse.
        outline = "demo/spec/개요.md"
        put(repo, outline, (repo / outline).read_text().replace("사용자가 기능을 씁니다.", "사용자가 매일 기능을 씁니다."))
        commit(repo, outline)
        direction(repo, "결정-003", "outline_approve", "confirmed")
        harness.child.inputs.clear()
        second = await harness.cycle(2, outline_approval="승인-3")
        assert second["detail"]["skipped"] and second["merged"] == []
        assert not harness.child.inputs and second["gate"]["ready"]
        direction(repo, "결정-004", "adjust", "queued")
        third = await harness.cycle(3, outline_approval="승인-3", adjustments=["결정-004"])
    assert third["adjustments_status"]["결정-004"] == {
        "status": "applied", "features": {"auth": "not_needed", "search": "not_needed"},
    }
    assert fixtures.records.Records.from_dir(repo / "demo").work_items()[-1]["status"] == "applied"


@pytest.mark.asyncio(loop_scope="module")
async def test_bad_source_fails_prepare_non_retryably_before_children(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth"])
    harness = CycleHarness(temporal_env, repo, "cycle-bad-source")
    async with harness.worker():
        result = await harness.cycle(1, source={"repo": "relative", "commit": "0" * 40, "paths": ["demo"]})
    assert result["outcome"] == "failed" and result["segments"] == 0
    assert len(harness.prepare_errors) == 1 and harness.prepare_errors[0].non_retryable
    assert not harness.child.inputs and not harness.reviews


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("case,outcome,stop_reason,cycles", [
    ("repair", "complete", "", 2),
    ("repeat", "return_to_director", "no_progress", 2),
    ("budget", "return_to_director", "cycle_budget", 3),
])
async def test_cycle_segments_follow_remaining_work_and_stop_bounds(temporal_env, tmp_path, case, outcome, stop_reason, cycles):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, f"cycle-{case}-disposition")
    if case == "budget":
        direction(repo, "결정-003", "adjust", "queued")
        finding = {"severity": "medium", "level": "detail", "feature": "search", "requirement": "REQ-200", "text": "검색 기준 보완"}
        harness.integrated_findings_by_cycle = {1: [finding], 3: [finding]}
        harness.review_extensions[1] = {"directions": [], "previous": []}
        harness.child.result_by_cycle = {2: {"search": "budget_exhausted"}}
        harness.allocations = dict.fromkeys((2, 3), {"plan": {
            "assignments": [{"feature": "search", "goal": "검색 기준 보완", "directions": [], "adjustments": []}],
            "deferred": [], "summary": "검색 기준을 보완합니다.",
        }})
    else:
        harness.child.result_by_cycle = {1: {"search": "budget_exhausted"}}
        if case == "repeat":
            harness.child.result_by_cycle[2] = harness.child.result_by_cycle[1]
    async with harness.worker():
        result = await harness.cycle(1, **({"mode": "full", "segments": 4, "adjustments": ["결정-003"]}
                                           if case == "budget" else {"segments": 3}))
    assert (result["outcome"], result["stop_reason"], result["segments"]) == (outcome, stop_reason, cycles)
    records = harness.records[result["work_id"]]
    assert [row["trigger_kind"] for row in records["GraphSegment"]] == ["initial"] + ["remaining_work"] * (cycles - 1)
    assert set(records["GraphSegment"][1]["target_criterion_ids"]) == {
        "gate-final-review", "gate-integrated-review" if case == "budget" else "feature-search-pass",
    }
    assert [p.feature for p in harness.child.inputs if p.cycle > 1] == ["search"] * (cycles - 1)
    persisted = specs.parse_cycles(repo / "demo")
    assert [row["decision"] for row in persisted] == ["continue"] * (cycles - 1) + [result["decision"]]
    assert records["WorkRun"][-1]["repeated_gap_count"] == int(case == "repeat")
    if case == "budget":
        assert persisted[0]["adjustments_status"]["결정-003"]["status"] == "applied"
        assert all(not row["adjustments_status"] for row in persisted[1:])
        assert fixtures.records.Records.from_dir(repo / "demo").work_items()[-1]["status"] == "applied"


@pytest.mark.asyncio(loop_scope="module")
async def test_new_feature_pass_changes_the_gap_and_allows_third_cycle(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-feature-progress")
    harness.child.result_by_cycle = {1: {"auth": "budget_exhausted", "search": "budget_exhausted"},
                                     2: {"auth": "budget_exhausted"}}
    async with harness.worker():
        result = await harness.cycle(1, segments=3)
    assert (result["outcome"], result["segments"]) == ("complete", 3)
    records = harness.records[result["work_id"]]
    first, second = records["RemainingWork"]
    assert first["unmet_criterion_ids"] == ["feature-auth-pass", "feature-search-pass"]
    assert second["unmet_criterion_ids"] == ["feature-auth-pass"]
    assert first["gap_signature"] != second["gap_signature"]
    assert records["GraphSegment"][2]["target_criterion_ids"] == ["feature-auth-pass", "gate-final-review"]
    assert [p.feature for p in harness.child.inputs if p.cycle == 3] == ["auth"]


@pytest.mark.asyncio(loop_scope="module")
async def test_composite_waits_for_all_internal_executors_and_honors_stricter_cap(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-usage-waits")
    definition = harness.definition
    internal = set(next(iter(definition["composite_executors"].values())))
    evaluator = definition["evaluator_executor_id"]

    def usage(index, refs):
        decisions = dict.fromkeys(refs, {"kind": "allow"})
        if index == 1:
            assert set(refs) == internal and not harness.child.inputs
            decisions[sorted(internal)[0]] = {"kind": "wait", "wait_until": (activity.info().scheduled_time + timedelta(minutes=2)).isoformat()}
        if index == 2:
            assert set(refs) == internal and len(harness.child.inputs) <= 1
            decisions[sorted(internal)[0]] = {"kind": "unknown"}
        return decisions

    harness.usage = usage
    async with harness.worker():
        result = await harness.cycle(1, max_parallel=1)
    assert result["outcome"] == "complete" and harness.child.peak == 1
    assert [set(refs) for refs in harness.usage_requests] == [internal] * 4 + [{evaluator}] * 2
    history = await temporal_env.client.get_workflow_handle("cycle-usage-waits-c1").fetch_history()
    assert sum(e.HasField("timer_started_event_attributes") for e in history.events) >= 2


@pytest.mark.asyncio(loop_scope="module")
async def test_a_distant_reset_leaves_the_decision_to_each_feature_turn(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth"])
    harness = CycleHarness(temporal_env, repo, "cycle-usage-distant")
    internal = sorted(next(iter(harness.definition["composite_executors"].values())))

    def usage(index, refs):
        decisions = dict.fromkeys(refs, {"kind": "allow"})
        if set(refs) == set(internal):
            decisions[internal[0]] = {"kind": "wait", "wait_until": (activity.info().scheduled_time + timedelta(days=2)).isoformat()}
            decisions[internal[1]] = {"kind": "unknown"}
        return decisions

    harness.usage = usage
    async with harness.worker():
        result = await harness.cycle(1)
    assert result["outcome"] == "complete" and len(harness.child.inputs) == 1


@pytest.mark.asyncio(loop_scope="module")
async def test_technical_child_failure_is_unresolved_without_relaunch_or_merge(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-child-unknown")
    harness.child.crash.add("auth")
    before = git(repo, "rev-parse", "HEAD")
    async with harness.worker():
        result = await harness.cycle(1, segments=3)
    assert result["outcome"] == "failed" and result["segments"] == 1 and not harness.reviews
    assert git(repo, "rev-parse", "HEAD") == before
    assert sum(p.feature == "auth" for p in harness.child.inputs) == 1
    records = harness.records[result["work_id"]]
    [checkpoint] = records["GraphCheckpoint"]
    assert checkpoint["state"] == "unknown" and "feature.auth" in checkpoint["active_node_ids"]
    [unknown] = [r for r in records["ExecutionReceipt"] if r["outcome"] == "outcome_unknown"]
    assert records["WorkRun"][-1]["unresolved_effect_ids"] == [unknown["effect_id"]]


@pytest.mark.asyncio(loop_scope="module")
async def test_a_usage_limit_records_finished_features_and_stops_without_a_charge(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-usage-limit")
    harness.child.result = {"auth": "usage_limited"}
    async with harness.worker():
        result = await harness.cycle(1, segments=3)
    assert result["segments"] == 1 and len(harness.reviews) == 1
    assert (result["decision"], result["stop_reason"], result["merged"]) == ("stop", "usage_limited", ["search"])
    [record] = specs.parse_cycles(repo / "demo")
    assert record["stop_reason"] == "usage_limited" and record["features"]["auth"]["result"] == "usage_limited"
    assert spec_scope.cycle_budget_history([record], outline_approval=record["outline_approval"], adjustments=[]) == (0, [])
    mode = modes.derive_mode(repo, "demo")
    assert mode["mode"] == "CYCLE" and "usage limit" in mode["reasons"][0]


@pytest.mark.asyncio(loop_scope="module")
async def test_an_interrupted_feature_is_named_and_the_others_are_merged(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-interrupted")
    harness.child.result = {"auth": "interrupted"}
    async with harness.worker():
        result = await harness.cycle(1, segments=3)
    assert result["outcome"] == "return_to_director" and result["segments"] == 1 and len(harness.reviews) == 1
    assert (result["decision"], result["stop_reason"], result["merged"]) == ("stop", "interrupted", ["search"])
    assert "auth(검토했습니다.)" in result["cycle_summary"]  # the feature with the reason its loop gave
    [record] = specs.parse_cycles(repo / "demo")
    row = record["features"]["auth"]
    assert row["result"] == "interrupted" and row["commit"] == git(repo, "rev-parse", row["branch"])
    assert spec_scope.cycle_budget_history([record], outline_approval=record["outline_approval"], adjustments=[]) == (0, [])
    mode = modes.derive_mode(repo, "demo")
    assert mode["mode"] == "CYCLE" and "auth" in mode["reasons"][0]
    page = (repo / "demo" / "현재-상태.md").read_text(encoding="utf-8")
    assert "C-1에서 auth 기능의 실행이 끊겨 멈췄습니다" in page and "Cycle을 다시 시작합니다" in page


@pytest.mark.asyncio(loop_scope="module")
async def test_cancel_drains_started_child_and_stops_waiting_branch(temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    harness = CycleHarness(temporal_env, repo, "cycle-cancel")
    harness.child.hold = True
    params = harness.params(1)
    before = git(repo, "rev-parse", "HEAD")

    def usage(index, refs):
        return dict.fromkeys(refs, {"kind": "allow" if index == 1 else "unknown"})

    harness.usage = usage

    async def timer_event(handle, name):
        # The time-skipping server does not long-poll open histories for these events.
        async with asyncio.timeout(8):
            while True:
                if any(event.HasField(name) for event in (await handle.fetch_history()).events):
                    return
                await asyncio.sleep(0.02)

    async with harness.worker():
        handle = await temporal_env.client.start_workflow(WorkRunWorkflow.run, params,
                                                          id=harness.queue, task_queue=harness.queue)
        try:
            await asyncio.wait_for(harness.child.started.wait(), timeout=8)
            await timer_event(handle, "timer_started_event_attributes")
            await handle.cancel()
            await timer_event(handle, "timer_canceled_event_attributes")
        finally:
            harness.child.release.set()
        with pytest.raises(WorkflowFailureError) as error:
            await asyncio.wait_for(handle.result(), timeout=8)
    assert isinstance(error.value.cause, CancelledError)
    assert len(harness.child.inputs) == 1 and not harness.reviews
    assert git(repo, "rev-parse", "HEAD") == before
    rows = harness.records[params.work_id]
    [checkpoint] = rows["GraphCheckpoint"]
    done = f"feature.{harness.child.inputs[0].feature}"
    waiting = {"feature.auth", "feature.search"} - {done}
    assert set(checkpoint["active_node_ids"]) == waiting
    assert set(checkpoint["completed_node_ids"]) == {"prepare", done}
    assert checkpoint["effect_state"] == "reconciled"
    assert all(row["outcome"] == "succeeded" for row in rows["ExecutionReceipt"])
    assert rows["WorkRun"][-1]["state"] == "cancelled"
    await Replayer(workflows=[WorkRunWorkflow], plugins=[LangGraphPlugin(graphs={})]).replay_workflow(await handle.fetch_history())


def legacy_cycle(repo: Path, cycle: int, approval: str, *, features: dict | None = None,
                 integrated: list | None = None, questions: list | None = None, merged: list | None = None) -> None:
    """Write the original C-n shape, without even a final_commit."""
    base = git(repo, "rev-parse", "HEAD")
    old = {
        "cycle": cycle, "workflow_id": f"pf-demo-old-{cycle}", "base_commit": base,
        "outline_approval": approval, "inputs": {"carried_from": "", "findings": [], "adjustments": []},
        "detail": {"commit": base, "changed_features": [], "outline_proposals": []},
        "features": features or {}, "merged": merged or [],
        "integrated": {"verdict": "fail", "digest": gate.spec_digest(repo / "demo"), "findings": integrated or []},
        "gate": {"ready": False, "failures": ["이전 기록"]}, "questions": questions or [],
        "decision": "continue", "stop_reason": "", "summary": "이전 기록",
    }
    path = f"demo/cycles/C-{cycle}.md"
    put(repo, path, specs.render_cycle_record(old, date="2026-12-06T00:00:00Z"))
    commit(repo, path)


@pytest.mark.asyncio
async def test_prepare_carries_c2_findings_and_answered_qs_into_new_d9_sequence(tmp_path):
    repo = project(tmp_path, ["auth", "search", "billing", "help"], approval="승인-4")
    legacy_cycle(repo, 1, "승인-4")
    direction(repo, "결정-006", "outline_approve", "confirmed")
    finding = {"requirement": "REQ-200", "severity": "medium", "text": "검색 조건 수정", "evidence": "src/a:4"}
    legacy_cycle(repo, 2, "승인-6", features={"search": {
        "result": "budget_exhausted", "reviews": 5, "findings": [finding],
        "branch": "wt/demo/search-c2", "commit": "", "workflow_id": "pf-demo-old-2-f-search",
    }}, integrated=[
        {**finding, "level": "detail", "feature": "auth", "requirement": "REQ-100"},
        {**finding, "level": "outline", "feature": "help"},
        {**finding, "level": "detail", "feature": "removed"},
    ], questions=["Q-1", "Q-2"])
    fixtures.story(repo / "demo", 1, question="방식은 무엇인가요?", words=["기본 방식"], decision="기본 방식을 적용한다.",
                    features=[3], old=["Q-1", "ADR-1"])
    fixtures.story(repo / "demo", 2, question="방식은 무엇인가요?", words=["기본 방식"], decision="기본 방식을 적용한다.", old=["Q-2"])
    commit(repo, "demo/결정")
    direction(repo, "결정-009", "outline_approve", "confirmed")

    prep = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 3, "승인-9"))

    assert prep["carried_from"] == "C-2"
    assert [f["feature"] for f in prep["carried_findings"]] == ["search", "auth"]
    assert all(f["evidence"] == "src/a:4" for f in prep["carried_findings"])
    assert prep["excluded_findings"] == 2
    assert prep["detail_scope"] == ["auth", "search", "billing"]
    assert prep["detail_reasons"]["billing"] == ["결정-001 반영"]
    assert prep["feature_decisions"]["billing"] == ["결정-001", "결정-002"]
    assert prep["answered"] == [
        {"question": "Q-1", "requirement": "none", "feature": "billing", "adr": "결정-001"},
        {"question": "Q-2", "requirement": "none", "feature": "", "adr": "결정-002"},
    ]
    assert prep["detail_done_before"]
    assert prep["pins"]["stories"]["결정-001"] == fixtures.read_story(repo / "demo", 1).digest


@pytest.mark.asyncio
async def test_missing_basis_is_not_reusable_even_before_any_shared_change(tmp_path):
    repo = project(tmp_path, ["auth"])
    legacy_cycle(repo, 1, "승인-2", merged=["auth"], features={"auth": {
        "result": "pass", "reviews": 1, "findings": [], "branch": "wt/demo/auth-c1", "commit": "",
        "workflow_id": "pf-demo-old-1-f-auth",
    }})
    params = PrepareCycleInput(str(repo), "demo", 2, "승인-2")
    prep = await prepare_spec_cycle(params)
    assert prep["valid_passed_features"] == [] and prep["verify_scope"] == ["auth"]
    assert prep["review_baselines"] == {}
    ontology = "demo/spec/용어.md"
    put(repo, ontology, (repo / ontology).read_text() + "\n함께 쓸 수 있습니다.\n")
    commit(repo, ontology)
    prep = await prepare_spec_cycle(params)
    assert prep["detail_scope"] == [] and prep["verify_scope"] == ["auth"]
    direction(repo, "결정-003", "outline_revise", "confirmed")
    with pytest.raises(OutlineApprovalRequired):
        await prepare_spec_cycle(params)


@pytest.mark.asyncio
async def test_exact_sha_merge_reconciles_retry_refuses_moved_tip_and_aborts_real_conflict(tmp_path):
    repo = project(tmp_path, ["auth", "billing", "search"])
    base = git(repo, "rev-parse", "HEAD")
    candidates = []
    for idx, (fid, req) in enumerate((("auth", 100), ("billing", 200), ("search", 300)), 1):
        task = await ensure_feature_worktree_activity(EnsureFeatureWorktreeInput(str(repo), "demo", fid, 1, base))
        worktree = Path(task["worktree"])
        rel = f"demo/spec/기능/{idx}-{fid}/REQ-{req}-기본-요구.md"
        put(worktree, rel, f"---\ntags: [구조/요구사항]\n---\n# REQ-{req}: 검토한 변경\n\n근거: 개요 1장\n- AC-{req}-1: 확인.\n  - Verify: 테스트\n")
        # Force a collision between candidates at the Git merge boundary, not by moving the parent.
        paths = [rel]
        if fid == "auth":
            collision = "demo/spec/기능/3-search/REQ-300-기본-요구.md"
            put(worktree, collision, "---\ntags: [구조/요구사항]\n---\n# REQ-300: 먼저 병합되는 변경\n\n근거: 개요 1장\n")
            paths.append(collision)
        verified = commit(worktree, *paths)
        candidates.append({"feature": fid, "branch": task["branch"], "verified_commit": verified})
        if fid == "billing":
            put(worktree, rel, "---\ntags: [구조/요구사항]\n---\n# REQ-200: 검증되지 않은 후속 변경\n\n근거: 개요 1장\n")
            commit(worktree, rel)
    params = MergePassedFeaturesInput(str(repo), "demo", 1, candidates, base_commit=base)
    first = await merge_passed_features_activity(params)
    second = await merge_passed_features_activity(params)
    assert first == second and first["merged"] == ["auth"]
    assert first["bases"]["auth"].startswith("sha256:")
    assert "tip moved after verification" in first["conflicts"]["billing"][0].lower()
    assert first["conflicts"]["search"] == ["demo/spec/기능/3-search/REQ-300-기본-요구.md"]
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "rev-parse", "HEAD^2") == candidates[0]["verified_commit"]


@pytest.mark.asyncio(loop_scope="module")
async def test_cycle_records_directory_basis_and_reverifies_changed_documents(
        temporal_env, tmp_path):
    repo = project(tmp_path, ["auth", "search"])
    requirements = "demo/spec/기능/1-auth/REQ-100-기본-요구.md"
    token = "demo/spec/기능/1-auth/기준/기준-1-01-토큰.md"
    search_req = "demo/spec/기능/2-search/REQ-200-기본-요구.md"
    search_rule = "demo/spec/기능/2-search/기준/기준-2-01-오류.md"
    put(repo, token, "---\ntags: [구조/기준]\n---\n# 기준-1-01: 토큰\n\n만료 시간은 한 시간입니다.\n")
    put(repo, requirements, (repo / requirements).read_text() + "\n[토큰](기준/기준-1-01-토큰.md)\n")
    put(repo, search_rule, "---\ntags: [구조/기준]\n---\n# 기준-2-01: 오류\n\n오류에는 이유를 담습니다.\n")
    put(repo, search_req, (repo / search_req).read_text() + "\n[오류](기준/기준-2-01-오류.md)\n")
    commit(repo, "demo/spec")
    direction(repo, "결정-003", "outline_approve", "confirmed")
    assert specs.outline_check(repo / "demo") == []
    harness = CycleHarness(temporal_env, repo, "cycle-documents")
    harness.child.skip_edits.add("search")
    async with harness.worker():
        first = await harness.cycle(1, outline_approval="승인-3")
        assert first["merged"] == ["auth", "search"] and first["decision"] == "converged"
        # The basis the merge recorded is the basis preparation computes: nothing to run again.
        harness.child.inputs.clear()
        harness.child.skip_edits.add("auth")
        second = await harness.cycle(2, outline_approval="승인-3")
        assert not harness.child.inputs and second["decision"] == "converged"

        put(repo, token, "---\ntags: [구조/기준]\n---\n# 기준-1-01: 토큰\n\n만료 시간은 두 시간입니다.\n")
        commit(repo, token)
        prep = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 3, "승인-3"))
        assert prep["changed_features"] == ["auth"] and prep["valid_passed_features"] == ["search"]
        third = await harness.cycle(3, outline_approval="승인-3")
        assert [p.feature for p in harness.child.inputs] == ["auth"] and third["merged"] == ["auth"]

        harness.child.inputs.clear()
        put(repo, search_rule, "---\ntags: [구조/기준]\n---\n# 기준-2-01: 오류\n\n오류에는 이유와 다음 행동을 담습니다.\n")
        commit(repo, search_rule)
        prep4 = await prepare_spec_cycle(PrepareCycleInput(str(repo), "demo", 4, "승인-3"))
        assert prep4["changed_features"] == ["search"] and prep4["valid_passed_features"] == ["auth"]
        fourth = await harness.cycle(4, outline_approval="승인-3")
    assert [p.feature for p in harness.child.inputs] == ["search"] and fourth["merged"] == ["search"] and fourth["gate"]["ready"]


def test_scope_edits_reach_the_feature_that_owns_the_path():
    def edit(path: str) -> dict:
        return {"path": path, "start": 1, "end": 1, "issue": "수정"}

    paths = ["spec/기능/1-auth/1-auth.md", "spec/기능/2-search/REQ-200-기본-요구.md",
             "spec/기능/2-search/기준/기준-2-01-rank.md", "spec/기능/3-search-more/3-search-more.md", "spec/개요.md"]
    scope = {"mode": "focused", "base_commit": "0" * 40, "edits": [edit(path) for path in paths],
             "verify": {"auth": "확인", "billing": "확인"}}
    assert [e["path"] for e in _project_child_scope(scope, "auth")["edits"]] == paths[:1]
    assert [e["path"] for e in _project_child_scope(scope, "search")["edits"]] == paths[1:3]
    assert _declared_scope_targets(scope) == (
        {"auth", "search", "search-more"}, {"auth", "search", "search-more", "billing"})
