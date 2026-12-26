"""Layered layout: shared path API and outline rules."""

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
