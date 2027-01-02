"""Disposable Temporal, real WorkRun and Git, fake provider panes and GitHub."""
from dataclasses import replace
import json
import shutil

import pytest
from operationkit.canonical import canonical
from temporalio import activity
from temporalio.testing import WorkflowEnvironment

from productforge import admission, build_method, build_plan, build_plan_method, config, work_activities as actions, work_records
from productforge.work import _Work
from test_admission import FakeGh, PROJECT, REQUIREMENTS, example, git, reviewed
from test_build_method import graph_output
from test_build_plan import outline, save_plan, task
from test_work_workflow import Scenario, temporal_env, work_worker
from test_work_records import copy_core


LIVE = " 통과. **운영 승인 뒤 실제 환경:** [저장소](기준/기준-1-01-rules.md)에서 확인."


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
    req.write_text(
        "---\ntags: [구조/요구사항]\n---\n# REQ-1: A feature\n\n근거: 개요 1장\n" + "".join(
            f"- AC-1-{n}: 기능 {n}을 제공한다.\n  - Verify: {'실제 환경 확인.' if n == 4 else f'`$ test -f src/{n}.py`' + LIVE * (n == 3)}\n"
            for n in range(1, 6)) + "\n[공유 규칙](기준/기준-1-01-rules.md)\n",
        encoding="utf-8",
    )
    rules = req.parent / "기준"
    rules.mkdir(exist_ok=True)
    (rules / "기준-1-01-rules.md").write_text(
        "---\ntags: [구조/기준]\n---\n# 기준-1-01: Rules\n\n기능은 읽기 전용입니다.\n",
        encoding="utf-8",
    )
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


