from copy import deepcopy

import pytest

from operationkit import core
from operationkit.canonical import canonical
from productforge import admission, build_plan, modes, work_activities, work_records
from productforge.models import WorkRunInput
from test_admission import PROJECT, example, git
from test_work_records import copy_core


def outline():
    return {"results": [{"title": "첫 결과", "deliverable": "기능 1·2·5 사용", "criteria": ["AC-1-1", "AC-1-2", "AC-1-5"]},
                        {"title": "다음 결과", "deliverable": "기능 3 사용", "criteria": ["AC-1-3"]}],
            "held": [{"criterion": "AC-1-4", "reason": "현장 확인 필요", "kinds": ["live", "isolated"]}]}


def task(n, after=()):
    return {"id": f"w{n}", "goal": f"기능 {n}", "paths": [f"src/{n}.py"], "after": list(after),
            "verify": [{"criterion": f"AC-1-{n}", "kinds": ["repository"], "observes": "출력을 확인",
                        "provider": {"work": f"w{n}"}}]}


def acs(ids):
    return {cid: {"id": cid, "text": "기준", "verify": "검증"} for cid in ids}


@pytest.mark.parametrize("defect", [None, "missing", "duplicate", "unknown", "held"])
def test_outline_checks(defect):
    plan = outline()
    row = plan["results"][0]["criteria"]
    if defect:
        {"missing": row.pop, "duplicate": lambda: row.append("AC-1-4"), "unknown": lambda: row.append("AC-1-6"),
         "held": lambda: plan["held"][0].update(kinds=["isolated"])}[defect]()
    assert bool(build_plan.outline_errors(plan, acs(f"AC-1-{n}" for n in range(1, 6)))) == bool(defect)


def test_a_criterion_with_a_test_part_is_allocated_and_never_held():
    criteria = acs(f"AC-1-{n}" for n in range(1, 6))
    criteria["AC-1-4"]["live"] = "실물로 확인"
    plan = outline()
    assert build_plan.outline_errors(plan, criteria) == [
        "AC-1-4: 시험 환경에서 확인할 부분이 있으므로 결과에 배정해야 합니다. 실제 환경 부분은 코드가 따로 남깁니다."]
    plan["results"][1]["criteria"].append(plan["held"].pop()["criterion"])
    assert build_plan.outline_errors(plan, criteria) == []


@pytest.mark.parametrize("defect", [None, "early", "outside", "last", "other", "held", "duplicate", "dependency", "provider", "path", "file", "size"])
def test_detail_checks(example, defect):
    copy_core(example.root)
    plan = dict(outline(), project=PROJECT, target=example.target, pin=f"Specs@{example.pin}")
    criteria = acs(plan["results"][0]["criteria"])
    first, second = task(1), task(2, ["w1"])
    move = {"criterion": "AC-1-5", "to": 2, "reason": "다음 기능과 함께만 검증 가능"}
    detail = dict(works=[first, second], moves=[move], result=1, base=git(example.checkout, "rev-parse", "HEAD"))
    if defect == "size":
        for n in range(6, 66):
            cid = f"AC-1-{n}"
            criteria[cid] = dict(criteria["AC-1-1"], id=cid)
            first["verify"].append(dict(first["verify"][0], criterion=cid))
    elif defect:
        {"early": lambda: move.update(to=1), "outside": lambda: move.update(to=3), "last": lambda: detail.update(result=2),
         "other": lambda: move.update(criterion="AC-1-3"), "held": lambda: move.update(criterion="AC-1-4"),
         "duplicate": lambda: first["verify"].extend(second["verify"]), "dependency": lambda: first["after"].append("w2"),
         "provider": lambda: first["verify"][0].update(provider={"work": "w2"}), "path": lambda: first["paths"].append("../elsewhere"),
         "file": lambda: first["verify"][0].update(provider={"file": "absent.py"})}[defect]()
    assert bool(build_plan.detail_errors(plan, detail, criteria, example.root)) == bool(defect)


def test_detail_reports_all_defects_and_capacity(example):
    copy_core(example.root)
    e = example
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    specs, target = e.draft["input_references"]
    base = git(e.checkout, "rev-parse", "HEAD")
    planning = admission.admit(build_plan.request("만들어 주세요", specs, dict(target, commit=base)), PROJECT,
                               target=e.target, root=e.root, gh=e.gh)["work_id"]
    spec = admission.show(planning, root=e.root)["workspec"]
    criteria = acs(f"AC-1-{n}" for n in range(10, 60))
    limit = build_plan.capacity(e.root, PROJECT, spec, criteria)
    assert 1 < limit < len(criteria)
    plan = {"results": [{"title": "결과", "criteria": list(criteria)}], "project": PROJECT, "target": e.target, "pin": f"Specs@{e.pin}"}

    def detail(size):
        ids = list(criteria)
        return dict(result=1, base=base, moves=[], works=[dict(task(i), verify=[dict(task(i)["verify"][0], criterion=cid)
                    for cid in ids[i:i + size]]) for i in range(0, len(ids), size)])

    assert build_plan.detail_errors(plan, detail(limit), criteria, e.root) == []
    broken = detail(limit + 1)
    first, second = broken["works"][:2]
    first["paths"] = ["../outside"]
    second["verify"][0]["provider"] = {"file": "absent.py"}
    missing = second["verify"].pop()["criterion"]
    errors = build_plan.detail_errors(plan, broken, criteria, e.root)
    assert errors[0] == f"누락 기준: {missing}"
    assert [row.partition(":")[0] for row in errors[1:4]] == [first["id"], first["id"], second["id"]]
    assert "split off the last 1" in errors[2] and "absent.py" in errors[3]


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
    assert loaded["definition"]["method"] == {"method_id": "build_plan", "method_version": 2}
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


