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
from test_build_plan import proposal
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
        for n in range(1, 5)) + "\n[공유 규칙](details/rules.md#rules)\n")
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
    invalid = dict(summary="시험 계획", **proposal())
    invalid["results"][0]["works"][0]["paths"] = []
    invalid["results"][1]["works"][0]["goal"] = ""
    result = config.run_dir(params["effect_id"], e.root) / "answer.json"
    pane = PlannedBuild(e, "single", fake_hc_cls).fake_pane(lambda *_: result.write_bytes(canonical(invalid)))
    feedback = await build_plan_method.run_turn(params, root=e.root, hc=pane)
    assert {row.partition(":")[0] for row in feedback["errors"]} == {"results.0.works.0.paths", "results.1.works.0.goal"}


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
        node = params["node"]
        turns.append((node, params["effect_id"]))
        packet = proposal()
        if node == "build_plan_draft" and len(turns) == 1:
            packet["results"][0]["works"][0]["verify"][0]["provider"] = {"work": "w2"}
            packet["results"][1]["works"][0]["paths"] = ["../outside"]
        packet["results"][1]["works"][0]["verify"][0]["provider"] = {"file": "provider.txt"}
        answer = dict(summary="시험 계획", **packet) if node == "build_plan_draft" else {
            "summary": "독립 검토", "verdict": "pass", "errors": []}
        result = config.run_dir(params["effect_id"], root) / "answer.json"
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
        assert result["outcome"] == "complete" and result["segments"] == 2, capsys.readouterr().out
        # Code refuses the first proposal without a review, and the correction sees every defect.
        assert [node for node, _ in turns] == ["build_plan_draft", "build_plan_draft", "build_plan_review"]

        def supplied(turn):
            directory = config.run_dir(turns[turn][1], root)
            index = dict(line.split("\t") for line in (directory / "references/index.tsv").read_text().splitlines())
            prompt, = (directory / "prompts").glob("*.md")
            return prompt.read_text(), {name: (directory / "references" / file).read_text() for name, file in index.items()}

        prompt, files = supplied(1)
        assert "기능 1을 제공한다" not in prompt and "기능 1을 제공한다" in files["requirements/REQ-1.md"]
        errors = json.loads(files["correction.json"])["errors"]
        assert [row.partition(":")[0] for row in errors] == ["w1", "w3"]
        assert supplied(2)[1]["target/provider.txt"] == "observed\n"
        digest, plan = build_plan.load(root, PROJECT)
        assert await advance() == "소유자 발주를 기다립니다."
        build_plan.authorize(root, PROJECT, digest, "그 순서로 만들어 주세요.", gh=github)
        forged = dict(build_plan.draft(plan, "w1", base, {}), objective="다른 목표")
        with pytest.raises(ValueError, match="초안"):
            admission.admit(forged, PROJECT, target=e.target, root=root, gh=github)
        assert "b2 시작" in await advance()
        assert "b2" in await advance()  # running or awaiting verified collection, never a new Work
        failed = await collect("pf.example.b2")
        assert failed["outcome"] in {"return_to_director", "failed"}
        assert "b2 중단" in await advance()
        assert git(e.checkout, "rev-parse", "HEAD") == base
        scenario.case = "single"
        assert "b3 시작" in await advance(words="실패한 첫 Work를 다시 해 주세요.")
        assert (await collect("pf.example.b3"))["outcome"] == "complete"

    # Starting the next Work with a fresh furnace does not replay the first Work.
    async with furnace():
        assert "b4 시작" in await advance()
        second = await collect("pf.example.b4")
        assert second["outcome"] == "complete"
        assert "지금 PR 하나" in await advance()
        current = build_plan.position(root, digest, plan)
        with pytest.raises(ValueError, match="병합을 먼저"):
            admission.admit(build_plan.draft(plan, "w3", current["head"], current["done"]), PROJECT,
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
    assert "b5 시작" in await advance()
    git(e.checkout, "commit", "-qm", "Unapproved descendant after admission", "--allow-empty")
    async with furnace():
        moved = await collect("pf.example.b5")
        assert moved["outcome"] == "failed" and moved["segments"] == 0
        assert "b5 중단 (failed)" in await advance()
        assert [row.work_id for row in scenario.compositions] == ["pf.example.b2", "pf.example.b3", "pf.example.b4"]
    # Restore the disposable fixture's exact base, not a behavior provided by ProductForge.
    git(e.checkout, "reset", "--keep", tip)
    async with furnace():
        assert "b6 시작" in await advance(words="기준점을 되돌렸습니다. 세 번째 Work를 다시 해 주세요.")
        assert (await collect("pf.example.b6"))["outcome"] == "complete"
        assert "결과 2 완료" in await advance()
        assert "결과 2 완료" in await advance()
    capsys.readouterr()
    assert build_plan.main(["show", PROJECT]) == 0
    shown = capsys.readouterr().out.strip()
    assert "결과 PR 1/2 병합 · Work 3/3 완료" in shown
    assert "기준 3/4 충족 · 2 병합 · 1 보류" in shown
    record_property("show", shown)

    req = e.specs / PROJECT / REQUIREMENTS
    req.write_text(req.read_text().replace("`$ test -f src/1.py`", "`$ test -r src/1.py`"))
    (req.parent / "details/rules.md").write_text("# Rules\n\n기능은 작업 기록을 남깁니다.\n")
    latest = approve_tree(e)
    with pytest.raises(ValueError, match="새 명세"):
        await advance()
    stale = build_plan.show(root, PROJECT, gh=github)
    assert "기준 문구·Verify 변경: AC-1-1" in stale
    assert "연결 규칙 변경: AC-1-1, AC-1-2, AC-1-3, AC-1-4" in stale
    from productforge import modes

    status = modes.derive_mode(e.specs, PROJECT, spec_pr={"state": "merged", "draft": False, "approved": True}, root=root)
    assert status["mode"] == "BUILD" and status["next_action"] == "stale"
    assert status["build"]["new_pin"] == latest