@pytest.mark.asyncio
async def test_spec_notes_staging(example, fake_hc_cls, monkeypatch):
    import record_tree as fixtures
    from productforge import gate, specs
    from spec_tree import spec_tree, write_spec
    from stub_spec_review import final_pass
    from test_specs import STAMP, cycle_record, write

    e = example
    root = e.root
    copy_core(root)
    project_dir = e.specs / PROJECT
    shutil.rmtree(project_dir / "spec")
    write_spec(project_dir, spec_tree({"example": (1, 99, "".join(
        f"# REQ-{n}: Feature {n}\n- AC-{n}-1: 기능 {n}을 제공한다.\n  - Verify: `$ test -f src/{n}.py`\n\n"
        for n in (1, 2, 3)
    ))}))
    notes = [
        {"severity": "low", "requirement": "REQ-1", "text": "기능 1 메모", "level": "detail", "feature": PROJECT},
        {"severity": "low", "requirement": "none", "text": "AC-1-1 경계 메모", "level": "detail", "feature": PROJECT},
        {"severity": "low", "requirement": "REQ-2", "text": "기능 2 메모", "level": "detail", "feature": PROJECT},
        {"severity": "low", "requirement": "none", "text": "전반 참고 메모", "level": "detail", "feature": PROJECT},
    ]
    digest = gate.spec_digest(project_dir)
    record = cycle_record(1, decision="converged", digest=digest, results={PROJECT: "pass"})
    record["integrated"]["pins"] = fixtures.review_pins(project_dir, digest=digest)
    final = {**final_pass(digest), "findings": notes}
    write(project_dir, "cycles/C-1.md", specs.render_cycle_record(dict(record, final=final), date=STAMP))
    git(e.specs, "add", "-A", "--", PROJECT)
    tree = git(e.specs, "write-tree")
    parent = git(e.specs, "rev-parse", "refs/heads/main")
    pin = git(e.specs, "commit-tree", tree, "-p", parent, "-m", "Spec with final low notes")
    merge = git(e.specs, "commit-tree", tree, "-p", parent, "-p", pin, "-m", "Owner merge")
    git(e.specs, "update-ref", "refs/heads/main", merge)
    e.gh = FakeGh(pin, merge)
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    base = git(e.checkout, "rev-parse", "HEAD")
    proofs = {}
    monkeypatch.setattr(build_plan, "collected", lambda _root, wid: proofs.get(wid))

    async def supplied_for(wid):
        definition = admission.show(wid, root=root)["receipt"]["resolution"]["definition"]
        executor = definition["candidate_executors"][0]["executor_id"]
        eid = f"{wid}.turn"
        params = dict(work_id=wid, work_spec_revision=1, node="build_plan_draft",
                      effect_id=eid, executor_ref=definition["executor_refs"][executor])
        directory = config.run_dir(eid, root)
        pane = PlannedBuild(e, "single", fake_hc_cls).fake_pane(
            lambda *_: (directory / "answer.json").write_bytes(canonical({"summary": "ok"}))
        )
        await build_plan_method.run_turn(params, root=root, hc=pane)
        index = dict(line.split("\t") for line in (directory / "references/index.tsv").read_text().splitlines())
        prompt, = (directory / "prompts").glob("*.md")
        return prompt.read_text(), {name: (directory / "references" / file).read_text() for name, file in index.items()}

    ref_pin = f"Specs@{pin}"
    outline_wid = admission.admit(
        build_plan.request("구현해 주세요", {"kind": "specs", "ref": ref_pin},
                           {"kind": "target", "repo": e.target["repo"], "commit": base}),
        PROJECT, root=root, target=e.target, gh=e.gh,
    )["work_id"]
    prompt, files = await supplied_for(outline_wid)
    expected = [dict(row, cycle=1) for row in notes]
    assert "spec-notes.json" in prompt
    assert json.loads(files["spec-notes.json"]) == expected

    def admit_detail(plan_work, first, rest):
        plan = dict(
            results=[{"title": "첫 결과", "deliverable": "d1", "criteria": first},
                     {"title": "다음 결과", "deliverable": "d2", "criteria": rest}],
            held=[], notes=[], goal="구현해 주세요", project=PROJECT, pin=ref_pin,
            target=e.target, github_repo="devrestain/example", base=base, plan_work=plan_work,
        )
        plan_digest, proofs[plan_work] = save_plan(root, plan)
        build_plan.authorize(root, PROJECT, plan_digest, "진행해 주세요.", gh=e.gh)
        draft = build_plan.draft(plan, build_plan.position(root, plan_digest, plan))
        return admission.admit(draft, PROJECT, root=root, target=e.target, gh=e.gh)["work_id"]

    prompt, files = await supplied_for(admit_detail("pf.example.b98", ["AC-1-1"], ["AC-2-1", "AC-3-1"]))
    assert "spec-notes.json" in prompt
    assert json.loads(files["spec-notes.json"]) == expected[:2]

    prompt, files = await supplied_for(admit_detail("pf.example.b99", ["AC-3-1"], ["AC-1-1", "AC-2-1"]))
    assert "spec-notes.json" not in files and "spec-notes.json" not in prompt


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
    outline_note = {"subject": "AC-1-1", "problem": "상세 계획에서 기능 1의 경계를 확인해 주세요.", "kind": "other"}
    note = {"subject": "w1", "problem": "변경 이유를 설명해 주세요.", "kind": "other"}
    general = {"subject": "general", "problem": "공통 검토 메모입니다.", "kind": "other"}
    blocker = {"subject": "w1", "problem": "기능 1의 선행 검증 순서가 잘못되었습니다.", "kind": "order"}
    repaired_review = []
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
            answer = dict(outline(), answers=[]) if node == "build_plan_draft" else {"findings": [outline_note]}
        elif wid.endswith(".b2"):
            correction = params.get("correction")
            if node == "build_plan_review":
                answer = {"findings": [] if correction else [blocker, note, general]}
            else:
                first = task(1)
                replies = []  # First correction forgets the answer; code refuses it without a review.
                if correction:
                    first["verify"][0]["observes"] = "기능 1의 결과를 직접 확인"
                    if len(correction["blocking"]) == 2:
                        first["id"] = "first"
                        first["verify"][0]["provider"] = {"work": "first"}
                        replies = [dict(finding=f["finding"], answer="직접 확인합니다.") for f in correction["blocking"]]
                answer = dict(works=[first, task(5, [first["id"]])], moves=[move], answers=replies)
        else:
            assert wid.endswith(".b7")
            second = task(2)
            second["verify"][0]["provider"] = {"file": "src/1.py"}
            answer = dict(works=[second, task(3, ["w2"])], moves=[], answers=[]) if node == "build_plan_draft" else {"findings": []}
        result = config.run_dir(params["effect_id"], root) / "answer.json"
        answer["summary"] = "계획 시험"

        def write_answer(_hc, _pane, text):
            if wid.endswith(".b2") and node == "build_plan_review" and not correction:
                if not result.exists():
                    result.write_bytes(canonical(dict(answer, findings=[dict(blocker, kind="invalid")])))
                    return
                assert "failed validation" in text
                repaired_review.append(True)
            result.write_bytes(canonical(answer))

        return await build_plan_method.run_turn(params, root=root, hc=scenario.fake_pane(write_answer))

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
        assert "spec-notes.json" not in files and "spec-notes.json" not in prompt  # the final review left no note
        assert prompt.count('"live": true') == 1 and '"AC-1-3": {"req": "REQ-1", "command": "test -f src/3.py", "live": true}' in prompt
        assert "기능 1을 제공한다" not in prompt and "기능 1을 제공한다" in files["requirements/REQ-1.md"]
        digest, plan = build_plan.load(root, PROJECT)
        assert await advance() == "소유자 발주를 기다립니다."
        before = build_plan.show(root, PROJECT, gh=github)
        assert "기준 3개" in before and "현장 확인 필요" in before and "의 Work:" not in before
        assert outline_note["problem"] in before
        record_property("show_before_go_ahead", before)
        build_plan.authorize(root, PROJECT, digest, "그 순서로 만들어 주세요.", gh=github)
        assert "b2 시작: 결과 1 상세 계획" in await advance()
        assert "b2" in await advance()  # never admit another Work while planning
        detail = await collect("pf.example.b2")
        assert detail["outcome"] == "complete" and detail["segments"] == 3
        assert [node for _, node, _ in turns[2:]] == ["build_plan_draft", "build_plan_review", "build_plan_draft",
                                                     "build_plan_draft", "build_plan_review"]
        assert repaired_review == [True]
        for t in (2, 3):
            assert json.loads(supplied(t)[1]["outline.json"])["notes"] == [outline_note]
        redraft, _ = supplied(4)
        assert "Recheck other criteria whose whole Verify is enabled by a correction" in redraft
        corrected, packet = supplied(6)
        feedback = json.loads(packet["correction.json"])
        assert feedback["baseline"]["blocking"] == [blocker] and len(feedback["answers"]) == 2
        assert "ONLY changes" in corrected
        shown = build_plan.show(root, PROJECT, gh=github)
        assert "이동 AC-1-2: 결과 1 → 2" in shown and "first: 기능 1" in shown and "발주 당시:" in shown
        assert general["problem"] in shown and note["problem"] in shown
        forged = dict(build_plan.draft(plan, build_plan.position(root, digest, plan)), objective="다른 목표")
        with pytest.raises(ValueError, match="초안"):
            admission.admit(forged, PROJECT, target=e.target, root=root, gh=github)
        assert "이동 AC-1-2: 결과 1 → 2" in await advance()
        assert not config.work_dir("pf.example.b3", root).exists()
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
        notes = admission.show("pf.example.b5", root=root)["receipt"]["resolution"]["planned"]["notes"]
        assert note in notes and outline_note not in notes
        assert dict(general, subject=None, reported_subject="general") in notes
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
        assert "동기화" in await advance(words="두 번째 결과 계획을 다시 해 주세요.")
    # Replace at the newly synchronized default tip, not the stopped planner's base.
    git(e.checkout, "reset", "--keep", tip)
    tip = git(e.checkout, "commit-tree", f"{tip}^{{tree}}", "-p", tip, "-m", "Another PR merged")
    git(e.checkout, "merge", "--ff-only", tip)
    async with furnace():
        assert "b7 시작" in await advance(words="두 번째 결과 계획을 다시 해 주세요.")
        result = await collect("pf.example.b7")
        assert result["outcome"] == "complete" and result["integration_head"] == tip
        assert supplied(8)[1]["target/src/1.py"] == git(e.checkout, "show", f"{tip}:src/1.py") + "\n"
        assert json.loads(supplied(7)[1]["outline.json"])["results"][1]["criteria"] == ["AC-1-3", "AC-1-2"]
        tip = git(e.checkout, "commit-tree", f"{tip}^{{tree}}", "-p", tip, "-m", "Merged before first code Work")
        assert "동기화" in await advance()
        git(e.checkout, "merge", "--ff-only", tip)
        for n in (8, 9):
            assert f"b{n} 시작" in await advance()
            assert (await collect(f"pf.example.b{n}"))["outcome"] == "complete"
        assert admission.show("pf.example.b8", root=root)["draft"]["input_references"][1]["commit"] == tip
        assert "결과 2 완료" in await advance()
        assert "결과 2 완료" in await advance()
    capsys.readouterr()
    assert build_plan.main(["show", PROJECT]) == 0
    shown = capsys.readouterr().out.strip()
    assert "결과 PR 1/2 병합" in shown and "확정된 구현 Work 4/4 완료" in shown
    # The test part of AC-1-3 is met by a Work; its real part stays open beside the held criterion.
    assert "기준 4/5 시험 환경에서 충족 · 2 병합 · 1 보류 · 1 실제 확인 남음" in shown
    assert "- 실제 확인 AC-1-3: 저장소에서 확인." in shown
    ended = [row.summary for row in scenario.notices if row.node == "workflow" and "남아 있습니다" in (row.summary or "")]
    assert ended and all("실제 환경 확인 1건" in row for row in ended)
    record_property("show", shown)

    req = e.specs / PROJECT / REQUIREMENTS
    req.write_text(req.read_text().replace("`$ test -f src/1.py`", "`$ test -r src/1.py`"))
    (req.parent / "기준/기준-1-01-rules.md").write_text(
        "---\ntags: [구조/기준]\n---\n# 기준-1-01: Rules\n\n기능은 작업 기록을 남깁니다.\n",
        encoding="utf-8",
    )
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


