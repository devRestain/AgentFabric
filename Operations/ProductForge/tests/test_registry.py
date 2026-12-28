"""Team admission resolution and Core assignment compatibility."""

from dataclasses import replace
import json
from pathlib import Path
import shutil

from jsonschema import Draft202012Validator
from operationkit import work
from operationkit.canonical import digest, sha256
import pytest

from productforge import registry
from productforge.config import operation_root, repo_root
from productforge.work_methods import SPEC_CAPABILITIES

CAPABILITIES = {
    handler: registry.Capability("1.2.3", f"{handler} {{task}}", {"type": "object", "additionalProperties": False})
    for handler in ("implement", "integrate", "review")
}


@pytest.fixture
def op(tmp_path: Path) -> Path:
    for path in ("config", "worker-skills", "souls"):
        shutil.copytree(operation_root() / path, tmp_path / path)
    return tmp_path


def _edit_json(path, mutate):
    doc = json.loads(path.read_text())
    mutate(doc)
    path.write_text(json.dumps(doc))


def _assignment_schema():
    return json.loads((repo_root() / "Core/schemas/GraphAssignment.schema.json").read_text())


def test_registered_build_team():
    reg = registry.load_registry()
    assert reg.version == 1
    assert reg.teams["build"] == {
        "manager_role": "build_manager",
        "candidate_roles": ["build_implement", "build_integrate", "build_review"],
        "evaluator_role": "build_eval",
        "max_parallel_branches": 4,
        "method": {"method_id": "build", "method_version": 1},
        "continuation": {"max_segments": 3, "max_repeated_gaps": 2},
    }
    with pytest.raises(registry.RegistryError, match="unknown Team"):
        registry.resolve_team("missing", CAPABILITIES, registry=reg)
    with pytest.raises(registry.RegistryError, match="missing capability.*review"):
        registry.resolve_team("build", {k: v for k, v in CAPABILITIES.items() if k != "review"}, registry=reg)


@pytest.mark.parametrize("mutate,message", [
    (lambda doc: doc.update(version=True), "unsupported registry version"),
    (lambda doc: doc.update(officers={}), "expected fields version teams"),
    (lambda doc: doc["teams"]["build"].update(manager_role="missing"), "unknown interactive executor role"),
    (lambda doc: doc["teams"]["build"].update(evaluator_role="system1"), "unknown interactive executor role"),
    (lambda doc: doc["teams"]["build"]["candidate_roles"].append("missing"), "unknown interactive executor role"),
    (lambda doc: doc["teams"]["build"].update(candidate_roles=["build_implement"] * 2), "distinct role names"),
    (lambda doc: doc["teams"]["build"]["candidate_roles"].append("spec_draft_full"), "no build v1 handler"),
    (lambda doc: doc["teams"]["build"].update(max_parallel_branches=5), "max_parallel_branches"),
    (lambda doc: doc["teams"]["build"]["method"].update(method_version=2), "only build v1"),
    (lambda doc: doc["teams"]["build_plan"]["method"].update(method_version=1), "only build_plan v2"),
    (lambda doc: doc["teams"]["build_plan"]["continuation"].update(max_segments=2), "two corrections"),
    (lambda doc: doc["teams"]["build"]["continuation"].update(max_segments=0), "continuation.max_segments"),
])
def test_invalid_teams_are_refused(op, mutate, message):
    _edit_json(op / "config/registry.json", mutate)
    with pytest.raises(registry.RegistryError, match=message):
        registry.load_registry(op_root=op)


@pytest.mark.parametrize("ref", ["pi:gpt-6.2-sol:high", "claude:sonnet-5.6:xhigh"])
def test_evaluator_cannot_share_an_executor_with_manager_or_any_candidate(op, ref):
    _edit_json(op / "config/role-bindings.json", lambda doc: doc["roles"].update(build_eval=[ref]))
    with pytest.raises(registry.RegistryError, match="evaluator executors must be disjoint"):
        registry.load_registry(op_root=op)