def save_plan(root, plan, *, detail=False):
    digest = core.core_digest(plan)
    work_records.publish_json(build_plan.plan_path(root, PROJECT, digest, detail=detail), canonical(plan))
    return digest, dict(outcome="complete", build_plan_digest=digest, integration_head=plan["base"])


@pytest.fixture
def saved_plan(example, monkeypatch):
    e = example
    git(e.checkout, "remote", "add", "origin", "https://github.com/devRestain/example.git")
    plan = dict(results=[dict(outline()["results"][0], criteria=["AC-1-1"])], held=[], notes=[], goal="만들어 주세요",
                project=PROJECT, pin=f"Specs@{e.pin}", target=e.target, github_repo="devrestain/example",
                base=git(e.checkout, "rev-parse", "HEAD"), plan_work="pf.example.b98")
    digest, proof = save_plan(e.root, plan)
    monkeypatch.setattr(build_plan, "collected", lambda _root, wid: proof if wid == plan["plan_work"] else None)
    return digest, plan


def test_only_a_collected_outline_is_current(example, saved_plan, monkeypatch):
    e = example
    digest, plan = saved_plan
    build_plan.authorize(e.root, PROJECT, digest, "진행해 주세요.", gh=e.gh)
    save_plan(e.root, dict(plan, plan_work="pf.example.b99"))
    monkeypatch.setattr(admission, "_gh", e.gh)

    def mode():
        return modes.derive_mode(e.specs, PROJECT, spec_pr={"state": "merged", "draft": False, "approved": True}, root=e.root)

    assert build_plan.load(e.root, PROJECT)[0] == digest
    assert mode()["mode"] == "BUILD"
    with monkeypatch.context() as patched:
        patched.setattr(build_plan, "position", lambda *_: dict(action="done", done={}, merged=1, met=[], merged_criteria=[],
                             works=[], works_total=1, allocation=[["AC-1-1"]], moves=[]))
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


@pytest.mark.asyncio
async def test_detail_requires_owner_go_ahead_and_exact_draft(example, saved_plan):
    e = example
    digest, plan = saved_plan
    state = build_plan.position(e.root, digest, plan)
    draft = build_plan.draft(plan, state)

    def submit(row):
        return admission.admit(row, PROJECT, root=e.root, target=e.target, gh=e.gh)

    with pytest.raises(ValueError, match="발주 전"):
        submit(draft)
    shown = build_plan.show(e.root, PROJECT, gh=e.gh)
    assert "기준 1개" in shown and "소유자 확인을 기다립니다" in shown and "의 Work:" not in shown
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
    loaded = await work_activities.run_load_admission(WorkRunInput(wid, 1), root=e.root)
    assert loaded["target"]["plan_pin"] == record["pin"] and loaded["target"]["require_exact_base"]
    marker = admission.show(wid, root=e.root)["receipt"]["resolution"]["planned"]
    assert marker["digest"] == digest and marker["planning"]["result"] == 1
    with pytest.raises(ValueError, match="이미 접수"):
        submit(draft)


def test_a_new_base_may_not_carry_any_merge_of_a_stopped_work(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@example.invalid", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(name):
        git("commit", "-q", "--allow-empty", "-m", name)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    start = commit("start")
    git("checkout", "-q", "-b", "task")
    task = commit("task")
    git("checkout", "-q", start)
    git("merge", "-q", "--no-ff", "-m", "first merge", "task")
    first, last = git("rev-parse", "HEAD"), commit("last merge")
    git("checkout", "-q", first)
    synced = commit("default branch after only the first merge")
    git("checkout", "-q", start)
    clean = commit("default branch without the Work")
    assert build_plan.carries(tmp_path, start, last, synced)
    assert build_plan.carries(tmp_path, start, last, task)  # the task's own commit, merged without the Work
    assert not build_plan.carries(tmp_path, start, last, clean)


def test_later_work_names_what_it_needs_and_follows_every_move(monkeypatch, tmp_path):
    first, second = task(1), task(2, ["w1"])
    second["verify"][0]["provider"] = {"work": "w1"}
    plan = {"results": [{"title": t, "criteria": []} for t in ("앞 결과", "이번 결과", "뒤 결과")]}
    now = dict(result=2, works=[first, second], detail="sha256:d", allocation=[[], ["AC-1-1", "AC-1-2"], ["AC-9-9"]])
    monkeypatch.setattr(build_plan, "load", lambda *_: ("sha256:o", plan))
    monkeypatch.setattr(build_plan, "position", lambda *_: now)
    planned = {"digest": "sha256:o", "detail": "sha256:d", "id": "r2-w1"}
    text = build_plan.later_work(tmp_path, "example", planned)
    assert '"observes": "출력을 확인"' in text  # the later Work's check relies on what w1 builds
    assert "AC-9-9" in text and "앞 결과" not in text  # moved there by an earlier result
    with pytest.raises(ValueError, match="현재 위치"):
        build_plan.later_work(tmp_path, "example", dict(planned, detail="sha256:x"))
    now.update(result=3, works=[first])
    assert build_plan.later_work(tmp_path, "example", dict(planned, id="r3-w1")) == ""


@pytest.mark.parametrize("verdict,severity,valid", [
    ("fail", "low", False), ("fail", "medium", True), ("pass", "low", True), ("pass", "high", False)])
def test_only_high_and_medium_findings_fail_a_build_review(verdict, severity, valid):
    from productforge.schemas import validate_node_result

    row = dict(summary="검토", verdict=verdict, needs_spec=False, questions=[],
               findings=[dict(severity=severity, requirement="REQ-1", text="지적")])
    if valid:
        validate_node_result("build_review", row)
    else:
        with pytest.raises(ValueError, match="high or medium"):
            validate_node_result("build_review", row)
