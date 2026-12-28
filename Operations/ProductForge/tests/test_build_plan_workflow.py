"""Disposable Temporal, real WorkRun and Git, fake provider panes and GitHub."""
from dataclasses import replace
import json

import pytest
from operationkit.canonical import canonical
from temporalio import activity

from productforge import admission, build_method, build_plan, build_plan_method, config, work_activities as actions
from productforge.work import _Work
from test_admission import FakeGh, PROJECT, REQUIREMENTS, example, git, reviewed
from test_build_method import graph_output
from test_build_plan import outline, task
from test_work_workflow import Scenario, temporal_env, work_worker
from test_work_records import copy_core


class PlannedBuild(Scenario):
    @activity.defn(name="compose_graph")
    async def compose(self, params: actions.ComposeGraphInput) -> dict:
        self.compositions.append(params)
        record = admission.show(params.work_id, root=self.example.root)
        scope, = record["receipt"]["resolution"]["planned"]["paths"]
        criterion, = record["workspec"]["acceptance_criteria"]
        graph = graph_output(self.definition)
        graph["nodes"][0]["task"].update(scope=[scope], criterion_ids=[criterion["criterion_id"]], check=f"test -f {scope}")
        graph["nodes"][-1]["task"]["check"] = f"test -f {scope}"
        directory = build_method.segment_dir(params.work_id, 1, params.segment_index, self.example.root)
        pane = self.fake_pane(lambda *_: (directory / "compose/manager.json").write_bytes(canonical(graph)))
        return await actions.run_compose_graph(params, root=self.example.root, hc=pane)


def spec_with_works(e):
    req = e.specs / PROJECT / REQUIREMENTS
    req.write_text("# Example\n\n## REQ-1: A feature\n" + "".join(
        f"- AC-1-{n}: 기능 {n}을 제공한다.\n  - Verify: {'실제 환경 확인.' if n == 4 else f'`$ test -f src/{n}.py`'}\n"
        for n in range(1, 6)) + "\n[공유 규칙](details/rules.md#rules)\n")
    details = req.parent / "details"
    details.mkdir()
    (details / "rules.md").write_text("# Rules\n\n기능은 읽기 전용입니다.\n")
    return approve_tree(e)


def approve_tree(e):
    reviewed(e.specs / PROJECT)
    git(e.specs, "add", "--", PROJECT)
    tree = git(e.specs, "write-tree")
    pin = git(e.specs, "commit-tree", tree, "-p", e.main, "-m", "Approved whole specification")
    merge = git(e.specs, "commit-tree", tree, "-p", e.main, "-p", pin, "-m", "Owner merge")
    git(e.specs, "update-ref", "refs/heads/main", merge)
    e.gh = FakeGh(pin, merge)
    return f"Specs@{pin}"


@pytest.mark.asyncio
async def test_invalid_draft_reports_all_shape_errors(example, fake_hc_cls):
    e = example
    copy_core(e.root)
    pin = spec_with_works(e)
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    content = build_plan.request("구현해 주세요", {"kind": "specs", "ref": pin},
                                 {"kind": "target", "repo": e.target["repo"], "commit": git(e.checkout, "rev-parse", "HEAD")})
    wid = admission.admit(content, PROJECT, root=e.root, target=e.target, gh=e.gh)["work_id"]
    definition = admission.show(wid, root=e.root)["receipt"]["resolution"]["definition"]
    executor = definition["candidate_executors"][0]["executor_id"]
    params = dict(work_id=wid, work_spec_revision=1, node="build_plan_draft",
                  effect_id=f"{wid}.r1.schema", executor_ref=definition["executor_refs"][executor])
    invalid = dict(outline(), answers=[], summary="계획 초안")
    invalid["results"][0]["criteria"] = []
    invalid["results"][1]["deliverable"] = ""
    result = config.run_dir(params["effect_id"], e.root) / "answer.json"
    pane = PlannedBuild(e, "single", fake_hc_cls).fake_pane(lambda *_: result.write_bytes(canonical(invalid)))
    feedback = await build_plan_method.run_turn(params, root=e.root, hc=pane)
    assert {row.partition(":")[0] for row in feedback["errors"]} == {"results.0.criteria", "results.1.deliverable"}