@pytest.mark.parametrize("ref", ["pi:gpt-6.2-sol:high", "claude:sonnet-5.6:high", "antigravity:neon:xhigh"])
def test_spec_evaluator_is_independent_of_graph_and_internal_providers(op, ref):
    _edit_json(op / "config/role-bindings.json", lambda doc: doc["roles"].update(spec_macro_review=[ref]))
    with pytest.raises(registry.RegistryError, match="disjoint.*internal roles"):
        registry.load_registry(op_root=op)


def test_cycle_fallback_evaluator_requires_the_registered_readiness_gate(op):
    _edit_json(op / "config/executors.json", lambda doc: doc["roles"]["spec_readiness_gate"].update(
        executors=["productforge:other-gate:v1"]))
    with pytest.raises(registry.RegistryError, match=r"spec_cycle requires deterministic spec_readiness_gate"):
        registry.load_registry(op_root=op)


@pytest.mark.parametrize("edit", [lambda team: team.update(manager_role="build_manager"),
                                  lambda team: team["methods"].pop(), lambda team: team["candidate_roles"].pop()])
def test_invalid_spec_team(op, edit):
    _edit_json(op / "config/registry.json", lambda doc: edit(doc["teams"]["spec"]))
    with pytest.raises(registry.RegistryError, match=r"teams\.spec"):
        registry.load_registry(op_root=op)


@pytest.mark.parametrize("role", ["spec_method", "missing", "build_review", [], "spec_macro_review"])
def test_spec_cycle_manager_must_be_interactive_single_and_disjoint(op, role):
    _edit_json(op / "config/registry.json", lambda doc: doc["teams"]["spec"]["methods"][1].update(manager_role=role))
    with pytest.raises(registry.RegistryError, match="disjoint|manager_role requires one interactive executor"):
        registry.load_registry(op_root=op)


def test_spec_team_resolves_fixed_methods_with_a_dedicated_manager(op):
    reg = registry.load_registry(op_root=op)
    assert reg.teams["spec"]["continuation"] == {"max_segments": 3, "max_repeated_gaps": 3}
    assert reg.teams["spec"]["max_parallel_branches"] == 4
    with pytest.raises(registry.RegistryError, match="select a registered method"):
        registry.resolve_team("spec", SPEC_CAPABILITIES, registry=reg)
    definitions = [registry.resolve_team("spec", SPEC_CAPABILITIES, method_id=method, registry=reg)
                   for method in ("spec_outline", "spec_cycle")]
    assert reg.executors.deterministic_roles["spec_method"] == "productforge:spec-method:v1"
    assert definitions[0]["evaluator_executor_id"] == "productforge.outline-check.v1"
    assert definitions[1]["evaluator_executor_id"] == "claude.opus-5-6.high"
    assert definitions[1]["fallback_evaluator_executor_id"] == "productforge.readiness-gate.v1"
    assert definitions[1]["executor_refs"]["productforge.readiness-gate.v1"] == "productforge:readiness-gate:v1"
    assert "fallback_evaluator_executor_id" not in definitions[0]
    assert "method_manager_role" not in definitions[0] and "spec_manager" not in definitions[0]["role_bindings"]
    assert definitions[0]["continuation"]["max_repeated_gaps"] == 1
    cycle = definitions[1]
    assert cycle["method_manager_role"] == "spec_manager"
    assert cycle["method_manager_executor_id"] == "pi.gpt-6-2-sol.high"
    assert cycle["role_bindings"][cycle["method_manager_role"]] == [cycle["executor_refs"][cycle["method_manager_executor_id"]]]
    assert cycle["method_manager_role_digest"].startswith("sha256:")
    assert not reg.executors.roles["spec_manager"].use
    for ref in definitions:
        assert ref["manager_role"] == "spec_method"
        assert ref["manager_executor_id"] == "productforge.spec-method.v1"
        assert ref["executor_refs"][ref["manager_executor_id"]] == "productforge:spec-method:v1"
        assert "model_guide_digest" not in ref
        composite = "productforge.spec-feature-loop.v1"
        assert ref["composite_executors"] == {composite: ["antigravity.neon.xhigh", "pi.gpt-6-2-sol.high", "claude.sonnet-5-6.high"]}
        candidate = next(row for row in ref["candidate_executors"] if row["executor_id"] == composite)
        assert candidate["role_id"] == "spec_feature_loop"
    assert definitions[0]["definition_digest"] != definitions[1]["definition_digest"]
    soul = op / "souls/spec-manager.md"
    soul.write_bytes(soul.read_bytes() + b"\n")
    reloaded = registry.load_registry(op_root=op)
    assert registry.resolve_team("spec", SPEC_CAPABILITIES, method_id="spec_outline", registry=reloaded) == definitions[0]
    changed = registry.resolve_team("spec", SPEC_CAPABILITIES, method_id="spec_cycle", registry=reloaded)
    assert changed["definition_digest"] != cycle["definition_digest"]
    assert changed["method_manager_role_digest"] != cycle["method_manager_role_digest"]
    skill = op / "worker-skills/pf-spec-issues/SKILL.md"
    skill.write_bytes(skill.read_bytes() + b"\n")
    changed = registry.resolve_team("spec", SPEC_CAPABILITIES, method_id="spec_cycle", registry=registry.load_registry(op_root=op))
    assert changed["definition_digest"] != definitions[1]["definition_digest"]


