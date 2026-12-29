"""Offline slice lifecycle across the real Admission, SPEC parent and BUILD boundaries."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest
from temporalio import activity

from productforge import acceptance, admission, build_activities, config, evaluation, spec_feature_nodes, specs, status, work_activities, worker
from productforge import integrated_review, mermaid, spec_manager, spec_references, spec_shared, spec_v2_activities as activities
from spec_tree import owner_page
from productforge.hc_client import run_interactive_node
from productforge.models import NotifyInput, WorkRunInput
from productforge.work_workflow import WorkRunWorkflow
from test_admission import PROJECT, FakeGh, admit, example, git
from test_build_method import graph_output
from test_build_slice import block
from test_slice_admission import (
    COMPONENT, LOCATOR, REPO, REQS, SliceGh, _direction_plan, _json_section, _merged_build, _plan, _slice_contract, _target,
)
from test_spec_admission import _commit, _direction, _draft, _put, spec_project
from test_spec_v2_workflows import temporal_env
from test_specs import DOCUMENTS
from test_work_records import copy_core

pytestmark = pytest.mark.asyncio(loop_scope="module")
TRACE = f"{COMPONENT}/TRACE.md"


class ProviderFacts(SliceGh):
    def __init__(self, default, specs_main):
        super().__init__(default, specs_main=specs_main)
        self.approvals = {}
        self.targets = {}

    def __call__(self, *args):
        url = args[-1]
        if "state=closed" in args:
            return [[{"number": n, "head": facts.pr["head"]} for n, facts in self.approvals.items()]]
        for number, facts in self.approvals.items():
            if url == f"repos/devRestain/SpecHub/pulls/{number}":
                return deepcopy(facts.pr)
        if url.startswith(f"repos/{REPO}/pulls/"):
            return deepcopy(self.targets[int(url.rsplit('/', 1)[1])])
        if "state=all" in args:
            return [list(self.targets.values())]
        if url.endswith("/pulls") and f"repos/{REPO}/commits/" in url:
            sha = url.split("/")[-2]
            return [[pr for pr in self.targets.values() if pr["merge_commit_sha"] == sha]]
        return super().__call__(*args)


def record_merge(repo, base, head, label):
    sha = git(repo, "commit-tree", f"{head}^{{tree}}", "-p", base, "-p", head, "-m", label)
    git(repo, "update-ref", "refs/heads/main", sha, base)
    return sha


def files_for_outline(intent, round_num, previous=None):
    # Only the touched feature is mapped; Save is a read-only target invariant.
    files = {name: text for name, text in DOCUMENTS.items()
             if not name.startswith("features/") or name == "features/search/index.md"}
    files["map.md"] = "\n".join(line for line in files["map.md"].splitlines() if "save-note" not in line) + "\n"
    files["Outline.md"] = owner_page({"search": "검색"}, title="이어 쓰기").replace(
        "[검색](features/search/index.md)", "[검색](features/search/index.md), 메모 저장")
    files["Outline.md"] += "\n[흐름 설명](background/flow.md) [출처](background/sources.md)\n"
    files["map.md"] = (files["map.md"].replace("| 설명 |", "| 설명 | 목표 권위 |")
                       .replace("|---|---|---|---|", "|---|---|---|---|---|")
                       .replace("문서를 찾습니다. |", f"문서를 찾습니다. | {intent} |"))
    files["features/search/index.md"] += _json_section("Target locator", LOCATOR)
    req = "## REQ-100: 검색\n\n- AC-100-1: 문서를 찾습니다.\n  - Verify: 검색하면 저장한 문서가 표시됩니다.\n근거: 검색\n"
    prefix = "## Change contract\n\n이번 변경만 검토합니다.\n\n" if intent == "target" else ""
    if previous:
        prefix += f"[이전 요구사항](https://github.com/devRestain/SpecHub/blob/{previous}/{PROJECT}/{REQS})\n\n"
    files[REQS.removeprefix("spec/")] = f"# 검색\n\n{prefix}{req}\n검토 범위 {round_num}.\n"
    return files, req


async def test_slice_lifecycle(example, temporal_env, monkeypatch, fake_hc_cls):
    e = example
    copy_core(e.root)
    tip = _target(e)
    target_wt = Path(e.target["integration_worktree"])
    selectors = [{"id": "behavior", "path": LOCATOR["path"]},
                 {"id": "capabilities", "path": f"{COMPONENT}/CAPABILITIES.md"}]
    (e.root / selectors[1]["path"]).write_text("# Capabilities\n\n## Save\n\nWrite a note.\n")
    ref_config = e.root / spec_references.CONFIG_PATH
    ref_config.write_text(json.dumps({PROJECT: selectors}))
    git(e.root, "add", "--", spec_references.CONFIG_PATH, selectors[1]["path"])
    git(e.root, "commit", "-qm", "Pin existing target documentation")
    tip = git(e.root, "rev-parse", "HEAD")
    git(target_wt, "reset", "--keep", tip)
    contract = _slice_contract(e)
    gh = ProviderFacts(tip, contract)
    checkout = e.root / "Tmp/worktrees/Vaults/Specs" / PROJECT
    checkout.parent.mkdir(parents=True)
    git(e.specs, "worktree", "add", "-b", PROJECT, str(checkout), contract)
    git(checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _put(checkout, "brief.md", "# 이어서 개발\n\n기존 동작을 보존합니다. https://example.invalid/issue/54\n")
    _commit(checkout)
    assert not (checkout / PROJECT / "spec").exists()
    queue = "slice-e2e"

    @activity.defn(name="notify")
    async def notify(params: NotifyInput) -> dict:
        assert params.project == PROJECT
        return {"outcome": "delivered"}

    @activity.defn(name="observe_usage")
    async def usage(refs: dict) -> dict:
        return {"decisions": dict.fromkeys(refs, {"kind": "allow"})}

    async def feature_pane(*, node, cwd, prompt, **kwargs):
        assert not (cwd / "ctx/scope.json").exists()
        req = cwd / "work/requirements.md"
        assert req.exists()
        rows = json.loads((cwd / "ctx/slice.json").read_text())
        assert rows["change"][0]["feature"] == "search" and rows["exclude"] and "ctx/slice.json" in prompt
        common = {"summary": "확인했습니다.", "needs_human": False, "questions": []}
        if node == "detail":
            if (cwd / "ctx/task.json").is_file():
                req.write_text(req.read_text() + "\n검색 뒤에도 저장한 메모는 남습니다.\n")
            return {**common, "outline_proposals": [], "adjustments": []}
        if node == "find_fix":
            return {**common, "issues": []}
        assert node == "feature_review"
        if not history and not (cwd / "ctx/task.json").is_file():
            return {**common, "verdict": "fail", "findings": [], "needs_human": True,
                    "questions": [{"requirement": "REQ-100", "text": "검색 뒤에 메모를 보존해야 하나요?", "blocking": True}]}
        return {**common, "verdict": "pass", "findings": []}

    async def manager(*args, prompt, **kwargs):
        data = json.loads(prompt.split("Input data JSON:\n")[1])
        [did] = data["rework"]["directions"]
        assert [row["feature"] for row in data["features"]] == ["search"]
        assert all(row["feature"] == "search" for row in data["rework"]["directions"][did]["changes"])
        return {"summary": "검색의 보존 규칙을 반영합니다.", "assignments": [{"feature": "search", "goal": "메모를 보존합니다.",
                "directions": [did], "adjustments": []}], "deferred": []}

    async def shared(*args, cwd, **kwargs):
        path = cwd / PROJECT / "spec/choices.md"
        path.write_text(path.read_text() + "\n검색 뒤에도 메모를 보존합니다.\n")
        return {"summary": "공유 선택을 정리했습니다."}

    monkeypatch.setattr(worker, "notify_activity", notify)
    monkeypatch.setattr(worker, "observe_usage", usage)
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(mermaid, "check_syntax", lambda diagrams: [None] * len(diagrams))
    monkeypatch.setattr(activities, "repo_root", lambda: e.root)
    monkeypatch.setattr(integrated_review, "repo_root", lambda: e.root)
    monkeypatch.setattr(spec_feature_nodes, "HcClient", fake_hc_cls)
    monkeypatch.setattr(spec_feature_nodes, "run_interactive_node", feature_pane)
    monkeypatch.setattr(spec_manager, "run_interactive_node", manager)
    monkeypatch.setattr(spec_shared, "run_interactive_node", shared)
    history = []
    next_direction = 1
    outline_number = 0

    async def execute(method, **constraints):
        e.head = git(checkout, "rev-parse", "HEAD")
        draft = _draft(e, method, mode="scoped" if method == "spec_outline" else "full", **constraints)
        fields = admission.spec_criteria(draft, PROJECT, root=e.root)
        admitted = admission.admit({**draft, **fields}, PROJECT, root=e.root, gh=gh)
        result = await temporal_env.client.execute_workflow(
            WorkRunWorkflow.run, WorkRunInput(admitted["work_id"], admitted["revision"]),
            id=admitted["work_id"], task_queue=queue,
        )
        assert result["outcome"] == "complete", result
        return result

    async def outline(plan, direction_number, files, *, investigate=False):
        nonlocal outline_number
        outline_number += 1
        calls = []

        async def pane(role, node, prompt, result_path, *, cwd, **kwargs):
            calls.append(node)
            if node.startswith("slice_investigation"):
                assert [p.relative_to(cwd).as_posix() for p in cwd.rglob("*.md")] == [LOCATOR["path"]]
                assert not (cwd / LOCATOR["path"]).stat().st_mode & 0o222
                return {"summary": "확인했습니다.", "findings": [{"behavior": "Save writes a note", "kind": "docs",
                         "path": LOCATOR["path"], "line": 9}], "missing": [], "disagreements": []}
            if investigate and not node.endswith("-resume"):
                return {"summary": "확인하겠습니다.", "investigate": {"feature": "save-note", "question": "저장 동작은?",
                        "paths": [LOCATOR["path"]]}}
            if investigate:
                assert "Save writes a note" in prompt
            changed = []
            for name, text in files.items():
                path = cwd / PROJECT / "spec" / name
                if not path.exists() or path.read_text() != text:
                    _put(cwd, f"spec/{name}", text)
                    changed.append(f"{PROJECT}/spec/{name}")
            return {"summary": "정리했습니다.", "files": changed, "needs_human": False, "questions": [],
                    "directives_applied": [{"directive": f"D-{direction_number}/D1", "applied": True, "note": "반영"}],
                    "proposals": []}

        monkeypatch.setattr(activities, "run_interactive_node", pane)
        result = await execute("spec_outline", round=outline_number, scope_ref=f"D-{direction_number}")
        assert result["status"] == "outlined" and specs.outline_check(checkout / PROJECT) == []
        assert any(node.startswith("slice_investigation") for node in calls) == investigate
        assert specs.parse_directions(checkout / PROJECT)[-1]["status"] == "applied"

    def plan_for(direction, files, intent=None):
        plan = _plan(gh.tip, first=True)
        plan["slice_id"] = f"D-{direction}"
        plan["target_paths"].append(TRACE)
        plan["transfers"] = {"search": intent} if intent else {}
        plan["change"][0]["requirements"] = ["REQ-100"]
        for name, text in files.items():
            path = checkout / PROJECT / "spec" / name
            if not path.exists():
                plan["spec_adds"].append(f"spec/{name}")
            elif path.read_text() != text:
                plan["spec_scope"]["edits"].append({"path": f"spec/{name}", "start": 1,
                    "end": len(path.read_text().splitlines()), "issue": "Owner-confirmed fixture revision"})
        if plan["spec_scope"]["edits"]:
            plan["spec_scope"]["verify"] = {"search": "Check revised search behavior"}
        return plan

    def approve_specs():
        pin = git(checkout, "rev-parse", "HEAD")
        merge = record_merge(e.specs, gh.specs_main, pin, "Owner merges reviewed Specs")
        facts = FakeGh(pin, merge)
        number = 7 + len(gh.approvals)
        facts.pr["number"] = number
        gh.approvals[number] = facts
        gh.specs_main = merge
        git(checkout, "reset", "--keep", merge)
        return pin, facts

    async def spec_round(intent, *, transfer=None, previous=None, investigate=False):
        nonlocal next_direction
        number = next_direction
        next_direction += 3
        files, req = files_for_outline(intent, number, previous)
        plan = plan_for(number, files, transfer)
        _direction_plan(checkout, number, plan)
        _commit(checkout)
        await outline(plan, number, files, investigate=investigate)
        outline_head = git(checkout, "rev-parse", "HEAD")
        changed = not history or "spec/Outline.md" in {row["path"] for row in plan["spec_scope"]["edits"]}
        assert specs.main(["outline-unchanged", outline_head, "--project-dir", str(checkout / PROJECT)]) == int(changed)
        _direction(checkout, number + 2, "outline_approve", "confirmed")
        admission_pin = _commit(checkout)
        first_cycle = len(specs.parse_cycles(checkout / PROJECT)) + 1
        did = "I-1-1"

        async def review(*args, node, prompt, cwd, **kwargs):
            from stub_spec_review import review_data

            data = review_data(prompt)
            assert set(data["external_contracts"]) == {"behavior", "capabilities"}
            path = cwd / data["external_contracts"]["capabilities"]
            assert "Write a note." in path.read_text() and not path.stat().st_mode & 0o222
            preservation = [{"obligation": 1, "status": "supported", "path": LOCATOR["path"], "line": 9, "note": "Save"}]
            assert (cwd / data["evidence_directory"] / LOCATOR["path"]).is_file()
            packet = {"summary": "검토했습니다.", "digest": kwargs["expected_digest"], "verdict": "pass", "findings": [],
                      "directions": [], "preservation": preservation}
            if node == "final_review":
                assert "open_directions" not in data and "inbox" not in data
                return {**packet, "items": [{"id": item["id"], "status": "met", "note": "근거를 확인했습니다.",
                    "evidence": ["REQ-100" if item["feature"] or item["table"] != "기능" else "contracts/capabilities.md:5"]}
                    for item in data["items"]]}
            assert node == "integrated_review"
            if data["cycle"] == 1:
                [inbox] = data["inbox"]
                assert inbox["kind"] == "question"
                direction = {"resolves": [1], "rule": "메모를 보존합니다.",
                             "authority": {"kind": "external", "path": "capabilities", "heading": "Save"},
                             "references": [], "changes": [{"path": REQS, "feature": "search", "requirement": "REQ-100", "action": "보존"},
                                 {"path": "spec/choices.md", "feature": "", "requirement": "none", "action": "선택 정리"}],
                             "check": "저장 유지", "needs_owner": False, "question": "", "decided": ""}
                return {**packet, "verdict": "fail", "findings": [{"feature": "search", "severity": "medium", "requirement": "REQ-100",
                        "level": "detail", "text": "검색 뒤에도 저장한 메모가 남아야 합니다."}], "previous": [],
                        "directions": [direction], "inbox_rulings": [{"id": inbox["id"], "direction": 1, "reason": ""}]}
            return {**packet, "previous": [{"id": id, "status": "resolved", "note": "반영했습니다."} for id in data["open_directions"]]}

        monkeypatch.setattr(integrated_review, "run_interactive_node", review)
        result = await execute("spec_cycle", cycle=first_cycle, scope_ref=f"D-{number}")
        assert result["decision"] == "converged"
        records = specs.parse_cycles(checkout / PROJECT)
        record = records[-1]
        assert record["gate"]["ready"] and set(record["features"]) == {"search"}
        assert record["inputs"]["slice"]["specs_commit"] == admission_pin
        head = git(checkout, "rev-parse", "HEAD")
        assert specs.main(["check-slice-cycle", str(checkout / PROJECT), head, "--admission-pin", admission_pin]) == 0
        if first_cycle == 1:
            assert result["segments"] == 2 and record["base_commit"] != admission_pin
            assert records[0]["inbox_rulings"][0]["direction"] == did and not records[0]["questions"]
            assert record["shared_commit"] and record["inputs"]["plan"]["assignments"][0]["directions"] == [did]
            assert "검색 뒤에도 저장한 메모는 남습니다." in (checkout / PROJECT / REQS).read_text()
            assert any(row["evidence"] == ["contracts/capabilities.md:5"] for row in record["final"]["items"])
        assert record["inputs"]["slice"]["source"] == plan["source"]
        assert record["inputs"]["slice"]["evidence"]["save-note"].keys() == {LOCATOR["path"]}
        pin, facts = approve_specs()
        history.append(pin)
        return plan, pin, facts, req, f"D-{number}"

    async def build(round_result, *, authority, activate=True, stale=False):
        plan, pin, facts, restored_req, ref = round_result
        acs = acceptance.parse_acceptance(acceptance.load_spec_files(e.specs, pin, PROJECT))
        draft = dict(e.draft, constraints=json.dumps({"change_level": "detail", "scope_ref": ref}),
                     input_references=[{"kind": "specs", "ref": f"Specs@{pin}"},
                                       {"kind": "target", "repo": str(e.root), "commit": gh.tip},
                                       {"kind": "target_default", "repo": str(e.root), "branch": "main", "commit": gh.tip}],
                     acceptance_criteria=[{"criterion_id": cid.lower()} for cid in acs])
        if stale:
            owner = facts.pr["merged_by"]
            facts.pr["merged_by"] = {"login": "IridiumScape", "type": "User"}
            with pytest.raises(ValueError, match="merged by the owner's account"):
                admission.admit(draft, PROJECT, root=e.root, target=e.target, gh=gh)
            facts.pr["merged_by"] = owner
        admitted = admission.admit(draft, PROJECT, root=e.root, target=e.target, gh=gh)
        loaded = await work_activities.run_load_admission(WorkRunInput(admitted["work_id"], 1), root=e.root)
        assert loaded["context"]["slice"] is True
        resolution = admission.show(admitted["work_id"], root=e.root)["receipt"]["resolution"]
        snapshot = resolution["authority_snapshot"]
        assert snapshot["features"]["search"]["authority"] == authority
        assert resolution["method_inputs"]["slice"]["plan"]["transfers"] == plan["transfers"]
        dest = plan["transfers"].get("search", authority)
        content = (block("specs-reference", repo="devRestain/SpecHub", project=PROJECT, feature="search",
                         ref=f"Specs@{pin}", path=f"{PROJECT}/{REQS}") if dest == "specs"
                   else f"문서를 찾습니다. 변경 {ref}.\n\n" + restored_req.replace("## REQ-", "### REQ-"))
        (target_wt / LOCATOR["path"]).write_text(f"# Behavior\n\n## Search\n\n{content}\n## Save\n\nWrite a note.\n")
        (target_wt / TRACE).write_text(f"# Trace {ref}\n\n" + block("specs-trace", feature="search", aliases={"SEARCH": list(acs)}))
        git(target_wt, "add", "--", LOCATOR["path"], TRACE)
        git(target_wt, "commit", "-qm", "Implementation candidate")
        head = git(target_wt, "rev-parse", "HEAD")
        checked = await work_activities.run_work_node({"node": {"handler_id": "productforge.slice_check"}, "assignment": None,
                    "target": loaded["target"], "integration_head": head, "project": PROJECT,
                    "work_id": admitted["work_id"], "work_spec_revision": 1}, root=e.root)
        assert checked["checks_passed"], checked
        refs, traces = build_activities.target_handoffs(e.root, head, COMPONENT)
        assert ("search" in refs) == (dest == "specs") and "search" in traces
        n = 33 + len(gh.targets)
        pr = {"number": n, "merged": False, "state": "open", "merge_commit_sha": None, "head": {"sha": head},
              "body": f"ProductForge-Slice: devRestain/SpecHub/{PROJECT}/{plan['slice_id']}@{pin}",
              "base": {"ref": "main", "repo": {"full_name": REPO}}}
        gh.targets[n] = pr
        tree = admission.spec_admission._ProjectTree(e.specs, PROJECT, pin)
        later = dict(plan, slice_id=f"D-{next_direction}")
        actual = admission._authority_snapshot(e.root, gh.tip, e.specs, tree, PROJECT, plan, gh)
        assert actual == snapshot
        if plan["transfers"]:
            observed = admission.observe_slice_status(e.root, e.specs, PROJECT, gh.specs_main, gh)
            rendered = status.render(checkout / PROJECT, source_commit=gh.specs_main,
                                     observed_at="2026-12-12T12:00:00Z", authority_snapshot=observed)
            pending = "승격" if dest == "specs" else "강등"
            assert f"{pending} 대기 ({facts.pr['merged_at']})" in rendered
        with pytest.raises(ValueError, match="not owner-merged"):
            admission._previous_slice(e.root, gh.tip, e.specs, PROJECT, tree, later, gh)
        if activate:
            old = gh.tip
            gh.tip = record_merge(e.root, old, head, "Owner merges implementation")
            pr.update(merged=True, state="closed", merge_commit_sha=gh.tip, merged_by={"login": "devRestain", "type": "User"})
            git(target_wt, "reset", "--keep", gh.tip)
            active = admission._authority_snapshot(e.root, gh.tip, e.specs, tree, PROJECT, plan, gh)["features"]["search"]
            assert active["authority"] == dest
            if dest == "specs":
                assert active["ref"] == f"Specs@{pin}" and active["activation_commit"] == gh.tip
        return pr

    async with worker.create_worker(temporal_env.client, task_queue=queue):
        await build(await spec_round("target", investigate=True), authority="target", stale=True)
        promotion = await spec_round("specs", transfer="specs")
        await build(promotion, authority="target")
        # S-D19: every touched feature is already SpecHub-authoritative. Save is
        # preservation-only and does not cause a promotion step.
        ordinary = await spec_round("specs")
        await build(ordinary, authority="specs")
        await build(await spec_round("target", transfer="target", previous=ordinary[1]), authority="specs")
        abandoned = await spec_round("specs", transfer="specs")
        pr = await build(abandoned, authority="target", activate=False)
        pr["state"] = "closed"
        git(target_wt, "reset", "--keep", gh.tip)
        git(e.root, "update-ref", "refs/heads/dev/example", gh.tip)
        files, _ = files_for_outline("target", next_direction)
        plan = plan_for(next_direction, files, "target")
        plan["slice_id"] = abandoned[0]["slice_id"]
        _direction_plan(checkout, next_direction, plan)
        path = checkout / PROJECT / f"directions/D-{next_direction}.md"
        path.write_text(path.read_text() + _json_section("Slice abandonment", ["search"]))
        _commit(checkout)
        await outline(plan, next_direction, files)
        approve_specs()
        observed = admission.observe_slice_status(e.root, e.specs, PROJECT, gh.specs_main, gh)
        rendered = status.render(checkout / PROJECT, source_commit=gh.specs_main,
                                 observed_at="2026-12-12T12:00:00Z", authority_snapshot=observed)
        assert f"권위 이전 철회 (D-{next_direction})" in rendered
        next_direction += 1
        await spec_round("target")  # next admission accepts the verified withdrawal


@pytest.mark.parametrize("valid_candidate", [False, True], ids=["missing-trace", "valid-promotion"])
async def test_slice_build_workflow_aggregate_gate(example, temporal_env, monkeypatch, fake_hc_cls, valid_candidate):
    e, _ = _merged_build(example, intent="specs")
    copy_core(e.root)
    admitted = admit(e)
    work_id = admitted["work_id"]
    definition = admission.show(work_id, root=e.root)["receipt"]["resolution"]["definition"]
    criteria = [row["criterion_id"] for row in e.draft["acceptance_criteria"]]
    doc = LOCATOR["path"]
    check = f"test -s {doc}"
    graph = graph_output(definition)
    graph["nodes"][0]["task"].update(scope=[doc, TRACE], check=check, criterion_ids=criteria)
    graph["nodes"][-1]["task"]["check"] = check
    notices = []

    @activity.defn(name="notify")
    async def notify(params: NotifyInput) -> dict:
        notices.append(params)
        return {"outcome": "delivered"}

    @activity.defn(name="observe_usage")
    async def usage(refs: dict) -> dict:
        return {"decisions": dict.fromkeys(refs, {"kind": "allow"})}

    async def pane(*, role, node, prompt, result_path, hc, **kwargs):
        def answer(client, *_):
            checkout = client.launched[0][1]
            payload = {"summary": "확인했습니다.", "needs_spec": False, "questions": []}
            if role == "build_manager":
                payload = graph
            elif role == "build_implement":
                reference = block("specs-reference", repo="devRestain/SpecHub", project=PROJECT, feature="search",
                                  ref=f"Specs@{e.pin}", path=f"{PROJECT}/{REQS}")
                (checkout / doc).write_text((checkout / doc).read_text().replace("Find a note.\n", reference))
                changed = [doc]
                if valid_candidate:
                    (checkout / TRACE).write_text(block("specs-trace", feature="search",
                                                        aliases={"SEARCH": [cid.upper() for cid in criteria]}))
                    changed.append(TRACE)
                git(checkout, "add", "--", *changed)
                git(checkout, "commit", "-qm", "Implement promotion candidate")
                payload.update(commits=[git(checkout, "rev-parse", "HEAD")], checks=[])
            elif role == "build_review":
                payload.update(verdict="pass", findings=[])
            else:
                assert role == "build_eval"
                bundle = json.loads((result_path.parent / "evidence.json").read_text())
                aggregate, = [row for row in bundle["graph_evidence"] if row["handler"] == "slice_check"]
                proof = json.loads(Path(aggregate["result_file"]).read_text())["slice_evidence"]
                assert proof["integration_head"] == bundle["integration_head"] == git(checkout, "rev-parse", "HEAD")
                payload.update(judgments=[{"ac": cid.upper(), "status": "met", "reason": "Verified candidate"}
                                          for cid in criteria], findings=[])
            result_path.write_text(json.dumps(payload, ensure_ascii=False))

        assert hc is None
        fake = fake_hc_cls(boot_status={"app": "pi", "state": "idle"}, on_send=answer)
        return await run_interactive_node(role, node, prompt, result_path, hc=fake, trust_settle_delay=0, **kwargs)

    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(worker, "notify_activity", notify)
    monkeypatch.setattr(worker, "observe_usage", usage)
    for module in (work_activities, build_activities, evaluation):
        monkeypatch.setattr(module, "run_interactive_node", pane)

    queue = "slice-build-gate"
    async with worker.create_worker(temporal_env.client, task_queue=queue):
        handle = await temporal_env.client.start_workflow(
            WorkRunWorkflow.run, WorkRunInput(work_id, admitted["revision"]),
            id=f"{work_id}-{valid_candidate}", task_queue=queue,
        )
        result = await asyncio.wait_for(handle.result(), timeout=30)

    assert result["segments"] == 1
    assert result["integration_head"] == git(e.target["integration_worktree"], "rev-parse", "HEAD") != e.tip
    stages = [(n.task, n.status) for n in notices if n.phase == "end" and n.task in {"merge", "pf.slice-check", "check"}]
    if valid_candidate:
        assert result["outcome"] == "complete" and result["assessment_ref"], result
        assert stages == [("merge", "pass"), ("pf.slice-check", "pass"), ("check", "pass")]
    else:
        assert result["outcome"] == "return_to_director" and result["assessment_ref"] is None, result
        assert "missing changed target spec or trace" in result["summary"]
        assert stages == [("merge", "pass"), ("pf.slice-check", "fail")]


async def test_legacy_full_and_inline_work_inputs_unchanged(spec_project):
    e = spec_project
    for draft in (_draft(e), _draft(e, mode="scoped", scope={"mode": "focused", "base_commit": e.head,
                  "edits": [{"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "Edit heading"}], "verify": {}})):
        row = admission.admit(draft, PROJECT, root=e.root, gh=e.gh)
        shown = admission.show(row["work_id"], root=e.root)
        assert not shown["verification_errors"]
        resolution = shown["receipt"]["resolution"]
        assert "slice" not in resolution["method_inputs"] and "slice_contract_commit" not in resolution
    assert e.gh.calls == []


async def test_slice_cap_counts_three_edits_or_transfers_not_preservation(spec_project):
    e = spec_project
    tip = _target(e)
    gh = SliceGh(tip, specs_main=_slice_contract(e))
    git(e.spec_checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _commit(e.spec_checkout)
    plan = _plan(tip, first=True)
    plan["spec_adds"] = ["spec/Outline.md"]
    plan["transfers"] = {"search": "specs", "index": "specs", "retrieve": "specs"}
    _direction_plan(e.spec_checkout, 3, plan)
    e.head = _commit(e.spec_checkout)
    row = admission.admit(_draft(e, mode="scoped", scope_ref="D-3"), PROJECT, root=e.root, gh=gh)
    shown = admission.show(row["work_id"], root=e.root)
    assert shown["receipt"]["resolution"]["method_inputs"]["slice"]["cap"] == 3
    plan["slice_id"] = "D-4"
    plan["transfers"]["publish"] = "specs"
    _direction_plan(e.spec_checkout, 4, plan)
    e.head = _commit(e.spec_checkout)
    with pytest.raises(ValueError, match="4 edited/transferring features; cap is 3"):
        admission.admit(_draft(e, mode="scoped", scope_ref="D-4"), PROJECT, root=e.root, gh=gh)
