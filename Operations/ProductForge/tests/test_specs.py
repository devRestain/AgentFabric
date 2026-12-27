"""Revision 2 Specs document and record contract tests, with shared builders."""

import copy

import pytest

from productforge import specs
from productforge.gate import spec_digest
from spec_tree import write_spec


STAMP = "2026-12-04T01:02:03Z"
BASE = "a" * 40

INDEX = """# 검색 서비스

저장한 글을 다시 찾는 서비스입니다.

- [기능 지도](map.md)
- [설계 선택](choices.md)
- [공유 규칙](contracts/index.md)
- [용어](ontology.md)
- [배경](background/sources.md)

## 기능

| 기능 | 설명 |
|---|---|
| [검색](features/search/index.md) | 글을 찾습니다. |
| [메모 저장](features/save-note/index.md) | 메모를 남깁니다. |
"""

MAP = """# 기능 지도

## 기능 지도

| 기능 | 파일 | REQ 대역 | 설명 |
|---|---|---|---|
| `search` | [features/search/index.md](features/search/index.md) | REQ-100..REQ-199 | 문서를 찾습니다. |
| `save-note` | [features/save-note/index.md](features/save-note/index.md) | REQ-200..REQ-299 | 메모를 저장합니다. |
"""

CHOICES = "# 설계 선택\n\n## 설계 선택\n\n없음\n"
CONTRACT_SECTION = "## 공유 계약\n\n모든 기능은 같은 문서 식별자를 씁니다.\n"
CONTRACTS = f"# 공유 계약\n\n{CONTRACT_SECTION}\n[식별자 형식](identifiers.md)\n"

ONTOLOGY = """# 용어와 관계

## 용어

- 문서(document): 저장하는 글입니다.

## 관계

- 메모는 문서의 한 종류입니다. [개요](index.md)
"""

SEARCH = """# 검색

[저장](../save-note/index.md)한 문서를 찾습니다.

## REQ-100: 제목으로 찾기
- AC-100-1: 제목이 같은 문서가 나옵니다.
  - Verify: `search title` 결과에 문서가 있습니다.
근거: 검색

## REQ-101: 빈 결과
- AC-101-1: 없으면 빈 목록이 나옵니다.
  - Verify: 목록 길이가 0입니다.

[값](details/limits.md)
근거: 검색
"""

SAVE = """# 메모 저장

## REQ-200: 저장
- AC-200-1: 메모가 저장됩니다.
  - Verify: `save` 명령이 0으로 끝납니다.
근거: 메모 저장
"""

DOCUMENTS = {
    "index.md": INDEX,
    "map.md": MAP,
    "choices.md": CHOICES,
    "ontology.md": ONTOLOGY,
    "contracts/index.md": CONTRACTS,
    "contracts/identifiers.md": "# 식별자 형식\n\n소문자만 씁니다.\n",
    "background/sources.md": "# 출처\n\n[흐름](flow.md)\n",
    "background/flow.md": "# 흐름\n\n저장한 뒤 찾습니다.\n",
    "features/search/index.md": "# 검색\n\n글을 찾습니다. [요구사항](requirements.md)\n",
    "features/search/requirements.md": SEARCH,
    "features/search/details/limits.md": "# 한도\n\n[순서](order.md)\n",
    "features/search/details/order.md": "# 순서\n\n최신 글이 먼저입니다.\n",
    "features/save-note/index.md": "# 메모 저장\n\n메모를 남깁니다. [요구사항](requirements.md)\n",
    "features/save-note/requirements.md": SAVE,
}


def write(project, name, text):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return path


def make_project(root, name="demo"):
    project = root / name
    write_spec(project, DOCUMENTS)
    return project


def snapshot(project):
    return {path.relative_to(project / "spec").as_posix(): path.read_bytes()
            for path in (project / "spec").rglob("*") if path.is_file()}


def direction(project, n, kind, status=None, *, date=STAMP, words="사용자가 한 말", directives=None, replaces=None):
    status = status or {"adjust": "queued"}.get(kind, "confirmed")
    if directives is None:
        directives = [] if kind in ("outline_approve", "park", "resume") else ["검색을 먼저 만든다."]
    bullets = "".join(f"- D{k}: {text}\n" for k, text in enumerate(directives, 1))
    target = f"replaces: {replaces}\n" if replaces is not None else ""
    return write(project, f"directions/D-{n}.md",
                 f"---\nkind: {kind}\nstatus: {status}\nrecorded_by: blacksmith\ndate: {date}\n{target}---\n"
                 f"## User words\n{words}\n\n## Directives\n{bullets}")


def question(project, n=1, *, blocking="true", status="open", answer="null"):
    return write(project, f"questions/Q-{n}.md",
                 f"---\nblocking: {blocking}\nrequirement: REQ-100\nraised_by: spec_issue_finder\n"
                 f"status: {status}\nanswer: {answer}\n---\n어디에 저장할까요?\n")


