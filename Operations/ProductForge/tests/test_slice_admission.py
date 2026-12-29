"""Q1 fixtures: pinned plans, exact Admission, readiness and authority intent."""

from copy import deepcopy
import json
import shutil

import pytest

from productforge import admission, config, gate, modes, slice_plan, source_pin, spec_admission, spec_layout, spec_references, specs, status, work_activities
from productforge.spec_feature_graph import OutlineCheckInput
from productforge.spec_v2_activities import outline_check_activity
from test_admission import PROJECT, FakeGh, admit, example, git, init
from test_spec_admission import _commit, _direction, _draft, _put, spec_project
from test_specs import (
    DOCUMENTS,
    SAVE_DOC_PATH,
    SAVE_REQ_200_PATH,
    SEARCH_DOC_PATH,
    SEARCH_REQ_100_PATH,
    cycle_record,
    question,
    snapshot,
)

REPO = "devRestain/AgentFabric"
COMPONENT = "Operations/Example"
SEARCH_DOC = f"spec/{SEARCH_DOC_PATH}"
SAVE_DOC = f"spec/{SAVE_DOC_PATH}"
REQS = f"spec/{SEARCH_REQ_100_PATH}"
DECISION = ("---\nstatus: accepted\ncontext: 선택\ndecision: 저장 방식을 바꿉니다.\nconsequences: 반영\n"
            "source_question: ../questions/Q-1.md\n---\n")
LOCATOR = {"path": f"{COMPONENT}/SPEC.md", "section": "Search"}


def _json_section(heading, value):
    return f"\n## {heading}\n```json\n{json.dumps(value, ensure_ascii=False, indent=2)}\n```\n"


def _direction_plan(checkout, n, plan, *, state="confirmed"):
    _direction(checkout, n, "outline_revise", state)
    path = checkout / PROJECT / f"directions/D-{n}.md"
    path.write_text(path.read_text() + _json_section("Slice plan", plan))


def _plan(commit, *, first=False):
    return {
        "slice_id": "D-3", "source": {"repo": REPO, "component_root": COMPONENT, "commit": commit, "read_roots": []},
        "change": [{"feature": "search", "description": "Change search carefully, according to the owner. " * 12}],
        "preserve": [{"feature": "save-note", "invariant": "Save still writes a note.",
                      "evidence": {"path": f"{COMPONENT}/SPEC.md", "section": "Save"}, "requirements": ["REQ-100"]}],
        "exclude": ["Unrelated indexing changes"], "edited_features": ["search"], "verify_only_features": ["save-note"],
        "transfers": {}, "spec_scope": {"mode": "focused", "edits": [] if first else [
            {"path": REQS, "start": 3, "end": 4, "issue": "Change search"}],
            "verify": {} if first else {"search": "New outcome and neighbor preservation"}},
        "spec_adds": [], "target_paths": [f"{COMPONENT}/SPEC.md", f"{COMPONENT}/src/example.py"],
    }


def _amendment(commit, **updates):
    """A later plan of the same slice without Outline changes."""
    plan = _plan(commit)
    plan["spec_scope"]["edits"] = []
    return {**plan, **updates}


def _write_opted(checkout, *, intent="target", neighbor=True):
    shutil.rmtree(checkout / PROJECT / "spec", ignore_errors=True)
    for name, body in DOCUMENTS.items():
        if name == SAVE_REQ_200_PATH:
            continue
        if not neighbor and name.startswith("features/2-메모-저장/"):
            continue
        if not neighbor and name == "Outline.md":
            body = "\n".join(line for line in body.splitlines() if "2-메모-저장" not in line) + "\n"
            body = body.replace("\n## 2. 메모 저장\n\n기능 2가 새 메모를 보관합니다.\n", "")
        if not neighbor and name == SEARCH_REQ_100_PATH:
            body = body.replace("[저장](../2-메모-저장/2-메모-저장.md)한 ", "")
        if name == SEARCH_DOC_PATH:
            body = body.replace("tags: [층/기능]", f"authority: {intent}\ntags: [층/기능]")
            body += _json_section("Target locator", LOCATOR)
        elif name == SEARCH_REQ_100_PATH and intent == "target":
            body = body.replace("근거: Outline 1장\n", "근거: Outline 1장\n\n## Change contract\n\nThis review covers only the current slice.\n")
        elif name == SAVE_DOC_PATH:
            body = body.replace("tags: [층/기능]", "authority: target\ntags: [층/기능]")
            body = body.replace("- [REQ-200: 저장](REQ-200-저장.md)", "기존 동작을 그대로 유지합니다.")
            body += _json_section("Target locator", {**LOCATOR, "section": "Save"})
        _put(checkout, f"spec/{name}", body)


def _target(e):
    init(e.root / ".fixture-git", "main")  # prepare Git config without staging the fixture's Core/Specs files
    (e.root / ".fixture-git/.git").rename(e.root / ".git")
    target = e.root / COMPONENT
    target.mkdir(parents=True)
    (target / "AGENTS.md").write_text("# Operation fixture\n")
    (target / "SPEC.md").write_text("# Behavior\n\n## Search\n\nFind a note.\n\n## Save\n\nWrite a note.\n")
    git(e.root, "config", "remote.origin.url", f"https://github.com/{REPO}.git")
    git(e.root, "add", "--", COMPONENT)
    git(e.root, "commit", "-qm", "Target default")
    tip = git(e.root, "rev-parse", "HEAD")
    worktree = e.root / "Tmp/worktrees" / COMPONENT
    git(e.root, "worktree", "add", "-b", COMPONENT, str(worktree), tip)
    e.target = {"kind": "agentfabric", "repo": str(e.root), "integration_worktree": str(worktree),
                "integration_branch": COMPONENT, "task_branch_prefix": f"wt/{COMPONENT}/",
                "worktree_root": str(e.root / "Tmp/worktrees")}
    e.tip = tip
    return tip


