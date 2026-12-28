from copy import deepcopy

import pytest

from productforge import acceptance, admission, build_plan, schemas, work_activities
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
    if defect:
        with pytest.raises(ValueError):
            build_plan.partition(plan, acs, example.root)
    else:
        build_plan.partition(plan, acs, example.root)


@pytest.mark.asyncio
async def test_registered_plan_admission(example):
    e = example
    draft = build_plan.request("만들어 주세요", *e.draft["input_references"])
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
