"""Reference validation and read-only impact planning with disposable Git snapshots."""

import json
import os
import subprocess

import pytest

from productforge import acceptance, gate, spec_impact, specs


def declare(body):
    return f"```toml spec-graph\n{body}\n```\n"


def documents(*, term_name="분류", term_definition="규격의 한 부분입니다.",
              policy_definition="표현과 다른 개념입니다.", term_extra="",
              ac1="첫 번째 검증", verify1="출력 확인", first_dep="TERM-class",
              files="", contract="공통 규칙입니다.", contract_extra="",
              extra_ontology="", feature_intro="", ac3=False, first=True):
    ontology = (f"# 온톨로지\n\n## 용어\n\n### {term_name}\n{term_definition}\n"
                + declare(f'id = "TERM-class"\ndistinct_from = ["TERM-policy"]\n{term_extra}'.strip())
                + f"\n### 정책\n{policy_definition}\n" + declare('id = "TERM-policy"')
                + "\n## 관계\n두 용어를 구분합니다.\n" + extra_ontology)
    contracts = (f"# 계약\n\n## 공유 계약\n\n### 분류 계약\n{contract}\n"
                 + declare(f'id = "RULE-class"\ndepends_on = ["TERM-class"]\n{contract_extra}'.strip()))
    feature = f"# 기능\n\n{feature_intro}## REQ-1: 목적\n두 동작을 확인합니다.\n"
    if first:
        feature += f"- AC-1-1: {ac1}\n  - Verify: {verify1}\n"
        dep_line = f'depends_on = ["{first_dep}"]\n' if first_dep else ""
        feature += declare(f"inputs_complete = true\n{dep_line}{files}".strip())
    feature += "- AC-1-2: 두 번째 검증\n  - Verify: 다른 출력 확인\n" + declare("inputs_complete = true")
    if ac3:
        feature += "- AC-1-3: 구조화하지 않은 검증\n  - Verify: 출력 확인\n"
    return {"ontology.md": ontology, "contracts.md": contracts, "features/flow.md": feature}


def compile_files(files):
    return spec_impact.compile_graph([(name, text.encode() if isinstance(text, str) else text)
                                      for name, text in files.items()])


def compile_doc(**kwargs):
    return compile_files(documents(**kwargs))


def ids(report, status):
    return [r["ac"] for r in report[status]]


def test_one_line_ac_edit_needs_no_metadata_edits_and_does_not_spread_to_sibling():
    old = compile_doc(ac3=True)
    new = compile_doc(ac1="첫 번째 검증 기준 수정", ac3=True)
    report = spec_impact.compare(old, new)
    assert ids(report, "reverify") == ["AC-1-1"]
    assert ids(report, "reuse_candidate") == ["AC-1-2"]
    assert ids(report, "unknown") == ["AC-1-3"]
    assert report["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed", "path": ["AC-1-1"]}]
    assert report["unknown"][0]["unresolved"] == ["inputs_not_declared_complete_in_both_versions"]

    # Editing Verify prose alone is localized to that AC without touching spec-graph blocks.
    verify_edit = spec_impact.compare(old, compile_doc(verify1="바뀐 출력 확인", ac3=True))
    assert ids(verify_edit, "reverify") == ["AC-1-1"]
    assert ids(verify_edit, "reuse_candidate") == ["AC-1-2"]

    # Unstructured feature intro change turns only that feature's ACs unknown, not another feature's.
    base_files = documents()
    base_files["features/other.md"] = (
        "# 다른 기능\n\n## REQ-2: 독립\n- AC-2-1: 독립 기준\n  - Verify: 확인\n"
        + declare("inputs_complete = true")
    )
    edited_files = dict(base_files)
    edited_files["features/flow.md"] = documents(feature_intro="기능 공통 전제 추가\n\n")["features/flow.md"]
    scoped = spec_impact.compare(compile_files(base_files), compile_files(edited_files))
    assert ids(scoped, "unknown") == ["AC-1-1", "AC-1-2"]
    assert ids(scoped, "reuse_candidate") == ["AC-2-1"]
    assert scoped["unknown"][0]["unresolved"] == ["unstructured_feature_change:spec/features/flow.md"]