def _slice_contract(e):
    (e.specs / "AGENTS.md").write_text(admission.SLICE_CONTRACT_MARKER + "\n")
    git(e.specs, "add", "--", "AGENTS.md")
    git(e.specs, "commit", "-qm", "Fixture contract enabled", "--", "AGENTS.md")
    return git(e.specs, "rev-parse", "HEAD")


def test_slice_cycle_admits_and_displays_open_directions(spec_project):
    e = spec_project
    tip = _target(e)
    git(e.spec_checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _write_opted(e.spec_checkout)
    _commit(e.spec_checkout)
    _direction_plan(e.spec_checkout, 3, _plan(tip, first=True), state="applied")
    _direction_plan(e.spec_checkout, 4, _amendment(tip))
    _direction(e.spec_checkout, 5, "outline_approve", "confirmed")
    record = cycle_record(1, approval="D-5", digest="sha256:" + "a" * 64)
    record["integrated"] = {"verdict": "fail", "digest": "sha256:" + "a" * 64,
        "findings": [{"severity": "high", "requirement": "REQ-1", "text": "충돌", "level": "detail", "feature": "search"}],
        "directions": [{"id": "I-1-1", "resolves": [1], "rule": "이전 규칙", "authority": {"kind": "feature", "path": REQS, "heading": ""},
                        "references": [], "changes": [{"feature": "search", "path": REQS, "requirement": "REQ-1", "action": "수정"}],
                        "check": "확인", "needs_owner": False, "question": ""}],
        "previous": []}
    _put(e.spec_checkout, "cycles/C-1.md", specs.render_cycle_record(record, date="2026-12-01T00:00:00Z"))
    e.head = _commit(e.spec_checkout)
    limits = dict(graph_node_limit=12, criteria_limit=8, parallel_limit=3, slice_cap=3)
    inputs, features, _ = spec_admission.validate_project_inputs(
        {"mode": "full", "cycle": 2, "scope_ref": "D-4"}, "spec_cycle", e.specs, PROJECT, e.head, **limits,
    )
    assert inputs["scope_ref"] == "D-4" and features == ["search"]
    with pytest.raises(ValueError, match="scope_ref|sliced|opted-in"):
        spec_admission.validate_project_inputs({"mode": "full", "cycle": 2}, "spec_cycle", e.specs, PROJECT, e.head, **limits)
    rendered = status.render(e.spec_checkout / PROJECT, source_commit=e.head, observed_at="2026-12-22T00:00:00Z")
    assert "I-1-1" in rendered and "통합 방향과 배분" in rendered
    assert specs.parse_cycles(e.spec_checkout / PROJECT)[0]["integrated"]["directions"][0]["id"] == "I-1-1"


class SliceGh:
    def __init__(self, tip, approve=None, *, specs_main=None):
        self.tip = tip
        self.branch = "main"
        self.approve = approve
        self.calls = []
        self.resolve = True
        self.specs_main = specs_main
        self.target_prs = []
        self.target_pr = {}

    def __call__(self, *args):
        self.calls.append(args)
        if args == ("repos/devRestain/SpecHub/branches/main",):
            return {"name": "main", "commit": {"sha": self.specs_main}}
        prefix = f"repos/{REPO}"
        if args == (prefix,):
            return {"full_name": REPO, "default_branch": self.branch}
        if args == (f"{prefix}/branches/main",):
            return {"name": "main", "commit": {"sha": self.tip}}
        if args == (f"{prefix}/commits/{self.tip}",):
            return {"sha": self.tip} if self.resolve else {}
        if "state=all" in args or args[-1] == f"{prefix}/commits/{self.tip}/pulls":
            return [self.target_prs]
        if args == (f"{prefix}/pulls/33",):
            return self.target_pr
        assert self.approve is not None, args
        return self.approve(*args)


def _merged_build(example, *, intent="target", early_write=None, findings=(), external=False, long_ac=False):
    e = example
    tip = _target(e)
    if external:
        refs = e.root / spec_references.CONFIG_PATH
        refs.write_text(json.dumps({PROJECT: [{"id": "rule", "path": "Core/rules.md"},
                                              {"id": "unused", "path": "Core/unused.md"}]}))
        (e.root / "Core/rules.md").write_text("# Rules\n\n## Search\n\nSearch stays local.\n\n## Other\n\nNot cited.\n")
        (e.root / "Core/unused.md").write_text("# Never cited\n")
        git(e.root, "add", "--", spec_references.CONFIG_PATH, "Core/rules.md", "Core/unused.md")
        git(e.root, "commit", "-qm", "Reviewed rules")
        tip = e.tip = git(e.root, "rev-parse", "HEAD")
        git(e.target["integration_worktree"], "merge", "--ff-only", tip)
    e.merge = _slice_contract(e)
    branch = e.root / "Tmp/spec-fixture"
    git(e.specs, "worktree", "add", "-b", PROJECT, str(branch), e.merge)
    _write_opted(branch)
    _commit(branch)
    _write_opted(branch, intent=intent)
    if external:
        _put(branch, "spec/외부-규칙.md",
             "---\ntags: [층/외부-규칙]\n---\n# 외부 규칙\n\n| ID | 계약 | 규칙 | 처리 |\n|---|---|---|---|\n"
             f"| X-1 | `rule/search` | 로컬에서 검색합니다. | [검색]({SEARCH_REQ_100_PATH}) |\n")
        page = branch / PROJECT / "spec/Outline.md"
        page.write_text(page.read_text() + "- [외부 규칙](외부-규칙.md): 외부 규칙.\n")
    requirements = branch / PROJECT / REQS
    text = requirements.read_text().replace("`search title` 결과에 문서가 있습니다.", "제목으로 찾아 문서가 나오는지 확인합니다.")
    if long_ac:
        text = text.replace("- AC-100-1: ", "- AC-100-1: " + "가" * 1200)
    requirements.write_text(text)
    plan = _plan(tip)
    plan["target_paths"].append(f"{COMPONENT}/TRACE.md")
    if intent == "specs":
        plan["transfers"] = {"search": "specs"}
    _direction_plan(branch, 3, plan, state="applied")
    _direction(branch, 4, "outline_approve", "confirmed")
    cycle_base = _commit(branch)
    digest = gate.spec_digest(branch / PROJECT)
    record = cycle_record(decision="converged", digest=digest, approval="D-4", results={"search": "pass"})
    record["base_commit"] = record["final_commit"] = cycle_base
    blobs = {did: git(branch, "rev-parse", f"{cycle_base}:{PROJECT}/directions/{did}.md") for did in ("D-3", "D-4")}
    record["integrated"]["pins"] = {"outline_approval": "D-4", "outline_commit": cycle_base, "outline_digest": digest,
                                     "brief": "", "directions": blobs, "decisions": {}}
    evidence = source_pin.evidence_manifest({"repo": str(e.root), "commit": tip, "paths": [COMPONENT]}, [LOCATOR["path"]])
    preservation = [{"obligation": 1, "status": "supported", "path": LOCATOR["path"], "line": 9, "note": "Save"}]
    record["integrated"].update(preservation=preservation, findings=list(findings))
    record["final"] = {"base_commit": "", "changed_nodes": [], "verdict": "pass", "digest": digest,
                       "summary": "확인했습니다.", "items": [], "findings": [], "directions": [], "preservation": preservation}
    record["inputs"]["slice"] = {"slice_id": "D-3", "direction_id": "D-3", "specs_commit": cycle_base,
                                 "plan_blob": blobs["D-3"],
                                 "source": plan["source"], "evidence": {"search": {}, "save-note": evidence}}
    if external:
        record["inputs"]["contract_commit"] = tip
    if early_write:
        _put(branch, early_write, "# Untouched feature\n")
        early = deepcopy(record)
        early.pop("final")
        early.update(final_commit=_commit(branch), decision="continue", gate={"ready": False, "failures": ["Pending"]})
        _put(branch, "cycles/C-1.md", specs.render_cycle_record(early, date="2026-12-10T12:00:00Z"))
        record.update(cycle=2, base_commit=_commit(branch))
        record["final_commit"] = record["base_commit"]
    _put(branch, f"cycles/C-{record['cycle']}.md", specs.render_cycle_record(record, date="2026-12-10T12:00:00Z"))
    e.pin = _commit(branch)
    e.merge = git(e.specs, "commit-tree", f"{e.pin}^{{tree}}", "-p", e.merge, "-p", e.pin, "-m", "Merge slice")
    git(e.specs, "update-ref", "refs/heads/main", e.merge)
    files = snapshot(branch / PROJECT)
    from productforge.acceptance import parse_acceptance
    criteria = parse_acceptance(list(files.items()))
    e.draft.update(constraints='{"change_level":"outline","scope_ref":"D-3"}', acceptance_criteria=[
        {"criterion_id": cid.lower()} for cid in criteria
    ], input_references=[{"kind": "specs", "ref": f"Specs@{e.pin}"},
                         {"kind": "target", "repo": str(e.root), "commit": tip},
                         {"kind": "target_default", "repo": str(e.root), "branch": "main", "commit": tip}])
    e.gh = SliceGh(tip, FakeGh(e.pin, e.merge), specs_main=e.merge)
    return e, plan


def test_long_slice_restores_the_exact_approved_set(example):
    e, _ = _merged_build(example, long_ac=True)
    shown = admission.show(admit(e)["work_id"], root=e.root)
    spec, res = shown["workspec"], shown["receipt"]["resolution"]
    ids = [row["criterion_id"] for row in spec["acceptance_criteria"]]
    restored = work_activities._spec_context(res, spec, ids)
    assert restored["criteria"]["ac-100-1"]["text"].startswith("가" * 1200)
    assert restored["slice_criteria"] == {key.upper(): row for key, row in restored["criteria"].items()}
    res["method_inputs"]["slice"]["criteria"]["AC-100-1"]["verify"] = "changed"
    with pytest.raises(ValueError, match="AC/Verify"):
        work_activities._spec_context(res, spec, [])


def test_slice_build_pins_source_scope_criteria_and_effective_default(example):
    advisory = {"severity": "low", "feature": "search", "level": "detail", "requirement": "REQ-100", "text": "읽기 쉬운 표현"}
    e, plan = _merged_build(example, intent="specs", findings=[advisory])
    admitted = admit(e)
    shown = admission.show(admitted["work_id"], root=e.root)
    res = shown["receipt"]["resolution"]
    assert shown["verification_errors"] == []
    binding = res["method_inputs"]["slice"]
    assert binding["plan"] == plan
    assert binding["cap"] == 3
    assert binding["specs_commit"] == e.pin
    assert res["authority_snapshot"]["commit"] == e.tip
    assert res["authority_snapshot"]["features"]["search"] == {"authority": "target", "locator": LOCATOR}
    assert res["specs_approval"]["merge_commit"] == e.merge
    assert len(e.gh.approve.calls) == 2
    assert shown["workspec"]["input_references"][2]["source_revision"] == e.tip


def test_publication_and_build_check_changes_from_before_the_last_cycle(example, capsys):
    e, _ = _merged_build(example, early_write="brief.md")
    checkout = e.root / "Tmp/spec-fixture"
    first, last = specs.parse_cycles(checkout / PROJECT)
    assert first["base_commit"] != last["base_commit"]
    assert git(checkout, "diff", "--name-only", last["base_commit"], e.pin) == f"{PROJECT}/cycles/C-2.md"
    code = specs.main(["check-slice-cycle", str(checkout / PROJECT), e.pin,
                       "--admission-pin", first["base_commit"]])
    assert code == 1 and f"{PROJECT}/brief.md" in capsys.readouterr().err
    with pytest.raises(ValueError, match="admitted write scope.*brief.md"):
        admit(e)


@pytest.mark.parametrize("later,error", [
    ("records", None), ("main", None), ("nonblocking", None), ("brief", "프로젝트 브리프"),
    ("blocking", "차단 질문"), ("adr", "승인된 결정 기록"), ("spec", "specification changed after C-1"),
])
def test_post_cycle_changes_recheck_the_review_basis(example, capsys, later, error):
    e, _ = _merged_build(example)
    checkout = e.root / "Tmp/spec-fixture"
    if later == "main":
        other = e.root / "Tmp/other"
        git(e.specs, "worktree", "add", "-b", "other", str(other), f"{e.merge}^1")
        (other / "other").mkdir()
        (other / "other/brief.md").write_text("# Another project\n")
        git(other, "add", "--", "other")
        git(other, "commit", "-qm", "Another project")
        git(checkout, "merge", "-q", "--no-edit", "other")
    elif later == "spec":
        _put(checkout, "spec/용어.md", (checkout / PROJECT / "spec/용어.md").read_text() + "\n- 검색: 바꿨습니다.\n")
    elif later == "brief":
        _put(checkout, "brief.md", "# 나중에 받은 말\n\nhttps://example.invalid/brief\n")
    elif later in ("blocking", "nonblocking"):
        question(checkout / PROJECT, blocking="true" if later == "blocking" else "false")
    elif later == "adr":
        _put(checkout, "decisions/ADR-1.md", DECISION)
    else:
        _direction(checkout, 5, "park", "confirmed")
        _direction(checkout, 6, "resume", "confirmed")
    head = git(checkout, "rev-parse", "HEAD") if later == "main" else _commit(checkout)
    pin = specs.parse_cycles(checkout / PROJECT)[-1]["base_commit"]
    published = specs.main(["check-slice-cycle", str(checkout / PROJECT), head, "--admission-pin", pin])
    assert published == int(later == "spec"), capsys.readouterr().err
    if later == "blocking":
        with pytest.raises(ValueError, match="차단 질문"):
            status.render_pr_body(e.specs, PROJECT, head)
    elif later == "brief":
        assert modes.derive_mode(checkout, PROJECT)["mode"] == "CYCLE"
        assert "승인 요청 조건: 미충족" in status.render_pr_body(e.specs, PROJECT, head)
    e.merge = git(e.specs, "commit-tree", f"{head}^{{tree}}", "-p", e.merge, "-p", head, "-m", "Merge later head")
    git(e.specs, "update-ref", "refs/heads/main", e.merge)
    e.draft["input_references"][0]["ref"] = f"Specs@{head}"
    e.gh = SliceGh(e.tip, FakeGh(head, e.merge), specs_main=e.merge)
    if error:
        with pytest.raises(ValueError, match=error):
            admit(e)
    else:
        assert admit(e)["work_id"]


@pytest.mark.parametrize("later,error", [("amendment", "stale"), ("withdrawal", "stale"),
                                         ("spec", "same plan and spec tree"), ("merged", "already implemented"),
                                         ("resume", None), ("brief", "프로젝트 브리프"), ("question", "차단 질문")])
def test_slice_build_rechecks_current_main_and_target_disposition(example, later, error):
    e, plan = _merged_build(example, intent="specs")
    checkout = e.root / "Tmp/spec-fixture"
    if later == "merged":
        e.gh.target_pr = {"number": 33, "merged": True, "state": "closed",
                          "body": f"ProductForge-Slice: devRestain/SpecHub/{PROJECT}/D-3@{e.pin}",
                          "base": {"ref": "main", "repo": {"full_name": REPO}}}
        e.gh.target_prs = [e.gh.target_pr]
    else:
        if later in ("amendment", "withdrawal"):
            if later == "withdrawal":
                plan["transfers"] = {"search": "target"}
                _write_opted(checkout)
            _direction_plan(checkout, 5, plan, state="applied")
            if later == "withdrawal":
                path = checkout / PROJECT / "directions/D-5.md"
                path.write_text(path.read_text() + _json_section("Slice abandonment", ["search"]))
        elif later == "spec":
            _put(checkout, "spec/용어.md", (checkout / PROJECT / "spec/용어.md").read_text() + "\n- 새 용어: 설명.\n")
        elif later == "brief":
            _put(checkout, "brief.md", "# 새 요구\n\nhttps://example.invalid/brief\n")
        elif later == "question":
            question(checkout / PROJECT)
        else:
            _direction(checkout, 5, "resume", "confirmed")
        head = _commit(checkout)
        e.gh.specs_main = git(e.specs, "commit-tree", f"{head}^{{tree}}", "-p", e.merge, "-p", head, "-m", "Later merge")
        git(e.specs, "update-ref", "refs/heads/main", e.gh.specs_main)
    if error:
        with pytest.raises(ValueError, match=error):
            admit(e)
    else:
        assert admit(e)["work_id"]


def test_only_cited_external_excerpts_must_match_the_build_base(example):
    e, _ = _merged_build(example, external=True)
    assert admit(e)["work_id"]

    def advance(path, content):
        (e.root / path).write_bytes(content)
        git(e.root, "add", "--", path)
        git(e.root, "commit", "-qm", "Target rule update")
        tip = git(e.root, "rev-parse", "HEAD")
        git(e.target["integration_worktree"], "merge", "--ff-only", tip)
        e.gh.tip = tip
        for ref in e.draft["input_references"][1:]:
            ref["commit"] = tip

    advance("Core/unused.md", b"x" * (source_pin.MAX_ITEM_BYTES + 1))
    rules = (e.root / "Core/rules.md").read_bytes()
    advance("Core/rules.md", rules.replace(b"Not cited", b"Still not cited"))
    assert admit(e)["work_id"]
    advance("Core/rules.md", rules.replace(b"Search stays local", b"Send results off-device"))
    with pytest.raises(ValueError, match="Cited external rules changed"):
        admit(e)


def _forbid_source_resolution(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("external slice reached source resolution")

    monkeypatch.setattr(admission, "_source_inputs", unexpected)


@pytest.mark.parametrize("case,error", [
    ("missing", "exactly one target_default"), ("stale", "current tip"), ("branch", "default branch"),
    ("bad_lookup", "exact target default-branch commit"), ("wrong_repository", "verified AgentFabric"),
    ("subset", "exact approved AC set"), ("outside_base", "ancestor of the integration base"),
    ("external_slice", "^#50 blocks external slice Admission$"),
    ("external_pure_fix", "^#50 blocks external slice Admission$"),
])
def test_build_rejects_invalid_snapshot_or_criteria(example, case, error, monkeypatch):
    external_target = example.target
    external_pin = example.draft["input_references"][1]
    e, _ = _merged_build(example, intent="specs" if case == "external_pure_fix" else "target")
    if case.startswith("external_"):
        _forbid_source_resolution(monkeypatch)
        e.target = external_target  # already on the valid pf/<project> integration branch
        git(e.checkout, "update-ref", "refs/heads/main", external_pin["commit"])
        e.draft["input_references"][1:] = [external_pin, dict(external_pin, kind="target_default", branch="main")]
        if case == "external_pure_fix":
            e.draft["constraints"] = '{"change_level":"none","max_tasks":1}'
        e.gh.specs_main = None  # #50 must refuse even before the contract lookup.
    elif case == "missing":
        e.draft["input_references"].pop()
    elif case == "stale":
        e.gh.tip = "f" * 40
    elif case == "branch":
        e.gh.branch = "next"
    elif case == "bad_lookup":
        e.gh.resolve = False
    elif case == "wrong_repository":
        git(e.root, "config", "remote.origin.url", "https://github.com/elsewhere/notfabric.git")
    elif case == "subset":
        e.draft["acceptance_criteria"].pop()
    else:
        git(e.root, "commit", "-qm", "Main advanced", "--allow-empty")
        e.gh.tip = git(e.root, "rev-parse", "HEAD")
        e.draft["input_references"][-1]["commit"] = e.gh.tip
    with pytest.raises(ValueError, match=error):
        admit(e)
    if case.startswith("external_"):
        assert not e.gh.calls
        assert not config.work_root(e.root).exists()


def test_spec_slice_refuses_external_plan_source(spec_project, monkeypatch):
    _forbid_source_resolution(monkeypatch)
    e = spec_project
    git(e.spec_checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _commit(e.spec_checkout)
    plan = _plan(git(e.checkout, "rev-parse", "HEAD"), first=True)
    plan["source"]["repo"] = "elsewhere/External"
    plan["spec_adds"] = ["spec/Outline.md", SEARCH_DOC, REQS]
    _direction_plan(e.spec_checkout, 3, plan)
    e.head = _commit(e.spec_checkout)
    with pytest.raises(ValueError, match="^#50 blocks external slice Admission$"):
        admission.admit(_draft(e, mode="scoped", scope_ref="D-3"), PROJECT, root=e.root, gh=e.gh)
    assert not e.gh.calls
    assert not config.work_root(e.root).exists()


def test_scoped_outline_resolves_large_plan_without_outline_or_live_source(spec_project):
    e = spec_project
    tip = _target(e)
    git(e.spec_checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _commit(e.spec_checkout)
    plan = _plan(tip, first=True)
    plan["spec_adds"] = ["spec/Outline.md", SEARCH_DOC, REQS]
    _direction_plan(e.spec_checkout, 3, plan)
    e.head = _commit(e.spec_checkout)
    assert len(json.dumps(plan)) > 512
    assert modes.derive_mode(e.spec_checkout, PROJECT)["next_action"] == "outline_round"
    draft = _draft(e, mode="scoped", scope_ref="D-3")
    with pytest.raises(ValueError, match="S-D20.*_contract"):
        admission.admit(draft, PROJECT, root=e.root, gh=SliceGh(tip, specs_main=e.merge))
    enabled = _slice_contract(e)
    with pytest.raises(ValueError, match="S-D20.*sync"):
        admission.admit(draft, PROJECT, root=e.root, gh=SliceGh(tip, specs_main=e.merge))
    result = admission.admit(draft, PROJECT, root=e.root, gh=SliceGh(tip, specs_main=enabled))
    res = admission.show(result["work_id"], root=e.root)["receipt"]["resolution"]["method_inputs"]
    assert res["slice"] == {"scope_ref": "D-3", "plan": plan, "cap": 3}
    assert res["scope"] == {"mode": "focused", "base_commit": e.head, "edits": [], "verify": {}}
    assert res["source"] == {"repo": str(e.root), "commit": tip, "paths": [COMPONENT]}


def test_cycle_amendment_reserves_selected_feature_only(spec_project):
    e = spec_project
    tip = _target(e)
    git(e.spec_checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _write_opted(e.spec_checkout)
    _commit(e.spec_checkout)
    _direction_plan(e.spec_checkout, 3, _plan(tip, first=True), state="applied")
    _direction_plan(e.spec_checkout, 4, _amendment(tip))
    _direction(e.spec_checkout, 5, "outline_approve", "confirmed")
    e.head = _commit(e.spec_checkout)
    data = {"mode": "full", "cycle": 1, "scope_ref": "D-4"}
    reopened, features, consumed = spec_admission.validate_project_inputs(
        data, "spec_cycle", e.specs, PROJECT, e.head, graph_node_limit=12, criteria_limit=8, parallel_limit=3, slice_cap=3)
    assert features == reopened["required_feature_passes"] == ["search"] and consumed == 0
    assert reopened["scope"] == {}  # The old Outline span does not constrain a Cycle.
    assert reopened["outline_approval"] == "D-5"
    assert slice_plan.load_plan(e.specs, PROJECT, e.head, scope_ref="D-4") == _amendment(tip)
    with pytest.raises(ValueError, match="stale"):
        slice_plan.load_plan(e.specs, PROJECT, e.head, scope_ref="D-3")
    with pytest.raises(ValueError, match="without inline"):
        spec_admission.validate_project_inputs(dict(data, scope={}), "spec_cycle", e.specs, PROJECT, e.head,
                                               graph_node_limit=12, criteria_limit=8, parallel_limit=3, slice_cap=3)


def test_a_slice_repeats_outlines_until_its_build_is_merged(spec_project):
    e = spec_project
    checkout, tip = e.spec_checkout, _target(e)
    git(checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _commit(checkout)
    gh = SliceGh(tip, specs_main=_slice_contract(e))

    def outline(ref, number):
        draft = _draft(e, mode="scoped", scope_ref=ref, round=number)
        row = admission.admit(draft, PROJECT, root=e.root, gh=gh)
        return admission.show(row["work_id"], root=e.root)["receipt"]["resolution"]["method_inputs"]

    def cycle(ref):
        return spec_admission.validate_project_inputs(
            {"mode": "full", "cycle": 1, "scope_ref": ref}, "spec_cycle", e.specs, PROJECT, e.head,
            graph_node_limit=12, criteria_limit=8, parallel_limit=3, slice_cap=3)

    def next_action():
        return modes.derive_mode(checkout, PROJECT)["next_action"]

    first = _plan(tip, first=True)
    _write_opted(checkout, neighbor=False)
    first["spec_adds"] = [f"spec/{name}" for name in snapshot(checkout / PROJECT)]
    shutil.rmtree(checkout / PROJECT / "spec")
    _direction_plan(checkout, 3, first)
    confirmed = e.head = _commit(checkout)
    assert outline("D-3", 1)["scope"]["base_commit"] == confirmed
    # A failed check keeps the draft, here with a broken Outline; the same record continues it.
    _write_opted(checkout, neighbor=False)
    _put(checkout, "spec/Outline.md", "# 아직 쓰는 중\n")
    e.head = _commit(checkout)
    check_records = ["check", str(checkout / PROJECT), "--records-only"]
    assert specs.main(["check", str(checkout / PROJECT)]) == 1
    assert specs.main(check_records) == 0
    _put(checkout, "questions/Q-1.md", "# Invalid record\n")
    assert specs.main(check_records) == 1
    (checkout / PROJECT / "questions/Q-1.md").unlink()
    assert next_action() == "outline_round"
    assert outline("D-3", 2)["scope"]["base_commit"] == confirmed
    with pytest.raises(ValueError, match="Outline changes applied"):
        cycle("D-3")

    # The owner wants another page row changed: a later plan of the same slice, not a new slice.
    _write_opted(checkout, neighbor=False)
    _direction_plan(checkout, 3, first, state="applied")
    page = {"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "The owner's wording"}
    change = _amendment(tip, spec_scope={"mode": "focused", "edits": [page], "verify": {}})
    _direction_plan(checkout, 4, change)
    e.head = _commit(checkout)
    assert next_action() == "outline_round" and outline("D-4", 3)["directions"] == ["D-4"]

    # A plan without Outline changes only rescopes the Cycle.
    _direction_plan(checkout, 4, change, state="applied")
    _direction_plan(checkout, 5, _amendment(tip))
    e.head = _commit(checkout)
    assert next_action() == "outline_review"
    with pytest.raises(ValueError, match="unapplied spec_scope.edits or spec_adds"):
        outline("D-5", 4)
    _direction(checkout, 6, "outline_approve", "confirmed")
    pin = e.head = _commit(checkout)
    assert next_action() == "cycle" and cycle("D-5")[1] == ["search"]

    _direction_plan(checkout, 7, change)
    e.head = _commit(checkout)
    gh.specs_main = git(e.specs, "commit-tree", f"{gh.specs_main}^{{tree}}", "-p", gh.specs_main, "-p", pin, "-m", "Merge")
    git(e.specs, "update-ref", "refs/heads/main", gh.specs_main)
    gh.target_pr = {"number": 33, "merged": True, "state": "closed",
                    "body": f"ProductForge-Slice: devRestain/SpecHub/{PROJECT}/D-3@{pin}",
                    "base": {"ref": "main", "repo": {"full_name": REPO}}}
    gh.target_prs = [gh.target_pr]
    with pytest.raises(ValueError, match="already implemented.*start a new slice"):
        outline("D-7", 5)


@pytest.mark.parametrize("changed", ["file", "authority", "transfer"])
def test_amendment_cannot_drop_unshipped_changes(spec_project, changed):
    e = spec_project
    checkout, tip = e.spec_checkout, _target(e)
    gh = SliceGh(tip, specs_main=_slice_contract(e))
    _write_opted(checkout)
    _commit(checkout)
    path = REQS if changed == "file" else SEARCH_DOC
    before = (checkout / PROJECT / path).read_text()
    first = _plan(tip, first=True)
    if changed == "transfer":
        first["transfers"] = {"search": "specs"}
    _direction_plan(checkout, 3, first)
    _commit(checkout)
    if changed == "file":
        _put(checkout, path, before + "\n추가 동작입니다.\n")
    else:
        _put(checkout, path, before.replace("authority: target", "authority: specs"))
    _direction_plan(checkout, 3, first, state="applied")
    edited = ["search" if changed == "transfer" else "fourth", "fifth", "sixth"]
    amendment = _amendment(tip, edited_features=edited,
                           change=[{"feature": fid, "description": "New change"} for fid in edited],
                           spec_scope={"mode": "focused", "verify": {}, "edits": [
                               {"path": "spec/Outline.md", "start": 1, "end": 1, "issue": "Page revision"}]})
    _direction_plan(checkout, 4, amendment)
    e.head = _commit(checkout)
    with pytest.raises(ValueError, match="retain changed .*search"):
        admission.admit(_draft(e, mode="scoped", scope_ref="D-4"), PROJECT, root=e.root, gh=gh)
    next_id = 5
    if changed == "transfer":
        # Confirming a disallowed direction twice cannot replace the outstanding transfer.
        changed_intent = dict(amendment, transfers={"search": "target"})
        for n in (5, 6):
            _direction_plan(checkout, n, changed_intent)
            e.head = _commit(checkout)
            with pytest.raises(ValueError, match="retain changed transfers.*search"):
                admission.admit(_draft(e, mode="scoped", scope_ref=f"D-{n}"), PROJECT, root=e.root, gh=gh)
        next_id = 7
    # A different D can drop the old obligation once the tracked feature and row are restored.
    _put(checkout, path, before)
    _commit(checkout)
    _direction_plan(checkout, next_id, amendment)
    e.head = _commit(checkout)
    ref = f"D-{next_id}"
    assert admission.admit(_draft(e, mode="scoped", scope_ref=ref), PROJECT, root=e.root, gh=gh)["work_id"]
    if changed == "transfer":
        _put(checkout, REQS, (checkout / PROJECT / REQS).read_text() + "\n상세 설명을 바꿉니다.\n")
        tree = spec_admission._ProjectTree(e.specs, PROJECT, _commit(checkout))
        directions = spec_admission.project_directions(tree)
        slice_plan.check_retained_changes(tree, slice_plan.select_plan(directions, ref))


def test_other_outline_rows_may_be_reworded_or_opt_in(spec_project):
    e = spec_project
    checkout, tip = e.spec_checkout, _target(e)
    _write_opted(checkout)
    outline_before = (checkout / PROJECT / "spec/Outline.md").read_text()
    _put(checkout, "spec/Outline.md", outline_before)
    _commit(checkout)
    _direction_plan(checkout, 3, _plan(tip))
    _commit(checkout)
    _put(checkout, "spec/Outline.md", outline_before.replace("메모를 저장합니다.", "메모를 안전하게 저장합니다."))
    tree = spec_admission._ProjectTree(e.specs, PROJECT, _commit(checkout))
    slice_plan.check_retained_changes(tree, slice_plan.select_plan(spec_admission.project_directions(tree), "D-3"))
    git(checkout, "rm", "-q", "--", f"{PROJECT}/directions/D-3.md")
    _commit(checkout)

    # Opting a previously un-sliced project in (adding authority: target) counts as opting in, not a transfer.
    _put(checkout, SEARCH_DOC, (checkout / PROJECT / SEARCH_DOC).read_text().replace("authority: target\n", ""))
    _put(checkout, SAVE_DOC, (checkout / PROJECT / SAVE_DOC).read_text().replace("authority: target\n", ""))
    _commit(checkout)
    _direction_plan(checkout, 3, _plan(tip))
    _commit(checkout)
    _write_opted(checkout)
    tree = spec_admission._ProjectTree(e.specs, PROJECT, _commit(checkout))
    slice_plan.check_retained_changes(tree, slice_plan.select_plan(spec_admission.project_directions(tree), "D-3"))


@pytest.mark.parametrize("locator,error", [(None, "requires a Target locator"),
                                           ({"symbol": "not-present"}, "target symbol is missing"), (LOCATOR, None)])
def test_promotion_requires_checked_locator_before_cycle(spec_project, locator, error):
    e = spec_project
    checkout, tip = e.spec_checkout, _target(e)
    gh = SliceGh(tip, specs_main=_slice_contract(e))
    _write_opted(checkout)
    _commit(checkout)
    plan = _plan(tip, first=True)
    plan["transfers"] = {"search": "specs"}
    _direction_plan(checkout, 3, plan)
    _commit(checkout)
    _write_opted(checkout, intent="specs")
    overview = checkout / PROJECT / SEARCH_DOC
    if locator is None:
        overview.write_text(overview.read_text().split("## Target locator")[0])
    else:
        overview.write_text(overview.read_text().replace(_json_section("Target locator", LOCATOR),
                                                         _json_section("Target locator", {"path": LOCATOR["path"], **locator})))
    _direction_plan(checkout, 3, plan, state="applied")
    _direction(checkout, 4, "outline_approve", "confirmed")
    e.head = _commit(checkout)
    draft = _draft(e, "spec_cycle", mode="full", scope_ref="D-3")
    draft["acceptance_criteria"] = [{"criterion_id": c["criterion_id"]}
                                    for c in spec_admission.criterion_rows("spec_cycle", ["search"])]
    if error:
        with pytest.raises(ValueError, match=error):
            admission.admit(draft, PROJECT, root=e.root, gh=gh)
    else:
        assert admission.admit(draft, PROJECT, root=e.root, gh=gh)["work_id"]


def test_page_is_compared_with_the_last_approved_page(spec_project, capsys):
    checkout, tip = spec_project.spec_checkout, "a" * 40
    git(checkout, "rm", "-r", "--", f"{PROJECT}/spec")
    _write_opted(checkout)
    page = (checkout / PROJECT / "spec/Outline.md").read_text()

    def unchanged(text):
        _put(checkout, "spec/Outline.md", text)
        return specs.main(["outline-unchanged", _commit(checkout), "--project-dir", str(checkout / PROJECT)])

    git(checkout, "rm", "-q", "--", f"{PROJECT}/directions/D-1.md")
    plan = _amendment(tip)
    _direction_plan(checkout, 3, plan, state="applied")
    assert unchanged(page) == 1  # no page was approved yet
    _direction(checkout, 4, "outline_approve", "confirmed")
    _commit(checkout)
    _direction_plan(checkout, 5, plan)
    assert unchanged(page) == 0  # a new plan with the same Outline
    assert unchanged(page.replace("문서를 찾습니다.", "문서를 빠르게 찾습니다.")) == 1  # even a word needs approval
    assert "소유자에게 보여 주고 승인을 받으세요" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_untouched_target_feature_readers_and_actual_pass(tmp_path):
    _write_opted(tmp_path)
    project = tmp_path / PROJECT
    assert specs.outline_check(project) == []
    checked = await outline_check_activity(OutlineCheckInput(str(tmp_path), PROJECT))
    assert checked["passed"] is True and checked["failures"] == []
    assert specs.feature_authority(project, "search") == {"authority": "target", "locator": LOCATOR}
    assert specs.feature_authority(project, "unmapped") is None
    assert specs.feature_requirements(project, "save-note") == []
    assert spec_layout.from_project_dir(project).untouched_target_features() == {"save-note"}
    digest = gate.spec_digest(project)
    fields = dict(integrated={"verdict": "pass", "digest": digest}, feature_results={"search": "pass"},
                  open_high_issues=0, outline_approved=True)
    scoped = gate.check_v2(project, required_feature_passes=["search"], **fields)
    assert scoped == {"ready": True, "failures": [], "digest": digest}
    assert not gate.check_v2(project, required_feature_passes=["search", "search"], **fields)["ready"]
    assert not gate.check_v2(project, required_feature_passes=["unknown"], **fields)["ready"]
    assert not gate.check_v2(project, required_feature_passes=["save-note"], **fields)["ready"]
    assert "목표 권위" in status.render(project, source_commit="pin", observed_at="2026-12-10T13:00:00Z")
    # Adding a stray broken REQ under an untouched target feature breaks outline & gate checks.
    _put(tmp_path, "spec/features/2-메모-저장/REQ-200-저장.md", "---\ntags: [층/요구사항]\n---\n# REQ-200: 저장\n\n- AC-1-1: stray\n")
    assert specs.outline_check(project)
    assert not gate.check_v2(project, required_feature_passes=["search"], **fields)["ready"]


def test_cap_counts_union_not_verify_only():
    plan = _plan("a" * 40)
    plan["transfers"] = {"search": "target", "share": "specs", "score": "specs"}
    plan["verify_only_features"].append("preview")
    plan["preserve"].append(dict(plan["preserve"][0], feature="preview"))
    assert slice_plan.validate_plan(plan) is plan
    slice_plan.check_cap(plan, 3)
    plan["transfers"]["publish"] = "specs"
    with pytest.raises(ValueError, match="Split into separately mergeable slices"):
        slice_plan.check_cap(plan, 3)


@pytest.mark.parametrize("case", ["unknown", "bad_source", "duplicate", "write_neighbor", "traversal", "specs_hash"])
def test_bad_plan(case):
    plan = _plan("a" * 40)
    if case == "unknown":
        plan["surplus"] = True
    elif case == "bad_source":
        plan["source"]["commit"] = "main"
    elif case == "duplicate":
        plan["target_paths"].append(plan["target_paths"][0])
    elif case == "write_neighbor":
        plan["spec_adds"] = ["spec/features/2-메모-저장/기준/기준-2-01-other.md"]
    elif case == "traversal":
        plan["target_paths"] = [f"{COMPONENT}/../Other/spec.md"]
    else:
        plan["spec_scope"]["base_commit"] = "a" * 40
    with pytest.raises(ValueError):
        slice_plan.validate_plan(plan)


def test_candidate_not_effective_until_owner_merge_then_next_slice(example):
    e, plan = _merged_build(example, intent="specs")
    candidate_checkout = e.target["integration_worktree"]
    from pathlib import Path

    path = Path(candidate_checkout) / LOCATOR["path"]
    ref = {"repo": "devRestain/SpecHub", "project": PROJECT, "feature": "search",
           "ref": f"Specs@{e.pin}", "path": f"{PROJECT}/{SEARCH_DOC}"}
    path.write_text("# Behavior\n\n## Search\n\n```specs-reference\n" + json.dumps(ref)
                    + "\n```\n\n## Save\n\nWrite a note.\n")
    trace = Path(candidate_checkout) / COMPONENT / "TRACE.md"
    criteria = [row["criterion_id"].upper() for row in e.draft["acceptance_criteria"]]
    trace.write_text("```specs-trace\n" + json.dumps({"feature": "search", "aliases": {"SEARCH": criteria}}) + "\n```\n")
    git(candidate_checkout, "add", "--", LOCATOR["path"], str(trace))
    git(candidate_checkout, "commit", "-qm", "Promotion candidate")
    candidate = git(candidate_checkout, "rev-parse", "HEAD")
    tree = spec_admission._ProjectTree(e.specs, PROJECT, e.pin)
    assert admission._authority_snapshot(e.root, e.tip, e.specs, tree, PROJECT, plan, e.gh)["features"]["search"]["authority"] == "target"
    next_plan = dict(plan, slice_id="D-6")
    with pytest.raises(ValueError, match="one verified target PR"):
        admission._previous_slice(e.root, e.tip, e.specs, PROJECT, tree, next_plan, e.gh)

    merged = git(e.root, "commit-tree", f"{candidate}^{{tree}}", "-p", e.tip, "-p", candidate, "-m", "Owner merged")
    git(e.root, "update-ref", "refs/heads/main", merged, e.tip)
    e.gh.tip = merged
    pr = {"number": 33, "merged": True, "state": "closed", "merge_commit_sha": merged,
          "body": f"ProductForge-Slice: devRestain/SpecHub/{PROJECT}/D-3@{e.pin}",
          "merged_by": {"login": "devRestain", "type": "User"},
          "base": {"ref": "main", "repo": {"full_name": REPO}}}
    e.gh.target_prs = [pr]
    e.gh.target_pr = dict(pr, merged_by={"login": "bot", "type": "Bot"})
    with pytest.raises(ValueError, match="verified owner merge"):
        admission._authority_snapshot(e.root, merged, e.specs, tree, PROJECT, plan, e.gh)
    e.gh.target_pr = pr
    active = admission._authority_snapshot(e.root, merged, e.specs, tree, PROJECT, plan, e.gh)
    assert active["features"]["search"] == {"authority": "specs", **ref, "locator": LOCATOR,
                                            "activation_commit": merged}
    admission._previous_slice(e.root, merged, e.specs, PROJECT, tree, next_plan, e.gh)


def test_second_same_ref_merged_approval_uses_exact_historical_head(example):
    e = example
    e2_pin = git(e.specs, "commit-tree", f"{e.pin}^{{tree}}", "-p", e.pin, "-m", "Second slice")
    e2_merge = git(e.specs, "commit-tree", f"{e.pin}^{{tree}}", "-p", e.merge, "-p", e2_pin, "-m", "Merge second")
    git(e.specs, "update-ref", "refs/heads/main", e2_merge)
    first, second = FakeGh(e.pin, e.merge), FakeGh(e2_pin, e2_merge)
    second.pr["number"] = 8

    def fake(*args):
        if "state=closed" in args:
            return [[{"number": p.pr["number"], "head": deepcopy(p.pr["head"])} for p in (first, second)]]
        if args[-1].endswith("/8"):
            return second.pr
        return first(*args)

    assert admission.merged_approval(e.specs, PROJECT, e.pin, fake)["number"] == 7
    assert admission.merged_approval(e.specs, PROJECT, e2_pin, fake)["number"] == 8
