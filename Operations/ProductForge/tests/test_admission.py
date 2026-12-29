from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import jsonschema
from operationkit import core, models, work
from operationkit.canonical import canonical
import pytest

from productforge import admission, config, registry, work_activities
from spec_tree import spec_tree, write_spec


PROJECT = "example"
REQUIREMENTS = "spec/features/1-example/REQ-1-A-feature.md"
SAMPLE_ID = f"pf.{PROJECT}.b1"


def git(path, *args, data=None):
    return subprocess.run(["git", "-C", str(path), *args], input=data, text=True,
                          capture_output=True, check=True).stdout.strip()


def init(path, branch):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", branch)
    git(path, "config", "user.name", "Fixture")
    git(path, "config", "user.email", "fixture@example.invalid")
    git(path, "commit", "-qm", "Initial", "--allow-empty")
    return git(path, "rev-parse", "HEAD")


class FakeGh:
    def __init__(self, pin, merge):
        remote = {"full_name": "devRestain/SpecHub"}
        self.pr = {"number": 7, "state": "closed", "merged": True, "draft": False,
                   "head": {"sha": pin, "ref": PROJECT, "repo": remote},
                   "base": {"ref": "main", "repo": remote}, "merge_commit_sha": merge,
                   "merged_by": {"login": "devRestain", "type": "User"}, "merged_at": "2026-12-10T12:00:00Z"}
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        api = "repos/devRestain/SpecHub/pulls"
        if args[-1] == f"{api}/7":
            return deepcopy(self.pr)
        if args[-1] == "repos/devRestain/SpecHub/branches/main":
            return {"name": "main", "commit": {"sha": self.pr["merge_commit_sha"]}}
        assert api in args and f"head=devRestain:{PROJECT}" in args and "base=main" in args
        return [[{"number": 7, "head": deepcopy(self.pr["head"]), "merged_at": self.pr["merged_at"]}]]


def reviewed(project):
    from productforge import gate, specs, spec_graph_inputs
    from stub_spec_review import final_pass
    from test_specs import STAMP, cycle_record, write

    digest = gate.spec_digest(project)
    record = cycle_record(1, decision="converged", digest=digest, results={"example": "pass"})
    record["integrated"]["pins"] = {"decisions": {Path(name).stem: specs.git_blob_id(raw)
        for name, raw in spec_graph_inputs.decisions(project).items() if specs.decision_status(Path(name).name, raw) == "accepted"}}
    if (project / "brief.md").exists():
        record["integrated"]["pins"]["brief"] = specs.git_blob_id((project / "brief.md").read_bytes())
    # Use the ordinary minimal proof shape unless owner records need pins.
    if not any(record["integrated"]["pins"].values()):
        del record["integrated"]["pins"]
    else:
        record["integrated"]["pins"].update(outline_approval="D-1", outline_commit="a" * 40, outline_digest=digest,
                                                directions={}, brief=record["integrated"]["pins"].get("brief", ""))
    write(project, "cycles/C-1.md", specs.render_cycle_record(dict(record, final=final_pass(digest)), date=STAMP))