def test_ontology_label_vs_definition_and_transitive_rule_paths():
    old = compile_doc(first_dep="RULE-class")
    assert ids(spec_impact.compare(old, compile_doc(first_dep="RULE-class", term_name="분류의 새 표시 이름")),
               "reuse_candidate") == ["AC-1-1", "AC-1-2"]
    report = spec_impact.compare(old, compile_doc(first_dep="RULE-class", term_definition="정의가 다릅니다."))
    assert ids(report, "reverify") == ["AC-1-1"]
    assert ids(report, "reuse_candidate") == ["AC-1-2"]
    assert report["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                 "path": ["TERM-class", "RULE-class", "AC-1-1"]}]
    # The shared text is changed without changing a declared subsection: unknown, not auto-expansion.
    unstructured = spec_impact.compare(old, compile_doc(first_dep="RULE-class", extra_ontology="공통 조건 추가\n"))
    assert ids(unstructured, "unknown") == ["AC-1-1", "AC-1-2"] and not unstructured["reverify"]

    # Subsections under ## 관계 and legacy ## 공유 계약 inside index.md follow the same label vs body rule.
    legacy_base = {
        "index.md": (
            "# 서비스\n\n## 공유 계약\n\n### 기존 규칙 제목\n고정 규칙 본문.\n"
            + declare('id = "RULE-legacy"\ndepends_on = ["TERM-rel"]')
        ),
        "ontology.md": (
            "# 온톨로지\n\n## 용어\n- 기존 불릿: 유지\n\n## 관계\n\n### 기존 관계 라벨\n관계 본문.\n"
            + declare('id = "TERM-rel"')
        ),
        "features/flow.md": (
            "# 기능\n\n## REQ-1: 목적\n- AC-1-1: 기준\n  - Verify: 확인\n"
            + declare('inputs_complete = true\ndepends_on = ["RULE-legacy"]')
        ),
    }
    renamed = dict(legacy_base)
    renamed["index.md"] = renamed["index.md"].replace("### 기존 규칙 제목", "### 바뀐 규칙 제목")
    renamed["ontology.md"] = renamed["ontology.md"].replace("### 기존 관계 라벨", "### 바뀐 관계 라벨")
    assert ids(spec_impact.compare(compile_files(legacy_base), compile_files(renamed)),
               "reuse_candidate") == ["AC-1-1"]
    body_changed = dict(legacy_base)
    body_changed["ontology.md"] = body_changed["ontology.md"].replace("관계 본문.", "바뀐 관계 본문.")
    rel_impact = spec_impact.compare(compile_files(legacy_base), compile_files(body_changed))
    assert ids(rel_impact, "reverify") == ["AC-1-1"]
    assert rel_impact["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                     "path": ["TERM-rel", "RULE-legacy", "AC-1-1"]}]


def test_descriptive_domain_relations_never_propagate_unlike_explicit_dependencies():
    extra = (
        "\n### 상위 개념\n상위 정의.\n" + declare('id = "TERM-base"')
        + "\n### 출처 개념\n출처 정의.\n" + declare('id = "TERM-origin"')
    )
    base_files = documents(
        term_extra='is_a = ["TERM-base"]\nderived_from = ["TERM-origin"]',
        extra_ontology=extra,
    )
    base_graph = compile_files(base_files)

    # Editing terms linked only through is_a / distinct_from / derived_from does not trigger reverify.
    changed_descriptive = documents(
        policy_definition="정책 정의가 완전히 달라졌습니다.",
        term_extra='is_a = ["TERM-base"]\nderived_from = ["TERM-origin"]',
        extra_ontology=extra.replace("상위 정의.", "바뀐 상위 정의.").replace("출처 정의.", "바뀐 출처 정의."),
    )
    descriptive_report = spec_impact.compare(base_graph, compile_files(changed_descriptive))
    assert ids(descriptive_report, "reuse_candidate") == ["AC-1-1", "AC-1-2"]
    assert not descriptive_report["reverify"] and not descriptive_report["unknown"]

    # Adding/removing descriptive edges on TERM-class itself does not trigger verification impact.
    changed_edge_only = documents(
        term_extra='is_a = ["TERM-base"]',
        extra_ontology=extra,
    )
    assert ids(spec_impact.compare(base_graph, compile_files(changed_edge_only)),
               "reuse_candidate") == ["AC-1-1", "AC-1-2"]

    # Explicit depends_on on TERM-class DOES propagate policy definition changes.
    explicit_old = compile_files(documents(term_extra='depends_on = ["TERM-policy"]'))
    explicit_new = compile_files(documents(
        policy_definition="정책 정의가 달라졌습니다.",
        term_extra='depends_on = ["TERM-policy"]',
    ))
    explicit_report = spec_impact.compare(explicit_old, explicit_new)
    assert ids(explicit_report, "reverify") == ["AC-1-1"]
    assert ids(explicit_report, "reuse_candidate") == ["AC-1-2"]
    assert explicit_report["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                          "path": ["TERM-policy", "TERM-class", "AC-1-1"]}]

    # Typed graph projection retains descriptive edges alongside dependency edges.
    exported = base_graph.export()
    assert {"from": "TERM-class", "kind": "distinct_from", "to": "TERM-policy"} in exported["edges"]
    assert {"from": "TERM-class", "kind": "is_a", "to": "TERM-base"} in exported["edges"]
    assert {"from": "TERM-class", "kind": "derived_from", "to": "TERM-origin"} in exported["edges"]


def test_changed_requirements_edges_and_removed_criteria_are_not_lost():
    old = compile_doc(first_dep="RULE-class")
    new = compile_doc(first_dep="TERM-policy", contract="바뀐 규칙입니다.")
    report = spec_impact.compare(old, new)
    assert {tuple(x["path"]) for x in report["reverify"][0]["reasons"]} == {
        ("AC-1-1",), ("RULE-class", "AC-1-1"),
    }
    assert ids(report, "reuse_candidate") == ["AC-1-2"]
    assert ids(spec_impact.compare(old, compile_doc(first=False)), "removed") == ["AC-1-1"]

    # Purely dropping depends_on (even if RULE-class did not change) still marks AC-1-1 reverify.
    dropped_dep = spec_impact.compare(old, compile_doc(first_dep=""))
    assert ids(dropped_dep, "reverify") == ["AC-1-1"]
    assert dropped_dep["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed", "path": ["AC-1-1"]}]

    # Dropping depends_on while deleting RULE-class keeps both AC change and removed_node paths.
    deleted_rule_files = documents(first_dep="")
    deleted_rule_files["contracts.md"] = "# 계약\n\n## 공유 계약\n"
    deleted_rule = spec_impact.compare(old, compile_files(deleted_rule_files))
    assert ids(deleted_rule, "reverify") == ["AC-1-1"]
    assert {(x["reason"], tuple(x["path"])) for x in deleted_rule["reverify"][0]["reasons"]} == {
        ("text_or_inputs_changed", ("AC-1-1",)),
        ("removed_node", ("RULE-class", "AC-1-1")),
    }

    # Editing parent REQ body propagates to all child ACs.
    files = documents(first_dep="RULE-class")
    files["features/flow.md"] = files["features/flow.md"].replace("두 동작을 확인합니다.", "공통 전제 변경")
    assert ids(spec_impact.compare(old, compile_files(files)), "reverify") == ["AC-1-1", "AC-1-2"]

    # Moving an unchanged AC to another feature file cannot silently become reuse_candidate.
    moved_base = {
        "features/a.md": "# A\n\n## REQ-1: 이동\n- AC-1-1: 기준\n  - Verify: 확인\n" + declare("inputs_complete = true"),
        "features/b.md": "# B\n",
    }
    moved_head = {
        "features/a.md": "# A\n",
        "features/b.md": "# B\n\n## REQ-1: 이동\n- AC-1-1: 기준\n  - Verify: 확인\n" + declare("inputs_complete = true"),
    }
    moved = spec_impact.compare(compile_files(moved_base), compile_files(moved_head))
    assert ids(moved, "unknown") == ["AC-1-1"]
    assert "feature_file_changed:spec/features/a.md->spec/features/b.md" in moved["unknown"][0]["unresolved"]


@pytest.mark.parametrize(("replacement", "error"), [
    ('depends_on = ["TERM-missing"]', "not a distinct declared TERM or RULE"),
    ('depends_on = ["AC-1-2"]', "not a distinct declared TERM or RULE"),
    ('inputs_complete = "true"', "must be a boolean"),
    ('inputs_complete = true\ninputs_complete = true', "invalid spec-graph TOML"),
    ('unknown_field = true', "unsupported fields"),
    ('source_files = ["../outside"]', "invalid repo-relative source file"),
    ('source_symbols = ["src/feature.py::A.method"]', "expected a Python path"),
    ('source_symbols = ["src/feature.py::class"]', "expected a Python path"),
])
def test_declarations_fail_closed(replacement, error):
    files = documents()
    file = "features/flow.md"
    files[file] = files[file].replace('inputs_complete = true\ndepends_on = ["TERM-class"]', replacement, 1)
    with pytest.raises(ValueError, match=error):
        compile_files(files)


def test_parser_tightening_fences_headings_and_markers():
    # Inline triple-backtick code span does not swallow following ACs/declarations, and trailing heading spaces work.
    files = documents()
    files["ontology.md"] = files["ontology.md"].replace("## 용어\n", "## 용어   \n")
    files["contracts.md"] = files["contracts.md"].replace("## 공유 계약\n", "## 공유 계약  \n")
    files["features/flow.md"] = files["features/flow.md"].replace(
        "두 동작을 확인합니다.\n", "두 동작을 확인합니다.\n```inline``` 예시입니다.\n",
    ).replace("```toml spec-graph\n", "```toml   spec-graph\n", 1)
    graph = compile_files(files)
    assert ids(spec_impact.compare(graph, graph), "reuse_candidate") == ["AC-1-1", "AC-1-2"]

    bad_cases = [
        ("features/flow.md", "```toml spec-graph\n", "```spec-graph\n", "malformed spec-graph fence"),
        ("features/flow.md", "```toml spec-graph\n", "```TOML spec-graph\n", "malformed spec-graph fence"),
        ("features/flow.md", "```toml spec-graph\n", "```toml spec-graph extra\n", "malformed spec-graph fence"),
        ("features/flow.md", "```toml spec-graph\n", "    ```toml spec-graph\n", "indented by at most 3 spaces"),
        ("features/flow.md", "## REQ-1:", "### REQ-1:", "malformed REQ heading"),
        ("features/flow.md", "- AC-1-2:", "* AC-1-2:", "malformed AC"),
        ("features/flow.md", "  - Verify: 다른 출력 확인", "- Verify: 다른 출력 확인", "malformed Verify"),
        ("features/flow.md", "  - Verify: 다른 출력 확인", "  - Verify:   ", "empty Verify"),
        ("features/flow.md", "두 동작을 확인합니다.\n", "두 동작을 확인합니다.\n  - Verify: 고아\n", "Verify has no matching AC"),
        ("contracts.md", "공통 규칙입니다.\n", "공통 규칙입니다.\n## REQ-9: 금지\n", "must live in a feature file"),
        ("ontology.md", "### 분류\n", "###   \n", "shared level-three subsection"),
        ("ontology.md", "규격의 한 부분입니다.\n", "", "no definition text"),
    ]
    for target_file, old_text, new_text, error in bad_cases:
        mutated = documents()
        mutated[target_file] = mutated[target_file].replace(old_text, new_text, 1)
        with pytest.raises(ValueError, match=error):
            compile_files(mutated)

    # Duplicate ## 공유 계약 across index.md and contracts.md fails closed.
    both_contracts = documents()
    both_contracts["index.md"] = "# 개요\n\n## 공유 계약\n중복입니다.\n"
    with pytest.raises(ValueError, match="both spec/index.md and spec/contracts.md"):
        compile_files(both_contracts)

    # Duplicate file entries fail closed.
    with pytest.raises(ValueError, match="duplicate file entry"):
        spec_impact.compile_graph([("ontology.md", b"# a\n"), ("ontology.md", b"# b\n")])


def test_legacy_docs_and_examples_do_not_declare_or_promote_a_pass(tmp_path):
    raw = b"# Spec\n\n## REQ-1: Existing\n- AC-1-1: Old\n  - Verify: read\n"
    raw += b"````markdown\n```toml spec-graph\ninputs_complete = true\n```\n````\n"
    graph = spec_impact.compile_graph([("features/old.md", raw), ("ontology.md", b"# Terms\n")])
    assert ids(spec_impact.compare(graph, graph), "unknown") == ["AC-1-1"]

    # Unannotated legacy project stays valid: unchanged is unknown, edited AC is reverify.
    legacy_old = {
        "index.md": "# 레거시\n\n## 공유 계약\n공통 규칙\n",
        "ontology.md": "# 용어\n\n## 용어\n- 문서(document): 저장하는 글입니다.\n\n## 관계\n- 메모는 문서입니다.\n",
        "features/old.md": "# 옛 기능\n\n## REQ-1: 저장\n- AC-1-1: 문서를 저장한다.\n  - Verify: 파일 생성 확인\n",
    }
    legacy_new = dict(legacy_old)
    legacy_new["features/old.md"] = legacy_new["features/old.md"].replace("문서를 저장한다.", "문서를 안전하게 저장한다.")
    unchanged = spec_impact.compare(compile_files(legacy_old), compile_files(legacy_old))
    assert ids(unchanged, "unknown") == ["AC-1-1"] and not unchanged["reuse_candidate"]
    changed = spec_impact.compare(compile_files(legacy_old), compile_files(legacy_new))
    assert ids(changed, "reverify") == ["AC-1-1"]
    assert changed["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed", "path": ["AC-1-1"]}]

    # Annotations do not affect existing outline_check, acceptance parsing, or specs check behavior.
    project = tmp_path / "demo"
    index = (
        "# 데모\n\n[용어](ontology.md)와 [계약](contracts.md)을 따릅니다.\n\n"
        "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
        "| `flow` | [features/flow.md](features/flow.md) | REQ-1..REQ-10 | 흐름 |\n"
    )
    all_files = {"index.md": index, **documents()}
    for rel, text in all_files.items():
        path = project / "spec" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert specs.outline_check(project) == []
    assert specs.check_project(project) == []
    assert list(acceptance.parse_acceptance([(k, v.encode()) for k, v in all_files.items()])) == ["AC-1-1", "AC-1-2"]

    # Even an annotation error leaves specs.check_project unchanged while impact compilation refuses it.
    broken = (project / "spec/features/flow.md").read_text(encoding="utf-8").replace("TERM-class", "TERM-missing")
    (project / "spec/features/flow.md").write_text(broken, encoding="utf-8")
    assert specs.check_project(project) == []
    with pytest.raises(ValueError, match="not a distinct declared TERM or RULE"):
        compile_files({**all_files, "features/flow.md": broken})


def git(repo, *args):
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, env=env).strip()


