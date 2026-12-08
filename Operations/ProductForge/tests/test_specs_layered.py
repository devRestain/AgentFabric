"""Layered layout: shared path API, outline rules and deterministic migration."""

import json

import pytest

from productforge import specs
from test_specs import CONTRACT_SECTION, ONTOLOGY, SAVE, SEARCH, make_project, replace, write


INDEX = """# 검색 서비스

저장한 글을 다시 찾는 서비스입니다.

- [기능 지도](map.md)
- [설계 선택](choices.md)
- [공유 규칙](contracts/index.md)
- [용어](ontology.md)
- [배경](background/sources.md)
"""

MAP = """# 기능 지도

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `search` | [features/search/index.md](features/search/index.md) | REQ-100..REQ-199 | 문서를 찾습니다. |
| `save-note` | [features/save-note/index.md](features/save-note/index.md) | REQ-200..REQ-299 | 메모를 저장합니다. |
"""

CHOICES = "# 설계 선택\n\n## 설계 선택\n\n없음\n"
CONTRACTS = f"# 공유 계약\n\n{CONTRACT_SECTION}\n[식별자 형식](identifiers.md)\n"
SEARCH_REQUIREMENTS = SEARCH.replace("(save-note.md)", "(../save-note/index.md)") + "\n[값](details/limits.md)\n"

LAYERED = {
    "index.md": INDEX,
    "map.md": MAP,
    "choices.md": CHOICES,
    "ontology.md": ONTOLOGY.replace("index.md#목표", "index.md"),
    "contracts/index.md": CONTRACTS,
    "contracts/identifiers.md": "# 식별자 형식\n\n소문자만 씁니다.\n",
    "background/sources.md": "# 출처\n\n[흐름](flow.md)\n",
    "background/flow.md": "# 흐름\n\n저장한 뒤 찾습니다.\n",
    "features/search/index.md": "# 검색\n\n글을 찾습니다. [요구사항](requirements.md)\n",
    "features/search/requirements.md": SEARCH_REQUIREMENTS,
    "features/search/details/limits.md": "# 한도\n\n[순서](order.md)\n",
    "features/search/details/order.md": "# 순서\n\n최신 글이 먼저입니다.\n",
    "features/save-note/index.md": "# 메모 저장\n\n메모를 남깁니다. [요구사항](requirements.md)\n",
    "features/save-note/requirements.md": SAVE,
}


def make_layered(root, name="demo"):
    project = root / name
    for path, text in LAYERED.items():
        write(project, f"spec/{path}", text)
    return project


@pytest.fixture
def project(tmp_path):
    return make_layered(tmp_path)


def snapshot(project):
    return {path.relative_to(project / "spec").as_posix(): path.read_bytes()
            for path in (project / "spec").rglob("*") if path.is_file()}


def assert_failure(project, fragment):
    failures = specs.outline_check(project)
    assert any(fragment in failure for failure in failures), failures


# --- shared API -----------------------------------------------------------------


@pytest.mark.parametrize(("names", "layout"), [
    (["index.md"], "legacy"), (["index.md", "contracts.md"], "split"),
    (["index.md", "map.md"], "layered"), (["map.md", "contracts.md"], "layered"),
    (["features/map.md", "contracts/index.md"], "legacy"),
])
def test_layout_from_names(names, layout):
    assert specs.spec_layout_from_names(iter(names)) == layout


@pytest.mark.parametrize(("layout", "map_path", "doc", "requirements", "prefix", "contracts"), [
    ("legacy", "index.md", "features/a.md", "features/a.md", "features/a.md", "index.md"),
    ("split", "index.md", "features/a.md", "features/a.md", "features/a.md", "contracts.md"),
    ("layered", "map.md", "features/a/index.md", "features/a/requirements.md", "features/a/",
     "contracts/index.md"),
])
def test_layout_paths(layout, map_path, doc, requirements, prefix, contracts):
    assert specs.feature_map_path(layout) == map_path
    assert specs.feature_doc_path(layout, "a") == doc
    assert specs.feature_requirements_path(layout, "a") == requirements
    assert specs.feature_paths_prefix(layout, "a") == prefix
    assert specs.contracts_path(layout) == contracts


@pytest.mark.parametrize(("name", "fid"), [
    ("features/x.md", "x"), ("features/save-note/index.md", "save-note"), ("features/x/details/a.md", "x"),
    ("features/x/", None), ("features/X.md", None), ("features/x.txt", None), ("contracts/index.md", None),
    ("index.md", None), ("spec/features/x.md", None),
])
def test_feature_of_spec_path(name, fid):
    assert specs.feature_of_spec_path(name) == fid


