"""Run #94 through production admission, Worker registration and Git with scripted provider panes."""
import json
import os
from pathlib import Path
import shutil
import zlib

import pytest
from temporalio import activity

from productforge import admission, config, integrated_review, modes, spec_manager, spec_scope, specs, worker
from productforge import spec_feature_nodes, spec_v2_activities
from productforge.hc_client import run_interactive_node
from productforge.models import NotifyInput, WorkRunInput
from productforge.notice_templates import render
from productforge.spec_references import CONFIG_PATH
from productforge.work_workflow import WorkRunWorkflow
from test_admission import example, git  # noqa: F401 (pytest fixture)
from test_integrated_review import EXPERIENCE, FEATURES, FIXTURES, RELEASE
from test_spec_v2_workflows import commit, project, put, temporal_env  # noqa: F401 (pytest fixture)
from test_work_records import copy_core

pytestmark = pytest.mark.asyncio(loop_scope="module")
C6_HEAD = "eab3f5952933fa2d577148889a398d7f8cbe2580"
RULE = "`all_operations`에서 `affected_operations`는 생략하거나 `[]`로 둡니다."
PR = {"state": "open", "draft": True, "approved": False}
SUMMARY = "현재 스냅샷을 확인했습니다."


def row(n, feature, path, *, authority=None, also=None, question="", references=()):
    changes = [{"feature": fid, "path": file, "requirement": req, "action": "기준과 일치시킵니다."}
               for fid, file, req in [*([] if also is None else [also]), (feature, path, "REQ-61" if feature == "release-review" else "none")]]
    return {"resolves": [n], "rule": RULE, "authority": {"kind": "feature", "path": authority or path, "heading": ""},
            "references": list(references), "changes": changes, "check": "두 기능의 인계 필드가 일치합니다.",
            "needs_owner": bool(question), "question": question}