def repo_at(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    return path


def put(repo, path, text):
    path = repo / path
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "--", str(path))


def commit(repo):
    git(repo, "commit", "-qm", "snapshot")
    return git(repo, "rev-parse", "HEAD")


def test_immutable_snapshots_ignore_unrelated_file_and_function_changes(tmp_path, capsys, monkeypatch):
    specs_repo = repo_at(tmp_path / "Specs")
    source = repo_at(tmp_path / "source")
    decoy = repo_at(tmp_path / "decoy")
    put(decoy, "README.md", "decoy\n")
    commit(decoy)

    docs = documents(
        first_dep="RULE-class",
        files='source_symbols = ["src/behavior.py::entry"]\nsource_files = ["settings.toml"]',
        contract_extra='source_files = ["src/shared_rule.py"]',
    )
    for path, text in docs.items():
        put(specs_repo, f"demo/spec/{path}", text)
    put(specs_repo, "demo/spec/schema.json", '{"v": 1}\n')
    put(specs_repo, "demo/spec/notes.md", "# 참고\n고정 메모\n")
    spec_sha = commit(specs_repo)
    expected_digest = gate.spec_digest(specs_repo / "demo")

    program = (
        "import re\n\n"
        "def entry(x=1):\n    return helper(x) + len(re.compile(r'\\d').findall('1'))\n\n"
        "def helper(x):\n    return x + 1\n\n"
        "def independent(y=1):\n    return y + 10\n"
    )
    put(source, "src/behavior.py", program)
    put(source, "src/shared_rule.py", "RULE = 1\n")
    put(source, "settings.toml", "limit = 1\n")
    put(source, "README.md", "old\n")
    old = commit(source)

    put(source, "README.md", "new\n")
    put(source, "src/behavior.py", program.replace("y=1", "y=2").replace("return y + 10", "return y + 20"))
    independent = commit(source)

    put(source, "src/behavior.py", program.replace("return x + 1", "return x + 2"))
    dependent = commit(source)

    put(source, "settings.toml", "limit = 2\n")
    settings = commit(source)

    put(source, "src/shared_rule.py", "RULE = 2\n")
    shared_rule = commit(source)

    git(source, "update-index", "--chmod=+x", "settings.toml")
    chmod_commit = commit(source)

    # Uncommitted edits and hostile GIT_DIR env vars must never influence pinned snapshot reads.
    (source / "src/behavior.py").write_text("not even Python!", encoding="utf-8")
    (specs_repo / "demo/spec/ontology.md").write_text("corrupted working tree!", encoding="utf-8")
    before = git(source, "status", "--porcelain")
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))

    args = ["impact", str(specs_repo), "demo", spec_sha.upper(), spec_sha.upper(),
            "--source-repo", str(source), "--source-base", old.upper(), "--source-head"]
    assert specs.main([*args, independent.upper(), "--graph"]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert ids(clean, "reuse_candidate") == ["AC-1-1", "AC-1-2"]
    assert clean["specs_repo"] == str(specs_repo.resolve())
    assert clean["source_repo"] == str(source.resolve())
    assert clean["spec_base"] == spec_sha and clean["spec_head"] == spec_sha
    assert clean["spec_base_digest"] == expected_digest and clean["spec_head_digest"] == expected_digest
    assert clean["source_base"] == old and clean["source_head"] == independent
    graph = clean["graph"]
    assert list(graph["nodes"]) == sorted(graph["nodes"])
    assert graph["nodes"]["AC-1-1"]["inputs_complete"] is True
    assert graph["nodes"]["source:settings.toml"] == {"kind": "source_input", "selector": "settings.toml"}
    assert {"from": "TERM-class", "kind": "distinct_from", "to": "TERM-policy"} in graph["edges"]
    assert {"from": "RULE-class", "kind": "source_input", "to": "source:src/shared_rule.py"} in graph["edges"]
    serialized_graph = json.dumps(graph, ensure_ascii=False)
    assert "규격의 한 부분입니다" not in serialized_graph and "def entry" not in serialized_graph

    assert specs.main([*args, dependent]) == 0
    changed = json.loads(capsys.readouterr().out)
    assert ids(changed, "reverify") == ["AC-1-1"] and ids(changed, "reuse_candidate") == ["AC-1-2"]
    assert changed["reverify"][0]["reasons"] == [{"reason": "source_content_changed",
                                                  "path": ["source:src/behavior.py::entry", "AC-1-1"]}]

    assert specs.main([*args, settings]) == 0
    result = json.loads(capsys.readouterr().out)
    assert {x["path"][0] for x in result["reverify"][0]["reasons"]} == {"source:settings.toml", "source:src/behavior.py::entry"}

    # Source input declared on a shared RULE propagates transitively to the dependent AC.
    assert specs.main([*args, shared_rule]) == 0
    via_rule = json.loads(capsys.readouterr().out)
    assert {"reason": "source_content_changed",
            "path": ["source:src/shared_rule.py", "RULE-class", "AC-1-1"]} in via_rule["reverify"][0]["reasons"]

    # File executable-mode change alone (same blob content) still triggers reverify.
    mode_report = spec_impact.compare_revisions(
        specs_repo, "demo", spec_sha, spec_sha,
        source_repo=source, source_base=shared_rule, source_head=chmod_commit,
    )
    assert ids(mode_report, "reverify") == ["AC-1-1"]
    assert mode_report["reverify"][0]["reasons"] == [{"reason": "source_content_changed",
                                                      "path": ["source:settings.toml", "AC-1-1"]}]
    assert git(source, "status", "--porcelain") == before

    # Omitting source snapshots leaves ACs with source inputs unknown, never reuse_candidate.
    no_source = spec_impact.compare_revisions(specs_repo, "demo", spec_sha, spec_sha)
    assert no_source["source_repo"] is None and no_source["source_base"] is None and no_source["source_head"] is None
    assert ids(no_source, "unknown") == ["AC-1-1"] and ids(no_source, "reuse_candidate") == ["AC-1-2"]
    assert no_source["unknown"][0]["unresolved"] == [
        "unresolved:source:settings.toml",
        "unresolved:source:src/behavior.py::entry",
        "unresolved:source:src/shared_rule.py",
    ]

    # Auxiliary Markdown and non-Markdown asset changes under spec/ produce unknown, never reuse_candidate.
    monkeypatch.delenv("GIT_DIR")
    git(specs_repo, "checkout", "--", "demo/spec/ontology.md")
    put(specs_repo, "demo/spec/schema.json", '{"v": 2}\n')
    asset_sha = commit(specs_repo)
    asset_report = spec_impact.compare_revisions(
        specs_repo, "demo", spec_sha, asset_sha,
        source_repo=source, source_base=old, source_head=old,
    )
    assert asset_report["spec_base_digest"] != asset_report["spec_head_digest"]
    assert ids(asset_report, "unknown") == ["AC-1-1", "AC-1-2"]
    assert "unstructured_shared_change:spec/schema.json" in asset_report["unknown"][0]["unresolved"]

    put(specs_repo, "demo/spec/notes.md", "# 참고\n바뀐 메모\n")
    notes_sha = commit(specs_repo)
    notes_report = spec_impact.compare_revisions(
        specs_repo, "demo", asset_sha, notes_sha,
        source_repo=source, source_base=old, source_head=old,
    )
    assert ids(notes_report, "unknown") == ["AC-1-1", "AC-1-2"]
    assert "unstructured_shared_change:spec/notes.md" in notes_report["unknown"][0]["unresolved"]


def test_pinned_git_validation_rejects_unpinned_or_non_root_inputs(tmp_path, capsys):
    specs_repo = repo_at(tmp_path / "Specs")
    source = repo_at(tmp_path / "source")
    for path, text in documents().items():
        put(specs_repo, f"demo/spec/{path}", text)
    spec_sha = commit(specs_repo)
    put(source, "src/app.py", "def run():\n    return 1\n")
    src_sha = commit(source)

    git(specs_repo, "tag", "-a", "v1", "-m", "tag", spec_sha)
    tag_sha = git(specs_repo, "rev-parse", "v1")
    tree_sha = git(specs_repo, "rev-parse", f"{spec_sha}^{{tree}}")
    blob_sha = git(specs_repo, "rev-parse", f"{spec_sha}:demo/spec/ontology.md")
    src_tree_sha = git(source, "rev-parse", f"{src_sha}^{{tree}}")
    src_blob_sha = git(source, "rev-parse", f"{src_sha}:src/app.py")

    for bad_ref in ("HEAD", "main", spec_sha[:12], tag_sha, tree_sha, blob_sha):
        with pytest.raises(ValueError):
            spec_impact.compare_revisions(specs_repo, "demo", bad_ref, spec_sha)
    for bad_src in ("HEAD", "main", src_sha[:12], src_tree_sha, src_blob_sha):
        with pytest.raises(ValueError):
            spec_impact.compare_revisions(
                specs_repo, "demo", spec_sha, spec_sha,
                source_repo=source, source_base=bad_src, source_head=src_sha,
            )

    # Subdirectory of a Git repo is rejected rather than walking up to the repository root.
    with pytest.raises(ValueError, match="Git repository root"):
        spec_impact.compare_revisions(specs_repo / "demo", "demo", spec_sha, spec_sha)
    with pytest.raises(ValueError, match="Git repository root"):
        spec_impact.at_source(source / "src", src_sha)

    # Partial source flags or empty --source-repo fail closed via CLI.
    assert specs.main(["impact", str(specs_repo), "demo", spec_sha, spec_sha, "--source-repo", str(source)]) == 1
    assert "required together" in capsys.readouterr().err
    assert specs.main(["impact", str(specs_repo), "demo", spec_sha, spec_sha,
                       "--source-repo", "", "--source-base", src_sha, "--source-head", src_sha]) == 1
    assert "non-empty path" in capsys.readouterr().err

    # Symlink committed under spec/ is rejected.
    os.symlink("ontology.md", specs_repo / "demo/spec/link.md")
    git(specs_repo, "add", "--", "demo/spec/link.md")
    symlink_sha = commit(specs_repo)
    with pytest.raises(ValueError, match="ordinary file"):
        spec_impact.compare_revisions(specs_repo, "demo", spec_sha, symlink_sha)


def test_dynamic_and_ambiguous_source_inputs_report_unknown_not_reuse(tmp_path):
    specs_repo = repo_at(tmp_path / "Specs")
    for path, text in documents(files='source_symbols = ["impl.py::entry"]').items():
        put(specs_repo, f"demo/spec/{path}", text)
    spec_sha = commit(specs_repo)

    opaque_cases = [
        'def entry():\n    return globals()["target"]()\n',
        'import builtins\ndef entry():\n    return builtins.getattr(builtins, "len")([])\n',
        'import sys\ndef entry():\n    return sys.modules[__name__]\n',
        'def entry():\n    return entry.__globals__\n',
        'exec("x = 1")\ndef entry():\n    return 1\n',
        'from other import *\ndef entry():\n    return 1\n',
        'def register(fn):\n    return fn\n\n@register\ndef plugin():\n    return 1\n\ndef entry():\n    return 2\n',
        'FLAG = True\ndef entry():\n    return 1\nif FLAG:\n    def entry():\n        return 2\n',
        'def entry():\n    return 1  # type: ignore\n',
        'def entry(:\n',
        'class entry:\n    pass\n',
    ]
    source = repo_at(tmp_path / "source")
    for idx, code in enumerate(opaque_cases):
        put(source, "impl.py", code)
        sha = commit(source)
        read = spec_impact.at_source(source, sha)
        assert read("impl.py::entry") is None, f"case {idx} should be opaque"
        assert read("impl.py") is not None, f"case {idx} whole-file blob should still resolve"
        report = spec_impact.compare_revisions(
            specs_repo, "demo", spec_sha, spec_sha,
            source_repo=source, source_base=sha, source_head=sha,
        )
        assert ids(report, "unknown") == ["AC-1-1"]
        assert ids(report, "reuse_candidate") == ["AC-1-2"]
        assert not report["reverify"]
        assert report["unknown"][0]["unresolved"] == ["unresolved:source:impl.py::entry"]

    # Symlinked source file cannot be resolved as either a whole-file or symbol input.
    (source / "impl.py").unlink()
    put(source, "real.py", "def entry():\n    return 1\n")
    os.symlink("real.py", source / "impl.py")
    git(source, "add", "--", "impl.py")
    sym_sha = commit(source)
    read_sym = spec_impact.at_source(source, sym_sha)
    assert read_sym("impl.py") is None and read_sym("impl.py::entry") is None

    # Non-constant default on an unrelated function tracks def-time side effects without tracking its body.
    (source / "impl.py").unlink()
    base_code = (
        "from setup import init_default\n\n"
        "def entry():\n    return 1\n\n"
        "def independent(x=init_default(1)):\n    return x + 1\n"
    )
    put(source, "impl.py", base_code)
    s1 = commit(source)
    put(source, "impl.py", base_code.replace("return x + 1", "return x + 2"))
    s2 = commit(source)
    put(source, "impl.py", base_code.replace("init_default(1)", "init_default(2)"))
    s3 = commit(source)
    id1 = spec_impact.at_source(source, s1)("impl.py::entry")
    id2 = spec_impact.at_source(source, s2)("impl.py::entry")
    id3 = spec_impact.at_source(source, s3)("impl.py::entry")
    assert id1 is not None and id1 == id2 and id1 != id3


def layered_documents(*, map_extra="", choices_body="없음", index_extra="",
                      contract="공통 규칙입니다.", contract_heading="분류 계약",
                      contract_intro="", contract_extra="", contract_detail="소문자만 씁니다.",
                      background="배경 설명입니다.", flow_intro="기능 개요입니다.",
                      flow_detail="한도 값입니다.", ac1="첫 번째 검증", verify1="출력 확인",
                      first_dep="RULE-class", other_ac="독립 기준", ac3=False):
    index = (
        "# 데모\n\n서비스 개요입니다.\n\n"
        "- [기능 지도](map.md)\n"
        "- [설계 선택](choices.md)\n"
        "- [공유 계약](contracts/index.md)\n"
        "- [용어](ontology.md)\n"
        "- [배경](background/sources.md)\n"
        "- [흐름](features/flow/index.md)\n"
        "- [다른 기능](features/other/index.md)\n"
        + index_extra
    )
    feature_map = (
        "# 기능 지도\n\n## 기능 지도\n\n"
        "| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
        "| `flow` | [features/flow/index.md](features/flow/index.md) | REQ-1..REQ-10 | 흐름입니다. |\n"
        "| `other` | [features/other/index.md](features/other/index.md) | REQ-11..REQ-20 | 다른 기능입니다. |\n"
        + map_extra
    )
    choices = f"# 설계 선택\n\n## 설계 선택\n\n{choices_body}\n"
    ontology = (
        "# 온톨로지\n\n## 용어\n\n### 분류\n규격의 한 부분입니다.\n"
        + declare('id = "TERM-class"')
        + "\n## 관계\n두 용어를 구분합니다.\n"
    )
    contracts_index = (
        f"# 공유 계약\n\n## 공유 계약\n\n{contract_intro}"
        f"### {contract_heading}\n{contract}\n"
        + declare(f'id = "RULE-class"\ndepends_on = ["TERM-class"]\n{contract_extra}'.strip())
        + "\n[식별자](identifiers.md)\n"
    )
    contracts_detail = f"# 식별자\n\n{contract_detail}\n"
    background_doc = f"# 출처\n\n{background}\n"
    flow_index = f"# 흐름\n\n{flow_intro}\n\n- [요구사항](requirements.md)\n"
    flow_req = (
        "# 흐름\n\n## REQ-1: 목적\n두 동작을 확인합니다.\n"
        f"- AC-1-1: {ac1}\n  - Verify: {verify1}\n"
        + declare(f'inputs_complete = true\ndepends_on = ["{first_dep}"]'.strip())
        + "- AC-1-2: 두 번째 검증\n  - Verify: 다른 출력 확인\n"
        + declare("inputs_complete = true")
    )
    if ac3:
        flow_req += "- AC-1-3: 구조화하지 않은 검증\n  - Verify: 출력 확인\n"
    flow_req += "\n[세부 한도](details/limits.md)\n"
    flow_detail_doc = f"# 세부 한도\n\n{flow_detail}\n"
    other_index = "# 다른 기능\n\n다른 기능 개요입니다.\n\n- [요구사항](requirements.md)\n"
    other_req = (
        "# 다른 기능\n\n## REQ-11: 독립\n"
        f"- AC-11-1: {other_ac}\n  - Verify: 확인\n"
        + declare("inputs_complete = true")
    )
    return {
        "index.md": index,
        "map.md": feature_map,
        "choices.md": choices,
        "ontology.md": ontology,
        "contracts/index.md": contracts_index,
        "contracts/identifiers.md": contracts_detail,
        "background/sources.md": background_doc,
        "features/flow/index.md": flow_index,
        "features/flow/requirements.md": flow_req,
        "features/flow/details/limits.md": flow_detail_doc,
        "features/other/index.md": other_index,
        "features/other/requirements.md": other_req,
    }


def test_layered_contracts_feature_ownership_and_unstructured_changes(tmp_path, capsys):
    base_docs = layered_documents()
    project = tmp_path / "demo"
    for rel, text in base_docs.items():
        path = project / "spec" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert specs.outline_check(project) == []
    assert specs.check_project(project) == []

    old = compile_files(base_docs)
    assert ids(spec_impact.compare(old, old), "reuse_candidate") == ["AC-1-1", "AC-1-2", "AC-11-1"]

    # Heading label rename on RULE in contracts/index.md does not invalidate dependents.
    renamed = compile_files(layered_documents(contract_heading="바뀐 계약 제목"))
    assert ids(spec_impact.compare(old, renamed), "reuse_candidate") == ["AC-1-1", "AC-1-2", "AC-11-1"]

    # RULE body change in contracts/index.md propagates only to dependent ACs.
    rule_edited = compile_files(layered_documents(contract="바뀐 공통 규칙입니다."))
    rule_report = spec_impact.compare(old, rule_edited)
    assert ids(rule_report, "reverify") == ["AC-1-1"]
    assert ids(rule_report, "reuse_candidate") == ["AC-1-2", "AC-11-1"]
    assert rule_report["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                       "path": ["RULE-class", "AC-1-1"]}]

    # TERM body edit in ontology.md propagates transitively through RULE in contracts/index.md.
    term_docs = layered_documents()
    term_docs["ontology.md"] = term_docs["ontology.md"].replace("규격의 한 부분입니다.", "바뀐 용어 정의입니다.")
    term_report = spec_impact.compare(old, compile_files(term_docs))
    assert ids(term_report, "reverify") == ["AC-1-1"]
    assert term_report["reverify"][0]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                       "path": ["TERM-class", "RULE-class", "AC-1-1"]}]

    # Localized AC edit or removal in requirements.md leaves siblings and other features reusable.
    ac_report = spec_impact.compare(old, compile_files(layered_documents(ac1="첫 번째 검증 수정")))
    assert ids(ac_report, "reverify") == ["AC-1-1"]
    assert ids(ac_report, "reuse_candidate") == ["AC-1-2", "AC-11-1"]

    ac_removed_docs = layered_documents()
    ac_removed_docs["features/flow/requirements.md"] = ac_removed_docs["features/flow/requirements.md"].replace(
        "- AC-1-2: 두 번째 검증\n  - Verify: 다른 출력 확인\n" + declare("inputs_complete = true"), "",
    )
    ac_removed_report = spec_impact.compare(old, compile_files(ac_removed_docs))
    assert ids(ac_removed_report, "removed") == ["AC-1-2"]
    assert ids(ac_removed_report, "reuse_candidate") == ["AC-1-1", "AC-11-1"]

    # Feature-directory files (index.md, details/*.md, unstructured requirements.md) turn only that feature unknown.
    for key, patch in (
        ("features/flow/index.md", {"flow_intro": "바뀐 흐름 개요입니다."}),
        ("features/flow/details/limits.md", {"flow_detail": "바뀐 한도 값입니다."}),
    ):
        scoped = spec_impact.compare(old, compile_files(layered_documents(**patch)))
        assert ids(scoped, "unknown") == ["AC-1-1", "AC-1-2"]
        assert ids(scoped, "reuse_candidate") == ["AC-11-1"]
        assert scoped["unknown"][0]["unresolved"] == [f"unstructured_feature_change:spec/{key}"]

    req_intro_docs = layered_documents()
    req_intro_docs["features/flow/requirements.md"] = req_intro_docs["features/flow/requirements.md"].replace(
        "# 흐름\n\n", "# 흐름\n\n공통 전제 추가\n\n", 1,
    )
    req_intro_report = spec_impact.compare(old, compile_files(req_intro_docs))
    assert ids(req_intro_report, "unknown") == ["AC-1-1", "AC-1-2"]
    assert ids(req_intro_report, "reuse_candidate") == ["AC-11-1"]
    assert req_intro_report["unknown"][0]["unresolved"] == [
        "unstructured_feature_change:spec/features/flow/requirements.md",
    ]

    added_detail = layered_documents()
    added_detail["features/flow/details/extra.md"] = "# 추가\n\n새 세부 사항\n"
    added_report = spec_impact.compare(old, compile_files(added_detail))
    assert ids(added_report, "unknown") == ["AC-1-1", "AC-1-2"]
    assert ids(added_report, "reuse_candidate") == ["AC-11-1"]
    assert added_report["unknown"][0]["unresolved"] == [
        "unstructured_feature_change:spec/features/flow/details/extra.md",
    ]

    removed_detail = layered_documents()
    del removed_detail["features/flow/details/limits.md"]
    removed_report = spec_impact.compare(old, compile_files(removed_detail))
    assert ids(removed_report, "unknown") == ["AC-1-1", "AC-1-2"]
    assert ids(removed_report, "reuse_candidate") == ["AC-11-1"]
    assert removed_report["unknown"][0]["unresolved"] == [
        "unstructured_feature_change:spec/features/flow/details/limits.md",
    ]

    # Shared/auxiliary layered changes turn all dependents unknown, never reuse_candidate.
    for key, patch in (
        ("index.md", {"index_extra": "\n문서 설명 추가\n"}),
        ("map.md", {"map_extra": "<!-- 지도 메모 -->\n"}),
        ("choices.md", {"choices_body": "- 새 선택을 추가했습니다."}),
        ("background/sources.md", {"background": "바뀐 배경 설명입니다."}),
        ("contracts/identifiers.md", {"contract_detail": "영숫자만 씁니다."}),
        ("contracts/index.md", {"contract_intro": "계약 공통 전제입니다.\n\n"}),
    ):
        shared_report = spec_impact.compare(old, compile_files(layered_documents(**patch)))
        assert ids(shared_report, "unknown") == ["AC-1-1", "AC-1-2", "AC-11-1"]
        assert not shared_report["reverify"] and not shared_report["reuse_candidate"]
        assert shared_report["unknown"][0]["unresolved"] == [f"unstructured_shared_change:spec/{key}"]

    # Moving an AC across layered feature directories cannot silently reuse.
    same_req_a = {
        "map.md": base_docs["map.md"],
        "features/flow/requirements.md": "# 흐름\n\n## REQ-1: 이동\n- AC-1-1: 기준\n  - Verify: 확인\n" + declare("inputs_complete = true"),
        "features/other/requirements.md": "# 다른\n",
    }
    same_req_b = {
        "map.md": base_docs["map.md"],
        "features/flow/requirements.md": "# 흐름\n",
        "features/other/requirements.md": "# 다른\n\n## REQ-1: 이동\n- AC-1-1: 기준\n  - Verify: 확인\n" + declare("inputs_complete = true"),
    }
    same_req_moved = spec_impact.compare(compile_files(same_req_a), compile_files(same_req_b))
    assert ids(same_req_moved, "unknown") == ["AC-1-1"]
    assert "feature_file_changed:spec/features/flow/requirements.md->spec/features/other/requirements.md" in (
        same_req_moved["unknown"][0]["unresolved"]
    )

    # CLI, --graph, and --source-repo work on a layered Git repository snapshot.
    specs_repo = repo_at(tmp_path / "Specs")
    source_docs = layered_documents(contract_extra='source_files = ["src/rule.py"]')
    source_docs["features/flow/requirements.md"] = source_docs["features/flow/requirements.md"].replace(
        'depends_on = ["RULE-class"]',
        'depends_on = ["RULE-class"]\nsource_symbols = ["src/flow.py::entry"]',
    )
    for rel, text in source_docs.items():
        put(specs_repo, f"demo/spec/{rel}", text)
    sha = commit(specs_repo)

    source_repo = repo_at(tmp_path / "source")
    put(source_repo, "src/rule.py", "LIMIT = 1\n")
    put(source_repo, "src/flow.py", "def entry():\n    return 1\n")
    src_old = commit(source_repo)
    put(source_repo, "src/rule.py", "LIMIT = 2\n")
    src_rule = commit(source_repo)

    assert specs.main(["impact", str(specs_repo), "demo", sha, sha, "--graph",
                       "--source-repo", str(source_repo), "--source-base", src_old, "--source-head", src_old]) == 0
    cli_report = json.loads(capsys.readouterr().out)
    assert ids(cli_report, "reuse_candidate") == ["AC-1-1", "AC-1-2", "AC-11-1"]
    assert cli_report["graph"]["nodes"]["RULE-class"]["location"].startswith("spec/contracts/index.md:")
    assert cli_report["graph"]["nodes"]["AC-1-1"]["location"].startswith("spec/features/flow/requirements.md:")

    assert specs.main(["impact", str(specs_repo), "demo", sha, sha,
                       "--source-repo", str(source_repo), "--source-base", src_old, "--source-head", src_rule]) == 0
    rule_src_report = json.loads(capsys.readouterr().out)
    assert ids(rule_src_report, "reverify") == ["AC-1-1"]
    assert rule_src_report["reverify"][0]["reasons"] == [
        {"reason": "source_content_changed", "path": ["source:src/rule.py", "RULE-class", "AC-1-1"]},
    ]
    assert ids(rule_src_report, "reuse_candidate") == ["AC-1-2", "AC-11-1"]


