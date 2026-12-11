import pytest
from operationkit import work
from operationkit.canonical import sha256

from productforge import build_method, registry, schemas, work_records
from test_work_records import RUN_ID, sample_spec


def graph_output(definition, *, count=1, sequential=False):
    pick = {row["capability_id"]: row["executor_id"] for row in definition["candidate_executors"]}
    nodes, edges = [], []

    def add(node_id, handler, *, scope=(), criteria=(), **extras):
        nodes.append(dict(node_id=node_id, handler=handler, executor_id=pick.get(f"productforge.{handler}"),
                          max_attempts=1, task=dict(goal="Implement or verify", scope=list(scope),
                                                    check="make test", criterion_ids=list(criteria)), **extras))

    def link(src, dst):
        edges.append({"source": src, "target": dst, "condition": "success"})

    for i in range(1, count + 1):
        add(f"task{i}", "implement", scope=[f"src/{i}.py"], criteria=["ac-1-1"])
        add(f"review{i}", "review", reviews=f"task{i}")
        link(f"task{i}", f"review{i}")
        link(f"review{i}", f"task{i + 1}" if sequential and i < count else "merge")
    add("merge", "integrate")
    add("check", "check")
    link("merge", "check")
    return {"summary": "구현과 검토를 나눴습니다. 통합 후 검사합니다.", "nodes": nodes, "edges": edges, "start_node_id": "task1"}


@pytest.fixture
def method(tmp_path):
    reg = registry.load_registry()
    definition = registry.resolve_team("build", build_method.CAPABILITIES, registry=reg)
    contract = work_records.load_core()
    return dict(spec=sample_spec(work_records.live_pins(contract)), criterion_ids=["ac-1-1"], definition=definition,
                guide=reg.model_guide, target=tmp_path.resolve(), decisions={key: "allow" for key in definition["executor_refs"]})


def compile_and_validate(graph, method):
    contract = work_records.load_core()
    schemas.validate_node_result("build_graph_v1", graph)
    compiled = build_method.compile_graph(graph, **method, work_run_id=RUN_ID, segment_index=1, contract=contract)
    spec, nodes, edges, assignments = (compiled[k] for k in ("graph_spec", "nodes", "edges", "assignments"))
    args = method["spec"], method["definition"], spec, nodes, edges, assignments, contract.limits
    assert work.validate_graph(*args) == []
    assert spec["graph_digest"] == work.graph_digest(spec, nodes, edges)
    assert sorted({row["selection_authority"] for row in assignments}) == ["bounded_manager", "operation_fixed"]
    assert not any(row["node_id"] == "check" for row in assignments)
    return compiled, args


def test_parallel_join_and_review_retry_compile(method, tmp_path):
    graph = graph_output(method["definition"], count=2)
    graph["edges"].append({"source": "review1", "target": "task1", "condition": "failure", "max_traversals": 2})
    compiled, args = compile_and_validate(graph, method)
    reversed_graph = dict(graph, nodes=graph["nodes"][::-1], edges=graph["edges"][::-1])
    assert compile_and_validate(reversed_graph, method)[0] == compiled
    build_method.write_tasks(compiled, tmp_path)
    for node in compiled["nodes"]:
        if reference := node.get("task_reference"):
            digest = reference["content_digest"].removeprefix("sha256:")
            data = (tmp_path / "tasks" / f"{digest}.json").read_bytes()
            assert sha256(data) == digest
            assert len(data) == reference["size_bytes"]

    progress = work.start(*args)

    def resolve(node, outcome="success"):
        nonlocal progress
        progress = work.advance(work.dispatch(progress, node), node, outcome)

    resolve(compiled["graph_spec"]["start_node_id"])
    assert set(progress.ready_node_ids) == {"task1", "task2"}
    resolve("task1")
    resolve("review1", "failure")
    resolve("task1")
    resolve("review1")
    assert progress.ready_node_ids == ("task2",)
    resolve("task2")
    resolve("review2")
    resolve(progress.ready_node_ids[0])  # internal all-join
    resolve("merge")
    resolve("check")
    assert progress.status == "completed"


def test_review_has_one_attempt_and_method_explains_all_join(method):
    graph = graph_output(method["definition"])
    graph["nodes"][1]["max_attempts"] = 2
    assert build_method.validate_build_graph(graph, **method) == [
        "review1: review requires max_attempts == 1; rework uses the bounded failure edge"
    ]
    with pytest.raises(ValueError, match="1 was expected"):
        schemas.validate_node_result("build_graph_v1", graph)
    text = build_method.rules_text(method["spec"], method["definition"])
    assert "max_attempts: 1" in text and "all parallel branches must converge" in text
    assert "taken or can no longer be taken" in text