def allocation(*assignments, deferred=()):
    return {"assignments": [{"feature": feature, "goal": "인계 값을 일치시킵니다.", "directions": ids, "adjustments": []}
                            for feature, ids in assignments],
            "deferred": [{"item": item, "reason": "다음 검토 때 처리합니다."} for item in deferred],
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
        self.approval = "D-9" if c6 else "D-2"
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
        if c6 and (source_repo := os.getenv("PF_TEST_C6_SPECS_REPO")):
            # An optional exact-tree run; all effects still go to the independent clone.
            shutil.rmtree(example.specs)
            git(root, "clone", "--no-local", "--branch", name, source_repo, str(example.specs))
            git(example.specs, "checkout", "--detach", C6_HEAD)
            git(example.specs, "branch", "-f", name, C6_HEAD)
            git(example.specs, "worktree", "add", str(checkout), name)
            git(checkout, "config", "user.name", "Fixture")
            git(checkout, "config", "user.email", "test@example.invalid")
            git(checkout, "config", "commit.gpgsign", "false")
            assert (self.directory / "cycles/C-6.md").read_bytes() == (FIXTURES / "C-6.md").read_bytes()
        else:
            # Default suite projects the spec tree and remaps historical snapshot pins.
            mini = project(root, FEATURES if c6 else ["alpha", "bravo", "charlie"], layered=True, approval=self.approval)
            git(example.specs, "worktree", "add", "-b", name, str(checkout), example.main)
            shutil.copytree(mini / "demo", self.directory)
            if c6:
                for path, text, feature in (
                    (EXPERIENCE, "# 등급 분류\n\n`affected_operations`는 비워 둘 수 있습니다.\n", "experience-synthesis"),
                    (RELEASE, "# 배포 형식\n\n`affected_operations`는 `null`이어야 합니다.\n", "release-review"),
                ):
                    put(self.directory, path, text)
                    index = self.directory / f"spec/features/{feature}/index.md"
                    index.write_text(index.read_text() + f"\n[세부](details/{Path(path).name})\n")
            projected = commit(checkout, name)
            if c6:
                for n in (1, 5, 6):
                    filename = f"C-{n}.md"
                    record = specs.parse_cycle_text((FIXTURES / filename).read_text())
                    record["final_commit"] = projected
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
                if c6:
                    staged = config.run_dir(wf, root) / f"integrated-review-{number}/contracts/core-git-mailbox.json"
                    assert staged.is_file() and not staged.stat().st_mode & 0o222
                    assert "core-git-mailbox" in prompt
                reply = lambda: dict(self.reviews[number](), digest=kwargs["expected_digest"], summary=SUMMARY)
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
                result_path.write_text(json.dumps(reply(), ensure_ascii=False), encoding="utf-8")

            hc = fake_hc_cls(boot_status={"app": "fake", "state": "idle"}, on_send=sent)
            self.panes.append((key, hc))
            kwargs.pop("hc", None)
            return await run_interactive_node(role, node, prompt, result_path, hc=hc, trust_settle_delay=0, **kwargs)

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

    async def execute(self, cycle, **constraints):
        draft = {"objective": "Complete the approved specification.", "target_kind": "team", "target_name": "spec",
                 "method_contract_ref": {"owner_operation_id": "productforge", "method_id": "spec_cycle", "method_version": 1},
                 "input_references": [{"kind": "specs", "ref": "Specs@" + git(self.checkout, "rev-parse", "HEAD")}],
                 "constraints": json.dumps({"mode": "full", "cycle": cycle, **constraints})}
        fields = admission.spec_criteria(draft, self.project, root=self.root)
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
    before_budget = spec_scope.cycle_budget_history(run.cycles(), outline_approval="D-9", adjustments=[])
    packet = row(1, "release-review", RELEASE, authority=EXPERIENCE, also=("experience-synthesis", EXPERIENCE, "none"),
                 references=[{"path": "core-git-mailbox", "heading": ""}, {"path": "brief.md", "heading": ""}])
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
            target = cwd / "work/details" / Path(EXPERIENCE).name
            target.write_text(target.read_text() + f"\n{RULE}\n")
        if fid == "release-review":
            pinned = cwd / "ctx/references" / EXPERIENCE
            assert pinned.read_text().endswith(RULE + "\n") and not pinned.stat().st_mode & 0o222
            assert (cwd / "ctx/references/contracts/core-git-mailbox.json").is_file()
            assert (cwd / "ctx/references/brief.md").is_file()
            if node == "detail":
                target = cwd / "work/details" / Path(RELEASE).name
                text = target.read_text()
                text = text.replace("`affected_operations`는 `null`이어야 합니다.", "")
                text = text.replace("`all_operations`는 `target_operation`과 `affected_operations`를 생략하거나 `null`로 두어야 한다",
                                    "`all_operations`는 `target_operation`을 생략하거나 `null`로 두며, `affected_operations`는 생략하거나 `[]`로 둔다")
                text = text.replace("`target_operation`과 `affected_operations`는 생략 또는 `null`만 허용하고",
                                    "`target_operation`은 생략 또는 `null`, `affected_operations`는 생략 또는 `[]`를 허용하고")
                text = text.replace("Operation 식별자나 배열이 함께 들어 있으면", "Operation 식별자나 비어 있지 않은 배열이 함께 들어 있으면")
                target.write_text(text + f"\n{pinned.read_text().splitlines()[-1]}\n")
                reqs = cwd / "work/requirements.md"
                reqs.write_text(reqs.read_text().replace("전체 대상 Tier 2(`tier-2`, `all_operations`) 마크다운",
                                                        "전체 대상 Tier 2(`tier-2`, `all_operations`, `affected_operations` 생략과 `[]` 각각) 마크다운"))

    def integrated_pass():
        assert (run.directory / EXPERIENCE).read_text().endswith(RULE + "\n")
        consumer = (run.directory / RELEASE).read_text()
        assert consumer.endswith(RULE + "\n") and "`affected_operations`는 `null`이어야 합니다." not in consumer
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
    assert spec_scope.cycle_budget_history(records[:-1], outline_approval="D-9", adjustments=[]) == before_budget == (1, [])
    if os.getenv("PF_TEST_C6_SPECS_REPO"):
        assert len(bootstrap["features"]) == 3
    assert all(row["reviews"] == 1 for row in bootstrap["features"].values())
    assert all(node == "feature_review" for _, _, node, task in run.feature_tasks if task.get("review_only"))
    order = final["inputs"]["plan"]["order"]
    assert order.index("experience-synthesis") < order.index("release-review")
    producer = final["features"]["experience-synthesis"]["verified_commit"]
    refs = final["features"]["release-review"]["references"]
    assert {"commit": producer, "path": EXPERIENCE, "blob": git(run.checkout, "rev-parse", f"{producer}:{run.project}/{EXPERIENCE}")} in refs
    assert final["decision"] == "converged" and final["integrated"]["verdict"] == "pass" and final["gate"]["ready"]
    assert modes.derive_mode(run.checkout, run.project, spec_pr=PR)["mode"] == "READY"


@pytest.mark.parametrize("scenario", ["defer", "deferred-resolved", "prerequisite", "no-progress", "budget",
                                      "question", "bad-manager", "bad-directions"])
async def test_convergence_rework_and_stops(example, monkeypatch, fake_hc_cls, temporal_env, scenario):
    run = Run(example, monkeypatch, fake_hc_cls, temporal_env, scenario)
    alpha, bravo, charlie = [f"spec/features/{fid}/requirements.md" for fid in ("alpha", "bravo", "charlie")]
    first = row(1, "bravo", bravo, authority=alpha, also=("alpha", alpha, "none"))
    second = row(2, "charlie", charlie)
    own = finding("charlie", "독립 검증 항목을 보존합니다.", "low")
    first_findings = [finding("bravo")]
    directions = [first]
    if scenario in {"defer", "deferred-resolved"}:
        first_findings.append(finding("charlie" if scenario == "defer" else "bravo", "다른 규칙도 확인합니다."))
        if scenario == "defer":
            first_findings.append(own)
        directions.append(second)
    if scenario == "question":
        directions = [{**first, "needs_owner": True, "question": "어느 값을 사용할까요?"}]
    if scenario == "bad-directions":
        directions = []  # leaves one uncovered medium finding in both provider turns
    run.reviews[1] = lambda: review(first_findings, directions)

    def plan2(data):
        assert data["rework"]["directions"]["I-1-1"]["status"] == "unresolved"
        if scenario == "bad-manager":
            return allocation()  # fails coverage in both turns
        if scenario == "budget":
            return allocation(deferred=["I-1-1", "bravo"])
        deferrals = {"defer": ["I-1-2", "charlie"], "deferred-resolved": ["I-1-2"]}.get(scenario, [])
        return allocation(("bravo", ["I-1-1"]), ("alpha", ["I-1-1"]), deferred=deferrals)

    def plan3(data):
        if scenario == "budget":
            assert set(data["rework"]["own_items"]) == {"bravo"}
            return allocation(deferred=["I-1-1", "bravo"])
        if scenario == "defer":
            assert set(data["rework"]["directions"]) == {"I-1-2"}
            assert own in data["rework"]["own_items"]["charlie"]
            return allocation(("charlie", ["I-1-2"]))
        assert scenario == "prerequisite"
        assert data["rework"]["directions"]["I-1-1"]["status"] == "partial"
        assert first_findings[0] in data["rework"]["own_items"]["bravo"]
        return allocation(("alpha", ["I-1-1"]), ("bravo", ["I-1-1"]))

    run.allocations.update({2: plan2, 3: plan3})
    status2 = {"prerequisite": "partial", "no-progress": "unresolved", "budget": "unresolved"}.get(scenario, "resolved")
    previous2 = [judged("I-1-1", status2)]
    if scenario in {"defer", "deferred-resolved"}:
        previous2.append(judged("I-1-2", "unresolved" if scenario == "defer" else "resolved"))
    run.reviews[2] = lambda: review(previous=previous2)
    run.reviews[3] = lambda: review(previous=[judged("I-1-2" if scenario == "defer" else "I-1-1",
                                                    "unresolved" if scenario == "budget" else "resolved")])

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
        if scenario == "prerequisite":
            child = rows[1]["features"]["bravo"]
            assert child["result"] == "prerequisite_failed" and child["findings"] == first_findings
            assert not any(fid == "bravo" and ".s2." in wf for wf, fid, _, _ in run.feature_tasks)
    else:
        assert result["outcome"] == "return_to_director" and result["segments"] == len(rows)
        if scenario == "bad-manager":
            assert len(rows) == 1 and rows[-1]["decision"] == "continue" and terminal_mode == "CYCLE"
            assert run.calls.count(("spec_cycle_plan", 2)) == 2
            assert sum(e.node == "compose" and e.status == "error" and "I-1-1" in text for e, text in run.notices) == 1
            assert not any(".s2." in wf for wf, *_ in run.feature_tasks)
        elif scenario == "question":
            assert terminal_mode == "INTERVIEW" and rows[-1]["stop_reason"] == "question"
            qid = rows[-1]["integrated"]["directions"][0]["question_id"]
            [q] = specs.parse_questions(run.directory)
            assert q["id"] == qid and q["blocking"] and q["text"] == directions[0]["question"]
        else:
            assert terminal_mode == "HALTED" and rows[-1]["stop_reason"] == {
                "no-progress": "no_progress", "budget": "cycle_budget", "bad-directions": "invalid_directions"}[scenario]
            if scenario == "budget":
                assert len(rows) == 3 and run.manager_inputs[-1]["remaining_segments"] == 1
            if scenario == "bad-directions":
                assert run.calls.count(("integrated_review", 1)) == 2
                assert rows[-1]["integrated"]["directions"] == [] and rows[-1]["integrated"]["findings"] == first_findings