def test_layered_mixed_layout_and_location_refusals():
    # Mixed layouts fail consistently with outline_check.
    mixed_cases = [
        ("contracts.md", "# 계약\n\n## 공유 계약\n중복입니다.\n", "spec/contracts.md: mixed layout"),
        ("features/flow.md", "# 흐름\n", "spec/features/flow.md: mixed layout"),
        ("index.md", layered_documents()["index.md"] + "\n## 기능 지도\n",
         "spec/index.md: mixed layout; '## 기능 지도' belongs in spec/map.md"),
        ("index.md", layered_documents()["index.md"] + "\n## 공유 계약\n규칙\n",
         "spec/index.md: mixed layout; '## 공유 계약' belongs in spec/contracts/index.md"),
    ]
    for path, content, error in mixed_cases:
        mutated = layered_documents()
        mutated[path] = content
        with pytest.raises(ValueError, match=error):
            compile_files(mutated)

    # Fenced ## 공유 계약 or ## 기능 지도 in layered index.md is an example, not a mixed layout.
    fenced_example = layered_documents(index_extra="\n```md\n## 기능 지도\n## 공유 계약\n```\n")
    assert compile_files(fenced_example).nodes["AC-1-1"].complete is True

    # REQ/AC/Verify and spec-graph declarations are restricted to requirements.md and contracts/index.md.
    bad_locations = [
        ("features/flow/index.md", "개요입니다.\n", "개요입니다.\n## REQ-9: 금지\n", "requirements.md"),
        ("features/flow/details/limits.md", "한도 값입니다.\n", "한도 값입니다.\n## REQ-9: 금지\n", "requirements.md"),
        ("features/flow/index.md", "개요입니다.\n", "개요입니다.\n- AC-1-9: 금지\n", "requirements.md"),
        ("features/flow/index.md", "개요입니다.\n", "개요입니다.\n  - Verify: 금지\n", "Verify has no matching AC"),
        ("features/flow/index.md", "개요입니다.\n",
         "개요입니다.\n" + declare('inputs_complete = true'), "shared level-three subsection"),
        ("contracts/identifiers.md", "소문자만 씁니다.\n",
         "소문자만 씁니다.\n\n### 세부\n규칙\n" + declare('id = "RULE-sub"'), "shared level-three subsection"),
        ("background/sources.md", "배경 설명입니다.\n",
         "배경 설명입니다.\n\n### 배경\n내용\n" + declare('id = "RULE-bg"'), "shared level-three subsection"),
        ("contracts/index.md", "[식별자](identifiers.md)\n",
         "[식별자](identifiers.md)\n\n## 참고\n\n### 비계약\n본문\n" + declare('id = "RULE-extra"'),
         "shared level-three subsection"),
    ]
    for target_file, old_text, new_text, error in bad_locations:
        mutated = layered_documents()
        mutated[target_file] = mutated[target_file].replace(old_text, new_text, 1)
        with pytest.raises(ValueError, match=error):
            compile_files(mutated)