def test_distinct_executor_refs_must_not_collapse_to_the_same_core_id(op):
    def add_alias(doc):
        doc["harnesses"]["pi"]["models"]["gpt-6-2-sol"] = "different-model"

    _edit_json(op / "config/executors.json", add_alias)
    _edit_json(op / "config/role-bindings.json", lambda doc: doc["roles"].update(build_integrate=["pi:gpt-6-2-sol:high"]))
    with pytest.raises(registry.RegistryError, match="both map to"):
        registry.load_registry(op_root=op)


def test_model_guide_exposes_profiles_for_manager_selection(op):
    # A distinct integration executor still does not need a guide row.
    _edit_json(op / "config/role-bindings.json", lambda doc: doc["roles"].update(build_integrate=["pi:gpt-6.2-sol:max"]))
    reg = registry.load_registry(op_root=op)
    profiles = {profile.executor: profile for profile in reg.model_guide.executors}
    assert set(profiles) == {e.ref for role in ("build_implement", "build_review")
                             for e in reg.executors.roles[role].executors}
    assert profiles["claude:sonnet-5.6:xhigh"].good_for == {"review-deep"}
    assert reg.model_guide.traits["review-deep"]


@pytest.mark.parametrize("replacement,message", [
    ("", "executor 'claude:sonnet-5.6:high' is not profiled in the guide"),
    ("claude:opus-5.6:high", "executor 'claude:sonnet-5.6:high' is not profiled in the guide"),
    ("invalid", "invalid executor key"),
])
def test_invalid_model_guides_are_refused(op, replacement, message):
    path = op / "config/model-guide.md"
    text = path.read_text()
    prefix = "| claude:sonnet-5.6:high |"
    row = next(line for line in text.splitlines() if line.startswith(prefix))
    new_row = row.replace("claude:sonnet-5.6:high", replacement) + "\n" if replacement else ""
    path.write_text(text.replace(row + "\n", new_row))
    with pytest.raises(registry.RegistryError, match=message):
        registry.load_registry(op_root=op)


def test_missing_guide_is_refused(op):
    (op / "config/model-guide.md").unlink()
    with pytest.raises(registry.RegistryError, match="model-guide.md"):
        registry.load_registry(op_root=op)