def test_valid_layered_tree_reads_through_the_api(project):
    assert specs.outline_check(project) == []
    assert specs.check_project(project) == []
    assert specs.spec_layout(project) == "layered"
    index = specs.parse_index(project)
    assert index == specs.parse_feature_map_text(MAP, "layered")
    assert index["title"] == "기능 지도"
    assert index["features"][0] == {"id": "search", "file": "features/search/index.md", "band": [100, 199],
                                    "summary": "문서를 찾습니다."}
    assert specs.feature_requirements(project, "search") == ["REQ-100", "REQ-101"]
    assert specs.feature_ac_gaps(project) == []
    write(project, "spec/features/save-note/requirements.md", SAVE.split("- AC-")[0])
    assert specs.feature_ac_gaps(project) == ["save-note"]
    expected = {"layout": "layered", "path": "spec/contracts/index.md",
                "text": CONTRACT_SECTION + "\n[식별자 형식](identifiers.md)\n"}
    assert specs.shared_contracts(project) == expected
    assert specs.shared_contracts_from_texts(INDEX, CONTRACTS, layout="layered") == expected


@pytest.mark.parametrize(("index", "contracts", "fragment"), [
    (INDEX, None, "missing non-empty"),
    (INDEX, "# 공유 계약\n\n## 공유 계약\n", "missing non-empty"),
    (INDEX + CONTRACT_SECTION, CONTRACTS, "appears in both"),
])
def test_layered_contract_extraction_refuses_invalid_texts(index, contracts, fragment):
    with pytest.raises(ValueError, match=fragment):
        specs.shared_contracts_from_texts(index, contracts, layout="layered")


def test_layered_map_requires_overview_links():
    with pytest.raises(ValueError, match="spec/map.md: file cell of search must link to features/search/index.md"):
        specs.parse_feature_map_text(MAP.replace("](features/search/index.md)", "](features/search.md)"), "layered")


def test_feature_files(project, tmp_path):
    files = specs.feature_files(project, "search")
    assert [name for name, _ in files] == [
        "features/search/details/limits.md", "features/search/details/order.md",
        "features/search/index.md", "features/search/requirements.md"]
    assert files[-1][1] == SEARCH_REQUIREMENTS.encode()
    flat = make_project(tmp_path / "flat")
    assert specs.feature_files(flat, "search") == [("features/search.md", SEARCH.encode())]
    for target in (project, flat):
        for fid in ("missing", "../search", "Search"):
            with pytest.raises(ValueError):
                specs.feature_files(target, fid)


def test_layered_reads_reject_symlinked_directories(project, tmp_path):
    outside = tmp_path / "outside"
    (project / "spec/features/search").rename(outside)
    (project / "spec/features/search").symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        specs.feature_requirements(project, "search")
    with pytest.raises(ValueError):
        specs.feature_files(project, "search")
    assert_failure(project, "found link or special file")


# --- outline rules --------------------------------------------------------------


@pytest.mark.parametrize("path", [
    "notes.md", "contracts/Bad.md", "contracts/deep/a.md", "background/deep/a.md", "background/a.png",
    "features/search/notes.md", "features/search/details/deep/a.md", "features/search/details/a.txt",
    "features/Search/index.md",
])
def test_only_listed_paths_are_allowed(project, path):
    write(project, f"spec/{path}", "# 참고\n")
    assert_failure(project, f"spec/{path}: not an allowed path in the layered layout")


@pytest.mark.parametrize(("path", "text", "fragment"), [
    ("contracts.md", f"# 공통\n\n{CONTRACT_SECTION}", "spec/contracts.md: mixed layout"),
    ("features/search.md", SEARCH, "spec/features/search.md: mixed layout"),
    ("index.md", INDEX + "\n## 공유 계약\n\n규칙\n", "spec/index.md: mixed layout; '## 공유 계약'"),
    ("index.md", INDEX + "\n## 기능 지도\n", "spec/index.md: mixed layout; '## 기능 지도'"),
])
def test_mixed_layouts_fail(project, path, text, fragment):
    write(project, f"spec/{path}", text)
    assert_failure(project, fragment)


@pytest.mark.parametrize("path", [
    "index.md", "choices.md", "ontology.md", "contracts/index.md",
    "features/search/index.md", "features/search/requirements.md",
])
def test_required_documents(project, path):
    (project / "spec" / path).unlink()
    assert_failure(project, f"spec/{path}: ")
    assert any("missing" in failure for failure in specs.outline_check(project))


