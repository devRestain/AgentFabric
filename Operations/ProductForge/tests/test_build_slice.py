"""Fixture Git histories and committed map/locator inputs for the BUILD boundary."""

from copy import deepcopy
from types import SimpleNamespace
import json
import subprocess

import pytest

from productforge import acceptance, build_activities, build_method, lanes, work_activities
from productforge.work_method import DirectorStop
from productforge.work_records import load_core
from spec_tree import TERMS, feature_doc, owner_page, req_doc
from temporalio.exceptions import ApplicationError
from test_build_method import graph_output, method
from test_work_records import RUN_ID


COMPONENT = "Operations/Demo"
DOC = f"{COMPONENT}/SPEC.md"
TRACE = f"{COMPONENT}/TRACE.md"
CODE = f"{COMPONENT}/code.py"
NEIGHBOR = f"{COMPONENT}/neighbor.py"
LOCATOR = {"path": DOC, "section": "Search"}
SPEC_REPO = "devRestain/SpecHub"
FEATURE_DOC_PATH = "spec/features/1-search/1-search.md"
REQ_PATH = "spec/features/1-search/REQ-10-Search.md"
MAIN_DOC = "# Demo\n\n## Search\n\nSearch is case insensitive.\n\n## Other\n\nDo not change this section.\n"
AC = "- AC-10-1: Search is case insensitive.\n  - Verify: Search for HELLO and find hello.\n"
REQ_BODY = f"근거: Outline 1장\n\n{AC}"
REQ = req_doc("REQ-10", "Search", REQ_BODY)


def git(repo, *args, input=None):
    return subprocess.run(["git", "-C", str(repo), *args], input=input, capture_output=True, text=True,
                          check=True).stdout.strip()


def commit(repo, changes):
    for path, data in changes.items():
        name = repo / path
        if data is None:
            name.unlink()
        else:
            name.parent.mkdir(parents=True, exist_ok=True)
            name.write_text(data)
    git(repo, "add", "--", *changes)
    git(repo, "commit", "-qm", "Fixture")
    return git(repo, "rev-parse", "HEAD")


def block(kind, **row):
    return f"```{kind}\n{json.dumps(row)}\n```\n"


def reference(spec_pin, **changes):
    row = {"repo": SPEC_REPO, "project": "demo", "feature": "search", "ref": spec_pin, "path": f"demo/{FEATURE_DOC_PATH}"}
    return block("specs-reference", **(row | changes))


def candidate_doc(ref):
    return MAIN_DOC.replace("Search is case insensitive.\n", ref)


def trace(**aliases):
    return block("specs-trace", feature="search", aliases=aliases or {"SEARCH-1": ["AC-10-1"]})


def feature_index(intent, *, with_req=True, with_locator=True, extra=""):
    loc = f"## Target locator\n```json\n{json.dumps(LOCATOR)}\n```\n" if with_locator else ""
    body = f"{loc}\n{extra}".strip()
    return feature_doc(
        1, "search", fid="search", band=(10, 19), summary="Search.",
        req_links=[("REQ-10: Search", "REQ-10-Search.md")] if with_req else [],
        authority=intent,
        extra_body=body,
    )


OUTLINE_MD = owner_page({"search": "search"})


@pytest.fixture
def slice_case(tmp_path):
    repos = tmp_path / "target", tmp_path / "specs"
    for repo in repos:
        repo.mkdir()
        git(repo, "init", "-q", "-b", COMPONENT if repo == repos[0] else "main")
        git(repo, "config", "user.email", "test@example.org")
        git(repo, "config", "user.name", "Fixture")
    target_repo, spec_repo = repos
    base = commit(target_repo, {DOC: MAIN_DOC, CODE: "# Base", NEIGHBOR: "# Preserve"})
    git(target_repo, "update-ref", "refs/heads/main", base)
    files = {
        "demo/spec/Outline.md": OUTLINE_MD,
        "demo/spec/용어.md": TERMS,
        f"demo/{FEATURE_DOC_PATH}": feature_index("specs"),
        f"demo/{REQ_PATH}": REQ,
    }
    pin = "Specs@" + commit(spec_repo, files)
    snapshot = {"repo": "devRestain/AgentFabric", "branch": "main", "commit": base,
                "features": {"search": {"authority": "target", "locator": LOCATOR},
                             "neighbor": {"authority": "target", "locator": {"path": NEIGHBOR}}}}
    plan = {"slice_id": "D-1", "source": {"repo": snapshot["repo"], "component_root": COMPONENT, "commit": base,
                                           "read_roots": []},
            "edited_features": ["search"], "verify_only_features": ["neighbor"], "transfers": {"search": "specs"},
            "target_paths": [DOC, TRACE, CODE], "change": [], "preserve": [], "exclude": []}
    context = {"pin": pin, "criteria": {"ac-10-1": acceptance.parse_acceptance([(REQ_PATH, REQ.encode())])["AC-10-1"]},
               "slice": {"plan": plan, "authority_snapshot": snapshot, "specs_repo": str(spec_repo),
                         "base_commit": base, "pure_fix": False,
                         "specs_approval": {"repository": SPEC_REPO, "number": 1, "merged_by": "devRestain"}}}
    target = {"kind": "agentfabric", "repo": str(target_repo), "integration_worktree": str(target_repo),
              "integration_branch": COMPONENT}
    return target_repo, spec_repo, target, context


