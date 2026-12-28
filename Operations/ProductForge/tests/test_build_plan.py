from copy import deepcopy

import pytest

from operationkit import core
from operationkit.canonical import canonical
from productforge import admission, build_plan, modes, schemas, work_activities, work_records
from productforge.models import WorkRunInput
from test_admission import PROJECT, example, git
from test_work_records import copy_core


def proposal():
    def task(n, after=()):
        return {"id": f"w{n}", "goal": f"기능 {n}", "paths": [f"src/{n}.py"], "after": list(after),
                "verify": [{"criterion": f"AC-1-{n}", "kinds": ["repository"], "observes": "출력을 확인",
                            "provider": {"work": f"w{n}"}}]}
    return {"results": [{"title": "첫 결과", "works": [task(1), task(2, ["w1"])]},
                        {"title": "다음 결과", "works": [task(3, ["w2"])]}],
            "held": [{"criterion": "AC-1-4", "reason": "현장 확인 필요", "kinds": ["live"]}]}


@pytest.mark.parametrize("defect", [None, "missing", "duplicate", "unknown", "dependency", "provider", "path", "file", "size"])
def test_partition(example, defect):
    copy_core(example.root)
    plan = dict(proposal(), project=PROJECT, target=example.target, base=git(example.checkout, "rev-parse", "HEAD"),
                pin=f"Specs@{example.pin}")
    acs = {f"AC-1-{n}": {"id": f"AC-1-{n}", "text": "기준", "verify": "검증"} for n in range(1, 5)}
    first, second = plan["results"][0]["works"]
    if defect == "size":
        for n in range(5, 65):
            cid = f"AC-1-{n}"
            acs[cid] = dict(acs["AC-1-1"], id=cid)
            first["verify"].append(dict(first["verify"][0], criterion=cid))
    elif defect:
        changes = {"missing": lambda: plan["held"].clear(), "duplicate": lambda: first["verify"].extend(second["verify"]),
                   "unknown": lambda: first["verify"][0].update(criterion="AC-1-7"),
                   "dependency": lambda: first["after"].append("w2"),
                   "provider": lambda: first["verify"][0].update(provider={"work": "w2"}),
                   "path": lambda: first["paths"].append("../elsewhere"),
                   "file": lambda: first["verify"][0].update(provider={"file": "absent.py"})}
        changes[defect]()
    schemas.validate_node_result("build_plan_draft", dict(summary="계획", **{k: plan[k] for k in ("results", "held")}))
    assert bool(build_plan.partition(plan, acs, example.root)) == bool(defect)


def test_partition_reports_every_defect_and_the_stated_capacity(example):
    copy_core(example.root)
    e = example
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    specs, target = e.draft["input_references"]
    base = git(e.checkout, "rev-parse", "HEAD")
    planning = admission.admit(build_plan.request("만들어 주세요", specs, dict(target, commit=base)), PROJECT,
                               target=e.target, root=e.root, gh=e.gh)["work_id"]
    spec = admission.show(planning, root=e.root)["workspec"]
    acs = {f"AC-1-{n}": {"id": f"AC-1-{n}", "text": "기준", "verify": "검증"} for n in range(10, 60)}
    limit = build_plan.capacity(e.root, PROJECT, spec, acs)
    assert 1 < limit < len(acs)

    def plan(size):
        ids = list(acs)
        works = [{"id": f"w{i}", "goal": "기능", "paths": [f"src/{i}.py"], "after": [],
                  "verify": [{"criterion": cid, "kinds": ["repository"], "observes": "출력", "provider": {"work": f"w{i}"}}
                             for cid in ids[i:i + size]]} for i in range(0, len(ids), size)]
        return {"results": [{"title": "결과", "works": works}], "held": [], "project": PROJECT, "target": e.target,
                "base": base, "pin": f"Specs@{e.pin}"}

    assert build_plan.partition(plan(limit), acs, e.root) == []
    broken = plan(limit + 1)
    first, second = broken["results"][0]["works"][:2]
    first["paths"] = ["../outside"]
    second["verify"][0]["provider"] = {"file": "absent.py"}
    missing = second["verify"].pop()["criterion"]
    errors = build_plan.partition(broken, acs, e.root)
    assert [row.partition(":")[0] for row in errors[:3]] == [first["id"], first["id"], second["id"]]
    assert "split off the last 1" in errors[1] and "absent.py" in errors[2]
    assert errors[-1] == f"Missing criteria: {missing}"


@pytest.mark.parametrize("constraints", [None, '{"change_level":"new"}', '{"change_level":"detail"}', '{"change_level":"outline"}',
                                         '{"change_level":"none"}', '{"change_level":"none","max_tasks":2}'])
def test_only_a_single_task_fix_needs_no_plan(example, constraints):
    e = example
    draft = {key: value for key, value in e.draft.items() if key != "constraints"}
    with pytest.raises(ValueError, match="authorized plan reference"):
        admission.admit(dict(draft, **({"constraints": constraints} if constraints else {})), PROJECT, root=e.root, target=e.target, gh=e.gh)
    assert admission.admit(e.draft, PROJECT, root=e.root, target=e.target, gh=e.gh)["work_id"]