@pytest.mark.parametrize("target", ["map.md", "choices.md", "ontology.md", "contracts/index.md"])
def test_index_must_link_even_when_reachable(project, target):
    replace(project, "spec/index.md", f"({target})", "(background/flow.md)")
    write(project, "spec/background/flow.md", "# 흐름\n\n" + "".join(
        f"[x](../{name})\n" for name in ("map.md", "choices.md", "ontology.md", "contracts/index.md")))
    assert specs.outline_check(project) == [f"spec/index.md: must link to {target}"]


def test_overview_must_link_requirements(project):
    replace(project, "spec/features/save-note/index.md", "[요구사항](requirements.md)", "")
    replace(project, "spec/features/search/requirements.md", "# 검색", "# 검색\n[저장](../save-note/requirements.md)")
    assert specs.outline_check(project) == ["spec/features/save-note/index.md: must link to requirements.md"]


@pytest.mark.parametrize(("path", "old", "new", "fragment"), [
    ("features/search/index.md", "# 검색", "# 검색\n## REQ-150: x", "REQ-150 must live in a feature's requirements.md"),
    ("features/search/details/order.md", "# 순서", "# 순서\n## REQ-150: x", "must live in a feature's requirements.md"),
    ("index.md", "# 검색 서비스", "# 검색 서비스\n## REQ-150: x", "must live in a feature's requirements.md"),
    ("map.md", "## 기능 지도", "## REQ-150: x\n## 기능 지도", "must live in a feature's requirements.md"),
    ("contracts/index.md", "# 공유 계약", "# 공유 계약\n## REQ-150: x", "must live in a feature's requirements.md"),
    ("features/search/requirements.md", "## REQ-100:", "## REQ-300:", "outside the band REQ-100..REQ-199"),
    ("features/save-note/requirements.md", "## REQ-200:", "## REQ-100:", "duplicate REQ-100"),
    ("features/search/requirements.md", "## REQ-100:", "### REQ-100:", "malformed REQ heading"),
    ("features/save-note/requirements.md", "## REQ-200:", "## 저장", "needs at least one"),
    ("choices.md", "## 설계 선택\n\n없음", "없음", "spec/choices.md: missing non-empty '## 설계 선택'"),
    ("choices.md", "없음\n", "", "spec/choices.md: missing non-empty '## 설계 선택'"),
    ("contracts/index.md", "## 공유 계약", "## 계약", "spec/contracts/index.md: missing non-empty '## 공유 계약'"),
    ("ontology.md", "## 관계", "## 연결", "'## 관계'"),
    ("map.md", "## 기능 지도", "## 지도", "spec/map.md: expected exactly one '## 기능 지도'"),
    ("map.md", "# 기능 지도\n", "기능 지도\n", "spec/map.md: first line"),
    ("features/search/details/order.md", "# 순서", "순서", "details/order.md: first line"),
    ("background/flow.md", "# 흐름", "흐름", "spec/background/flow.md: first line"),
    ("features/search/details/limits.md", "(order.md)", "(gone.md)", "broken link"),
    ("features/search/details/limits.md", "(order.md)", "(../../../../brief.md)", "leaves spec/"),
    ("features/search/details/limits.md", "[순서](order.md)", "", "details/order.md: not reachable"),
    ("background/sources.md", "[흐름](flow.md)", "```", "unclosed code fence"),
])
def test_layered_outline_failures(project, path, old, new, fragment):
    replace(project, f"spec/{path}", old, new)
    assert_failure(project, fragment)


def test_every_feature_directory_is_listed(project):
    write(project, "spec/features/extra/details/a.md", "# 남는 글\n")
    assert_failure(project, "spec/features/extra/: not listed in the feature map")
    assert_failure(project, "spec/features/extra/details/a.md: not reachable")


# --- migration ------------------------------------------------------------------


GRAPH = '```toml spec-graph\nid = "RULE-ID"\n# [예시](features/search.md)\n```\n'