def candidate(target, context, head):
    return build_activities.check_slice_candidate(target, head, project="demo", context=context)


def test_promotion_pending_then_default_branch_activation_and_pure_fix(slice_case):
    repo, _, target, context = slice_case
    head = commit(repo, {DOC: candidate_doc(reference(context["pin"])), TRACE: trace()})
    proof = candidate(target, context, head)
    assert proof["changed_paths"] == [DOC, TRACE]
    assert proof["integration_head"] == head
    assert git(repo, "rev-parse", "main") != head  # Candidate is not activation.
    next_context = deepcopy(context)
    next_context["slice"]["base_commit"] = head
    with pytest.raises(ValueError, match="default-branch reference state"):
        candidate(target, next_context, head)

    original = git(repo, "rev-parse", "main")
    owner_merge = git(repo, "commit-tree", f"{head}^{{tree}}", "-p", original, "-p", head, input="Owner merge\n")
    git(repo, "update-ref", "refs/heads/main", owner_merge)
    git(repo, "update-ref", f"refs/heads/{COMPONENT}", owner_merge, head)
    handoff = next_context["slice"]
    handoff["base_commit"] = handoff["authority_snapshot"]["commit"] = owner_merge
    handoff["authority_snapshot"]["features"]["search"].update(authority="specs", ref=context["pin"])
    handoff["plan"] = None
    del handoff["authority_snapshot"]["features"]["neighbor"]
    handoff["pure_fix"] = True
    fixed = commit(repo, {CODE: "# Fixed"})
    assert candidate(target, next_context, fixed)["changed_paths"] == [CODE]
    assert reference(context["pin"]) in git(repo, "show", f"{fixed}:{DOC}") + "\n"


def test_withdrawn_promotion_does_not_change_authority(slice_case):
    repo, spec_repo, target, context = slice_case
    promoted = commit(repo, {DOC: candidate_doc(reference(context["pin"])), TRACE: trace()})
    assert candidate(target, context, promoted)["integration_head"] == promoted
    withdrawn = commit(repo, {DOC: MAIN_DOC, TRACE: None})
    assert git(repo, "rev-parse", "main") == context["slice"]["authority_snapshot"]["commit"]

    # Q1 supplies owner-confirmed abandonment and a new admission. The old
    # approved promotion is history, not effective authority for the next slice.
    context["pin"] = "Specs@" + commit(spec_repo, {f"demo/{FEATURE_DOC_PATH}": feature_index("target")})
    handoff = context["slice"]
    handoff["base_commit"] = withdrawn
    handoff["plan"]["transfers"] = {}
    head = commit(repo, {DOC: MAIN_DOC.replace("Search is case insensitive.", "Search ignores case."), TRACE: trace()})
    assert candidate(target, context, head)["changed_paths"] == [DOC, TRACE]


def test_demote_exact_active_contract(slice_case):
    repo, spec_repo, target, context = slice_case
    old_pin = context["pin"]
    promoted = commit(repo, {DOC: candidate_doc(reference(old_pin)), TRACE: trace()})
    git(repo, "update-ref", "refs/heads/main", promoted)
    previous = f"https://github.com/{SPEC_REPO}/blob/{old_pin.removeprefix('Specs@')}/demo/{FEATURE_DOC_PATH}"
    context["pin"] = "Specs@" + commit(spec_repo, {
        f"demo/{FEATURE_DOC_PATH}": feature_index("target"),
        f"demo/{REQ_PATH}": f"{REQ}\n[Previous feature]({previous})\n",
    })
    handoff = context["slice"]
    handoff["base_commit"] = handoff["authority_snapshot"]["commit"] = promoted
    handoff["authority_snapshot"]["features"]["search"].update(authority="specs", ref=old_pin)
    handoff["plan"]["transfers"]["search"] = "target"
    norm = "Search is case insensitive.\n\n### REQ-10: Search\n\n" + AC
    head = commit(repo, {DOC: MAIN_DOC.replace("Search is case insensitive.\n", norm), TRACE: "# Local trace\n\n" + trace()})
    assert candidate(target, context, head)["changed_paths"] == [DOC, TRACE]
    assert git(repo, "rev-parse", "main") == promoted
    context["pin"] = "Specs@" + commit(spec_repo, {f"demo/{REQ_PATH}": REQ})
    with pytest.raises(ValueError, match="cite the exact previous"):
        candidate(target, context, head)


