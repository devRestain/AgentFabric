"""Run #94 through production admission, Worker registration and Git with scripted provider panes."""
import json
from pathlib import Path
import re
import shutil
import zlib

import pytest
import record_tree as fixtures
from temporalio import activity

from productforge import admission, config, integrated_review, integration_plan, modes, spec_manager, spec_scope, specs, worker
from productforge import spec_feature_nodes, spec_graph, spec_shared, spec_v2_activities
from productforge.hc_client import run_interactive_node
from productforge.models import NotifyInput, WorkRunInput
from productforge.notice_templates import render
from productforge.spec_references import CONFIG_PATH
from productforge.work_workflow import WorkRunWorkflow
from test_admission import example, git  # noqa: F401 (pytest fixture)
from test_integrated_review import EXPERIENCE, FEATURES, FIXTURES, RELEASE
from spec_tree import rule_doc
from test_spec_v2_workflows import commit, direction, legacy_cycle, project, put, temporal_env  # noqa: F401 (pytest fixture)
from test_work_records import copy_core

pytestmark = pytest.mark.asyncio(loop_scope="module")
RULE = "all_operations에서 affected_operations는 생략하거나 빈 배열로 둡니다."
PR = {"state": "open", "draft": True, "approved": False}
SUMMARY = "현재 스냅샷을 확인했습니다."


def row(n, feature, path, *, authority=None, also=None, question="", references=()):
    changes = [{"feature": fid, "path": file, "requirement": req, "action": "기준과 일치시킵니다."}
               for fid, file, req in [*([] if also is None else [also]), (feature, path, "REQ-61" if feature == "release-review" else "none")]]
    return {"resolves": [n], "rule": RULE, "authority": {"kind": "feature", "path": authority or path, "heading": ""},
            "references": list(references), "changes": changes, "check": "두 기능의 인계 필드가 일치합니다.",
            "needs_owner": bool(question), "question": question, "decided": ""}


def allocation(*assignments, deferred=()):
    return {"assignments": [{"feature": feature, "goal": "인계 값을 일치시킵니다.", "directions": ids, "adjustments": []}
                            for feature, ids in assignments],
            "deferred": [{"item": item, "reason": "다음 검토 때 처리합니다.", "cause": "limit"} for item in deferred],
            "summary": "연결된 작업부터 배분했습니다."}


def finding(feature, text="인계 규칙이 어긋납니다.", severity="medium"):
    return {"feature": feature, "requirement": "none", "level": "detail", "severity": severity, "text": text}


def judged(did, status):
    return {"id": did, "status": status, "note": "통합 상태를 대조했습니다."}


class Run:
    def __init__(self, example, monkeypatch, fake_hc_cls, temporal_env, scenario, *, c6=False):
        self.env = temporal_env
        self.queue = f"spec-convergence-{scenario}"
        self.root = root = example.root
        self.project = name = "lemnosisland" if c6 else "demo"
        self.calls, self.notices, self.manager_inputs, self.feature_tasks, self.panes = [], [], [], [], []
        self.reviews, self.allocations, self.feature = {}, {}, lambda *_: None
        self.shared = lambda *_: {"summary": SUMMARY}
        self.review_prompts = {}
        self.final_reviews = {}
        self.approval = "승인-9" if c6 else "승인-2"
        copy_core(root)
        git(root, "init", "-b", "main")
        git(root, "config", "user.name", "Fixture")
        git(root, "config", "user.email", "test@example.invalid")
        git(root, "config", "commit.gpgsign", "false")
        if c6:
            source = config.repo_root()
            entries = json.loads((root / CONFIG_PATH).read_bytes())[name]
            for path in {item["path"] for item in entries}:
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / path, dest)
            commit(root, CONFIG_PATH, *(sorted({item["path"] for item in entries})))
        else:
            (root / CONFIG_PATH).unlink()
            git(root, "commit", "--allow-empty", "-m", "AgentFabric pin")
        checkout = root / "Tmp/worktrees/Vaults/Specs" / name
        self.checkout, self.directory = checkout, checkout / name
        checkout.parent.mkdir(parents=True)
        # Project the new spec tree around genuine historical Cycle fixtures.
        mini = project(root, FEATURES if c6 else ["alpha", "bravo", "charlie"], approval=self.approval)
        git(example.specs, "worktree", "add", "-b", name, str(checkout), example.main)
        shutil.copytree(mini / "demo", self.directory)
        if c6:
            fixtures.story(self.directory, 1, title="인계 규칙", decision="영향 범위를 읽는 곳을 정합니다.", features=[3, 4])
            page = self.directory / "spec/개요.md"
            page.write_text(page.read_text() + "- [외부 규칙](외부-규칙.md): 외부 계약 규칙을 확인합니다.\n")
            put(self.directory, "spec/외부-규칙.md",
                "---\ntags: [구조/계약]\n---\n# 외부 규칙\n\n| ID | 계약 | 규칙 | 처리 |\n|---|---|---|---|\n"
                "| X-1 | `core-git-mailbox/streams/writers` | 쓰기 권한은 외부 계약을 따른다. | [REQ-100](기능/1-mailbox-intake/REQ-100-기본-요구.md) |\n")
            for path, rule_id, title, body, fdoc_rel in (
                (EXPERIENCE, "기준-3-01", "등급 분류", "affected_operations는 비워 둘 수 있습니다.",
                 "spec/기능/3-experience-synthesis/3-experience-synthesis.md"),
                (RELEASE, "기준-4-01", "배포 형식", "affected_operations는 null이어야 합니다.",
                 "spec/기능/4-release-review/4-release-review.md"),
            ):
                put(self.directory, path, rule_doc(rule_id, title, body))
                fdoc = self.directory / fdoc_rel
                fdoc.write_text(fdoc.read_text() + f"- [{rule_id}: {title}](기준/{Path(path).name})\n")
        projected = commit(checkout, name)
        if c6:
            for n in (1, 5, 6):
                filename = f"C-{n}.md"
                record = specs.parse_cycle_text((FIXTURES / filename).read_text())
                record["final_commit"] = projected
                if record["outline_approval"] == "D-9":
                    record["outline_approval"] = self.approval
                put(self.directory, f"cycles/{filename}", specs.render_cycle_record(record, date=record["date"]))
            commit(checkout, f"{name}/cycles")
        self.base = git(checkout, "rev-parse", "HEAD")

        for module in (config, integrated_review, spec_v2_activities):
            monkeypatch.setattr(module, "repo_root", lambda: root)
        monkeypatch.setattr(spec_feature_nodes, "HcClient", fake_hc_cls)

        async def run_provider(role, node, prompt, result_path, **kwargs):
            number = kwargs["round_num"]
            cwd = kwargs["cwd"]
            wf = kwargs["workflow_id"]
            if node == "spec_cycle_plan":
                data = json.loads(prompt.split("Input data JSON:\n")[1])
                self.manager_inputs.append(data)
                reply = lambda: self.allocations[number](data)
                key = (node, number)
            elif node == "integrated_review":
                self.review_prompts[number] = prompt
                if c6:
                    staged = config.run_dir(wf, root) / f"integrated-review-{number}/contracts/core-git-mailbox.json"
                    assert staged.is_file() and not staged.stat().st_mode & 0o222
                    assert "core-git-mailbox" in prompt
                reply = lambda: dict(self.reviews[number](), digest=kwargs["expected_digest"], summary=SUMMARY)
                key = (node, number)
            elif node.removesuffix("-retry") == "final_review":
                self.review_prompts["final"] = prompt
                from stub_spec_review import final_pass, review_data

                reply = lambda: {**final_pass(kwargs["expected_digest"], data=review_data(prompt), cwd=cwd),
                                 **self.final_reviews.get(number, {})}
                key = (node, number)
            elif node == "shared_repair":
                data = json.loads(prompt.split("Task data:\n")[1])
                reply = lambda: self.shared(cwd, data)
                key = (node, number)
            else:
                fid = json.loads((cwd / "ctx/feature.json").read_text())["id"]
                task_path = cwd / "ctx/task.json"
                task = json.loads(task_path.read_text()) if task_path.exists() else {}
                self.feature_tasks.append((wf, fid, node, task))
                reply = lambda: self.feature(wf, fid, node, cwd, task) or self.feature_reply(node)
                key = (node, fid, wf)

            def sent(_hc, _pane, _message):
                self.calls.append(key)
                if node.removesuffix("-retry") == "final_review" and self.final_reviews.get(number, {}) is None:
                    _hc.panes[_pane]["state"] = "finished"
                    return
                result_path.write_text(json.dumps(reply(), ensure_ascii=False), encoding="utf-8")

            hc = fake_hc_cls(boot_status={"app": "fake", "state": "idle"}, on_send=sent)
            self.panes.append((key, hc))
            kwargs.pop("hc", None)
            return await run_interactive_node(role, node, prompt, result_path, hc=hc, trust_settle_delay=0, **kwargs)

        monkeypatch.setattr(spec_shared, "run_interactive_node", run_provider)
        monkeypatch.setattr(spec_manager, "run_interactive_node", run_provider)
        monkeypatch.setattr(integrated_review, "run_interactive_node", run_provider)
        monkeypatch.setattr(spec_feature_nodes, "run_interactive_node", run_provider)

        @activity.defn(name="notify")
        async def notify(params: NotifyInput) -> dict:
            self.notices.append((params, render(params)))
            return {"outcome": "delivered"}

        @activity.defn(name="observe_usage")
        async def usage(refs: dict) -> dict:
            return {"decisions": dict.fromkeys(refs, {"kind": "allow"})}

        monkeypatch.setattr(worker, "notify_activity", notify)
        monkeypatch.setattr(worker, "observe_usage", usage)

    @staticmethod
    def feature_reply(node):
        common = {"summary": SUMMARY, "needs_human": False, "questions": []}
        return {**common, **{"detail": {"outline_proposals": [], "adjustments": []},
                             "feature_review": {"verdict": "pass", "findings": []},
                             "find_fix": {"issues": []}, "fix": {"addressed": []}}[node]}

    def cycles(self):
        return specs.parse_cycles(self.directory)

    async def execute(self, cycle, *, limit=None, **constraints):
        draft = {"objective": "Complete the approved specification.", "target_kind": "team", "target_name": "spec",
                 "method_contract_ref": {"owner_operation_id": "productforge", "method_id": "spec_cycle", "method_version": 1},
                 "input_references": [{"kind": "specs", "ref": "Specs@" + git(self.checkout, "rev-parse", "HEAD")}],
                 "constraints": json.dumps({"mode": "full", "cycle": cycle, **constraints})}
        fields = admission.spec_criteria(draft, self.project, root=self.root)
        if limit is not None:
            fields["continuation_policy"]["max_segments"] = limit
        serial = zlib.crc32(self.queue.encode()) + cycle
        receipt = admission.admit({**draft, **fields}, self.project, root=self.root, work_id=f"pf.{self.project}.b{serial}")
        params = WorkRunInput(receipt["work_id"], receipt["revision"])
        async with worker.create_worker(self.env.client, task_queue=self.queue):
            result = await self.env.client.execute_workflow(WorkRunWorkflow.run, params, id=receipt["work_id"], task_queue=self.queue)
        assert result["outcome"] != "failed", result
        assert not git(self.checkout, "status", "--porcelain")
        return result