@pytest.mark.asyncio(loop_scope="module")
async def test_planned_sequence(example, temporal_env, fake_hc_cls, monkeypatch, capsys, record_property):
    e = example
    root = e.root
    copy_core(root)
    pin = spec_with_works(e)
    (e.checkout / "provider.txt").write_text("observed\n")
    git(e.checkout, "add", "--", "provider.txt")
    git(e.checkout, "commit", "-qm", "Existing provider")
    base = git(e.checkout, "rev-parse", "HEAD")
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    monkeypatch.setattr(config, "repo_root", lambda: root)

    async def no_experience(*args, **kwargs):
        pass

    monkeypatch.setattr("productforge.work._experience_trigger", no_experience)
    client = temporal_env.client
    binding = replace(config.load_runtime_binding(e.op / "config/runtime-binding.json"),
                      address=client.service_client.config.target_host, namespace=client.namespace, task_queue="plan-test")
    assert not binding.address.endswith(":7233")
    queue = config.project_task_queue(binding, PROJECT)
    turns = []
    move = {"criterion": "AC-1-2", "to": 2, "reason": "다음 결과에서 함께 확인합니다."}
    note = {"subject": "w1", "problem": "변경 이유를 설명해 주세요.", "blocking": False}
    blocker = {"subject": "w1", "problem": "기능 1의 출력을 직접 확인하지 않습니다.", "blocking": True}
    scenario = PlannedBuild(e, "review_exhausted", fake_hc_cls)
    api = "repos/devrestain/example"
    pulls, tip = [], None

    def github(*args):
        if args == (api,):
            return {"full_name": "devRestain/example", "default_branch": "main"}
        if args == (f"{api}/branches/main",):
            return {"name": "main", "commit": {"sha": tip}}
        if args == (f"{api}/pulls/1",):
            return pulls[0]
        if f"{api}/pulls" in args:
            return [pulls]
        return e.gh(*args)

    monkeypatch.setattr(admission, "_gh", github)

    @activity.defn(name="build_plan_turn")
    async def plan_turn(params: dict) -> dict:
        node, wid = params["node"], params["work_id"]
        turns.append((wid, node, params["effect_id"]))
        if wid.endswith(".b1"):
            answer = dict(outline(), answers=[]) if node == "build_plan_draft" else {"findings": []}
        elif wid.endswith(".b2"):
            correction = params.get("correction")
            if node == "build_plan_review":
                answer = {"findings": [] if correction else [blocker, note]}
            else:
                first = task(1)
                replies = []  # First correction forgets the answer; code refuses it without a review.
                if correction:
                    first["verify"][0]["observes"] = "기능 1의 결과를 직접 확인"
                    if len(correction["blocking"]) == 2:
                        replies = [dict(finding=f["finding"], answer="직접 확인합니다.") for f in correction["blocking"]]
                answer = dict(works=[first, task(5, ["w1"])], moves=[move], answers=replies)
        else:
            assert wid.endswith(".b7")
            second = task(2)
            second["verify"][0]["provider"] = {"file": "src/1.py"}
            answer = dict(works=[second, task(3, ["w2"])], moves=[], answers=[]) if node == "build_plan_draft" else {"findings": []}
        result = config.run_dir(params["effect_id"], root) / "answer.json"
        answer["summary"] = "계획 시험"
        return await build_plan_method.run_turn(params, root=root, hc=scenario.fake_pane(lambda *_: result.write_bytes(canonical(answer))))

    def furnace():
        return work_worker(client, task_queue=queue, activities=[*scenario.activities, plan_turn, build_plan_method.store])

    async def collect(wid):
        run = _Work(wid, 1, root=root)
        await client.get_workflow_handle(run.workflow_id).result()
        await run.collect(client)
        return build_plan.collected(root, wid)

    async def advance(**kwargs):
        return await build_plan.advance(root, PROJECT, gh=github, client=client, binding=binding, temporal="/stub/temporal", **kwargs)

    content = build_plan.request("구현해 주세요", {"kind": "specs", "ref": pin},
                                 {"kind": "target", "repo": e.target["repo"], "commit": base})
    plan_id = admission.admit(content, PROJECT, root=root, target=e.target, gh=github)["work_id"]
    async with furnace():
        await _Work(plan_id, 1, root=root).start(client, binding, "/stub/temporal", PROJECT)
        result = await collect(plan_id)
        assert result["outcome"] == "complete" and result["segments"] == 1, capsys.readouterr().out

        def supplied(turn):
            directory = config.run_dir(turns[turn][2], root)
            index = dict(line.split("\t") for line in (directory / "references/index.tsv").read_text().splitlines())
            prompt, = (directory / "prompts").glob("*.md")
            return prompt.read_text(), {name: (directory / "references" / file).read_text() for name, file in index.items()}

        prompt, files = supplied(0)
        assert "기능 1을 제공한다" not in prompt and "기능 1을 제공한다" in files["requirements/REQ-1.md"]
        digest, plan = build_plan.load(root, PROJECT)
        assert await advance() == "소유자 발주를 기다립니다."
        before = build_plan.show(root, PROJECT, gh=github)
        assert "기준 3개" in before and "현장 확인 필요" in before and "의 Work:" not in before
        record_property("show_before_go_ahead", before)
        build_plan.authorize(root, PROJECT, digest, "그 순서로 만들어 주세요.", gh=github)
        assert "b2 시작: 결과 1 상세 계획" in await advance()
        assert "b2" in await advance()  # never admit another Work while planning
        detail = await collect("pf.example.b2")
        assert detail["outcome"] == "complete" and detail["segments"] == 3
        assert [node for _, node, _ in turns[2:]] == ["build_plan_draft", "build_plan_review", "build_plan_draft",
                                                     "build_plan_draft", "build_plan_review"]
        redraft, _ = supplied(4)
        assert "Recheck other criteria whose whole Verify is enabled by a correction" in redraft
        corrected, packet = supplied(6)
        feedback = json.loads(packet["correction.json"])
        assert feedback["baseline"]["blocking"] == [blocker] and len(feedback["answers"]) == 2
        assert "ONLY changes" in corrected
        shown = build_plan.show(root, PROJECT, gh=github)
        assert "이동 AC-1-2: 결과 1 → 2" in shown and "w1: 기능 1" in shown
        forged = dict(build_plan.draft(plan, build_plan.position(root, digest, plan)), objective="다른 목표")
        with pytest.raises(ValueError, match="초안"):
            admission.admit(forged, PROJECT, target=e.target, root=root, gh=github)
        assert "b3 시작" in await advance()
        assert "b3" in await advance()
        failed = await collect("pf.example.b3")
        assert failed["outcome"] in {"return_to_director", "failed"}
        assert "b3 중단" in await advance()
        assert git(e.checkout, "rev-parse", "HEAD") == base
        prompt = build_method.segment_dir("pf.example.b3", 1, 1, root) / "compose/prompts/build_graph_v1_r1.md"
        assert "변경 이유를 설명해 주세요." in prompt.read_text()
        scenario.case = "single"
        assert "b4 시작" in await advance(words="실패한 첫 Work를 다시 해 주세요.")
        assert (await collect("pf.example.b4"))["outcome"] == "complete"

    # Starting the next Work with a fresh furnace does not replay the first Work.
    async with furnace():
        assert "b5 시작" in await advance()
        second = await collect("pf.example.b5")
        assert second["outcome"] == "complete"
        assert "지금 PR 하나" in await advance()
        current = build_plan.position(root, digest, plan)
        with pytest.raises(ValueError, match="병합을 먼저"):
            admission.admit(build_plan.draft(plan, dict(current, result=2, key="detail-2", row=None)), PROJECT,
                            target=e.target, root=root, gh=github)
        head = second["integration_head"]
        default = git(e.checkout, "commit-tree", f"{base}^{{tree}}", "-m", "Initial default")
        tip = git(e.checkout, "commit-tree", f"{head}^{{tree}}", "-p", default, "-p", head, "-m", "Owner merged")
        pulls.append({"number": 1, "draft": False, "state": "open", "merged": False,
                      "head": {"sha": head}, "base": {"ref": "main", "repo": {"full_name": "devRestain/example"}},
                      "body": build_plan.pr_marker(digest, 1)})
        assert "기다립니다" in await advance()
        pulls[0].update(state="closed", merged=True, merged_by={"login": "machine", "type": "User"}, merge_commit_sha=tip)
        with pytest.raises(ValueError, match="소유자"):
            await advance()
        pulls[0]["merged_by"]["login"] = "devRestain"
        assert "동기화" in await advance()
        git(e.checkout, "merge", "--ff-only", tip)

    # Admit and start while the Worker is down, then move the checkout before it takes the lock.
    assert "b6 시작: 결과 2 상세 계획" in await advance()
    git(e.checkout, "commit", "-qm", "Unapproved descendant after admission", "--allow-empty")
    async with furnace():
        moved = await collect("pf.example.b6")
        assert moved["outcome"] == "failed" and moved["segments"] == 0
        assert not any(wid.endswith(".b6") for wid, _, _ in turns)
        assert "b6 중단 (failed)" in await advance()
        with pytest.raises(ValueError, match="정확한 HEAD"):
            await advance(words="두 번째 결과 계획을 다시 해 주세요.")
    # Restore the disposable fixture's exact base, not a behavior provided by ProductForge.
    git(e.checkout, "reset", "--keep", tip)
    async with furnace():
        assert "b7 시작" in await advance(words="기준점을 되돌렸습니다. 두 번째 결과 계획을 다시 해 주세요.")
        assert (await collect("pf.example.b7"))["outcome"] == "complete"
        assert supplied(8)[1]["target/src/1.py"] == git(e.checkout, "show", f"{tip}:src/1.py") + "\n"
        assert json.loads(supplied(7)[1]["outline.json"])["results"][1]["criteria"] == ["AC-1-3", "AC-1-2"]
        for n in (8, 9):
            assert f"b{n} 시작" in await advance()
            assert (await collect(f"pf.example.b{n}"))["outcome"] == "complete"
        assert "결과 2 완료" in await advance()
        assert "결과 2 완료" in await advance()
    capsys.readouterr()
    assert build_plan.main(["show", PROJECT]) == 0
    shown = capsys.readouterr().out.strip()
    assert "결과 PR 1/2 병합" in shown and "확정된 구현 Work 4/4 완료" in shown
    assert "기준 4/5 충족 · 2 병합 · 1 보류" in shown
    record_property("show", shown)

    req = e.specs / PROJECT / REQUIREMENTS
    req.write_text(req.read_text().replace("`$ test -f src/1.py`", "`$ test -r src/1.py`"))
    (req.parent / "details/rules.md").write_text("# Rules\n\n기능은 작업 기록을 남깁니다.\n")
    latest = approve_tree(e)
    with pytest.raises(ValueError, match="새 명세"):
        await advance()
    stale = build_plan.show(root, PROJECT, gh=github)
    assert "기준 문구·Verify 변경: AC-1-1" in stale
    assert "연결 규칙 변경: AC-1-1, AC-1-2, AC-1-3, AC-1-4, AC-1-5" in stale
    from productforge import modes

    status = modes.derive_mode(e.specs, PROJECT, spec_pr={"state": "merged", "draft": False, "approved": True}, root=root)
    assert status["mode"] == "BUILD" and status["next_action"] == "stale"
    assert status["build"]["new_pin"] == latest