@pytest.mark.parametrize("fault,match", [
    ("path", "outside admitted target paths"), ("rename", "outside admitted target paths"),
    ("no-doc", "missing the required Specs reference"), ("no-trace", "missing changed target spec or trace"),
    ("repo", "exact Specs repo/project/feature/pin/path"), ("pin", "exact Specs repo/project/feature/pin/path"),
    ("feature", "unapproved target reference change"), ("project", "exact Specs repo/project/feature/pin/path"),
    ("requirements", "exact Specs repo/project/feature/pin/path"), ("ac", "exact acceptance IDs"),
    ("subset", "pinned feature obligations"), ("verify", "pinned feature obligations"),
    ("duplicate", "ambiguous specs-reference"), ("prose", "only the reference and links"),
    ("unaffected", "outside the approved primary sections"), ("broken-link", "broken target reference link"),
])
def test_reject_bad_aggregate_candidate(slice_case, fault, match):
    repo, _, target, context = slice_case
    ref = reference(context["pin"])
    mapping = {"repo": {"repo": "elsewhere/Specs"}, "pin": {"ref": "Specs@" + "a" * 40},
               "feature": {"feature": "other"}, "project": {"project": "wrong"},
               "requirements": {"path": "demo/spec/other.md"}}
    if fault in mapping:
        ref = reference(context["pin"], **mapping[fault])
    doc = candidate_doc(ref)
    changes = {DOC: doc, TRACE: trace()}
    if fault == "path":
        changes[NEIGHBOR] = "Changed by a merge resolution or a continuation"
    if fault == "rename":
        changes[NEIGHBOR] = None
        changes[CODE] = "# Preserve"
    if fault == "no-doc":
        del changes[DOC]
    if fault == "no-trace":
        del changes[TRACE]
    if fault == "ac":
        changes[TRACE] = trace(**{"SEARCH-1": ["AC-10-2"]})
    if fault == "subset":
        context["criteria"] = {}
    if fault == "verify":
        context["criteria"]["ac-10-1"]["verify"] = "Different"
    if fault == "duplicate":
        changes[DOC] += "\n## Duplicate\n\n" + ref
    if fault == "prose":
        changes[DOC] = candidate_doc(ref + "\nStill normative prose.\n")
    if fault == "unaffected":
        changes[DOC] += "Unexpected extra text.\n"
    if fault == "broken-link":
        changes[DOC] = candidate_doc(ref + "\n[Missing](absent.md)\n")
    head = commit(repo, changes)
    with pytest.raises(ValueError, match=match):
        candidate(target, context, head)


@pytest.mark.asyncio
async def test_mechanical_node_and_exact_head(slice_case, monkeypatch):
    repo, _, target, context = slice_case
    base = context["slice"]["base_commit"]
    head = commit(repo, {DOC: candidate_doc(reference(context["pin"])), TRACE: trace()})
    async def admitted(*_):
        return {}, {}

    monkeypatch.setattr(work_activities, "_read_admission", admitted)
    monkeypatch.setattr(work_activities, "_spec_context", lambda *_: context)
    inputs = {"node": {"handler_id": "productforge.slice_check"}, "assignment": None, "target": target,
              "integration_head": head, "project": "demo", "work_id": "pf.demo.b1", "work_spec_revision": 1}
    result = await work_activities.run_work_node(inputs)
    assert result["checks_passed"] and result["slice_evidence"]["base_commit"] == base
    result = await work_activities.run_work_node(dict(inputs, integration_head=base))
    assert not result["checks_passed"] and "changed outside" in result["summary"]
    with pytest.raises(ApplicationError, match="changed outside"):
        await work_activities.work_integration_head({"target": dict(target, slice_require_exact_base=True), "target_base": base})