def decision(project, n=1, source="../questions/Q-1.md"):
    return write(project, f"decisions/ADR-{n}.md",
                 f"---\nstatus: accepted\ncontext: |\n  저장 위치를 정합니다.\n  여러 줄입니다.\n"
                 f"decision: 로컬에 저장합니다.\nconsequences: 동기화는 없습니다.\n"
                 f"source_question: {source}\n---\n\n# ADR-{n}: 저장 위치\n")


def cycle_record(n=1, *, decision="continue", stop_reason="", digest="", approval="D-1", results=None):
    results = {"search": "pass", "save-note": "budget_exhausted"} if results is None else results
    finding = {"severity": "high", "requirement": "REQ-200", "text": "검증 방법이 모호합니다."}
    return {
        "cycle": n,
        "workflow_id": f"pf-demo-cycle-{n}",
        "base_commit": BASE,
        "outline_approval": approval,
        "inputs": {"carried_from": f"C-{n - 1}" if n > 1 else "", "findings": [], "adjustments": []},
        "detail": {"commit": "b" * 40, "changed_features": ["search"], "outline_proposals": []},
        "features": {
            fid: {"result": result, "reviews": 1 if result == "pass" else 5,
                  "findings": [] if result == "pass" else [finding],
                  "branch": f"wt/demo/{fid}-c{n}", "commit": "c" * 40,
                  "workflow_id": f"pf-demo-cycle-{n}-f-{fid}"}
            for fid, result in results.items()
        },
        "merged": [fid for fid, result in results.items() if result == "pass"],
        "integrated": {"verdict": "pass" if digest else "skipped", "digest": digest, "findings": []},
        "gate": {"ready": decision == "converged",
                 "failures": [] if decision == "converged" else ["feature save-note: not passed"]},
        "questions": [],
        "decision": decision,
        "stop_reason": stop_reason,
        "summary": "검색은 통과했고 저장은 다시 봐야 합니다.",
    }


def write_cycle(project, n=1, *, date=STAMP, **changes):
    return write(project, f"cycles/C-{n}.md",
                 specs.render_cycle_record(cycle_record(n, **changes), date=date))


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


def replace(project, name, old, new):
    text = (project / name).read_text(encoding="utf-8")
    assert old in text
    write(project, name, text.replace(old, new, 1))


def assert_outline_failure(project, fragment):
    failures = specs.outline_check(project)
    assert any(fragment in failure for failure in failures), failures


# --- index and features ---------------------------------------------------------


def test_valid_outline_passes_and_index_is_typed(project):
    assert specs.outline_check(project) == []
    assert specs.check_project(project) == []
    assert specs.parse_index(project) == specs.parse_feature_map_text(MAP)
    assert specs.parse_index(project) == {
        "title": "기능 지도",
        "features": [
            {"id": "search", "file": "features/search/index.md", "band": [100, 199], "summary": "문서를 찾습니다."},
            {"id": "save-note", "file": "features/save-note/index.md", "band": [200, 299],
             "summary": "메모를 저장합니다."},
        ],
    }
    assert specs.feature_requirements(project, "search") == ["REQ-100", "REQ-101"]



@pytest.mark.parametrize(("index", "contracts", "fragment"), [
    (INDEX, "", "spec/contracts/index.md: missing non-empty '## 공유 계약'"),
    (INDEX, "# 공유 계약\n\n## 공유 계약\n", "spec/contracts/index.md: missing non-empty '## 공유 계약'"),
    (INDEX + "\n" + CONTRACT_SECTION, CONTRACTS, "spec/index.md: '## 공유 계약' belongs in"),
])
def test_outline_refuses_invalid_shared_contract_texts(project, index, contracts, fragment):
    write(project, "spec/index.md", index)
    write(project, "spec/contracts/index.md", contracts)
    assert_outline_failure(project, fragment)


@pytest.mark.parametrize("name", ["map.md", "contracts/index.md"])
def test_missing_map_or_contracts_is_reported(project, name):
    (project / "spec" / name).unlink()
    assert_outline_failure(project, f"spec/{name}: missing")
    if name == "map.md":
        with pytest.raises(ValueError, match="spec/map.md"):
            specs.parse_index(project)


@pytest.mark.parametrize("band", ["REQ-100..REQ-199", "REQ-100–REQ-199", "REQ-100 — REQ-199",
                                  "REQ-100-REQ-199", "REQ-100 ~ REQ-199"])
def test_band_separators(project, band):
    replace(project, "spec/map.md", "REQ-100..REQ-199", band)
    assert specs.parse_index(project)["features"][0]["band"] == [100, 199]