@pytest.mark.asyncio
async def test_registered_plan_admission(example):
    e = example
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    specs, target = e.draft["input_references"]
    draft = build_plan.request("만들어 주세요", specs, dict(target, commit=git(e.checkout, "rev-parse", "HEAD")))
    result = admission.admit(draft, PROJECT, target=e.target, root=e.root, gh=e.gh)
    loaded = await work_activities.run_load_admission(WorkRunInput(result["work_id"], 1), root=e.root)
    assert loaded["target"]["require_exact_base"]
    assert loaded["definition"]["method"] == {"method_id": "build_plan", "method_version": 1}
    assert loaded["definition"]["candidate_executors"][0]["role_id"] == "build_manager"
    assert loaded["definition"]["evaluator_role"] == "build_eval"
    forged = deepcopy(draft)
    forged["continuation_policy"]["max_segments"] += 1
    with pytest.raises(ValueError, match="fixed BUILD planning draft"):
        admission.admit(forged, PROJECT, target=e.target, root=e.root, gh=e.gh)


def test_pre_final_review_approval_is_not_a_build_pin(example):
    e = example
    git(e.specs, "rm", "--cached", f"{PROJECT}/cycles/C-1.md")
    tree = git(e.specs, "write-tree")
    pin = git(e.specs, "commit-tree", tree, "-p", e.main, "-m", "Old-style spec without review")
    git(e.specs, "update-ref", "refs/heads/main", pin)
    e.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    with pytest.raises(ValueError, match="converged Cycle"):
        admission.admit(e.draft, PROJECT, root=e.root, target=e.target, gh=e.gh)


@pytest.fixture
def saved_plan(example, monkeypatch):
    e = example
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    plan = dict(proposal(), project=PROJECT, pin=f"Specs@{e.pin}", target=e.target, github_repo="devrestain/example",
                base=git(e.checkout, "rev-parse", "HEAD"), plan_work="pf.example.b98", version=1)
    plan["results"] = [{"title": "첫 결과", "works": plan["results"][0]["works"][:1]}]
    plan["held"] = []
    digest = core.core_digest(plan)
    work_records.publish_json(build_plan.plan_path(e.root, PROJECT, digest), canonical(plan))
    monkeypatch.setattr(build_plan, "collected", lambda _root, work_id: (
        dict(outcome="complete", build_plan_digest=digest, integration_head=plan["base"]) if work_id == plan["plan_work"] else None))
    return digest, plan


def test_only_a_collected_plan_is_current(example, saved_plan, monkeypatch):
    e = example
    digest, plan = saved_plan
    build_plan.authorize(e.root, PROJECT, digest, "진행해 주세요.", gh=e.gh)
    newer = dict(plan, plan_work="pf.example.b99")
    work_records.publish_json(build_plan.plan_path(e.root, PROJECT, core.core_digest(newer)), canonical(newer))
    monkeypatch.setattr(admission, "_gh", e.gh)

    def mode():
        return modes.derive_mode(e.specs, PROJECT, spec_pr={"state": "merged", "draft": False, "approved": True}, root=e.root)

    assert build_plan.load(e.root, PROJECT)[0] == digest
    assert mode()["mode"] == "BUILD"
    # A finished plan does not turn a later approved specification into a build request.
    with monkeypatch.context() as patched:
        patched.setattr(build_plan, "position", lambda *_: dict(action="done", done={"w1": "b1"}, merged=1, met=[], merged_criteria=[]))
        patched.setattr(build_plan, "current_pin", lambda *_: "Specs@" + "a" * 40)
        assert mode()["mode"] == "APPROVED"
    monkeypatch.setattr(build_plan, "collected", lambda *_: None)
    assert mode()["mode"] == "APPROVED"


def test_authorize_cli_takes_project_then_digest(example, saved_plan, monkeypatch, capsys):
    digest, _ = saved_plan
    words = "이 계획대로 만들어 주세요.\n"
    path = example.root / "owner-words.txt"
    path.write_text(words, encoding="utf-8")
    monkeypatch.setattr(build_plan.config, "repo_root", lambda: example.root)
    monkeypatch.setattr(admission, "_gh", example.gh)

    assert build_plan.main(["authorize", PROJECT, digest, "--words-file", str(path)]) == 0
    assert words.strip() in capsys.readouterr().out
    assert build_plan.authorization(example.root, digest, saved_plan[1])["owner_words"] == words


def test_owner_go_ahead_and_exact_draft(example, saved_plan):
    e = example
    digest, plan = saved_plan
    draft = build_plan.draft(plan, "w1", plan["base"], {})
    def submit(row):
        return admission.admit(row, PROJECT, root=e.root, target=e.target, gh=e.gh)

    with pytest.raises(ValueError, match="발주 전"):
        submit(draft)
    assert "소유자 확인을 기다립니다" in build_plan.show(e.root, PROJECT, gh=e.gh)
    record = build_plan.authorize(e.root, PROJECT, digest, "  이대로 만들어 주세요.\n", gh=e.gh)
    assert record["owner_words"] == "  이대로 만들어 주세요.\n"
    assert record["pin"] == plan["pin"] and record["base"] == plan["base"]
    with pytest.raises(ValueError, match="overwrite"):
        build_plan.authorize(e.root, PROJECT, digest, "다시", gh=e.gh)
    with pytest.raises(ValueError, match="초안"):
        submit(dict(draft, objective="다른 목표"))
    git(e.checkout, "remote", "set-url", "origin", "https://github.com/devRestain/other.git")
    with pytest.raises(ValueError, match="대상 저장소가 바뀌었습니다"):
        submit(draft)
    git(e.checkout, "remote", "set-url", "origin", "https://github.com/devRestain/example.git")
    wid = submit(draft)["work_id"]
    assert admission.show(wid, root=e.root)["receipt"]["resolution"]["planned"]["digest"] == digest
    with pytest.raises(ValueError, match="이미 접수"):
        submit(draft)