@pytest.fixture
def example(tmp_path):
    root = tmp_path / "fabric"
    src = config.repo_root()
    op = root / "Operations/ProductForge"
    for directory in ("config", "souls", "worker-skills"):
        shutil.copytree(config.operation_root() / directory, op / directory)
    for filename in ("release/manifest.json", "contracts/catalog.json", "schemas/WorkSpec.schema.json",
                     "schemas/WorkRun.schema.json", "schemas/CompletionAssessment.schema.json",
                     "schemas/RemainingWork.schema.json", "schemas/RunEvaluation.schema.json"):
        dest = root / "Core" / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / "Core" / filename, dest)

    specs = root / "Vaults/Specs"
    main = init(specs, "main")
    write_spec(specs / PROJECT, spec_tree({"example": (
        1, 99, "# REQ-1: A feature\n- AC-1-1: Keep 한글.\n  - Verify: `never-run-this` then inspect.\n")}))
    (specs / PROJECT / "directions").mkdir()
    (specs / PROJECT / "directions/D-1.md").write_text(
        "---\nkind: outline_approve\nstatus: confirmed\nrecorded_by: blacksmith\ndate: 2026-12-11T00:00:00Z\n---\n"
        "## User words\n승인합니다.\n\n## Directives\n", encoding="utf-8")
    reviewed(specs / PROJECT)
    git(specs, "add", "--", PROJECT)
    tree = git(specs, "write-tree")
    pin = git(specs, "commit-tree", tree, "-p", main, "-m", "Approved project")
    merge = git(specs, "commit-tree", tree, "-p", main, "-p", pin, "-m", "Merge project")
    git(specs, "update-ref", "refs/heads/main", merge, main)
    # The current filesystem text is not the authority for AC mapping.
    (specs / PROJECT / REQUIREMENTS).write_text("changed checkout text", encoding="utf-8")

    worktrees = tmp_path / "external"
    checkout = worktrees / "pf" / PROJECT
    base = init(checkout, f"pf/{PROJECT}")
    git(checkout, "commit", "-qm", "Integrated", "--allow-empty")
    target = {"kind": "external", "repo": str(checkout), "integration_worktree": str(checkout),
              "integration_branch": f"pf/{PROJECT}", "task_branch_prefix": f"wt/pf/{PROJECT}/",
              "worktree_root": str(worktrees)}
    draft = {"objective": "Preserve behavior.", "target_kind": "team", "target_name": "build",
             "constraints": '{"change_level":"none","max_tasks":1}',
             "acceptance_criteria": [{"criterion_id": "ac-1-1"}],
             "input_references": [{"kind": "specs", "ref": f"Specs@{pin}"},
                                  {"kind": "target", "repo": str(checkout), "commit": base}]}
    return SimpleNamespace(root=root, op=op, specs=specs, main=main, pin=pin, merge=merge,
                           checkout=checkout, target=target, draft=draft, gh=FakeGh(pin, merge))


def admit(example, work_id=None):
    return admission.admit(example.draft, PROJECT, root=example.root, target=example.target,
                           work_id=work_id, gh=example.gh)


def assert_no_work(example):
    assert not list(config.work_root(example.root).glob("pf.*"))
    assert not list(config.work_root(example.root).glob(".admission-*"))


def test_admit_and_verify_pinned_record(example):
    e = example
    result = admit(e)
    shown = admission.show(SAMPLE_ID, root=e.root)
    spec, receipt = shown["workspec"], shown["receipt"]
    assert result == {"work_id": SAMPLE_ID, "revision": 1, "spec_digest": spec["spec_digest"]}
    assert shown["verification_errors"] == work.verify_admission(spec, receipt) == []
    assert shown["draft"] == e.draft
    resolution = receipt["resolution"]
    assert resolution["project"] == PROJECT
    assert resolution["target"] == e.target
    assert resolution["specs_repo"] == str(e.specs)
    assert list(resolution["input_pins"].values()) == e.draft["input_references"]
    assert resolution["specs_approval"]["merge_commit"] == e.merge
    assert resolution["specs_approval"]["merged_by"] == "devRestain"
    reg = registry.load_registry(op_root=e.op)
    snapshot, team_digest = admission.team_snapshot(reg)
    assert snapshot["team"] == reg.teams["build"]
    assert snapshot["roles"]["build_manager"] == reg.executors.role_entries["build_manager"]
    assert snapshot["model_guide_digest"].startswith("sha256:")
    assert resolution["team"] == snapshot
    assert resolution["team_digest"] == team_digest == core.core_digest(snapshot)
    assert resolution["role_bindings"]["roles"].keys() == {"build_manager", "build_implement", "build_integrate", "build_review", "build_eval"}
    pinned = models.parse_bindings(json.dumps(resolution["role_bindings"]))
    assert pinned.roles == {role: reg.bindings.roles[role] for role in pinned.roles}
    assert resolution["role_bindings_digest"] == pinned.digest
    assert resolution["definition"]["role_bindings"]["build_manager"] == ["pi:gpt-6.2-sol:high"]
    for ref, pin in zip(spec["input_references"], e.draft["input_references"], strict=True):
        assert ref["content_digest"] == core.core_digest(pin)
        assert ref["size_bytes"] == len(canonical(pin))
    assert e.target["repo"] not in json.dumps(spec)
    contract = core.load_adopted_core(e.root / "Core", e.op / "config/core-adoption.json")
    assert spec["core_digest"] == contract.pins("kernel")["core_digest"]
    schema = contract.schema("WorkSpec")
    assert spec["schema_version"] == schema["x-agentfabric-contract"]["profile_version"]
    jsonschema.Draft202012Validator(schema).validate(spec)
    saved = config.work_revision_dir(SAMPLE_ID, 1, e.root)
    assert sorted(file.name for file in saved.iterdir()) == ["draft.json", "receipt.json", "workspec.json"]
    assert (saved / "workspec.json").read_bytes() == canonical(spec)