@pytest.mark.parametrize(("old", "new", "fragment"), [
    ("# 기능 지도\n", "기능 지도\n", "first line"),
    ("\n## 기능 지도", "\n## 기능", "exactly one '## 기능 지도'"),
    ("| 기능 | 파일 | REQ 대역 | 설명 |", "| 파일 | 기능 | REQ 대역 | 설명 |", "table header"),
    ("|---|---|---|---|", "| x | y | z | w |", "separator"),
    ("`search` |", "search |", "backticks"),
    ("`search` |", "`Search` |", "backticks"),
    ("`save-note` |", "`search` |", "duplicate feature id"),
    ("](features/search/index.md) |", "](./features/search/index.md) |", "file cell"),
    ("](features/search/index.md) |", "](features/search.md) |",
     "spec/map.md: file cell of search must link to features/search/index.md"),
    ("REQ-100..REQ-199", "REQ-199..REQ-100", "REQ band"),
    ("REQ-100..REQ-199", "REQ-0..REQ-199", "REQ band"),
    ("REQ-100..REQ-199", "100..199", "REQ band"),
    ("REQ-200..REQ-299", "REQ-199..REQ-299", "overlap"),
    ("| 문서를 찾습니다. |", "| |", "description"),
    ("| 문서를 찾습니다. |", "| 문서를 찾습니다. | 추가 |", "four cells"),
    ("| 메모를 저장합니다. |", "| 메모를 저장합니다. |\n\n| 다른 | 표 |", "exactly one table"),
])
def test_malformed_feature_map(project, old, new, fragment):
    replace(project, "spec/map.md", old, new)
    with pytest.raises(ValueError, match=fragment):
        specs.parse_index(project)
    assert_outline_failure(project, fragment)


def test_empty_table_and_fenced_table(project):
    text = (project / "spec/map.md").read_text()
    rows = [line for line in text.splitlines() if line.startswith("| `")]
    write(project, "spec/map.md", "\n".join(line for line in text.splitlines() if line not in rows))
    with pytest.raises(ValueError, match="no feature"):
        specs.parse_index(project)
    write(project, "spec/map.md", text + "\n```\n| 예시 |\n```\n")
    assert len(specs.parse_index(project)["features"]) == 2