@pytest.mark.asyncio
async def test_stopped_detail_replacement_and_result_replan(example, fake_hc_cls, monkeypatch):
    async with await WorkflowEnvironment.start_time_skipping() as env:
        await exercise_replacements(example, env.client, fake_hc_cls, monkeypatch)


async def exercise_replacements(e, client, fake_hc_cls, monkeypatch):
    copy_core(e.root)
    pin = spec_with_works(e)
    base = git(e.checkout, "rev-parse", "HEAD")
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    plan = dict(outline(), project=PROJECT, pin=pin, target=e.target, github_repo="devrestain/example",
                base=base, plan_work="pf.example.b98", notes=[], goal="계획대로 구현")
    digest, proof = save_plan(e.root, plan)
    collected = build_plan.collected
    monkeypatch.setattr(build_plan, "collected", lambda root, wid: proof if wid == plan["plan_work"] else collected(root, wid))
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    monkeypatch.setattr(admission, "_gh", e.gh)

    async def no_experience(*_):
        pass

    monkeypatch.setattr("productforge.work._experience_trigger", no_experience)
    binding = replace(config.load_runtime_binding(e.op / "config/runtime-binding.json"),
                      address=client.service_client.config.target_host, namespace=client.namespace, task_queue="plan-replacement")
    scenario = PlannedBuild(e, "review_exhausted", fake_hc_cls)
    blocker = dict(subject="w1", kind="path", problem="첫 Work에 필요한 검증 파일이 없습니다.")
    old_work = dict(task(1), paths=["src/wrong.py"])
    observed = {}

    @activity.defn(name="build_plan_turn")
    async def turn(params):
        wid = params["work_id"]
        if wid.endswith(".b1"):
            raise RuntimeError("lost planning pane")
        correction = params.get("correction")
        if params["node"] == "build_plan_review":
            findings = [dict(blocker, problem=f"{blocker['problem']} {len(correction['blocking']) if correction else 0}")]
            answer = {"findings": findings if wid.endswith(".b2") else []}
        else:
            first = task(1) if wid.endswith(".b5") else old_work
            works = [first, task(2, ["w1"]), task(5, ["w2"])]
            answer = dict(works=works, moves=[], answers=[dict(finding=f["finding"], answer="보정 시험")
                                                          for f in correction["blocking"]] if correction else [])
        directory = config.run_dir(params["effect_id"], e.root)

        def write_answer(*_):
            index = dict(line.split("\t") for line in (directory / "references/index.tsv").read_text().splitlines())
            if "replacement.json" in index:
                observed[wid, params["node"]] = json.loads((directory / "references" / index["replacement.json"]).read_text())
            (directory / "answer.json").write_bytes(canonical(dict(answer, summary="계획 시험")))

        return await build_plan_method.run_turn(params, root=e.root, hc=scenario.fake_pane(write_answer))

    async def collect(number):
        run = _Work(f"pf.example.b{number}", 1, root=e.root)
        await client.get_workflow_handle(run.workflow_id).result()
        await run.collect(client)
        return collected(e.root, run.work_id)

    async def advance(**kwargs):
        return await build_plan.advance(e.root, PROJECT, gh=e.gh, client=client, binding=binding,
                                        temporal="/stub/temporal", **kwargs)

    build_plan.authorize(e.root, PROJECT, digest, "진행해 주세요.", gh=e.gh)
    async with work_worker(client, task_queue=config.project_task_queue(binding, PROJECT),
                           activities=[*scenario.activities, turn, build_plan_method.store]):
        assert "b1 시작" in await advance()
        assert (await collect(1))["outcome"] == "failed"
        assert actions._latest_run("pf.example.b1", e.root)["unresolved_effect_ids"]
        assert "b2 시작" in await advance(words="읽기 전용 계획을 다시 작성해 주세요.")
        rejected = await collect(2)
        assert rejected["outcome"] == "return_to_director" and rejected["segments"] == 3
        assert "실행 구간 한도" in rejected["summary"] and blocker["problem"] in rejected["summary"]
        words = "  검증 파일을 빠뜨리지 말아 주세요.\n"
        assert "b3 시작" in await advance(words=words)
        assert (await collect(3))["outcome"] == "complete"
        for node in ("build_plan_draft", "build_plan_review"):
            packet = observed["pf.example.b3", node]
            assert packet["owner_words"] == words
            assert packet["previous"]["proposal"]["works"][0] == old_work
            assert packet["previous"]["findings"] == [dict(blocker, problem=f"{blocker['problem']} 1")]
        assert "b4 시작" in await advance()
        assert (await collect(4))["outcome"] in {"failed", "return_to_director"}
        latest_run = actions._latest_run
        with monkeypatch.context() as patch:
            patch.setattr(actions, "_latest_run", lambda *a, **kw: dict(latest_run(*a, **kw), unresolved_effect_ids=["unknown"]))
            with pytest.raises(ValueError, match="확인되지 않은 효과"):
                await advance(words="잘못된 경로를 다시 계획해 주세요.", replan=True)
        words = "잘못된 경로를 다시 계획해 주세요."
        assert "b5 시작: 결과 1 상세 계획" in await advance(words=words, replan=True)
        assert (await collect(5))["outcome"] == "complete"
        packet = observed["pf.example.b5", "build_plan_draft"]
        assert packet["owner_words"] == words and packet["previous"]["works"][0] == old_work
        assert packet["stop"]["work"] == "pf.example.b4"
        assert build_plan.load(e.root, PROJECT) == (digest, plan)
        assert "b6 시작: w1" in await advance()
        marker = admission.show("pf.example.b6", root=e.root)["receipt"]["resolution"]["planned"]
        assert marker["paths"] == ["src/1.py"] and "replacement" not in marker
        stopped = await collect(6)  # every review fails; nothing was merged, so it does not start over by itself
        assert stopped["outcome"] == "return_to_director" and stopped["segments"] == 1
        report = build_plan.stop_report(e.root, "pf.example.b6")
        assert not report["unreadable"] and report["findings"] and [gap["criterion_id"] for gap in report["gaps"]] == ["ac-1-1"]
        for prompts in (build_method.segment_dir("pf.example.b6", 1, 1, e.root) / "compose/prompts",
                        config.run_dir("pf.example.b6.r1.s1.task1.n1", e.root) / "prompts",
                        config.run_dir("pf.example.b6.r1.s1.review1.n2", e.root) / "prompts"):
            prompt = "".join(path.read_text() for path in prompts.glob("*.md"))
            assert "## Owned by later Works" in prompt and "w2" in prompt and "다음 결과" in prompt
            assert '"needs_from_this_work": []' in prompt.replace('\\"', '"')
        folder = config.work_dir("pf.example.b6", e.root) / "artifacts"
        journal = json.loads((folder / "pf.example.b6.r1.s1.progress.r1.json").read_text())
        last = [row for row in journal["effects"] if row["handler"] == "review"][-1]
        artifact = work_records.artifact_path("pf.example.b6", last["result_reference"], e.root)
        kept = artifact.rename(artifact.with_suffix(".kept"))
        partial = build_plan.stop_report(e.root, "pf.example.b6")
        assert partial["unreadable"] and partial["gaps"] == report["gaps"]
        kept.rename(artifact)
        pins, require_pin = [], build_plan.require_pin
        monkeypatch.setattr(build_plan, "require_pin", lambda root, row, *a: (pins.append(set(row)), require_pin(root, row, *a))[1])
        scenario.case = "repeat"  # it merges, but the evaluator keeps finding the gap
        words = "검토 지적을 먼저 반영해 주세요."
        assert "b7 시작: w1" in await advance(words=words)
        merged = await collect(7)
        assert merged["outcome"] == "return_to_director" and merged["segments"] == 2
        assert pins.count({"project", "pin"}) == 2  # after the lock, and again before the continuation
        prompt = (build_method.segment_dir("pf.example.b7", 1, 1, e.root) / "compose/prompts/build_graph_v1_r1.md").read_text()
        assert words in prompt and json.dumps(report["findings"][0]["text"], ensure_ascii=False) in prompt
        git(e.checkout, "update-ref", "refs/productforge/stopped/pf.example.b7", "HEAD")
        git(e.checkout, "reset", "-q", "--keep", base)
        scenario.case = "single"
        assert "b8 시작: w1" in await advance(words="합친 뒤 남은 문제를 고쳐 주세요.")
        assert (await collect(8))["outcome"] == "complete"
        with pytest.raises(ValueError, match="하나도 완료되지 않은"):
            await advance(words="이 결과를 다시 계획해 주세요.", replan=True)