def review(findings=(), directions=(), previous=()):
    return {"verdict": "fail" if findings else "pass", "findings": list(findings),
            "directions": list(directions), "previous": list(previous)}


async def test_c6_bootstrap_and_verified_handoff(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "c6-handoff", c6=True)
    c6 = run.cycles()[-1]
    issue = c6["integrated"]["findings"][0]
    assert issue["requirement"] == "REQ-61" and "affected_operations" in issue["text"]
    before_budget = spec_scope.cycle_budget_history(run.cycles(), outline_approval="승인-9", adjustments=[])
    packet = row(1, "release-review", RELEASE, authority=EXPERIENCE, also=("experience-synthesis", EXPERIENCE, "none"),
                 references=[{"path": "core-git-mailbox", "heading": ""}, {"path": "결정/결정-001-인계-규칙.md", "heading": ""}])
    run.reviews[7] = lambda: review([issue], [packet])

    def allocate(data):
        assert data["remaining_segments"] == 2 and list(data["rework"]["directions"]) == ["I-7-1"]
        take = ["experience-synthesis", "release-review"]
        return allocation(*[(fid, ["I-7-1"]) for fid in take],
                          *[(fid, []) for fid in data["rework"]["own_items"] if fid not in take])

    run.allocations[8] = allocate

    def feature(_wf, fid, node, cwd, task):
        if not task.get("goal") or fid not in ("experience-synthesis", "release-review"):
            return
        if fid == "experience-synthesis" and node == "detail":
            target = cwd / "work/기준" / Path(EXPERIENCE).name
            target.write_text(target.read_text() + f"\n{RULE}\n")
        if fid == "release-review":
            pinned = cwd / "ctx/references" / EXPERIENCE
            assert pinned.read_text().endswith(RULE + "\n") and not pinned.stat().st_mode & 0o222
            assert (cwd / "ctx/references/contracts/core-git-mailbox.json").is_file()
            assert (cwd / "ctx/references/결정/결정-001-인계-규칙.md").is_file()
            if node == "detail":
                target = cwd / "work/기준" / Path(RELEASE).name
                text = target.read_text()
                text = text.replace("affected_operations는 null이어야 합니다.", "")
                text = text.replace("`all_operations`는 `target_operation`과 `affected_operations`를 생략하거나 `null`로 두어야 한다",
                                    "`all_operations`는 `target_operation`을 생략하거나 `null`로 두며, `affected_operations`는 생략하거나 `[]`로 둔다")
                text = text.replace("`target_operation`과 `affected_operations`는 생략 또는 `null`만 허용하고",
                                    "`target_operation`은 생략 또는 `null`, `affected_operations`는 생략 또는 `[]`를 허용하고")
                text = text.replace("Operation 식별자나 배열이 함께 들어 있으면", "Operation 식별자나 비어 있지 않은 배열이 함께 들어 있으면")
                target.write_text(text + f"\n{pinned.read_text().splitlines()[-1]}\n")
                reqs = next((cwd / "work").glob("REQ-*.md"))
                reqs.write_text(reqs.read_text().replace("전체 대상 Tier 2(`tier-2`, `all_operations`) 마크다운",
                                                        "전체 대상 Tier 2(`tier-2`, `all_operations`, `affected_operations` 생략과 `[]` 각각) 마크다운"))

    def integrated_pass():
        assert (run.directory / EXPERIENCE).read_text().endswith(RULE + "\n")
        consumer = (run.directory / RELEASE).read_text()
        assert consumer.endswith(RULE + "\n") and "affected_operations는 null이어야 합니다." not in consumer
        assert "`target_operation`과 `affected_operations`는 생략 또는 `null`만 허용" not in consumer
        return review(previous=[judged("I-7-1", "resolved")])

    run.feature, run.reviews[8] = feature, integrated_pass
    result = await run.execute(7)
    assert result["outcome"] == "complete" and result["segments"] == 2
    records = run.cycles()
    bootstrap, final = records[-2:]
    assert bootstrap["cycle"] == 7 and bootstrap["inputs"]["bootstrap"] and bootstrap["inputs"]["adjustments"] == []
    assert bootstrap["base_commit"] == bootstrap["final_commit"] == run.base and bootstrap["detail"]["skipped"]
    assert bootstrap["integrated"]["directions"][0]["id"] == "I-7-1"
    assert len(c6["integrated"]["findings"]) == 6
    assert all(json.dumps(f["text"], ensure_ascii=False) in run.review_prompts[7] for f in c6["integrated"]["findings"])
    assert spec_scope.cycle_budget_history(records[:-1], outline_approval="승인-9", adjustments=[]) == before_budget == (1, [])
    assert all(row["reviews"] == 1 for row in bootstrap["features"].values())
    assert all(node == "feature_review" for _, _, node, task in run.feature_tasks if task.get("review_only"))
    order = final["inputs"]["plan"]["order"]
    assert order.index("experience-synthesis") < order.index("release-review")
    producer = final["features"]["experience-synthesis"]["verified_commit"]
    refs = final["features"]["release-review"]["references"]
    assert {"commit": producer, "path": EXPERIENCE, "blob": git(run.checkout, "rev-parse", f"{producer}:{run.project}/{EXPERIENCE}")} in refs
    assert final["decision"] == "converged" and final["integrated"]["verdict"] == "pass" and final["gate"]["ready"]
    assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "READY"


