"""Stops and repeats of one planned BUILD: disposable Temporal, real WorkRun and Git, fake panes and GitHub."""
from dataclasses import replace
from datetime import timedelta

import pytest
from productforge import admission, build_plan, config
from productforge.work import _Work
from test_admission import PROJECT, REQUIREMENTS, example, git
from test_build_plan import outline, save_plan, task
from test_build_plan_workflow import PlannedBuild, approve_tree, spec_with_works
from test_work_records import copy_core
from test_work_workflow import temporal_env, work_worker


@pytest.mark.asyncio(loop_scope="module")
async def test_planned_recovery(example, temporal_env, fake_hc_cls, monkeypatch):
    e, root, checkout = example, example.root, example.checkout
    copy_core(root)
    pin, base = spec_with_works(e), git(checkout, "rev-parse", "HEAD")
    git(checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    monkeypatch.setattr(config, "repo_root", lambda: root)

    async def no_experience(*args, **kwargs):
        pass

    monkeypatch.setattr("productforge.work._experience_trigger", no_experience)
    client = temporal_env.client
    binding = replace(config.load_runtime_binding(e.op / "config/runtime-binding.json"),
                      address=client.service_client.config.target_host, namespace=client.namespace, task_queue="recovery-test")
    scenario = PlannedBuild(e, "no_continuation", fake_hc_cls)
    api = "repos/devrestain/example"
    pulls, tip, unread, behind = [], None, 0, 0

    def github(*args):
        nonlocal unread, behind
        if unread:
            unread -= 1
            raise admission.Unobserved("gh could not verify GitHub facts (exit 1)")
        if behind and args[-1].endswith("SpecHub/branches/main"):
            behind -= 1
            return {"name": "main", "commit": {"sha": "f" * 40}}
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
    plan = dict(outline(), project=PROJECT, pin=pin, target=e.target, github_repo="devrestain/example",
                base=base, plan_work="pf.example.b98", version=2, notes=[], goal="계획대로 구현")
    plan["results"][0]["criteria"].remove("AC-1-5")
    plan["results"][1]["criteria"].append("AC-1-5")
    digest, outline_proof = save_plan(root, plan)
    proofs = {plan["plan_work"]: outline_proof}
    collected = build_plan.collected
    monkeypatch.setattr(build_plan, "collected", lambda base_root, wid: proofs[wid] if wid in proofs else collected(base_root, wid))
    build_plan.authorize(root, PROJECT, digest, "진행해 주세요.", gh=github)
    planned = build_plan.position(root, digest, plan)
    detail_id = admission.admit(build_plan.draft(plan, planned), PROJECT, root=root, target=e.target,
                                gh=github, work_id="pf.example.b97")["work_id"]
    _, proofs[detail_id] = save_plan(root, dict(outline=digest, base=base, result=1, project=PROJECT, plan_work=detail_id,
                                               moves=[], notes=[], works=[task(1), task(2, ["w1"])]), detail=True)

    def furnace():
        return work_worker(client, task_queue=config.project_task_queue(binding, PROJECT), activities=scenario.activities)

    async def collect(wid):
        run = _Work(wid, 1, root=root)
        await client.get_workflow_handle(run.workflow_id).result()
        await run.collect(client)
        return collected(root, wid)

    async def advance(**kwargs):
        return await build_plan.advance(root, PROJECT, **{"gh": github, "client": client, "binding": binding, "temporal": "/stub/temporal", **kwargs})

    # A Work that integrated commits and then missed its criterion reports that reason, and
    # can be replaced once the owner-approved reset has kept its tip and restored the recorded head.
    async with furnace():
        assert "b1 시작" in await advance()
        stopped = await collect("pf.example.b1")
    assert stopped["outcome"] == "return_to_director" and stopped["integration_head"] != base
    message = await advance()
    assert stopped["summary"] in message and base in message
    assert stopped["summary"] in build_plan.show(root, PROJECT, gh=github)
    with pytest.raises(ValueError, match="정확한 HEAD"):
        await advance(words="다시 해 주세요.")
    git(checkout, "update-ref", "refs/productforge/stopped/pf.example.b1", "HEAD", "")
    git(checkout, "reset", "--keep", base)
    scenario.case = "single"
    assert "b2 시작" in await advance(words="다시 해 주세요.")

    # An unreadable GitHub and a local Specs main that is behind are waits, not failures of the Work.
    unread, behind = 4, 2
    async with furnace():
        await temporal_env.sleep(timedelta(minutes=10))  # the retries' backoff
        assert (await collect("pf.example.b2"))["outcome"] == "complete"
        assert (unread, behind) == (0, 0)
        assert "b3 시작" in await advance()
        assert (await collect("pf.example.b3"))["outcome"] == "complete"

    # Publication moves the work branch to the stream's merge commit; advance stays repeatable.
    head = git(checkout, "rev-parse", "HEAD")
    tree = f"{head}^{{tree}}"
    assert "지금 PR 하나" in await advance()
    stream = git(checkout, "commit-tree", tree, "-p", base, "-p", head, "-m", "Merge the work branch into its stream")
    git(checkout, "merge", "--ff-only", stream)
    assert "지금 PR 하나" in await advance()
    pulls.append({"number": 1, "draft": False, "state": "open", "merged": False, "head": {"sha": stream},
                  "base": {"ref": "main", "repo": {"full_name": "devRestain/example"}}, "body": build_plan.pr_marker(digest, 1)})
    assert "소유자 병합을 기다립니다" in await advance()
    other = git(checkout, "commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "Another Operation")
    merge = tip = git(checkout, "commit-tree", tree, "-p", other, "-p", stream, "-m", "Owner merge")
    pulls[0].update(state="closed", merged=True, merged_by={"login": "devRestain", "type": "User"}, merge_commit_sha=merge)
    assert "동기화해 주세요" in await advance()
    git(checkout, "merge", "--ff-only", merge)
    tip = git(checkout, "commit-tree", tree, "-p", merge, "-m", "Another merge after the sync")
    assert "동기화해 주세요" in await advance()
    git(checkout, "merge", "--ff-only", tip)

    # The start fails after the merge was recorded, and main moves on before the next attempt.
    with pytest.raises(RuntimeError):
        await advance(client=None, binding=replace(binding, address="127.0.0.1:1"))
    recorded = admission._read(build_plan.merge_path(root, PROJECT, digest, 1))
    assert recorded["synchronized_head"] == tip
    tip = git(checkout, "commit-tree", tree, "-p", tip, "-m", "Yet another merge")
    git(checkout, "merge", "--ff-only", tip)
    assert "b4 시작" in await advance()
    assert build_plan.position(root, digest, plan)["head"] == tip

    # A different approved specification still ends the Work at once.
    req = e.specs / PROJECT / REQUIREMENTS
    req.write_text(req.read_text().replace("기능 3을", "새 기능 3을"))
    approve_tree(e)
    async with furnace():
        stale = await collect("pf.example.b4")
    assert stale["outcome"] == "failed" and stale["segments"] == 0 and build_plan.STALE in stale["summary"]