@pytest.mark.parametrize("later,error", [("brief", "프로젝트 브리프"), ("question", "차단 질문")])
def test_unsliced_build_rechecks_owner_records(example, later, error):
    from test_specs import question, write

    e = example
    checkout = e.root / "checkout"
    git(e.specs, "worktree", "add", "--detach", str(checkout), e.pin)
    project = checkout / PROJECT

    def owner_merge(parent):
        git(checkout, "add", "--", PROJECT)
        git(checkout, "commit", "-qm", "New records")
        head = git(checkout, "rev-parse", "HEAD")
        merge = git(e.specs, "commit-tree", f"{head}^{{tree}}", "-p", parent, "-p", head, "-m", "Owner merge")
        git(e.specs, "update-ref", "refs/heads/main", merge)
        return head, merge

    assert admit(e)["work_id"]
    if later == "brief":
        write(project, "brief.md", "# Revised brief\n\nhttps://example.invalid/brief\n")
    else:
        question(project)
    owner_merge(e.merge)
    with pytest.raises(ValueError, match=error):
        admit(e)


@pytest.mark.parametrize("removed_alias", ["unrelated", "used"])
def test_reload_scopes_alias_validation_to_admitted_team(example, removed_alias):
    # A pre-fix receipt recorded all roles. It must still load after pruning
    # a SPEC-only alias, but removing a BUILD candidate's alias fails closed.
    _, whole = registry.rebind_roles(example.op, {"spec_feature_fixer": ["pi:sonnet-5.6:high"]})
    admit(example)
    resolution = admission.show(SAMPLE_ID, root=example.root)["receipt"]["resolution"]
    legacy = dict(resolution, role_bindings={"version": 1, "roles": dict(whole.roles)},
                  role_bindings_digest=whole.digest)
    path = example.op / "config/executors.json"
    definitions = json.loads(path.read_bytes())
    definitions["roles"]["new_model_role"] = deepcopy(definitions["roles"]["spec_feature_fixer"])
    if removed_alias == "used":
        del definitions["harnesses"]["antigravity"]["models"]["hydrogen"]
    else:
        del definitions["harnesses"]["pi"]["models"]["sonnet-5.6"]
    path.write_bytes(canonical(definitions))
    if removed_alias == "used":
        for saved in (resolution, legacy):
            with pytest.raises(ValueError, match="antigravity:hydrogen:high.*not admitted"):
                admission.registry_from_resolution(saved, example.op, "build")
    else:
        for saved in (resolution, legacy):
            reg = admission.registry_from_resolution(saved, example.op, "build")
            assert reg.bindings.digest == resolution["role_bindings_digest"]
            assert admission.team_snapshot(reg)[1] == resolution["team_digest"]