async def test_cycle_reopens_unchanged_feature_when_new_alias_breaks_its_graph(example, monkeypatch,
                                                                          fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "graph-alias")
    relative = "spec/기능/2-bravo/REQ-200-기본-요구.md"
    bravo_path = run.directory / relative
    bravo_path.write_text(bravo_path.read_text() + "\n`batch_id`를 기록합니다.\n")
    base = commit(run.checkout, f"demo/{relative}")
    run.reviews.update({1: review, 2: review})

    def assign(data):
        (issue,) = data["rework"]["own_items"]["bravo"]
        assert issue["severity"] == "high" and issue["text"].startswith(f"{relative}:")
        assert "Link to 기준-1-01 beside the use of 'batch_id'" in issue["text"]
        return allocation(("bravo", []))

    def feature(wf, fid, node, cwd, task):
        if node != "detail":
            return
        path = next((cwd / "work").glob("REQ-*.md"))
        if ".s1." in wf and fid == "alpha":
            put(cwd, "work/기준/기준-1-01-배치-번호.md",
                rule_doc("기준-1-01", "배치 번호", "묶음마다 번호를 붙입니다.", code_names=("batch_id",)))
            doc = cwd / "work/1-alpha.md"
            doc.write_text(doc.read_text() + "- [기준-1-01: 배치 번호](기준/기준-1-01-배치-번호.md)\n")
            path.write_text(path.read_text() + "\n[배치 번호](기준/기준-1-01-배치-번호.md)를 붙입니다.\n")
        elif ".s2." in wf:
            assert fid == "bravo" and task["own_items"] == run.manager_inputs[0]["rework"]["own_items"]["bravo"]
            path.write_text(path.read_text().replace("`batch_id`", "[`batch_id`](../1-alpha/기준/기준-1-01-배치-번호.md)"))

    run.allocations[2] = assign
    run.feature = feature
    outcome = await run.execute(1)
    assert outcome["outcome"] == "complete" and outcome["segments"] == 2
    first, second = run.cycles()
    assert first["features"]["bravo"]["result"] == "pass" and not first["gate"]["ready"]
    assert any("Link to 기준-1-01" in message for message in first["gate"]["failures"])
    assert git(run.checkout, "diff", base, first["final_commit"], "--", "demo/spec/기능/2-bravo") == ""
    assert second["detail"]["scope"] == second["merged"] == ["bravo"]
    assert second["features"]["bravo"]["result"] == "pass" and second["gate"]["ready"]
    assert spec_graph.check(dict(specs._snapshot(run.directory)))[0] == []


async def test_cycle_repairs_ownerless_graph_problem_before_first_detail(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "shared-graph")
    path = "spec/외부-규칙.md"
    outline = "spec/개요.md"
    put(run.directory, outline, (run.directory / outline).read_text() + "\n- [외부 규칙](외부-규칙.md)\n")
    put(run.directory, path, "---\ntags: [구조/계약]\n---\n# 외부 규칙\n\n[용어](없는-파일.md)\n")
    commit(run.checkout, f"demo/{outline}", f"demo/{path}")
    direction(run.checkout, "결정-003", "outline_approve", "confirmed")
    run.approval = "승인-3"
    def repair(cwd, data):
        assert data["directions"] == {}
        [error] = data["graph_repairs"][path]
        assert f"{path}:6:" in error and "broken link" in error
        file = cwd / "demo" / path
        file.write_text(file.read_text().replace("없는-파일.md", "용어.md"))
        return {"summary": SUMMARY}

    run.shared, run.reviews[1] = repair, review
    result = await run.execute(1)
    assert result["outcome"] == "complete" and result["segments"] == 1
    assert run.calls[0] == ("shared_repair", 1) and run.cycles()[0]["shared_commit"]


@pytest.mark.parametrize("scenario", ["defer", "deferred-resolved", "prerequisite", "no-progress", "budget",
                                      "question", "question-mapped", "bad-manager", "bad-directions"])