def test_executor_ids_match_the_live_core_schema():
    validate_id = Draft202012Validator(_assignment_schema()["properties"]["executor_id"]).validate
    for ref, expected in {
        "pi:gpt-6.2-sol:high": "pi.gpt-6-2-sol.high",
        "claude:opus-5.6:high": "claude.opus-5-6.high",
        "antigravity:neon:xhigh": "antigravity.neon.xhigh",
        "productforge:spec-feature-loop:v1": "productforge.spec-feature-loop.v1",
        "productforge:spec-method:v1": "productforge.spec-method.v1",
    }.items():
        assert registry.executor_id(ref) == expected
        validate_id(expected)
    for ref in ("pi:Sol:high", "pi:sol:high\n", "pi:sol", f"pi:{'a' * 96}:high"):
        with pytest.raises(registry.RegistryError):
            registry.executor_id(ref)


def test_pins_and_definition_digest_are_exact_and_stable(op):
    reg = registry.load_registry(op_root=op)
    resolved = registry.resolve_team("build", CAPABILITIES, registry=reg)
    first_implement, *_, review_high, review_xhigh = resolved["candidate_executors"]
    cap = CAPABILITIES["implement"]
    assert first_implement == {
        "executor_id": "antigravity.hydrogen.high",
        "role_id": "build_implement",
        "role_version": "1.0.0",
        "role_digest": "sha256:" + digest({
            "role": reg.executors.role_entries["build_implement"],
            "souls": [sha256((op / file).read_bytes()) for file in reg.executors.roles["build_implement"].souls],
            "skills": [sha256((op / "worker-skills/pf-build-implement/SKILL.md").read_bytes())],
        }),
        "capability_id": "productforge.implement",
        "capability_version": "1.2.3",
        "capability_digest": "sha256:" + digest({"prompt_template": cap.prompt_template, "schema": cap.schema}),
    }
    assert [review_high["executor_id"], review_xhigh["executor_id"]] == ["claude.sonnet-5-6.high", "claude.sonnet-5-6.xhigh"]
    assert review_high == dict(review_xhigh, executor_id="claude.sonnet-5-6.high")
    assert resolved["manager_executor_id"] == "pi.gpt-6-2-sol.high"
    assert resolved["evaluator_executor_id"] == "claude.opus-5-6.high"
    assert resolved["executor_refs"][review_xhigh["executor_id"]] == "claude:sonnet-5.6:xhigh"
    assert resolved["model_guide_digest"] == "sha256:" + sha256((op / "config/model-guide.md").read_bytes())
    assert resolved["definition_digest"] == "sha256:" + digest({k: v for k, v in resolved.items() if k != "definition_digest"})
    _edit_json(op / "config/registry.json", lambda doc: doc.update(teams={"build": dict(reversed(list(reg.teams["build"].items())))}))
    reordered = dict(CAPABILITIES, implement=replace(cap, schema=dict(reversed(list(cap.schema.items())))))
    assert registry.resolve_team("build", reordered, registry=registry.load_registry(op_root=op)) == resolved


def test_pins_change_with_role_and_capability_material(op):
    def resolve(**capabilities):
        return registry.resolve_team("build", dict(CAPABILITIES, **capabilities), registry=registry.load_registry(op_root=op))

    before = resolve()
    role_digest = before["candidate_executors"][0]["role_digest"]
    for path in (op / "souls/build-implementer.md", op / "worker-skills/pf-build-implement/SKILL.md"):
        path.write_bytes(path.read_bytes() + b"\n")
        after = resolve()
        assert after["candidate_executors"][0]["role_digest"] != role_digest
        assert after["definition_digest"] != before["definition_digest"]
        before, role_digest = after, after["candidate_executors"][0]["role_digest"]
    _edit_json(op / "config/executors.json", lambda doc: doc["roles"]["build_implement"].update(description="Changed role"))
    after_role = resolve()
    assert after_role["candidate_executors"][0]["role_digest"] != role_digest
    cap = CAPABILITIES["implement"]
    for edited in (replace(cap, prompt_template="new {task}"), replace(cap, schema={"type": "array"})):
        after = resolve(implement=edited)
        assert after["candidate_executors"][0]["role_digest"] == after_role["candidate_executors"][0]["role_digest"]
        assert after["candidate_executors"][0]["capability_digest"] != after_role["candidate_executors"][0]["capability_digest"]
        assert after["definition_digest"] != after_role["definition_digest"]