def test_receipt_binds_slice_to_original_base_and_full_ac_verify(slice_case):
    _, _, target, context = slice_case
    handoff = context["slice"]
    binding = {"scope_ref": "D-1", "plan": handoff["plan"], "specs_commit": context["pin"].removeprefix("Specs@"),
               "criteria": {cid.upper(): row for cid, row in context["criteria"].items()}}
    resolution = {"method_inputs": {"scope_ref": "D-1", "slice": binding}, "target": target, "project": "demo",
                  "specs_repo": handoff["specs_repo"], "authority_snapshot": handoff["authority_snapshot"],
                  "specs_approval": handoff["specs_approval"], "input_pins": {
                      "specs": {"ref": context["pin"]}, "target": {"commit": handoff["base_commit"]}}}
    spec = {"constraints": '{"scope_ref":"D-1","change_level":"detail"}', "acceptance_criteria": [
        {"criterion_id": "ac-10-1", "description": acceptance.description(context["criteria"]["ac-10-1"])}]}
    actual = work_activities._spec_context(resolution, spec, ["ac-10-1"])
    assert actual["slice"] == handoff
    assert actual["criteria"] == context["criteria"]
    resolution["method_inputs"]["scope_ref"] = "D-2"
    with pytest.raises(ValueError, match="matching resolved scope_ref"):
        work_activities._spec_context(resolution, spec, ["ac-10-1"])


@pytest.mark.asyncio
async def test_rejected_aggregate_stops_before_any_later_checks(slice_case):
    repo, _, target, context = slice_case
    head = commit(repo, {CODE: "# Missing spec and trace"})
    result = await build_activities.run_slice_check(target, head, project="demo", context=context)
    halted = []

    async def notice(*args, **kwargs):
        pass

    run = SimpleNamespace(admitted={"context": context}, checks=[], findings=[], notice=notice)
    state = {"implementations": {}, "implement_nodes": {}}
    segment = SimpleNamespace(run=run, data=state, nodes={"aggregate": {"handler_id": "productforge.slice_check"}},
                              halt=halted.append)
    handler = build_method.BuildMethod.handlers["productforge.slice_check"]
    assert not handler.success(result)
    await handler.settled(segment, "aggregate", "effect", result, False)
    assert len(halted) == 1 and isinstance(halted[0], DirectorStop)
    assert run.checks[0]["exit_code"] == 1
    run.head = head
    segment.results = {"pf.slice-check": result}
    with pytest.raises(DirectorStop, match="did not pass the aggregate check"):
        await build_method.BuildMethod().evaluate(run, segment, {})


def test_compiler_inserts_aggregate_before_manager_check_and_requires_exact_paths(method):
    graph = graph_output(method["definition"])
    paths = frozenset({"src/1.py"})
    compiled = build_method.compile_graph(graph, **method, work_run_id=RUN_ID, segment_index=1,
                                          contract=load_core(), target_paths=paths)
    decision, = [node for node in compiled["nodes"] if node.get("handler_id") == "productforge.slice_check"]
    assert decision["node_kind"] == "decision" and "task_reference" not in decision
    assert all(row["node_id"] != decision["node_id"] for row in compiled["assignments"])
    edges = {(e["source_node_id"], e["target_node_id"], e["condition"]) for e in compiled["edges"]}
    assert ("merge", decision["node_id"], "success") in edges
    assert (decision["node_id"], "check", "success") in edges
    assert ("merge", "check", "success") not in edges
    graph["nodes"][0]["task"]["scope"] = ["src/"]
    assert any("exact admitted slice path" in error for error in build_method.validate_build_graph(graph, **method, target_paths=paths))


def test_only_validated_target_features_can_be_empty():
    base_files = [
        ("Outline.md", OUTLINE_MD.encode()),
        ("용어.md", TERMS.encode()),
        ("features/1-search/1-search.md", feature_index("target", with_req=False).encode()),
    ]
    assert acceptance.parse_acceptance(base_files) == {}
    assert lanes._requirements(acceptance.acceptance_sources(base_files)) == []
    # Without untouched text or a Target locator, target feature without REQ files fails.
    no_locator = (
        "---\nid: search\nreqs: REQ-10..REQ-19\nauthority: target\ntags: [층/기능]\n---\n"
        "# 1. search\n\nSearch behavior needs detailing.\n"
    ).encode()
    with pytest.raises(ValueError, match="Target locator"):
        acceptance.parse_acceptance([base_files[0], base_files[1], ("features/1-search/1-search.md", no_locator)])
    # A malformed AC inside a REQ file is still rejected.
    with_bad_req = [
        base_files[0],
        base_files[1],
        ("features/1-search/1-search.md", feature_index("target", with_req=True).encode()),
        ("features/1-search/REQ-10-Search.md", (REQ + "- AC-10-2 missing colon\n").encode()),
    ]
    with pytest.raises(ValueError, match="malformed AC"):
        acceptance.parse_acceptance(with_bad_req)