async def test_convergence_rework_and_stops(example, monkeypatch, fake_hc_cls, temporal_env, scenario):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, scenario)
    alpha, bravo, charlie = [
        f"spec/기능/{i}-{fid}/REQ-{i * 100}-기본-요구.md"
        for i, fid in enumerate(("alpha", "bravo", "charlie"), 1)
    ]
    first = row(1, "bravo", bravo, authority=alpha, also=("alpha", alpha, "none"))
    second = row(2, "charlie", charlie)
    own = finding("charlie", "독립 검증 항목을 보존합니다.", "low")
    blocked_own = finding("bravo", "선행 작업과 별도로 검증을 보완합니다.", "low")
    featureless = finding("", "공통 설명의 일관성을 재확인합니다.", "low")
    optional_path = "spec/기능/1-alpha/기준/기준-1-09-참고.md"
    optional_link = "\n- [기준-1-09: 참고](기준/기준-1-09-참고.md)\n"
    first_findings = [finding("bravo")]
    directions = [first]
    if scenario in {"defer", "deferred-resolved"}:
        first_findings.append(finding("bravo", "BRAVO-CHARLIE 충돌: charlie 값과 맞추세요."))
        if scenario == "defer":
            second = row(2, "bravo", bravo, authority=charlie, also=("charlie", charlie, "none"))
            first_findings.extend([own, featureless])
            put(run.directory, optional_path, rule_doc("기준-1-09", "참고", "참고 기준입니다."))
            index = run.directory / "spec/기능/1-alpha/1-alpha.md"
            index.write_text(index.read_text() + optional_link)
            commit(run.checkout, "demo/spec")
            first["references"] = [{"path": optional_path, "heading": ""}]
        directions.append(second)
    if scenario == "prerequisite":
        first_findings.append(blocked_own)
    if scenario.startswith("question"):
        if scenario == "question-mapped":
            first["changes"][-1]["requirement"] = "REQ-200"
        first["changes"].append({"feature": "", "path": "spec/개요.md", "requirement": "none",
                                 "action": "Outline에 소유자가 고른 값을 적습니다."})
        directions = [{**first, "rule": "값의 형식은 소유자 결정이 필요합니다.",
                       "needs_owner": True, "question": "어느 값을 사용할까요? 1. Outline을 그대로 둡니다: 기능의 값을 고칩니다. 2. 값을 바꿉니다."}]
    if scenario == "bad-directions":
        directions = []  # leaves one uncovered medium finding in both provider turns
    run.reviews[1] = lambda: review(first_findings, directions)

    def plan2(data):
        assert data["rework"]["directions"]["I-1-1"]["status"] == "unresolved"
        if scenario == "bad-manager":
            return allocation()  # fails coverage in both turns
        if scenario == "budget":
            return allocation(deferred=["I-1-1"])
        if scenario == "defer":
            assert "bravo" not in data["rework"]["own_items"] and own in data["rework"]["own_items"]["charlie"]
        deferrals = {"defer": ["I-1-2", "charlie"], "deferred-resolved": ["I-1-2"]}.get(scenario, [])
        return allocation(("bravo", ["I-1-1"]), ("alpha", ["I-1-1"]), deferred=deferrals)

    def plan3(data):
        if scenario == "budget":
            assert not data["rework"]["own_items"]
            return allocation(deferred=["I-1-1"])
        if scenario == "defer":
            assert set(data["rework"]["directions"]) == {"I-1-2"}
            assert own in data["rework"]["own_items"]["charlie"]
            return allocation(("bravo", ["I-1-2"]), ("charlie", ["I-1-2"]))
        assert scenario == "prerequisite"
        assert data["rework"]["directions"]["I-1-1"]["status"] == "partial"
        assert data["rework"]["own_items"]["bravo"] == [blocked_own]
        return allocation(("alpha", ["I-1-1"]), ("bravo", ["I-1-1"]))

    run.allocations.update({2: plan2, 3: plan3})
    status2 = {"prerequisite": "partial", "no-progress": "unresolved", "budget": "unresolved"}.get(scenario, "resolved")
    previous2 = [judged("I-1-1", status2)]
    if scenario in {"defer", "deferred-resolved"}:
        previous2.append(judged("I-1-2", "unresolved" if scenario == "defer" else "resolved"))
    run.reviews[2] = lambda: review(previous=previous2)
    run.reviews[3] = lambda: review(previous=[judged("I-1-2" if scenario == "defer" else "I-1-1",
                                                    "unresolved" if scenario == "budget" else "resolved")])

    if scenario == "defer":
        def remove_optional(wf, fid, node, cwd, task):
            if ".s2." not in wf or not task.get("goal"):
                return
            if fid == "alpha" and node == "detail":
                (cwd / "work/기준/기준-1-09-참고.md").unlink()
                index = cwd / "work/1-alpha.md"
                index.write_text(index.read_text().replace(optional_link, ""))
            if fid == "bravo":
                assert [d["id"] for d in task["directions"]] == ["I-1-1"]
                assert not task["own_items"] and not task["directions"][0]["references"]
                assert not (cwd / "ctx/references" / optional_path).exists()
        run.feature = remove_optional

    if scenario == "prerequisite":
        def feature(wf, fid, node, _cwd, _task):
            if ".s2." in wf and fid == "alpha" and node == "feature_review":
                return dict(run.feature_reply(node), verdict="fail", findings=[{"severity": "medium", "requirement": "none",
                                                                                "text": "선행 검증이 실패했습니다."}])
        run.feature = feature

    result = await run.execute(1, review_budget=1)
    rows = run.cycles()
    terminal_mode = modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"]
    if scenario in {"defer", "deferred-resolved", "prerequisite"}:
        assert result["outcome"] == "complete" and terminal_mode == "READY"
        assert len(rows) == (2 if scenario == "deferred-resolved" else 3)
        if scenario == "defer":
            plan = rows[1]["inputs"]["plan"]
            assert plan["deferred"][0]["item"] == "I-1-2" and own in plan["deferred"][1]["findings"]
            assert json.dumps(featureless["text"], ensure_ascii=False) in run.review_prompts[2]
            assert json.dumps(first_findings[1]["text"], ensure_ascii=False) not in run.review_prompts[2]
        if scenario == "prerequisite":
            child = rows[1]["features"]["bravo"]
            assert child["result"] == "prerequisite_failed" and child["findings"] == [blocked_own]
            assert not any(fid == "bravo" and ".s2." in wf for wf, fid, _, _ in run.feature_tasks)
    else:
        assert result["outcome"] == "return_to_director" and result["segments"] == len(rows)
        if scenario == "bad-manager":
            assert len(rows) == 1 and rows[-1]["decision"] == "continue" and terminal_mode == "CYCLE"
            assert run.calls.count(("spec_cycle_plan", 2)) == 2
            assert sum(e.node == "compose" and e.status == "error" and "I-1-1" in text for e, text in run.notices) == 1
            assert not any(".s2." in wf for wf, *_ in run.feature_tasks)
        elif scenario.startswith("question"):
            assert terminal_mode == "INTERVIEW" and rows[-1]["stop_reason"] == "outline"
            qid = rows[-1]["integrated"]["directions"][0]["question_id"]
            [q] = fixtures.records.Records.from_dir(run.directory).blocking()
            assert q.id == qid and q.sections["질문"].strip() == directions[0]["question"]
            assert q.features == ((2,) if scenario == "question-mapped" else ())
            answer = "OWNER-ANSWER-XYZ"
            qpath = fixtures.answer_question(run.directory, qid, words=[answer], decision="이대로 반영합니다.")
            commit(run.checkout, str(qpath.relative_to(run.checkout)))
            # Answered without an Outline revision: the page stays, and the next review closes the direction.
            assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "CYCLE"
            resumed = await run.execute(2)
            assert resumed["outcome"] == "complete", run.cycles()[-1]["gate"]
            assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "READY"
        else:
            assert terminal_mode == "HALTED" and rows[-1]["stop_reason"] == {
                "no-progress": "no_progress", "budget": "cycle_budget", "bad-directions": "invalid_directions"}[scenario]
            if scenario == "budget":
                assert len(rows) == 3 and run.manager_inputs[-1]["remaining_segments"] == 1
            if scenario == "bad-directions":
                assert run.calls.count(("integrated_review", 1)) == 2
                assert rows[-1]["integrated"]["directions"] == [] and rows[-1]["integrated"]["findings"] == first_findings
                [why] = [text for text in rows[-1]["gate"]["failures"] if "still invalid after one correction: " in text]
                assert why.partition("correction: ")[2]