OLD_INDEX = f"""# 검색 서비스

## 목표

[용어와 관계](ontology.md)를 읽고 [검색](features/search.md#req-100-제목으로-찾기)을 봅니다.
[규칙](#공유-계약)과 [선택](index.md#설계-선택)도 있습니다. `[코드](features/search.md)`

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `search` | [검색](features/search.md) | REQ-100..REQ-199 | [저장](features/save-note.md)한 글을 찾습니다. |
| `save-note` | [features/save-note.md](features/save-note.md) | REQ-200 – REQ-299 | 메모를 저장합니다. |

## 공유 계약

[목표](#목표)를 따르며 [용어][terms]를 씁니다.

### 식별자

모든 기능은 같은 문서 식별자를 씁니다. [검색](features/search.md)

{GRAPH}
## 설계 선택

- 로컬 저장을 골랐습니다. [규칙](#식별자)

## 범위 밖

[바깥](https://example.invalid/a.md) 동기화는 하지 않습니다.

[terms]: ontology.md "용어"
"""

OLD_ONTOLOGY = ONTOLOGY.replace("[개요](index.md#목표)", "[개요](index.md#목표) [규칙](index.md#식별자)")
REQUIREMENT_BLOCK = '## REQ-100: 제목으로 찾기\n- AC-100-1: 제목이 같은 문서가 나옵니다.\n  - Verify: `search title` 결과에 문서가 있습니다.\n'
OLD_SEARCH = SEARCH.replace(
    "[저장](save-note.md)한 문서를 찾습니다.",
    "[저장](save-note.md)한 문서를 [개요](../index.md#목표)와 [규칙](../index.md#공유-계약)대로 찾습니다. "
    "[아래](#req-101-빈-결과) [자기](search.md)")


def legacy_project(root):
    project = make_project(root)
    write(project, "spec/index.md", OLD_INDEX)
    write(project, "spec/ontology.md", OLD_ONTOLOGY)
    write(project, "spec/features/search.md", OLD_SEARCH)
    return project


def test_migrate_legacy(tmp_path):
    project = legacy_project(tmp_path)
    assert specs.outline_check(project) == []
    changed = specs.migrate_to_layered(project)
    assert changed == [
        "choices.md", "contracts/index.md", "features/save-note.md", "features/save-note/index.md",
        "features/save-note/requirements.md", "features/search.md", "features/search/index.md",
        "features/search/requirements.md", "index.md", "map.md", "ontology.md"]
    assert specs.outline_check(project) == []
    assert specs.spec_layout(project) == "layered"
    files = {name: content.decode() for name, content in snapshot(project).items()}
    assert sorted(files) == [name for name in changed if name not in ("features/search.md", "features/save-note.md")]

    assert files["features/save-note/requirements.md"] == SAVE
    assert files["features/search/requirements.md"] == OLD_SEARCH.replace(
        "(save-note.md)", "(../save-note/requirements.md)").replace(
        "(../index.md#목표)", "(../../index.md#목표)").replace(
        "(../index.md#공유-계약)", "(../../contracts/index.md#공유-계약-1)").replace(
        "(search.md)", "(requirements.md)")
    assert REQUIREMENT_BLOCK in files["features/search/requirements.md"]
    assert files["map.md"] == """# 기능 지도

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `search` | [features/search/index.md](features/search/index.md) | REQ-100..REQ-199 | [저장](features/save-note/requirements.md)한 글을 찾습니다. |
| `save-note` | [features/save-note/index.md](features/save-note/index.md) | REQ-200 – REQ-299 | 메모를 저장합니다. |
"""
    assert files["contracts/index.md"] == f"""# 공유 계약

## 공유 계약

[목표](../index.md#목표)를 따르며 [용어][terms]를 씁니다.

### 식별자

모든 기능은 같은 문서 식별자를 씁니다. [검색](../features/search/requirements.md)

{GRAPH}
[terms]: ../ontology.md "용어"
"""
    assert files["choices.md"] == "# 설계 선택\n\n## 설계 선택\n\n- 로컬 저장을 골랐습니다. [규칙](contracts/index.md#식별자)\n"
    assert files["index.md"] == """# 검색 서비스

## 목표

[용어와 관계](ontology.md)를 읽고 [검색](features/search/requirements.md#req-100-제목으로-찾기)을 봅니다.
[규칙](contracts/index.md#공유-계약-1)과 [선택](choices.md#설계-선택-1)도 있습니다. `[코드](features/search.md)`

## 범위 밖

[바깥](https://example.invalid/a.md) 동기화는 하지 않습니다.

[terms]: ontology.md "용어"

## 문서 안내

- [기능 지도](map.md)
- [설계 선택](choices.md)
- [공유 계약](contracts/index.md)
- [용어와 관계](ontology.md)
- [검색](features/search/index.md)
- [메모 저장](features/save-note/index.md)
"""
    assert files["features/search/index.md"] == (
        "# 검색\n\n[저장](../save-note/requirements.md)한 글을 찾습니다.\n\n- [요구사항과 인수 기준](requirements.md)\n")
    assert files["features/save-note/index.md"] == (
        "# 메모 저장\n\n메모를 저장합니다.\n\n- [요구사항과 인수 기준](requirements.md)\n")
    assert files["ontology.md"] == OLD_ONTOLOGY.replace("(index.md#식별자)", "(contracts/index.md#식별자)")