def test_team_snapshot_changes_with_team_role_or_guide(example):
    reg = registry.load_registry(op_root=example.op)
    snapshot, old = admission.team_snapshot(reg)
    entry = reg.executors.role_entries["build_manager"]
    entry["souls"] = ["souls/other.md"]
    assert snapshot["roles"]["build_manager"] != entry
    _, role_changed = admission.team_snapshot(reg)
    guide = example.op / "config/model-guide.md"
    guide.write_bytes(guide.read_bytes() + b"\nAnother note.\n")
    reg = registry.load_registry(op_root=example.op)
    _, guide_changed = admission.team_snapshot(reg)
    reg.teams["build"]["max_parallel_branches"] = 1
    _, cap_changed = admission.team_snapshot(reg)
    assert len({old, role_changed, guide_changed, cap_changed}) == 4


def test_explicit_retry_refuses_overwrite_and_allocation_fills_first_free(example):
    e = example
    chosen = f"pf.{PROJECT}.b2"
    first = admit(e, chosen)
    saved = config.work_revision_dir(chosen, 1, e.root)
    before = {p.name: p.read_bytes() for p in saved.iterdir()}
    count = len(e.gh.calls)
    with pytest.raises(ValueError, match="overwrite"):
        admit(e, chosen)
    assert len(e.gh.calls) == count
    assert {p.name: p.read_bytes() for p in saved.iterdir()} == before
    assert first["work_id"] == chosen
    assert admit(e)["work_id"] == SAMPLE_ID
    assert admit(e)["work_id"] == f"pf.{PROJECT}.b3"


def test_concurrent_auto_allocation(example):
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(admit, [example, example]))
    assert {r["work_id"] for r in records} == {SAMPLE_ID, f"pf.{PROJECT}.b2"}