async def test_an_answered_outline_direction_with_work_left_does_not_stop_for_the_outline(
    example, monkeypatch, fake_hc_cls, temporal_env,
):
    """2026-12-31, C-24: the Outline was approved after the answer, and only feature text was still open."""
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "answered-outline")
    bravo, alpha = "spec/기능/2-bravo/REQ-200-기본-요구.md", "spec/기능/1-alpha/REQ-100-기본-요구.md"
    asked = {**row(1, "bravo", bravo, authority=alpha), "rule": "소유자가 값을 정합니다.", "needs_owner": True,
             "question": "어느 값을 사용할까요? 1. Outline을 그대로 둡니다: 기능의 값을 고칩니다. 2. 값을 바꿉니다."}
    asked["changes"].append({"feature": "", "path": "spec/개요.md", "requirement": "none", "action": "고른 값을 적습니다."})
    run.reviews[1] = lambda: review([finding("bravo")], [asked])
    assert (await run.execute(1))["outcome"] == "return_to_director"
    assert run.cycles()[-1]["stop_reason"] == "outline"
    qid = run.cycles()[-1]["integrated"]["directions"][0]["question_id"]
    path = fixtures.answer_question(run.directory, qid, words=["1번으로 할게."], decision="개요를 그대로 둔다.")
    commit(run.checkout, str(path.relative_to(run.checkout)))

    run.allocations[2] = lambda data: allocation(*((fid, []) for fid in data["rework"]["own_items"]))
    run.reviews[2] = lambda: review([finding("bravo")], [row(1, "bravo", bravo, authority=alpha)], [judged("I-1-1", "partial")])
    run.allocations[3] = lambda data: allocation(("bravo", ["I-2-1"]))
    run.reviews[3] = lambda: review(previous=[judged("I-1-1", "resolved"), judged("I-2-1", "resolved")])
    result = await run.execute(2)
    assert run.cycles()[1]["stop_reason"] == "" and run.cycles()[1]["decision"] == "continue"
    assert result["outcome"] == "complete" and len(run.cycles()) == 3


@pytest.mark.parametrize("fits", [True, False])
async def test_the_integrated_review_settles_a_pass_whose_linked_text_changed(example, monkeypatch, fake_hc_cls, temporal_env, fits):
    """2027-01-01, C-26 and C-27: only low notes were left, yet every small edit made its neighbours unverified again."""
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, f"recheck-{fits}")
    rule = "spec/기능/1-alpha/기준/기준-1-09-한도.md"
    put(run.directory, rule, rule_doc("기준-1-09", "한도", "한도는 열 개입니다."))
    for name, link in (("1-alpha/1-alpha.md", "기준/기준-1-09-한도.md"),
                       ("2-bravo/REQ-200-기본-요구.md", "../1-alpha/기준/기준-1-09-한도.md")):
        path = run.directory / "spec/기능" / name
        path.write_text(path.read_text() + f"\n- [기준-1-09: 한도]({link})\n")
    commit(run.checkout, "demo/spec")

    def feature(_wf, fid, node, cwd, _task):
        if fid == "alpha" and node == "detail":
            path = cwd / "work/기준/기준-1-09-한도.md"
            path.write_text(path.read_text().replace("열 개", "스무 개"))

    run.feature = feature
    note = finding("charlie", "참고 사항입니다.", "low")
    bravo = "spec/기능/2-bravo/REQ-200-기본-요구.md"
    run.reviews[1] = lambda: ({**review(), "findings": [note]} if fits else review(
        [finding("bravo", "한도가 아직 열 개라고 읽힙니다.")], [row(1, "bravo", bravo, authority=rule)]))
    run.allocations[2] = lambda _: allocation(("bravo", ["I-1-1"]))
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", "resolved")])
    result = await run.execute(1)
    first = run.cycles()[0]
    assert json.loads(run.review_prompts[1].split("```json\n")[1].split("\n```")[0])["rechecks"] == {"bravo": ["기준-1-09", "용어.md"]}
    assert result["outcome"] == "complete", first["gate"]
    if fits:
        assert len(run.cycles()) == 1 and first["integrated"]["findings"] == [note]
        assert first["features"]["bravo"]["result"] == "pass" and first["integrated"]["confirmed"].keys() == {"bravo"}
        passes = spec_scope.summarize_prior_cycles(["alpha", "bravo", "charlie"], run.cycles(), current_cycle=2)["prior_pass_records"]
        assert passes.keys() == {"alpha", "bravo", "charlie"}  # a low note does not undo a pass
        assert passes["bravo"]["basis"] == first["integrated"]["confirmed"]["bravo"] != first["features"]["bravo"]["basis"]
    else:
        assert "confirmed" not in first["integrated"] and first["features"]["bravo"]["result"] == "budget_exhausted"
        assert "다시 확인" in first["features"]["bravo"]["findings"][-1]["text"]
        assert len(run.cycles()) == 2


async def test_a_feature_that_failed_again_is_not_taken_for_an_unconfirmed_pass(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "recheck-failed")
    rule, bravo = "spec/기능/1-alpha/기준/기준-1-09-한도.md", "spec/기능/2-bravo/REQ-200-기본-요구.md"
    put(run.directory, rule, rule_doc("기준-1-09", "한도", "한도는 열 개입니다."))
    for name, link in (("1-alpha/1-alpha.md", "기준/기준-1-09-한도.md"),
                       ("2-bravo/REQ-200-기본-요구.md", "../1-alpha/기준/기준-1-09-한도.md")):
        path = run.directory / "spec/기능" / name
        path.write_text(path.read_text() + f"\n- [기준-1-09: 한도]({link})\n")
    commit(run.checkout, "demo/spec")

    def feature(wf, fid, node, cwd, _task):
        if ".s2." in wf and fid == "alpha" and node == "detail":
            path = cwd / "work/기준/기준-1-09-한도.md"
            path.write_text(path.read_text().replace("열 개", "스무 개"))
        if ".s2." in wf and fid == "bravo" and node == "feature_review":
            return dict(run.feature_reply(node), verdict="fail", findings=[
                {"severity": "medium", "requirement": "none", "text": "한도를 읽는 방법이 없습니다."}])

    run.feature = feature
    run.reviews[1] = lambda: review([finding("alpha")], [row(1, "alpha", rule, authority=rule, also=("bravo", bravo, "none"))])
    run.allocations[2] = lambda _: allocation(("alpha", ["I-1-1"]), ("bravo", ["I-1-1"]))
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", "partial")])
    await run.execute(1, limit=2, review_budget=1)
    second = run.cycles()[1]
    assert second["features"]["bravo"]["result"] != "pass" and "rechecks" not in run.review_prompts[2]
    assert all("다시 확인" not in item["text"] for item in second["features"]["bravo"]["findings"])