def test_migrate_split_keeps_contracts_and_crlf_requirements(tmp_path):
    project = make_project(tmp_path)
    crlf = SAVE.replace("\n", "\r\n").encode()
    contracts = ("# 공통 규칙\n\n" + CONTRACT_SECTION + "\n[용어](ontology.md) [개요](index.md#목표) "
                 "[검색](features/search.md) [여기](contracts.md#공유-계약) [위](#공유-계약)\n\n" + GRAPH)
    index = (project / "spec/index.md").read_text().replace(CONTRACT_SECTION, "[계약](contracts.md#공유-계약)\n")
    write(project, "spec/index.md", index)
    write(project, "spec/contracts.md", contracts)
    write(project, "spec/features/save-note.md", crlf)
    assert specs.outline_check(project) == []
    changed = specs.migrate_to_layered(project)
    assert {"contracts.md", "contracts/index.md"} <= set(changed) and "ontology.md" not in changed
    assert specs.outline_check(project) == []
    files = snapshot(project)
    assert "contracts.md" not in files
    assert files["features/save-note/requirements.md"] == crlf
    # The fenced spec-graph block keeps its bytes, including the link-like comment.
    assert files["contracts/index.md"].decode() == contracts.removesuffix(GRAPH).replace(
        "(ontology.md)", "(../ontology.md)").replace("(index.md#목표)", "(../index.md#목표)").replace(
        "(features/search.md)", "(../features/search/requirements.md)").replace(
        "(contracts.md#공유-계약)", "(index.md#공유-계약)") + GRAPH
    # The link sat inside '## 기능 지도', so it moved with that section.
    assert "[계약](contracts/index.md#공유-계약)" in files["map.md"].decode()
    assert files["choices.md"].decode() == "# 설계 선택\n\n## 설계 선택\n\n없음\n"


def test_migrate_leaves_fenced_rows_in_the_map_section(tmp_path):
    project = make_project(tmp_path)
    example = "```\n| `search`\n| `save-note` | features/save-note.md |\n```\n"
    replace(project, "spec/index.md", "## 공유 계약", f"{example}\n## 공유 계약")
    specs.migrate_to_layered(project)
    assert example in (project / "spec/map.md").read_text()


def test_migrate_refuses_layered_and_invalid_outlines(tmp_path):
    layered = make_layered(tmp_path / "a")
    before = snapshot(layered)
    with pytest.raises(ValueError, match="already layered"):
        specs.migrate_to_layered(layered)
    assert snapshot(layered) == before

    broken = make_project(tmp_path / "b")
    replace(broken, "spec/features/search.md", "save-note.md", "gone.md")
    before = snapshot(broken)
    with pytest.raises(ValueError, match="before migration(.|\n)*gone.md"):
        specs.migrate_to_layered(broken)
    assert snapshot(broken) == before


@pytest.mark.parametrize(("name", "fragment"), [
    ("notes.md", "nothing was written(.|\n)*spec/notes.md: not an allowed path"),
    ("choices.md", "would overwrite existing files: spec/choices.md"),
])
def test_migrate_writes_nothing_when_the_result_would_be_invalid(tmp_path, name, fragment):
    project = make_project(tmp_path)
    write(project, f"spec/{name}", "# 참고\n")
    replace(project, "spec/features/search.md", "# 검색", f"# 검색\n[참고](../{name})")
    assert specs.outline_check(project) == []
    before = snapshot(project)
    with pytest.raises(ValueError, match=fragment):
        specs.migrate_to_layered(project)
    assert snapshot(project) == before


def test_cli_migrate_layered(tmp_path, capsys):
    project = make_project(tmp_path)
    assert specs.main(["migrate-layered", str(tmp_path), "demo"]) == 0
    changed = json.loads(capsys.readouterr().out)
    assert "map.md" in changed and "features/search.md" in changed
    assert specs.outline_check(project) == []
    assert specs.main(["migrate-layered", str(tmp_path), "demo"]) == 1
    assert "specs migrate-layered failed: spec/ is already layered" in capsys.readouterr().err
    assert specs.main(["migrate-layered", str(tmp_path), "../demo"]) == 1