def test_legacy_and_split_to_layered_migration_with_migrate_to_layered(tmp_path):
    specs_repo = repo_at(tmp_path / "Specs")
    project = specs_repo / "demo"
    legacy_files = {
        "index.md": (
            "# 검색 서비스\n\n## 목표\n\n[용어](ontology.md)와 [검색](features/search.md)입니다.\n\n"
            "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
            "| `search` | [features/search.md](features/search.md) | REQ-100..REQ-199 | 문서를 찾습니다. |\n"
            "| `save-note` | [features/save-note.md](features/save-note.md) | REQ-200..REQ-299 | 메모를 저장합니다. |\n\n"
            "## 공유 계약\n\n"
            "### 검색 대상 링크 계약\n모든 검색은 [검색 기능](features/search.md)을 따릅니다.\n"
            + declare('id = "RULE-linked"')
            + "\n### 고정 식별자 계약\n모든 문서는 소문자 식별자를 씁니다.\n"
            + declare('id = "RULE-stable"')
            + "\n## 설계 선택\n\n- 로컬 저장을 사용합니다.\n"
        ),
        "ontology.md": (
            "# 온톨로지\n\n## 용어\n\n### 문서\n저장하는 글입니다.\n"
            + declare('id = "TERM-doc"')
            + "\n## 관계\n- 메모는 문서의 한 종류입니다.\n"
        ),
        "features/search.md": (
            "# 검색\n\n## REQ-100: 문서 검색\n"
            "- AC-100-1: [저장](save-note.md)한 문서를 찾습니다.\n  - Verify: 검색 결과 확인\n"
            + declare("inputs_complete = true")
            + "- AC-100-2: 연결된 규칙을 지킵니다.\n  - Verify: 규칙 확인\n"
            + declare('inputs_complete = true\ndepends_on = ["RULE-linked"]')
        ),
        "features/save-note.md": (
            "# 메모 저장\n\n## REQ-200: 메모 기록\n"
            "- AC-200-1: 메모를 저장합니다.\n  - Verify: 저장 확인\n"
            + declare('inputs_complete = true\ndepends_on = ["RULE-stable", "TERM-doc"]')
            + "- AC-200-2: 구조화되지 않은 메모 기준입니다.\n  - Verify: 목록 확인\n"
        ),
    }
    for rel, text in legacy_files.items():
        put(specs_repo, f"demo/spec/{rel}", text)
    assert specs.outline_check(project) == []
    legacy_sha = commit(specs_repo)

    changed = specs.migrate_to_layered(project)
    assert specs.outline_check(project) == []
    assert specs.spec_layout(project) == "layered"
    git(specs_repo, "add", "--", *(f"demo/spec/{rel}" for rel in changed))
    migrated_sha = commit(specs_repo)

    migration_report = spec_impact.compare_revisions(specs_repo, "demo", legacy_sha, migrated_sha)
    # Rewritten relative links in AC-100-1 and RULE-linked trigger reverify with exact paths.
    assert ids(migration_report, "reverify") == ["AC-100-1", "AC-100-2"]
    by_reverify = {entry["ac"]: entry for entry in migration_report["reverify"]}
    assert by_reverify["AC-100-1"]["reasons"] == [{"reason": "text_or_inputs_changed", "path": ["AC-100-1"]}]
    assert by_reverify["AC-100-2"]["reasons"] == [{"reason": "text_or_inputs_changed",
                                                   "path": ["RULE-linked", "AC-100-2"]}]

    # Unchanged criteria in moved files keep ID identity (not removed/added) and fail closed to unknown.
    assert not migration_report["removed"]
    assert not migration_report["reuse_candidate"]
    assert ids(migration_report, "unknown") == ["AC-200-1", "AC-200-2"]
    by_unknown = {entry["ac"]: entry for entry in migration_report["unknown"]}
    assert by_unknown["AC-200-1"]["location"].startswith("spec/features/save-note/requirements.md:")
    assert by_unknown["AC-200-1"]["reasons"] == []
    assert "feature_file_changed:spec/features/save-note.md->spec/features/save-note/requirements.md" in (
        by_unknown["AC-200-1"]["unresolved"]
    )
    assert "unstructured_shared_change:spec/map.md" in by_unknown["AC-200-1"]["unresolved"]
    assert "unstructured_feature_change:spec/features/save-note/index.md" in by_unknown["AC-200-1"]["unresolved"]
    assert "inputs_not_declared_complete_in_both_versions" in by_unknown["AC-200-2"]["unresolved"]

    # Subsequent layered -> layered edit can reuse unchanged migrated criteria while scoping new changes.
    put(
        specs_repo,
        "demo/spec/features/search/requirements.md",
        (project / "spec/features/search/requirements.md").read_text(encoding="utf-8").replace(
            "규칙 확인", "새 규칙 확인",
        ),
    )
    post_sha = commit(specs_repo)
    post_report = spec_impact.compare_revisions(specs_repo, "demo", migrated_sha, post_sha)
    assert ids(post_report, "reverify") == ["AC-100-2"]
    assert ids(post_report, "reuse_candidate") == ["AC-100-1", "AC-200-1"]
    assert ids(post_report, "unknown") == ["AC-200-2"]

    # Split -> layered migration via migrate_to_layered also preserves IDs and turns moved unchanged ACs unknown.
    split_repo = repo_at(tmp_path / "SplitSpecs")
    split_project = split_repo / "demo"
    split_files = {
        "index.md": (
            "# 검색 서비스\n\n[공유 계약](contracts.md)\n[용어](ontology.md)\n\n"
            "## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n"
            "| `save-note` | [features/save-note.md](features/save-note.md) | REQ-200..REQ-299 | 메모 저장 |\n"
        ),
        "contracts.md": (
            "# 공유 계약\n\n## 공유 계약\n\n### 고정 식별자 계약\n소문자 식별자를 씁니다.\n"
            + declare('id = "RULE-stable"')
        ),
        "ontology.md": legacy_files["ontology.md"],
        "features/save-note.md": legacy_files["features/save-note.md"],
    }
    for rel, text in split_files.items():
        put(split_repo, f"demo/spec/{rel}", text)
    assert specs.outline_check(split_project) == []
    split_sha = commit(split_repo)

    split_changed = specs.migrate_to_layered(split_project)
    assert specs.outline_check(split_project) == []
    git(split_repo, "add", "--", *(f"demo/spec/{rel}" for rel in split_changed))
    split_migrated_sha = commit(split_repo)

    split_report = spec_impact.compare_revisions(split_repo, "demo", split_sha, split_migrated_sha)
    assert not split_report["reverify"] and not split_report["reuse_candidate"] and not split_report["removed"]
    assert ids(split_report, "unknown") == ["AC-200-1", "AC-200-2"]
    assert "feature_file_changed:spec/features/save-note.md->spec/features/save-note/requirements.md" in (
        split_report["unknown"][0]["unresolved"]
    )