async def test_deleted_direction_path_keeps_finding_for_allocation_and_review(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "obsolete-path")
    path = "spec/기능/2-bravo/기준/기준-2-09-추가.md"
    index = run.directory / "spec/기능/2-bravo/2-bravo.md"
    before = index.read_text()
    put(run.directory, path, rule_doc("기준-2-09", "추가", "값을 다시 정합니다."))
    index.write_text(before + "\n- [기준-2-09: 추가](기준/기준-2-09-추가.md)\n")
    commit(run.checkout, "demo/spec")
    authority = "spec/기능/1-alpha/REQ-100-기본-요구.md"
    issue = finding("bravo", "bravo와 alpha의 인계 규칙이 여전히 어긋납니다.")
    run.reviews[1] = lambda: review([issue], [row(1, "bravo", path, authority=authority)])
    assert (await run.execute(1, limit=1))["outcome"] == "return_to_director"
    (run.directory / path).unlink()
    index.write_text(before)
    commit(run.checkout, "demo/spec")

    run.allocations[2] = lambda _: allocation(("bravo", []))
    run.reviews[2] = lambda: review()
    assert (await run.execute(2))["outcome"] == "complete"
    [manager] = run.manager_inputs
    assert manager["rework"]["directions"] == {}
    assert manager["rework"]["own_items"] == {"bravo": [issue]}
    assert all(any(fid == "bravo" and node == stage and issue in task.get("own_items", [])
                   for _, fid, node, task in run.feature_tasks) for stage in ("detail", "feature_review"))
    from stub_spec_review import review_data

    earlier = json.dumps(review_data(run.review_prompts[2])["earlier_findings"], ensure_ascii=False)
    assert json.loads(earlier) == [issue]
    final = run.cycles()[-1]
    assert final["integrated"]["previous"] == [{"id": "I-1-1", "status": "obsolete", "note": f"경로 삭제: {path}"}]


async def test_mixed_direction_repairs_shared_first_and_pins_feature_references(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "mixed-direction")
    path, shared_path = "spec/기능/2-bravo/REQ-200-기본-요구.md", "spec/용어.md"
    mixed = row(1, "bravo", path, also=("", shared_path, "none"), references=[{"path": shared_path, "heading": ""}])
    run.reviews[1] = lambda: review([{**finding("bravo"), "level": "outline"}], [mixed])

    def allocate(data):
        [feature_edit] = data["rework"]["directions"]["I-1-1"]["changes"]
        assert feature_edit["path"] == path
        return allocation(("bravo", ["I-1-1"]))

    parent = None

    def shared(cwd, data):
        nonlocal parent
        [shared_edit] = data["directions"]["I-1-1"]["changes"]
        assert shared_edit["path"] == shared_path and data["editable_files"] == [f"demo/{shared_path}"]
        parent = git(run.checkout, "rev-parse", "HEAD")
        assert parent == data["base_commit"]
        target = cwd / "demo" / shared_path
        if run.calls.count(("shared_repair", 2)) == 1:
            target.write_text(target.read_text().replace("## 헷갈리기", "## 기타"))
        else:
            target.write_text(target.read_text().replace("## 기타", "## 헷갈리기") + "\n공유 설명을 바로잡았습니다.\n")
        return {"summary": SUMMARY}

    def feature(_wf, fid, node, cwd, task):
        if task.get("goal") and fid == "bravo" and node == "detail":
            assert git(run.checkout, "rev-parse", "HEAD") == parent
            ref = cwd / "ctx/references" / shared_path
            assert ref.read_text().endswith("공유 설명을 바로잡았습니다.\n")
            reqs = cwd / "work/REQ-200-기본-요구.md"
            reqs.write_text(reqs.read_text() + "\n기능 설명을 바로잡았습니다.\n")

    run.allocations[2], run.shared, run.feature = allocate, shared, feature
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", "resolved")])
    result = await run.execute(1)
    assert result["outcome"] == "complete" and result["segments"] == 2
    first, final = run.cycles()
    assert first["integrated"]["findings"][0]["level"] == "detail"
    assert set(final["features"]) == {"bravo"} and final["base_commit"] == parent
    [_, pane] = next(item for item in run.panes if item[0] == ("shared_repair", 2))
    assert len(pane.sent) == 2 and "Correct the reported draft errors" in pane.sent[1]
    merges = git(run.checkout, "rev-list", "--first-parent", "--reverse", "--parents", f"{parent}..{final['final_commit']}")
    assert [line.split()[2] for line in merges.splitlines()] == [final["shared_commit"], final["features"]["bravo"]["verified_commit"]]
    assert not integration_plan.open_directions(run.cycles())


@pytest.mark.parametrize("invalid", [False, True])
async def test_shared_only_attempt_skips_manager_and_stops_without_closing_direction(
    example, monkeypatch, fake_hc_cls, temporal_env, invalid,
):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, f"shared-only-{invalid}")
    path = "spec/용어.md"
    packet = {**row(1, "", path), "authority": {"kind": "shared", "path": path, "heading": ""}}
    if invalid:
        packet["changes"].append({"feature": "bravo", "path": "spec/기능/2-bravo/REQ-200-기본-요구.md", "requirement": "none",
                                  "action": "기능 설명을 보완합니다."})
        run.allocations[2] = lambda _: allocation(("bravo", ["I-1-1"]))
    run.reviews[1] = lambda: review([finding("")], [packet])
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", "unresolved")])

    def shared(cwd, data):
        target = "spec/개요.md" if invalid else path
        put(cwd, f"demo/{target}", (cwd / "demo" / target).read_text() + "\n새 설명\n")
        return {"summary": SUMMARY}

    run.shared = shared
    result = await run.execute(1)
    assert result["outcome"] == "return_to_director" and result["segments"] == 2
    assert len(run.manager_inputs) == int(invalid)
    assert list(integration_plan.open_directions(run.cycles())) == ["I-1-1"]
    assert all(".s2." not in wf for wf, *_ in run.feature_tasks)
    assert run.calls.count(("shared_repair", 2)) == (2 if invalid else 1)
    if invalid:
        assert "spec/개요.md" in result["summary"] and "지정되지 않은 파일" in result["summary"]
        assert len(run.cycles()) == 1 and ("integrated_review", 2) not in run.calls
        assert git(run.checkout, "rev-parse", "HEAD") == result["integration_head"]
    else:
        assert result["stop_reason"] == "no_progress" and run.cycles()[-1]["features"] == {}