@pytest.mark.parametrize(("name", "old", "new", "fragment"), [
    ("contracts/index.md", "모든 기능은 같은 문서 식별자를 씁니다.\n\n[식별자 형식](identifiers.md)", "",
     "spec/contracts/index.md: missing non-empty '## 공유 계약'"),
    ("contracts/index.md", "# 공유 계약", "공유 계약", "spec/contracts/index.md: first line must be '# <title>'"),
    ("ontology.md", "- 문서(document): 저장하는 글입니다.", "", "'## 용어'"),
    ("features/search/requirements.md", "# 검색", "검색", "first line"),
    ("features/search/requirements.md", "## REQ-101:", "## REQ-100:", "duplicate REQ-100"),
    ("ontology.md", "## 관계", "## REQ-150: 여기\n\n## 관계", "must live in a feature's requirements.md"),
    ("features/search/requirements.md", "# 검색", "# 검색\n```", "unclosed code fence"),
    ("features/search/requirements.md", "../save-note/index.md", "../save-note/missing.md", "broken link"),
    ("features/search/requirements.md", "../save-note/index.md", "../../../brief.md", "leaves spec/"),
    ("features/search/requirements.md", "../save-note/index.md", "/etc/hosts", "stay inside spec/"),
    ("features/search/requirements.md", "../save-note/index.md", "file:///etc/hosts", "stay inside spec/"),
    ("features/search/requirements.md", "../save-note/index.md", "../../features", "broken link"),
    ("features/search/requirements.md", "# 검색", "# 검색\n[ref]: nowhere.md", "broken link"),
    ("features/search/requirements.md", "# 검색", "# 검색\n![그림](<없는 그림.png> \"제목\")", "broken link"),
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
def test_outline_failures(project, name, old, new, fragment):
    write(project, "brief.md", "https://example.invalid/issue/1\n")
    replace(project, f"spec/{name}", old, new)
    assert_outline_failure(project, fragment)


def test_ignored_links_and_resolvable_forms(project):
    write(project, "spec/features/search/requirements.md", SEARCH + """
[외부](https://example.invalid/a) [메일](mailto:a@example.invalid) [절](#req-100)
`[예시](missing.md)` 그리고 [`save-note`](./../save-note/requirements.md#req-200 "저장")
[상위](../../index.md) [인코딩](../save%2Dnote/index.md)
```
[코드](missing.md)
## REQ-100: 코드 안의 예시
```
""")
    assert specs.outline_check(project) == []


def test_listing_reachability_and_extra_files(project):
    write(project, "spec/features/extra/details/a.md", "# 남는 글\n")
    assert_outline_failure(project, "spec/features/extra/: not listed in the feature map")
    assert_outline_failure(project, "spec/features/extra/details/a.md: not reachable")
    (project / "spec/features/extra/details/a.md").unlink()
    write(project, "spec/background/notes.md", "# 참고\n\n## REQ-150: 숨은 요구\n")
    assert_outline_failure(project, "spec/background/notes.md: not reachable")
    assert_outline_failure(project, "REQ-150 must live in a feature's requirements.md")
    write(project, "spec/background/notes.md", "# 참고\n")
    replace(project, "spec/features/search/requirements.md", "# 검색", "# 검색\n[참고](../../background/notes.md)")
    assert specs.outline_check(project) == []
    (project / "spec/features/save-note/requirements.md").unlink()
    assert_outline_failure(project, "spec/features/save-note/requirements.md: ")
    (project / "spec/features/save-note/index.md").unlink()
    assert_outline_failure(project, "spec/features/save-note/index.md: ")


@pytest.mark.parametrize("path", [
    "notes.md", "contracts.md", "features/search.md", "contracts/Bad.md",
    "contracts/deep/a.md", "background/deep/a.md", "background/a.png",
    "features/search/notes.md", "features/search/details/deep/a.md", "features/search/details/a.txt",
    "features/Search/index.md",
])
def test_only_listed_paths_are_allowed(project, path):
    write(project, f"spec/{path}", "# 참고\n")
    assert_outline_failure(project, f"spec/{path}: not an allowed path")


@pytest.mark.parametrize("heading", ["## 공유 계약\n\n규칙", "## 기능 지도"])
def test_index_holds_no_map_or_contracts(project, heading):
    write(project, "spec/index.md", INDEX + f"\n{heading}\n")
    assert_outline_failure(project, f"spec/index.md: '{heading.splitlines()[0]}' belongs in spec/")


@pytest.mark.parametrize("path", [
    "index.md", "map.md", "choices.md", "ontology.md", "contracts/index.md",
    "features/search/index.md", "features/search/requirements.md",
])
def test_required_documents(project, path):
    (project / "spec" / path).unlink()
    assert_outline_failure(project, f"spec/{path}: ")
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


def test_missing_documents_and_links_out_of_spec(project, tmp_path):
    (project / "spec/ontology.md").unlink()
    assert_outline_failure(project, "spec/ontology.md: missing")
    (project / "spec/index.md").unlink()
    assert_outline_failure(project, "spec/index.md: missing")
    outside = write(tmp_path, "outside.md", ONTOLOGY)
    (project / "spec/ontology.md").symlink_to(outside)
    assert_outline_failure(project, "found link or special file")
    assert specs.outline_check(tmp_path / "absent")
    (tmp_path / "linked").symlink_to(project)
    assert_outline_failure(tmp_path / "linked", "symbolic link")


@pytest.mark.parametrize("body", [
    "# 메모 저장\n", "# 메모 저장\n\n## 목적\n저장합니다.\n", "# 메모 저장\n\n```\n## REQ-200: 예시\n```\n",
])
@pytest.mark.parametrize("listed", [True, False])
def test_every_feature_file_needs_a_requirement(project, body, listed):
    if not listed:
        # The rule holds even when the feature map itself cannot be read.
        replace(project, "spec/map.md", "\n## 기능 지도", "\n## 지도")
    write(project, "spec/features/save-note/requirements.md", body)
    assert_outline_failure(project, "spec/features/save-note/requirements.md: needs at least one '## REQ-<n>: <title>'")
    assert not any("search/requirements.md: needs at least one" in failure for failure in specs.outline_check(project))


def test_outline_skeleton_requirement_is_enough(project):
    write(project, "spec/features/save-note/requirements.md", "# 메모 저장\n\n## REQ-200: 저장\n한 줄 의도입니다.\n")
    assert specs.outline_check(project) == []


@pytest.mark.parametrize("damage", ["## REQ-100 제목", "## REQ-101: 중복", "```"])
def test_feature_requirements_fail_closed(project, damage):
    write(project, "spec/features/search/requirements.md", SEARCH + damage + "\n")
    with pytest.raises(ValueError):
        specs.feature_requirements(project, "search")


@pytest.mark.parametrize(("text", "gap"), [
    (SEARCH, False),
    (SEARCH.replace("- AC-101-1: 없으면 빈 목록이 나옵니다.\n  - Verify: 목록 길이가 0입니다.\n", ""), True),
    (SEARCH.replace("Verify: 목록 길이가 0입니다.", "Verify: ` `"), True),
    (SEARCH.replace("  - Verify: 목록 길이가 0입니다.", "```\n  - Verify: 예시\n```"), True),
    (SEARCH.replace("AC-101-1", "AC-100-2"), True),
    (SEARCH + "\n```\n## REQ-900: 예시\n```\n", False),
])
def test_feature_text_has_ac_gap(text, gap):
    assert specs.feature_text_has_ac_gap(text) is gap


def test_feature_ac_gaps_in_index_order(project):
    assert specs.feature_ac_gaps(project) == []
    write(project, "spec/features/save-note/requirements.md", SAVE.split("- AC-")[0])
    assert specs.feature_ac_gaps(project) == ["save-note"]
    write(project, "spec/features/search/requirements.md", SEARCH.replace("Verify: 목록 길이가 0입니다.", "Verify: "))
    assert specs.feature_ac_gaps(project) == ["search", "save-note"]


def test_feature_files(project):
    files = specs.feature_files(project, "search")
    assert [name for name, _ in files] == [
        "features/search/details/limits.md", "features/search/details/order.md",
        "features/search/index.md", "features/search/requirements.md"]
    assert files[-1][1] == SEARCH.encode()
    for fid in ("missing", "../search", "Search"):
        with pytest.raises(ValueError):
            specs.feature_files(project, fid)


def test_reads_reject_symlinked_directories(project, tmp_path):
    outside = tmp_path / "outside"
    (project / "spec/features/search").rename(outside)
    (project / "spec/features/search").symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        specs.feature_requirements(project, "search")
    with pytest.raises(ValueError):
        specs.feature_files(project, "search")
    assert_outline_failure(project, "found link or special file")


@pytest.mark.parametrize(("name", "fid"), [
    ("features/x.md", None), ("features/x/index.md", "x"), ("features/save-note/index.md", "save-note"), ("features/x/details/a.md", "x"),
    ("features/x/", None), ("features/X.md", None), ("features/x.txt", None), ("contracts/index.md", None),
    ("index.md", None), ("spec/features/x.md", None),
])
def test_feature_of_spec_path(name, fid):
    assert specs.feature_of_spec_path(name) == fid


def test_feature_requirements_rejects_unknown_ids(project):
    for fid in ("../index", "missing", "Search"):
        with pytest.raises(ValueError):
            specs.feature_requirements(project, fid)


# --- directions -----------------------------------------------------------------


def test_directions_are_typed_sorted_and_keep_words(project):
    words = "첫 줄\n\n## Directives\n사용자가 쓴 제목\n  들여쓰기"
    direction(project, 10, "adjust", words=words, directives=["정렬한다.", "찾기를 고친다."])
    direction(project, 2, "outline_approve", words="좋아요, 승인합니다.")
    parsed = specs.parse_directions(project)
    assert [item["id"] for item in parsed] == ["D-2", "D-10"]
    assert parsed[0]["directives"] == []
    assert parsed[1] == {"id": "D-10", "n": 10, "kind": "adjust", "status": "queued",
                         "recorded_by": "blacksmith", "date": STAMP, "user_words": words,
                         "directives": ["D1: 정렬한다.", "D2: 찾기를 고친다."]}


@pytest.mark.parametrize(("kind", "status"), [
    ("outline_revise", "draft"), ("outline_revise", "confirmed"), ("outline_revise", "applied"),
    ("outline_approve", "confirmed"), ("adjust", "queued"), ("adjust", "applied"),
    ("park", "confirmed"), ("resume", "confirmed"),
])
def test_valid_direction_pairs(project, kind, status):
    direction(project, 1, kind, status)
    assert specs.parse_directions(project)[0]["status"] == status


@pytest.mark.parametrize(("old", "new"), [
    ("kind: adjust", "kind: other"),
    ("status: queued", "status: confirmed"),
    ("recorded_by: blacksmith", "recorded_by: dialogue"),
    (STAMP, "2026-12-04T01:02:03+09:00"),
    ("---\nkind", "kind"),
    ("kind: adjust\n", ""),
    ("kind: adjust", "kind: adjust\nextra: 1"),
    ("## User words", "## 사용자 말"),
    ("## Directives", "## 지시"),
    ("사용자가 한 말", ""),
    ("- D1: 검색을 먼저 만든다.\n", ""),
    ("- D1:", "- D0:"),
    ("- D1: 검색을 먼저 만든다.", "검색을 먼저 만든다."),
    ("- D1: 검색을 먼저 만든다.", "- D1: 하나\n- D1: 둘"),
])
def test_malformed_direction(project, old, new):
    path = direction(project, 1, "adjust")
    replace(project, "directions/D-1.md", old, new)
    with pytest.raises(ValueError, match="D-1.md"):
        specs.parse_directions(project)
    with pytest.raises(ValueError):
        specs.set_direction_status(path, "applied")


def test_unexpected_record_names_and_links(project, tmp_path):
    direction(project, 1, "park")
    write(project, "directions/note.md", "x")
    with pytest.raises(ValueError, match="D-<n>.md"):
        specs.parse_directions(project)
    (project / "directions/note.md").unlink()
    (project / "directions/D-2.md").symlink_to(project / "directions/D-1.md")
    with pytest.raises(ValueError):
        specs.parse_directions(project)
    assert specs.parse_directions(tmp_path / "absent") == []


def test_set_direction_status_rewrites_only_that_field(project):
    path = direction(project, 3, "outline_revise", "confirmed", words="status: confirmed")
    before = path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(before)
    specs.set_direction_status(path, "applied")
    assert path.read_bytes() == before.replace(b"status: confirmed", b"status: applied", 1)
    assert specs.parse_directions(project)[0]["status"] == "applied"
    specs.set_direction_status(path, "applied")
    with pytest.raises(ValueError, match="not valid"):
        specs.set_direction_status(path, "queued")
    assert sorted(item.name for item in path.parent.iterdir()) == ["D-3.md"]


# --- questions, decisions, numbering --------------------------------------------


def test_write_question_round_trip_and_retry(project):
    item = {"requirement": "REQ-100", "text": "어디에 저장할까요?\n\n선택지: 로컬, 원격",
            "blocking": True, "raised_by": "spec_issue_finder"}
    path = specs.write_question(project, item, 4)
    assert path == project / "questions/Q-4.md"
    assert path.read_text(encoding="utf-8").startswith(
        "---\nblocking: true\nrequirement: REQ-100\nraised_by: spec_issue_finder\n"
        "status: open\nanswer: null\n---\n")
    assert specs.parse_questions(project)[0]["text"] == item["text"]
    assert specs.write_question(project, item, 4) == path
    with pytest.raises(ValueError, match="already exists"):
        specs.write_question(project, {**item, "text": "다른 질문"}, 4)


@pytest.mark.parametrize("raised_by", ["role: with colon", "true", '"quoted"', "line break"])
def test_write_question_quotes_awkward_scalars(project, raised_by):
    specs.write_question(project, {"requirement": "REQ-1", "text": "질문", "blocking": False,
                                   "raised_by": raised_by}, 1)
    assert specs.parse_questions(project)[0]["raised_by"] == raised_by


def test_question_without_a_requirement(project):
    item = {"requirement": "none", "text": "대상 사용자는 누구인가요?", "blocking": True,
            "raised_by": "spec_draft_full"}
    path = specs.write_question(project, item, 1)
    assert "\nrequirement: none\n" in path.read_text(encoding="utf-8")
    assert specs.parse_questions(project)[0]["requirement"] == "none"
    assert specs.check_project(project) == []


@pytest.mark.parametrize("change", [
    {"requirement": "None"}, {"requirement": "REQ-0"},
    {"requirement": "steering"}, {"requirement": ""}, {"text": "  "}, {"raised_by": None},
    {"blocking": "true"},
])
def test_write_question_rejects_invalid_input(project, change):
    item = {"requirement": "REQ-1", "text": "질문", "blocking": True, "raised_by": "writer", **change}
    with pytest.raises(ValueError):
        specs.write_question(project, item, 1)
    assert not (project / "questions").exists()


def test_next_number(project):
    assert [specs.next_number(project, kind) for kind in ("D", "Q", "ADR", "C")] == [1, 1, 1, 1]
    direction(project, 2, "park")
    direction(project, 10, "resume")
    question(project, 3)
    decision(project, 5, "../questions/Q-3.md")
    write_cycle(project, 7)
    assert [specs.next_number(project, kind) for kind in ("D", "Q", "ADR", "C")] == [11, 4, 6, 8]
    with pytest.raises(ValueError):
        specs.next_number(project, "S")


# --- cycle records --------------------------------------------------------------


@pytest.mark.parametrize("changes", [
    {},
    {"decision": "converged", "digest": "sha256:" + "d" * 64},
    {"decision": "stop", "stop_reason": "outline"},
    {"results": {}},
])
@pytest.mark.parametrize("with_final_commit", [False, True])
def test_cycle_record_round_trip(changes, with_final_commit):
    record = cycle_record(2, **changes)
    if with_final_commit:
        record["final_commit"] = "e" * 40
    record["integrated"]["findings"] = [
        {"level": "outline", "feature": "search", "requirement": "REQ-100", "severity": "high",
         "text": "```\n## 기록\n```json\n줄 바꿈 | 표"}]
    record["summary"] = "## 기록\n```json\n{}\n```"
    original = copy.deepcopy(record)
    text = specs.render_cycle_record(record, date=STAMP)
    assert record == original
    parsed = specs.parse_cycle_text(text)
    assert parsed == {**original, "date": STAMP, "digest": original["integrated"]["digest"]}
    assert specs.render_cycle_record(parsed, date=parsed["date"]) == text
    assert text.startswith(f"---\ncycle: 2\nworkflow_id: pf-demo-cycle-2\ndate: {STAMP}\n")
    assert "## 요약\n" in text and "## 기록\n```json\n" in text


def test_cycle_round_trips_inbox_and_combines_final_without_changing_integrated():
    from productforge.integration_plan import open_directions, review_packet

    digest = "sha256:" + "a" * 64
    record = cycle_record(2, decision="continue", digest=digest)
    detail = {"level": "detail", "feature": "search", "requirement": "REQ-100"}
    record["integrated"].update(verdict="pass", findings=[{**detail, "severity": "low", "text": "나중에 확인합니다."}])
    record["inbox"] = [{"id": "C2-inbox-1", "feature": "save-note", "kind": "question", "text": "값을 어디에 쓰나요?"}]
    record["inbox_rulings"] = [{"id": "C2-inbox-1", "direction": "", "reason": "기존 규칙을 링크합니다."}]
    path = "spec/features/search/requirements.md"
    record["final"] = {"base_commit": "", "changed_nodes": ["REQ-100"], "verdict": "fail", "digest": digest,
        "summary": "검색 기준이 부족합니다.",
        "items": [{"id": "page:search", "status": "partial", "evidence": ["REQ-100"], "note": "기준이 빠졌습니다."}],
        "findings": [{**detail, "severity": "medium", "text": "기준이 빠졌습니다."}],
        "directions": [{"id": "I-2-1", "resolves": [1], "rule": "검색 기준이 필요합니다.", "references": [],
            "authority": {"kind": "feature", "path": path, "heading": ""}, "check": "검색 기준을 확인합니다.",
            "changes": [{"path": path, "feature": "search", "requirement": "REQ-100", "action": "기준을 적습니다."}],
            "needs_owner": False, "question": "", "decided": ""}]}
    parsed = specs.parse_cycle_text(specs.render_cycle_record(record, date=STAMP))
    assert parsed == {**record, "date": STAMP, "digest": digest}
    combined = review_packet(parsed)
    assert combined["verdict"] == "fail" and combined["directions"][0]["resolves"] == [2]
    assert parsed["integrated"]["verdict"] == "pass" and parsed["final"]["directions"][0]["resolves"] == [1]
    assert open_directions([parsed])["I-2-1"]["affected_features"] == ["search"]


def extended_cycle_record():
    record = cycle_record(results={"search": "pass", "save-note": "outline_proposal"})
    record["inputs"].update(carry_source_questions=["Q-1"], excluded_findings=2,
                            answered=[{"question": "Q-1", "requirement": "REQ-100", "feature": "search",
                                       "adr": "ADR-1"},
                                      {"question": "Q-2", "requirement": "none", "feature": "", "adr": ""}],
                            source={"repo": "/fixture/repo", "commit": BASE, "paths": ["src"]})
    record["detail"].update(scope=["search", "save-note"], reasons={"search": ["ADR-1 반영"]}, skipped=False,
                            findings_status={"search": [{"feature": "search", "requirement": "REQ-100",
                                                         "status": "applied", "note": "찾기 규칙을 고쳤습니다."}]})
    record["features"]["search"].update(detail_ran=True, verified_commit="c" * 40, basis="sha256:" + "d" * 64,
                                        review_modes=["full", "diff"], adjustments={"D-2": "not_needed"},
                                        evidence_requests=["src/search.py"])
    record["features"]["save-note"].update(basis="")
    record["integrated"]["pins"] = {"outline_approval": "D-1", "outline_commit": BASE,
                                    "outline_digest": "sha256:" + "d" * 64, "brief": "",
                                    "directions": {"D-1": BASE}, "decisions": {"ADR-1": BASE}}
    record["adjustments_status"] = {"D-2": {"status": "queued", "features": {"search": "not_needed"}}}
    return record


def test_extended_cycle_record_round_trip():
    record = extended_cycle_record()
    text = specs.render_cycle_record(record, date=STAMP)
    assert "| `save-note` | 아웃라인 변경 제안 |" in text
    assert specs.parse_cycle_text(text) == {**record, "date": STAMP, "digest": ""}


@pytest.mark.parametrize(("path", "key", "value"), [
    ("inputs", "carry_source_questions", ["D-1"]),
    ("inputs", "excluded_findings", False),
    ("inputs", "excluded_findings", -1),
    ("inputs", "answered", [{}]),
    ("inputs.answered.0", "adr", None),
    ("inputs", "source", []),
    ("inputs.source", "repo", 1),
    ("inputs.source", "commit", 1),
    ("inputs.source", "paths", [42]),
    ("inputs.source", "extra", "unexpected"),
    ("inputs", "unknown", True),
    ("detail", "scope", ["Bad Id"]),
    ("detail", "reasons", {"search": "string"}),
    ("detail", "skipped", 1),
    ("detail", "findings_status", {"search": [], "Bad Id": []}),
    ("detail.findings_status.search.0", "note", {}),
    ("detail.findings_status.search.0", "status", "queued"),
    ("features.search", "detail_ran", "yes"),
    ("features.search", "verified_commit", None),
    ("features.search", "basis", "sha256:abc"),
    ("features.search", "review_modes", ["all"]),
    ("features.search", "adjustments", {"D-2": "queued"}),
    ("features.search", "evidence_requests", "src"),
    ("features.search", "unknown", True),
    ("integrated.pins", "directions", {"Q-1": BASE}),
    ("integrated.pins", "decisions", {"ADR-1": False}),
    ("integrated.pins", "outline_digest", None),
    ("integrated.pins", "unknown", True),
    ("adjustments_status.D-2", "status", "not_needed"),
    ("adjustments_status.D-2", "features", {"search": 1}),
    ("adjustments_status.D-2", "extra", "unexpected"),
])
def test_invalid_extended_cycle_records(path, key, value):
    record = extended_cycle_record()
    target = record
    for part in path.split("."):
        target = target[int(part)] if isinstance(target, list) else target[part]
    target[key] = value
    with pytest.raises(ValueError, match="cycle record:"):
        specs.render_cycle_record(record, date=STAMP)


def test_cycle_summary_is_korean():
    text = specs.render_cycle_record(cycle_record(1, decision="stop", stop_reason="no_progress"), date=STAMP)
    summary = text.split("## 요약\n", 1)[1]
    assert "| 결정 | 중단 (진전 없음) |" in summary
    assert "| `save-note` | 리뷰 횟수 소진 | 5 | 1건 | wt/demo/save-note-c1 |" in summary
    assert 'stop_reason: no_progress\ndigest: ""\n' in text


@pytest.mark.parametrize("damage", [
    lambda r: r.pop("summary"),
    lambda r: r.update(extra=1),
    lambda r: r.update(cycle=True),
    lambda r: r.update(base_commit="abc"),
    lambda r: r.update(final_commit="abc"),
    lambda r: r.update(outline_approval=""),
    lambda r: r.update(decision="done"),
    lambda r: r.update(decision="stop", stop_reason=""),
    lambda r: r.update(stop_reason="outline"),
    lambda r: r.update(merged=["Bad Id"]),
    lambda r: r.update(questions=["REQ-1"]),
    lambda r: r["inputs"].update(carried_from="1"),
    lambda r: r["inputs"].update(adjustments=["Q-1"]),
    lambda r: r["detail"].pop("commit"),
    lambda r: r["features"]["search"].update(result="ready"),
    lambda r: r["features"]["search"].update(reviews=-1),
    lambda r: r["features"]["search"].update(findings=[{"severity": "high"}]),
    lambda r: r["integrated"].update(verdict="ok"),
    lambda r: r["integrated"].update(digest="sha256:x"),
    lambda r: r["integrated"].update(findings=[{"severity": "high", "requirement": "", "text": "t",
                                                "level": "other", "feature": ""}]),
    lambda r: r["gate"].update(ready="no"),
])
def test_invalid_cycle_records(damage):
    record = cycle_record()
    damage(record)
    with pytest.raises(ValueError):
        specs.render_cycle_record(record, date=STAMP)


@pytest.mark.parametrize(("old", "new"), [
    ("cycle: 1\n", "cycle: 2\n"),
    ("decision: continue\n", "decision: converged\n"),
    ('stop_reason: ""\n', "stop_reason: outline\n"),
    (f"date: {STAMP}", "date: yesterday"),
    ("## 요약", "## 개요"),
    ("## 기록", "## 로그"),
    ('"merged": [', '"merged": '),
    ('"cycle": 1,', '"cycle": 1,\n  "cycle": 1,'),
    ("\n}\n```\n", "\n}\n```\n추가\n"),
])
def test_malformed_cycle_text(project, old, new):
    text = specs.render_cycle_record(cycle_record(), date=STAMP)
    assert old in text
    write(project, "cycles/C-1.md", text.replace(old, new, 1))
    with pytest.raises(ValueError, match="C-1.md"):
        specs.parse_cycles(project)


def test_parse_cycles_sorts_and_matches_filenames(project):
    write_cycle(project, 10)
    write_cycle(project, 2)
    assert [record["cycle"] for record in specs.parse_cycles(project)] == [2, 10]
    (project / "cycles/C-2.md").rename(project / "cycles/C-3.md")
    with pytest.raises(ValueError, match="filename"):
        specs.parse_cycles(project)


# --- CLI ------------------------------------------------------------------------


def test_cli_check_accepts_every_record_type(project, capsys):
    direction(project, 1, "outline_approve")
    question(project, 1)
    decision(project, 1)
    write_cycle(project, 1)
    write(project, "brief.md", "## 사용자 원문\n말\n## 합의된 요약\n## 범위 밖\n## 열린 질문\n## 대화 재개 지점\n")
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert specs.main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "OK\n"
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}


def test_cli_check_lists_every_error(project, capsys):
    direction(project, 1, "adjust", "confirmed")
    direction(project, 2, "adjust", "draft")
    question(project, 1, blocking="maybe")
    decision(project, 1, "../questions/Q-9.md")
    write(project, "cycles/C-1.md", "broken")
    write(project, "brief.md", "## 사용자 원문\n말\n")
    replace(project, "spec/features/search/requirements.md", "../save-note/index.md", "../save-note/gone.md")
    assert specs.main(["check", str(project)]) == 1
    errors = capsys.readouterr().err
    for fragment in ("D-1.md", "D-2.md", "Q-1.md", "ADR-1.md", "C-1.md", "brief.md", "gone.md"):
        assert fragment in errors


@pytest.mark.parametrize(("brief", "code"), [
    ("https://github.com/example/repo/issues/1\n\n이슈 본문\n", 0), ("메모만 있습니다.\n", 1),
])
def test_cli_check_brief_before_outline(tmp_path, brief, code):
    write(tmp_path / "demo", "brief.md", brief)
    assert specs.main(["check", str(tmp_path / "demo")]) == code


def test_cli_digest_prints_gate_digest(project, capsys):
    assert specs.main(["digest", str(project)]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"{spec_digest(project)}\n"
    assert captured.err == ""


def test_cli_digest_requires_spec_directory(tmp_path, capsys):
    assert specs.main(["digest", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "specs digest failed: spec/: missing directory" in captured.err


def test_cli_digest_rejects_symlink(project, capsys):
    (project / "spec" / "copy.md").symlink_to("index.md")
    assert specs.main(["digest", str(project)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "specs digest failed: spec/copy.md" in captured.err


def test_cli_next_and_errors(project, tmp_path, capsys):
    direction(project, 4, "park")
    assert specs.main(["next", str(project), "D"]) == 0
    assert capsys.readouterr().out == "5\n"
    assert specs.main(["next", str(tmp_path / "absent"), "Q"]) == 1
    assert specs.main(["check", str(tmp_path / "absent")]) == 1
    assert capsys.readouterr().err