def test_model_guide_text_changes_definition_without_changing_candidate_pins(op):
    before = registry.resolve_team("build", CAPABILITIES, registry=registry.load_registry(op_root=op))
    path = op / "config/model-guide.md"
    path.write_bytes(path.read_bytes() + b"\nNew owner note.\n")
    after = registry.resolve_team("build", CAPABILITIES, registry=registry.load_registry(op_root=op))
    assert after["candidate_executors"] == before["candidate_executors"]
    assert after["model_guide_digest"] != before["model_guide_digest"]
    assert after["definition_digest"] != before["definition_digest"]


def test_resolved_team_accepts_exact_role_and_capability_pins_in_core_graph():
    definition = registry.resolve_team("build", CAPABILITIES)
    pin = "sha256:" + "a" * 64
    spec = work.admit_draft(
        {"target_kind": "team", "target_name": "build", "objective": "Build an example",
         "acceptance_criteria": [{"criterion_id": "done", "description": "It works"}]},
        work_id="example", work_spec_revision=1, owner_operation_id="productforge", admission_receipt_id="admission",
        pins=dict(core_version="1.0.0", core_digest=pin, schema_version="3.0.0", semantic_version="1.0.0", semantic_digest=pin),
    )
    identity = dict(graph_id="example.graph", graph_revision=1)
    nodes = [dict(identity, node_id=name, node_kind=kind, max_attempts=1)
             for name, kind in [("implement", "task"), ("integrate", "task"), ("done", "terminal")]]
    edges = [dict(identity, edge_id=f"e{n}", source_node_id=src, target_node_id=dst, condition="success")
             for n, (src, dst) in enumerate([("implement", "integrate"), ("integrate", "done")])]
    graph = dict(identity, owner_operation_id="productforge", start_node_id="implement", max_steps=4,
                 engine_id="agentfabric.operation.temporal_langgraph", engine_version=work.COMPILE_RULES_VERSION,
                 node_ids=[node["node_id"] for node in nodes], edge_ids=[edge["edge_id"] for edge in edges])
    graph["graph_digest"] = work.graph_digest(graph, nodes, edges)
    assignments = [dict(
        identity, **next(c for c in definition["candidate_executors"] if c["role_id"] == role
                         and c["executor_id"] == definition["manager_executor_id"]),
        node_id=node, owner_operation_id="productforge", work_run_id="run", work_spec_revision=1,
        work_spec_digest=spec["spec_digest"], assignment_generation=1, selection_authority=authority,
        semantic_version="1.0.0", semantic_digest=pin, admission_receipt_id="admission",
    ) for node, role, authority in [
        ("implement", "build_implement", "bounded_manager"), ("integrate", "build_integrate", "operation_fixed"),
    ]]
    for assignment in assignments:
        Draft202012Validator(_assignment_schema()).validate(assignment)
    limits = dict(max_graph_nodes=8, max_graph_edges=8, max_graph_steps=8, max_graph_attempts=2, max_graph_parallel_branches=4)
    errors, plan = work.validate_graph_v3(spec, definition, graph, nodes, edges, assignments, limits)
    assert not errors and plan["start"] == "implement"
    assignments[0]["capability_digest"] = pin
    errors, plan = work.validate_graph_v3(spec, definition, graph, nodes, edges, assignments, limits)
    assert plan is None and any("pins do not match" in error for error in errors)