async def test_answered_release_question_without_change_paths_converges_in_c8(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "release-question-without-paths", c6=True)
    fid = "release-review"
    path = RELEASE
    notes = [finding(fid, "전체 대상의 빈 배열을 정규화합니다."), finding(fid, "근거 원문은 게시하지 않습니다."),
             {**finding(fid, "전체 대상 릴리스의 수신자 목록을 정해야 합니다."), "requirement": "REQ-63"}]
    question = {**row(3, fid, path, question="전체 대상 릴리스의 수신자 목록을 언제 확정할까요?"),
                "changes": [], "authority": {"kind": "shared", "path": "", "heading": ""},
                "rule": "와일드카드 없이 소유자가 정한 수신자를 명시합니다.", "check": "수신자 목록을 확인합니다."}
    # Replay an already recorded pre-page-only question, not a new one.
    qid = fixtures.records.record_question(run.directory, question["question"], "none", "spec_macro_review", blocking=True)
    old = run.cycles()[-1]
    old.update(cycle=7, base_commit=run.base, final_commit=run.base, decision="stop", stop_reason="question", questions=[qid])
    old["integrated"].update(findings=notes, verdict="fail", directions=[
        dict(row(1, fid, path), id="I-7-1"), dict(row(2, fid, path), id="I-7-2"),
        dict(question, id="I-7-3", question_id=qid)], previous=[])
    put(run.directory, "cycles/C-7.md", specs.render_cycle_record(old, date=old["date"]))
    commit(run.checkout, f"{run.project}/cycles", f"{run.project}/결정")
    assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "INTERVIEW"

    # Normalize the live allocation case: take the two ready directions without taking the question.
    rework = integration_plan.open_rework_items(run.cycles(), [], FEATURES, notes)
    ready, waiting = ["I-7-1", "I-7-2"], "I-7-3"
    assert rework["directions"][waiting]["affected_features"] == [fid]
    assert not rework["own_items"] and not integration_plan.earlier_review_findings(run.cycles())
    assert integration_plan.validate_plan(allocation((fid, ready), deferred=[waiting]), rework, FEATURES) == []
    assert integration_plan.validate_plan(allocation((fid, [*ready, waiting])), rework, FEATURES) == [
        "I-7-3: owner question must be answered before assignment"]

    answer = "소유자 검토 시점에 목록을 확정합니다."
    qid = rework["directions"][waiting]["question_id"]
    fixtures.answer_question(run.directory, qid, words=[answer], decision="소유자의 목록을 사용합니다.")
    commit(run.checkout, f"{run.project}/결정")

    def allocate_answer(data):
        d = data["rework"]["directions"][waiting]
        assert d["affected_features"] == [fid] and d["changes"] == [] and d["answer"]["answer"] == answer
        assert not data["rework"]["own_items"]
        return allocation((fid, [*ready, waiting]))

    seen = set()

    def apply_answer(_wf, feature, node, cwd, task):
        if feature != fid or not task.get("goal"):
            return
        assigned = next(d for d in task["directions"] if d["id"] == waiting)
        assert assigned["answer"]["answer"] == answer and assigned["affected_features"] == [fid]
        assert all(assigned[key] == question[key] for key in ("question", "rule", "check", "changes"))
        detail = cwd / "work/기준" / Path(path).name
        if node == "detail":
            detail.write_text(detail.read_text() + f"\n{answer}\n")
        if node == "feature_review":
            assert detail.read_text().endswith(answer + "\n")
        seen.add(node)

    def recheck():
        assert (run.directory / path).read_text().endswith(answer + "\n")
        from stub_spec_review import review_data

        assert review_data(run.review_prompts[8])["open_directions"]["I-7-3"]["affected_features"] == ["release-review"]
        return review(previous=[judged(did, "resolved") for did in [*ready, waiting]])

    run.allocations[8], run.feature, run.reviews[8] = allocate_answer, apply_answer, recheck
    assert (await run.execute(8))["outcome"] == "complete"
    final = run.cycles()[-1]
    assert final["cycle"] == 8 and final["decision"] == "converged" and final["inputs"]["plan"]["order"] == [fid]
    assert {"detail", "feature_review"} <= seen


async def test_first_final_failure_reenters_loop_and_second_stops(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "second-final")
    path = "spec/기능/1-alpha/REQ-100-기본-요구.md"
    repair = row(1, "alpha", path)
    run.reviews.update({1: review, 2: lambda: review(previous=[judged("I-1-1", "resolved")])})
    run.allocations[2] = lambda data: allocation(("alpha", ["I-1-1"]))
    for cycle in (1, 2):
        run.final_reviews[cycle] = {"verdict": "fail", "findings": [finding("alpha")], "directions": [repair]}
    result = await run.execute(1)
    first, last = run.cycles()
    assert first["decision"] == "continue" and first["integrated"]["verdict"] == "pass"
    assert first["final"]["directions"][0]["id"] == "I-1-1" and not first["gate"]["ready"]
    assert last["stop_reason"] == result["stop_reason"] == "final_review" and not last["gate"]["ready"]
    # The second final review reads on from the failed one and takes over what that one judged met.
    assert first["final"]["base_commit"] == "" and last["final"]["base_commit"] == first["final_commit"]
    assert set(last["final"]["carried"].values()) == {1} and "page:charlie" in last["final"]["carried"]
    assert last["final"]["changed_nodes"] == ["REQ-100", "feature:alpha"]  # not the decision lists that the record step wrote
    assert "page:alpha" not in last["final"]["carried"]
    assert {row["id"] for row in last["final"]["items"]} == {row["id"] for row in first["final"]["items"]}
    assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "HALTED"
    assert spec_scope.cycle_budget_history([first, last], outline_approval=first["outline_approval"], adjustments=[]) == (1, [])


@pytest.mark.parametrize("missing", [False, True], ids=["invalid-packet", "finished-no-result"])
async def test_unusable_final_is_retried_once_then_stops_without_a_charge(example, monkeypatch, fake_hc_cls, temporal_env, missing):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, f"unusable-final-{missing}")
    run.reviews.update({1: review, 2: review})
    invalid = {"items": [{"id": "page:nope", "status": "met", "evidence": ["REQ-100"], "note": "없는 행"}]}
    run.final_reviews[1] = None if missing else invalid
    result = await run.execute(1)
    [stopped] = run.cycles()
    final_panes = [key for key, _pane in run.panes if key[0].startswith("final_review")]
    assert final_panes == [("final_review", 1), ("final_review-retry", 1)]
    assert result["outcome"] == "return_to_director" and stopped["stop_reason"] == "error" and "final" not in stopped
    assert "명세가 통과하지 못했다는 뜻은 아니며" in stopped["summary"]
    assert spec_scope.cycle_budget_history([stopped], outline_approval="승인-2", adjustments=[]) == (0, [])
    assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "HALTED"
    assert (await run.execute(2))["outcome"] == "complete"