def test_failed_state_write_does_not_publish_a_partial_revision(example, monkeypatch):
    def fail(_fd):
        raise OSError("simulated write failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(admission.os, "fsync", fail)
        with pytest.raises(OSError, match="simulated write failure"):
            admit(example)
    assert_no_work(example)
    assert admit(example)["work_id"] == SAMPLE_ID


@pytest.mark.parametrize(("field", "value", "match"), [
    ("work_id", SAMPLE_ID, "unexpected draft field"),
    ("target_kind", "officer", "team/build"),
    ("target_name", "other", "team/build"),
    ("constraints", "run make", "constraints"),
    ("constraints", '{"change_level":"none","check":"make test"}', "constraints"),
    ("constraints", '{"change_level":"none","max_tasks":13}', "max_tasks"),
    ("constraints", '{"change_level":"none","max_tasks":true}', "max_tasks"),
    ("method_contract_ref", {"owner_operation_id": "elsewhere", "method_id": "build", "method_version": "1.0.0"},
     "method_contract_ref"),
    ("continuation_policy", {"max_segments": 4, "max_repeated_gap_assessments": 1, "max_profile_invocations": 5},
     "Team limits"),
    ("continuation_policy", {"max_segments": 1, "max_repeated_gap_assessments": 3, "max_profile_invocations": 5},
     "Team limits"),
    ("acceptance_criteria", [{"criterion_id": "ac-1-2"}], "distinct AC"),
    ("acceptance_criteria", [{"criterion_id": 1}], "distinct AC"),
    ("acceptance_criteria", [{"criterion_id": "ac-1-1"}] * 2, "duplicate records"),
    ("acceptance_criteria", [{"criterion_id": "ac-1-1", "description": "AC-1-1: Keep 한글."}], "criterion_id only"),
    ("input_references", [], "exactly one"),
])
def test_draft_refusals(example, field, value, match):
    example.draft[field] = value
    with pytest.raises(ValueError, match=match):
        admit(example)
    assert example.gh.calls == []
    assert_no_work(example)


@pytest.mark.parametrize("work_id", ["../outside", "pf.other.b1", "pf.example.b0", "pf.example.b01"])
def test_invalid_requested_work_id(example, work_id):
    with pytest.raises(ValueError, match="work_id"):
        admit(example, work_id)
    assert_no_work(example)


@pytest.mark.parametrize(("field", "change", "match"), [
    ("kind", "wrong", "target checkout"),
    ("repo", "relative", "absolute local path"),
    ("integration_worktree", "/nonexistent-checkout", "not a directory"),
    ("task_branch_prefix", "../bad", "matching"),
    ("integration_branch", "not-the-expected-branch", "matching"),
])
def test_target_descriptor_refusals(example, field, change, match):
    example.target[field] = change
    with pytest.raises(ValueError, match=match):
        admit(example)
    assert_no_work(example)


@pytest.mark.parametrize("case", ["second_specs_pin", "second_target_pin", "invalid_specs_pin", "invalid_target_pin"])
def test_pin_shape_and_cardinality(example, case):
    refs = example.draft["input_references"]
    if case == "second_specs_pin":
        refs.append(dict(refs[0], ref=f"Specs@{example.main}"))
    elif case == "second_target_pin":
        refs.append(dict(refs[1], commit="f" * 40))
    elif case == "invalid_specs_pin":
        refs[0]["ref"] = "Specs@main"
    else:
        refs[1]["commit"] = "HEAD"
    with pytest.raises(ValueError, match="exactly one|Specs pin must|target base pin must"):
        admit(example)
    assert_no_work(example)


def test_specs_replacement_objects_are_refused(example):
    git(example.specs, "update-ref", f"refs/replace/{example.pin}", example.main)
    with pytest.raises(ValueError, match="replacement objects"):
        admit(example)
    assert_no_work(example)


def test_wrong_checked_out_branch_is_refused(example):
    e = example
    git(e.checkout, "update-ref", "refs/heads/wrong", "HEAD")
    git(e.checkout, "symbolic-ref", "HEAD", "refs/heads/wrong")
    with pytest.raises(ValueError, match="not on its declared branch"):
        admit(e)
    assert_no_work(e)


@pytest.mark.parametrize("kind", ["missing", "diverged", "tree"])
def test_target_pin_must_be_real_ancestor_commit(example, kind):
    e = example
    tree = git(e.checkout, "rev-parse", "HEAD^{tree}")
    e.draft["input_references"][1]["commit"] = {
        "missing": "a" * 40, "diverged": git(e.checkout, "commit-tree", tree, "-m", "Other history"), "tree": tree,
    }[kind]
    with pytest.raises(ValueError, match="cat-file|target base"):
        admit(e)
    assert_no_work(e)


def test_wrong_repository_integration_checkout_is_refused(example):
    other = example.checkout.parent / "wrong"
    init(other, f"pf/{PROJECT}")
    example.target["integration_worktree"] = str(other)
    with pytest.raises(ValueError, match="belong to the pinned target repo"):
        admit(example)
    assert_no_work(example)


@pytest.mark.parametrize(("key", "value", "match"), [
    ("merged", False, "exact merged head"),
    ("state", "open", "non-draft merge"),
    ("draft", True, "non-draft merge"),
    ("base", {"ref": "develop", "repo": {"full_name": "devRestain/SpecHub"}}, "non-draft merge"),
    ("merged_at", None, "timestamp"),
    ("merge_commit_sha", None, "merge commit"),
])
def test_pr_refusals(example, key, value, match):
    example.gh.pr[key] = value
    with pytest.raises(ValueError, match=match):
        admit(example)
    assert_no_work(example)


@pytest.mark.parametrize("kind", ["stale", "not_on_main", "not_merge", "does_not_contain_pin"])
def test_specs_pin_must_be_exact_merged_head_on_main(example, kind):
    e = example
    if kind == "stale":
        e.gh.pr["head"]["sha"] = e.main
    elif kind == "not_on_main":
        git(e.specs, "update-ref", "refs/heads/main", e.main, e.merge)
    elif kind == "not_merge":
        e.gh.pr["merge_commit_sha"] = e.pin
    else:
        tree = git(e.specs, "rev-parse", "HEAD^{tree}")
        unrelated = git(e.specs, "commit-tree", tree, "-p", e.main, "-m", "Other project head")
        e.gh.pr["merge_commit_sha"] = git(e.specs, "commit-tree", tree, "-p", e.main, "-p", unrelated, "-m", "Other merge")
        git(e.specs, "update-ref", "refs/heads/main", e.gh.pr["merge_commit_sha"], e.merge)
    with pytest.raises(ValueError, match="exact merged head|merge commit must contain"):
        admit(e)
    assert_no_work(e)


@pytest.mark.parametrize("merger", [None, {"login": "devRestain", "type": "Bot"}, {"login": "IridiumScape", "type": "User"},
                                    {"login": "someone", "type": "User"}])
def test_only_a_merge_by_the_owner_is_an_approval(example, merger):
    example.gh.pr["merged_by"] = merger
    with pytest.raises(ValueError, match="merged by the owner's account"):
        admit(example)
    assert_no_work(example)


def test_malformed_gh_data_fails_closed(example):
    with pytest.raises(ValueError, match="invalid paginated"):
        admission.admit(example.draft, PROJECT, root=example.root, target=example.target, gh=lambda *args: {})
    assert_no_work(example)


def test_schema_refusal_does_not_write_work(example):
    example.draft["input_references"].append({"artifact_id": "not-a-complete-reference"})
    with pytest.raises(ValueError, match="WorkSpec schema violation"):
        admit(example)
    assert_no_work(example)


@pytest.mark.parametrize("count", [14, 22])
def test_long_ac_binds_text_and_verify_but_still_checks_assessment_capacity(example, count):
    text = "가" * 1223
    spec_file = example.specs / PROJECT / REQUIREMENTS
    lines = ["---", "tags: [층/요구사항]", "---", "# REQ-1: Large", "", "근거: Outline 1장"]
    lines.extend(line for i in range(1, count + 1) for line in (f"- AC-1-{i}: {text}", "  - Verify: Inspect."))
    spec_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    reviewed(example.specs / PROJECT)
    git(example.specs, "add", "--", PROJECT)
    tree = git(example.specs, "write-tree")
    pin = git(example.specs, "commit-tree", tree, "-p", example.main, "-m", "Large approved project")
    merge = git(example.specs, "commit-tree", tree, "-p", example.main, "-p", pin, "-m", "Merge large project")
    git(example.specs, "update-ref", "refs/heads/main", merge, example.merge)
    example.gh = FakeGh(pin, merge)
    example.draft["input_references"][0]["ref"] = f"Specs@{pin}"
    ids = [f"ac-1-{i}" for i in range(1, count + 1)]
    example.draft["acceptance_criteria"] = [{"criterion_id": cid} for cid in ids]
    if count == 22:
        with pytest.raises(ValueError, match=r"CompletionAssessment.*split off the last \d+ of 22"):
            admit(example)
        assert_no_work(example)
        return

    shown = admission.show(admit(example)["work_id"], root=example.root)
    assert shown["draft"] == example.draft and not shown["verification_errors"]
    spec, resolution = shown["workspec"], shown["receipt"]["resolution"]
    for row in spec["acceptance_criteria"]:
        ac = row["criterion_id"].upper()
        digest = hashlib.sha256(f'["{ac}","{text}","Inspect."]'.encode()).hexdigest()
        assert row["description"] == f"{ac}: sha256:{digest}"
    restored = work_activities._spec_context(resolution, spec, ids)
    assert all(ac["text"] == text and ac["verify"] == "Inspect." for ac in restored["criteria"].values())

    spec_file.write_text(spec_file.read_text().replace("Verify: Inspect.", "Verify: Inspect again.", 1))
    git(example.specs, "add", "--", str(spec_file.relative_to(example.specs)))
    changed = git(example.specs, "commit-tree", git(example.specs, "write-tree"), "-p", pin, "-m", "Change only Verify")
    resolution["input_pins"]["specs"]["ref"] = f"Specs@{changed}"
    with pytest.raises(ValueError, match="ac-1-1: pinned AC/Verify"):
        work_activities._spec_context(resolution, spec, ["ac-1-1"])


def test_after_work_requires_earlier_verified_local_admission(example):
    with pytest.raises(ValueError, match="no admitted Work"):
        example.draft["after_work_ids"] = [SAMPLE_ID]
        admit(example, f"pf.{PROJECT}.b2")
    with pytest.raises(ValueError, match="own work_id"):
        admit(example, SAMPLE_ID)
    del example.draft["after_work_ids"]
    assert admit(example)["work_id"] == SAMPLE_ID
    example.draft["after_work_ids"] = [SAMPLE_ID]
    assert admit(example)["work_id"] == f"pf.{PROJECT}.b2"


@pytest.mark.parametrize(("part", "key", "match"), [("workspec", "objective", "WorkSpec spec_digest"),
                                                     ("draft", "objective", "stored draft"),
                                                     ("receipt", "resolution", "resolution_digest")])
def test_show_detects_tampering(example, part, key, match):
    admit(example)
    path = config.work_revision_dir(SAMPLE_ID, 1, example.root) / f"{part}.json"
    record = json.loads(path.read_bytes())
    record[key] = {"changed": True} if key == "resolution" else "altered"
    path.write_bytes(canonical(record))
    errors = admission.show(SAMPLE_ID, root=example.root)["verification_errors"]
    assert any(match in item for item in errors)


def test_cli_admit_show_and_refuse_duplicate(example, monkeypatch, capsys):
    e = example
    monkeypatch.setattr(config, "repo_root", lambda: e.root)
    original = admission.admit
    monkeypatch.setattr(admission, "admit", lambda *args, **kwargs: original(*args, **kwargs, gh=e.gh))
    draft = e.root / "draft.json"
    draft.write_bytes(canonical(e.draft))
    args = ["admit", "--draft", str(draft), "--project", PROJECT, "--work-id", SAMPLE_ID,
            "--target-kind", "external", "--integration-worktree", str(e.checkout),
            "--worktree-root", e.target["worktree_root"]]
    assert admission.main(args) == 0
    assert json.loads(capsys.readouterr().out)["work_id"] == SAMPLE_ID
    assert admission.main(["show", SAMPLE_ID]) == 0
    assert json.loads(capsys.readouterr().out)["verification_errors"] == []
    assert admission.main(["show", SAMPLE_ID, "--revision", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["verification_errors"] == []
    assert admission.main(["show", SAMPLE_ID, "--revision", "2"]) == 1
    assert "no admitted Work" in capsys.readouterr().err
    assert admission.main(args) == 1
    assert "overwrite" in capsys.readouterr().err


def test_page_roots_follow_the_pinned_project_id(tmp_path):
    tmp_path = tmp_path / "repo"
    base = init(tmp_path, "Operations/Island")
    target = {"repo": str(tmp_path), "integration_branch": "Operations/Island"}
    with pytest.raises(ValueError, match="no usable project id"):
        admission._page_roots(target, base)
    ledger = tmp_path / "Operations/Island/PROJECT_STATE.md"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("---\n/project id=lemnos.island title=x\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "Ledger")
    pinned = git(tmp_path, "rev-parse", "HEAD")
    ledger.write_text("/project id=other\n", encoding="utf-8")
    assert admission._page_roots(target, pinned) == ["Sites/lemnos.island"]
    ledger.write_text('/project id="assets"\n', encoding="utf-8")
    git(tmp_path, "commit", "-qam", "Reserved")
    with pytest.raises(ValueError, match="no usable project id"):
        admission._page_roots(target, git(tmp_path, "rev-parse", "HEAD"))