def test_sequential_dependency_compiles_at_cap_one(method):
    method["definition"]["max_parallel_branches"] = 1
    graph = graph_output(method["definition"], count=2, sequential=True)
    graph["nodes"][2]["task"]["scope"] = graph["nodes"][0]["task"]["scope"]
    # Explicit barrier arrivals from prerequisite reviews are redundant, not fan-out.
    graph["edges"].append({"source": "review1", "target": "merge", "condition": "success"})
    compile_and_validate(graph, method)


def test_exact_method_errors_for_invalid_topology_and_scope(method):
    graph = graph_output(method["definition"])
    graph["nodes"][0]["task"].update(scope=["../elsewhere"], criterion_ids=["ac-9-9"])
    graph["nodes"][1]["reviews"] = "check"
    graph["nodes"][2]["executor_id"] = graph["nodes"][1]["executor_id"]
    graph["nodes"][3]["executor_id"] = graph["nodes"][0]["executor_id"]
    graph["edges"][1]["source"] = "missing"
    assert build_method.validate_build_graph(graph, **method) == [
        "task1: scope '../elsewhere' must be a relative path inside the target",
        "task1: criterion_ids outside segment: ac-9-9",
        "merge: integrate must use executor_id 'pi.gpt-6-2-sol.high'",
        "check: check must use executor_id null",
        "segment criteria without implement coverage: ac-1-1",
        "review1: reviews must name an implement node",
        "task1: requires exactly one review (found 0)",
        "task1 -> review1: invalid forward edge for build v1; expected a success edge between method stages",
        "missing -> merge: edge endpoints must name defined nodes",
        "review1: review must lead to integrate on success",
    ]


def test_admitted_max_tasks_overlap_and_symlink_escapes(method, tmp_path):
    method["spec"]["constraints"] = '{"change_level":"none","max_tasks":1}'
    target = tmp_path / "repo"
    target.mkdir()
    (target / "out").symlink_to(tmp_path)
    method["target"] = target
    graph = graph_output(method["definition"], count=2)
    graph["nodes"][0]["task"]["scope"] = ["out/file.py", "src/"]
    assert build_method.validate_build_graph(graph, **method) == [
        "task1: scope 'out/file.py' must be a relative path inside the target",
        "build v1 requires 1 to 1 implement nodes (found 2)",
        "task1, task2: overlapping implement scopes require a forward dependency",
    ]


def test_model_select_checks_usage_not_ranking(method):
    graph = graph_output(method["definition"])
    executor = graph["nodes"][0]["executor_id"]
    assert build_method.validate_build_graph(graph, **method) == []  # not necessarily the cheapest allow
    method["decisions"][executor] = "wait"
    assert build_method.validate_build_graph(graph, **method) == [
        f"task1: executor_id {executor!r} is not allowed by usage while an allow candidate exists for implement"
    ]
    for row in method["definition"]["candidate_executors"]:
        if row["capability_id"] == "productforge.implement":
            method["decisions"][row["executor_id"]] = "unknown"
    assert build_method.validate_build_graph(graph, **method) == []
    outsider = method["definition"]["evaluator_executor_id"]
    graph["nodes"][0]["executor_id"] = outsider
    assert build_method.validate_build_graph(graph, **method) == [
        f"task1: executor_id {outsider!r} is not a Team candidate for implement"
    ]


def test_compile_reports_core_topology_errors(method):
    graph = graph_output(method["definition"], count=3)
    graph["edges"].extend([
        {"source": "review1", "target": "task3", "condition": "success"},
        {"source": "review2", "target": "task3", "condition": "success"},
    ])
    # The method allows either dependency separately, but Core does not allow
    # a parallel reconvergence directly into a task.
    assert build_method.validate_build_graph(graph, **method) == []
    with pytest.raises(build_method.BuildMethodError) as error:
        compile_and_validate(graph, method)
    assert "task3: concurrently active incoming branches require an all-join" in error.value.errors


def test_schema_rejects_extra_fields_and_unbounded_back_edge(method):
    graph = graph_output(method["definition"])
    graph["nodes"][0]["task"]["command"] = "another command"
    with pytest.raises(ValueError, match="Additional properties"):
        schemas.validate_node_result("build_graph_v1", graph)
    clean = graph_output(method["definition"])
    clean["edges"].append(dict(source="review1", target="task1", condition="failure", max_traversals=3))
    with pytest.raises(ValueError, match="greater than the maximum"):
        schemas.validate_node_result("build_graph_v1", clean)