async def test_one_adjust_moves_every_feature_to_shared_facts_without_blocking(example, monkeypatch, fake_hc_cls, temporal_env):
    """The graph migration of an old spec: one adjust, ordered writers, one definition of a shared name."""
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "graph-migration")
    legacy_cycle(run.checkout, 1, "승인-2")
    record = run.directory / "cycles/C-1.md"
    record.write_text(record.read_text().replace('"verdict": "fail"', '"verdict": "pass"'))
    for i, fid in enumerate(("alpha", "bravo", "charlie"), 1):
        path = run.directory / f"spec/기능/{i}-{fid}/REQ-{i * 100}-기본-요구.md"
        path.write_text(path.read_text() + "\n`batch_id`를 기록합니다.\n")
    commit(run.checkout, "demo")
    direction(run.checkout, "결정-003", "adjust", "queued")
    before = {feat.id: feat.req_files for feat in specs.parse_index(run.directory).features}
    fnum = {"alpha": 1, "bravo": 2, "charlie": 3}

    def feature(_wf, fid, node, cwd, task):
        if node != "detail":
            return None
        reply = {**run.feature_reply("detail"), "findings_status": [],
                 "adjustments": [{"directive": "결정-003/D1", "status": "applied", "reason": "그래프로 옮겼습니다."}]}
        path = next((cwd / "work").glob("REQ-*.md"))
        if "[`batch_id`]" in path.read_text():
            return reply
        peers = [p for p in (cwd / "ctx/references").glob("spec/기능/*/기준/기준-*.md")]
        owner_match = re.findall(r"Link to (기준-(\d+)-01)", json.dumps(task.get("own_items", []), ensure_ascii=False))
        if fid == "alpha" and len(run.cycles()) == 1:
            return {**reply, "outline_proposals": ["기록 방식을 확인해 주세요."]}  # This non-pass must not stop the others.
        if peers:
            rel_peer = peers[0].relative_to(cwd / "ctx/references/spec/기능").as_posix()
            target = f"../{rel_peer}"
        elif owner_match:
            num = int(owner_match[0][1])
            owner_fid = next(k for k, v in fnum.items() if v == num)
            target = f"../{num}-{owner_fid}/기준/기준-{num}-01-묶음-번호.md"
        else:
            num = fnum[fid]
            target = f"기준/기준-{num}-01-묶음-번호.md"
            put(cwd, f"work/{target}",
                rule_doc(f"기준-{num}-01", "묶음 번호", "묶음마다 번호를 붙입니다.", code_names=("batch_id",)))
            index = cwd / f"work/{num}-{fid}.md"
            index.write_text(index.read_text() + f"- [기준-{num}-01: 묶음 번호]({target})\n")
        path.write_text(path.read_text().replace("`batch_id`", f"[`batch_id`]({target})"))
        return reply

    def ruled():
        return {**review(), "verdict": "fail", "inbox_rulings": [
            {"id": "C2-inbox-1", "direction": 0, "reason": "승인된 Outline이 이미 정했습니다."}]}

    def assign(data):
        plan = allocation(*((fid, []) for fid in ("alpha", "bravo", "charlie")))
        for assignment in plan["assignments"]:
            assignment["adjustments"] = list(data["rework"]["directives"])
        return plan

    run.feature = feature
    run.reviews.update({2: ruled, 3: review, 4: review})
    run.allocations.update({2: assign, 3: assign, 4: assign})
    result = await run.execute(2, adjustments=["결정-003"])
    first = run.cycles()[1]
    assert first["features"]["alpha"]["result"] == "budget_exhausted" and first["merged"] == ["bravo", "charlie"]
    assert [row["text"] for row in first["inbox"]] == ["기록 방식을 확인해 주세요."]
    assert result["outcome"] == "complete", [(c["stop_reason"], c["gate"]["failures"]) for c in run.cycles()]
    assert [path.parent.parent.name for path in run.directory.glob("spec/기능/*/기준/기준-*.md")] == ["2-bravo"]
    assert {feat.id: feat.req_files for feat in specs.parse_index(run.directory).features} == before


@pytest.mark.parametrize("status, later", [("obsolete", ""), ("unresolved", "obsolete"), ("unresolved", "resolved")])
async def test_an_applied_owner_replacement_closes_the_direction_it_names(example, monkeypatch, fake_hc_cls, temporal_env, status, later):
    from stub_spec_review import review_data

    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, f"replaced-{status}-{later}")
    path = "spec/기능/2-bravo/REQ-200-기본-요구.md"
    run.reviews[1] = lambda: review([finding("bravo")], [{**row(1, "bravo", path), "decided": "옛 선택입니다."}])
    assert (await run.execute(1, limit=1))["outcome"] == "return_to_director"
    direction(run.checkout, "결정-003", "adjust", "queued")
    record = run.directory / "결정/결정-003-시험-이야기-3.md"
    record.write_text(record.read_text().replace("검색을 먼저 만든다.", "I-1-1 대신 지금 규칙을 유지합니다."))
    commit(run.checkout, "demo/결정")

    def assign(data):
        assert data["rework"]["directions"] == {}  # the queued adjust already replaces I-1-1
        plan = allocation(("alpha", []))
        plan["assignments"][0]["adjustments"] = ["결정-003/D1"]
        return plan

    def feature(_wf, _fid, node, _cwd, task):
        if node == "detail" and task["directives"]:
            return {**run.feature_reply(node), "findings_status": [], "adjustments": [
                {"directive": "결정-003/D1", "status": "applied", "reason": "지금 규칙을 확인했습니다."}]}

    run.allocations[2], run.feature = assign, feature
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", status)])
    result = await run.execute(2, limit=1, adjustments=["결정-003"])
    assert review_data(run.review_prompts[2])["owner_can_supersede"] == ["I-1-1"]
    assert run.cycles()[-1]["adjustments_status"]["결정-003"]["status"] == "applied"
    if status == "obsolete":
        assert result["outcome"] == "complete", run.cycles()[-1]["gate"]
        return
    assert result["outcome"] == "return_to_director"
    # The replaced instruction is never handed out again, and only a review closes it.
    run.allocations[3] = lambda data: allocation(*((fid, []) for fid in data["rework"]["own_items"]))
    run.reviews[3] = lambda: review(previous=[judged("I-1-1", later)])
    assert (await run.execute(3))["outcome"] == "complete", run.cycles()[-1]["gate"]
    assert all(not data["rework"]["directions"] for data in run.manager_inputs[1:])
    assert review_data(run.review_prompts[3])["owner_can_supersede"] == ["I-1-1"]
    assert review_data(run.review_prompts["final"])["decided"] == {}


async def test_same_cause_passes_other_rules_to_assigned_features(example, monkeypatch, fake_hc_cls, temporal_env):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, "same-cause")
    alpha, bravo, charlie = [
        f"spec/기능/{i}-{fid}/REQ-{i * 100}-기본-요구.md"
        for i, fid in enumerate(("alpha", "bravo", "charlie"), 1)
    ]
    d1 = {**row(1, "alpha", alpha), "rule": "규칙 1", "check": "확인 1"}
    d2 = {**row(2, "bravo", bravo), "rule": "규칙 2", "check": "확인 2"}
    d3 = {**row(3, "charlie", charlie), "rule": "규칙 3", "check": "확인 3"}
    run.reviews[1] = lambda: review([finding("alpha"), finding("bravo"), finding("charlie")], [d1, d2, d3])
    run.allocations[2] = lambda _: {
        **allocation(("alpha", ["I-1-1"]), ("bravo", ["I-1-2"]), ("charlie", ["I-1-3"])),
        "same_cause": [{"directions": ["I-1-1", "I-1-2"], "feature": "alpha"}],
    }
    run.reviews[2] = lambda: review(previous=[judged("I-1-1", "resolved"), judged("I-1-2", "resolved"), judged("I-1-3", "resolved")])
    result = await run.execute(1)
    assert result["outcome"] == "complete"
    tasks = {fid: task for wf, fid, node, task in run.feature_tasks if ".s2." in wf and node == "detail"}
    assert tasks["alpha"]["same_cause"] == [
        {"directions": ["I-1-1", "I-1-2"], "feature": "alpha", "other_rules": {"I-1-2": {"rule": "규칙 2", "check": "확인 2"}}}
    ]
    assert tasks["bravo"]["same_cause"] == [
        {"directions": ["I-1-1", "I-1-2"], "feature": "alpha", "other_rules": {"I-1-1": {"rule": "규칙 1", "check": "확인 1"}}}
    ]
    assert "same_cause" not in tasks["charlie"]
