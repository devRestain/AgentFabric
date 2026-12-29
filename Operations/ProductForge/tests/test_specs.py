"""Four-level Specs document and record contract tests, with shared builders."""

import copy

import pytest

from productforge import records, spec_layout, specs
import record_tree as fixtures
from productforge.gate import spec_digest
from spec_tree import TERMS, feature_doc, owner_page, req_doc, rule_doc, write_spec


STAMP = "2026-12-04T01:02:03Z"
BASE = "a" * 40

INDEX = (
    "---\ntags: [층/개요]\n---\n"
    "# 검색 서비스\n\n"
    "저장한 글을 다시 찾는 서비스입니다.\n\n"
    "예를 들어 사용자가 제목을 적으면 맞는 글을 찾아 줍니다.\n\n"
    "## 한눈에 보기\n\n"
    "```mermaid\nflowchart LR\n  A[저장] --> B[검색]\n```\n\n"
    "## 기능\n\n"
    "| 기능 | 하는 일 | 위치 |\n"
    "| --- | --- | --- |\n"
    "| [1. 검색](기능/1-검색/1-검색.md) | 문서를 찾습니다. | 1장 |\n"
    "| [2. 메모 저장](기능/2-메모-저장/2-메모-저장.md) | 메모를 저장합니다. | 2장 |\n\n"
    "## 1. 검색\n\n"
    "기능 1이 저장된 글을 제목으로 찾습니다.\n\n"
    "## 2. 메모 저장\n\n"
    "기능 2가 새 메모를 보관합니다.\n\n"
    "## 이번 버전의 범위\n\n"
    "| 이번에 만듭니다 | 하지 않습니다 |\n"
    "| --- | --- |\n"
    "| 검색과 메모 저장 | 원격 동기화 |\n\n"
    "## 더 읽을거리\n\n"
    "- [용어](용어.md): 이 프로젝트에서 쓰는 말.\n"
)

ONTOLOGY = TERMS + "- 메모는 문서의 한 종류입니다. [개요](개요.md)\n"

SEARCH_DIR = "기능/1-검색"
SAVE_DIR = "기능/2-메모-저장"
SEARCH_DOC_PATH = f"{SEARCH_DIR}/1-검색.md"
SAVE_DOC_PATH = f"{SAVE_DIR}/2-메모-저장.md"
SEARCH_REQ_100_PATH = f"{SEARCH_DIR}/REQ-100-제목으로-찾기.md"
SEARCH_REQ_101_PATH = f"{SEARCH_DIR}/REQ-101-빈-결과.md"
SEARCH_RULE_1_PATH = f"{SEARCH_DIR}/기준/기준-1-01-한도.md"
SEARCH_RULE_2_PATH = f"{SEARCH_DIR}/기준/기준-1-02-순서.md"
SAVE_REQ_200_PATH = f"{SAVE_DIR}/REQ-200-저장.md"

SEARCH_REQ_100 = req_doc(
    "REQ-100",
    "제목으로 찾기",
    "[저장](../2-메모-저장/2-메모-저장.md)한 문서를 찾습니다.\n"
    "- AC-100-1: 제목이 같은 문서가 나옵니다.\n"
    "  - Verify: `search title` 결과에 문서가 있습니다.\n"
    "근거: 개요 1장\n",
)

SEARCH_REQ_101 = req_doc(
    "REQ-101",
    "빈 결과",
    "- AC-101-1: 없으면 빈 목록이 나옵니다.\n"
    "  - Verify: 목록 길이가 0입니다.\n\n"
    "[값](기준/기준-1-01-한도.md)\n"
    "근거: 개요 1장\n",
)

SAVE_REQ_200 = req_doc(
    "REQ-200",
    "저장",
    "- AC-200-1: 메모가 저장됩니다.\n"
    "  - Verify: `save` 명령이 0으로 끝납니다.\n"
    "근거: 개요 2장\n",
)

SEARCH_DOC = feature_doc(
    1,
    "검색",
    fid="search",
    band=(100, 199),
    summary="글을 찾습니다.",
    req_links=[
        ("REQ-100: 제목으로 찾기", "REQ-100-제목으로-찾기.md"),
        ("REQ-101: 빈 결과", "REQ-101-빈-결과.md"),
    ],
    rule_links=[("기준-1-01: 한도", "기준/기준-1-01-한도.md")],
)

SAVE_DOC = feature_doc(
    2,
    "메모 저장",
    fid="save-note",
    band=(200, 299),
    summary="메모를 남깁니다.",
    req_links=[("REQ-200: 저장", "REQ-200-저장.md")],
)

DOCUMENTS = {
    "개요.md": INDEX,
    "용어.md": ONTOLOGY,
    SEARCH_DOC_PATH: SEARCH_DOC,
    SEARCH_REQ_100_PATH: SEARCH_REQ_100,
    SEARCH_REQ_101_PATH: SEARCH_REQ_101,
    SEARCH_RULE_1_PATH: rule_doc("기준-1-01", "한도", "[순서](기준-1-02-순서.md)\n"),
    SEARCH_RULE_2_PATH: rule_doc("기준-1-02", "순서", "최신 글이 먼저입니다.\n"),
    SAVE_DOC_PATH: SAVE_DOC,
    SAVE_REQ_200_PATH: SAVE_REQ_200,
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
    if kind in {"outline_approve", "park", "resume"}:
        return fixtures.approval(project, n, {"outline_approve": "개요 전체", "park": "보류", "resume": "다시 시작"}[kind], date=date, words=words)
    tasks = [records.REOPEN] if kind == "outline_revise" else (directives if directives is not None else ["검색을 먼저 만든다."])
    result = fixtures.story(project, n, status="반영됨" if status == "applied" else "반영-기다림", words=[words], tasks=tasks)
    if replaces:
        records.annotate_replacement(project, replaces, fixtures.sid(n))
    return result


def question(project, n=1, *, blocking="true", status="open", answer="null"):
    result = fixtures.open_question(project, n, blocking=blocking in {True, "true"})
    if status == "answered":
        result = fixtures.answer_question(project, n, words=(answer.strip('"'),))
    return result


def decision(project, n=1, source=None):
    result = fixtures.story(project, n, status="유효", situation="저장 위치를 정합니다.\n여러 줄입니다.",
                            question="어디에 저장할까요?", words=["로컬에 저장합니다."],
                            decision="로컬에 저장합니다. 동기화는 없습니다.", features=[1])
    return result


def cycle_record(n=1, *, decision="continue", stop_reason="", digest="", approval="승인-1", results=None):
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


# --- layout and features --------------------------------------------------------


def test_valid_outline_passes_and_layout_is_typed(project):
    assert specs.outline_check(project) == []
    assert specs.check_project(project) == []
    layout = specs.parse_index(project)
    assert isinstance(layout, spec_layout.SpecLayout)
    assert layout.title == "검색 서비스"
    assert [(f.number, f.id, f.document, f.band, f.summary) for f in layout.features] == [
        (1, "search", SEARCH_DOC_PATH, (100, 199), "문서를 찾습니다."),
        (2, "save-note", SAVE_DOC_PATH, (200, 299), "메모를 저장합니다."),
    ]
    assert specs.feature_requirements(project, "search") == ["REQ-100", "REQ-101"]
    assert specs.feature_requirements(project, "save-note") == ["REQ-200"]


@pytest.mark.parametrize("band", ["REQ-100..REQ-199", "REQ-100–REQ-199", "REQ-100 — REQ-199",
                                  "REQ-100-REQ-199", "REQ-100 ~ REQ-199"])
def test_band_separators(project, band):
    replace(project, f"spec/{SEARCH_DOC_PATH}", "REQ-100..REQ-199", band)
    assert specs.parse_index(project).by_id["search"].band == (100, 199)


@pytest.mark.parametrize(("target", "old", "new", "fragment"), [
    ("개요.md", "# 검색 서비스\n", "검색 서비스\n", "missing '# <title>'"),
    ("개요.md", "\n## 기능\n", "\n## 기능 목록\n", "exactly one '## 기능'"),
    ("개요.md", "| 기능 | 하는 일 | 위치 |", "| 위치 | 기능 | 하는 일 |", "'## 기능' header"),
    ("개요.md", "| --- | --- | --- |", "| x | y | z |", "separator"),
    ("개요.md", "[1. 검색](기능/1-검색/1-검색.md)", "1. 검색", "feature cell"),
    ("개요.md", "[2. 메모 저장](기능/2-메모-저장/2-메모-저장.md)",
     "[1. 메모 저장](기능/1-검색/1-검색.md)", "duplicate feature number"),
    ("개요.md", "| 문서를 찾습니다. |", "| |", "하는 일"),
    ("개요.md", "| 1장 |", "| |", "위치"),
    ("개요.md", "| 1장 |", "| 1장 | 추가 |", "3 cells"),
    ("개요.md", "| 2장 |", "| 2장 |\n\n| 다른 | 표 | 위치 |\n| --- | --- | --- |\n| x | y | z |", "exactly one table"),
    (SAVE_DOC_PATH, "id: save-note", "id: search", "duplicate feature id"),
    (SEARCH_DOC_PATH, "id: search", "id: Search", "lowercase"),
    (SEARCH_DOC_PATH, "REQ-100..REQ-199", "REQ-199..REQ-100", "reqs must be"),
    (SEARCH_DOC_PATH, "REQ-100..REQ-199", "REQ-0..REQ-199", "reqs must be"),
    (SEARCH_DOC_PATH, "REQ-100..REQ-199", "100..199", "reqs must be"),
    (SAVE_DOC_PATH, "REQ-200..REQ-299", "REQ-199..REQ-299", "overlaps"),
])
def test_malformed_outline_or_feature_front_matter(project, target, old, new, fragment):
    replace(project, f"spec/{target}", old, new)
    with pytest.raises(ValueError, match=fragment):
        specs.parse_index(project)
    assert_outline_failure(project, fragment)


def test_empty_feature_table_and_fenced_table(project):
    text = (project / "spec/개요.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| [")]
    write(project, "spec/개요.md", "\n".join(line for line in text.splitlines() if line not in rows))
    with pytest.raises(ValueError, match="at least one feature"):
        specs.parse_index(project)
    write(project, "spec/개요.md", text + "\n```\n| 예시 | 설명 | 위치 |\n```\n")
    assert len(specs.parse_index(project).features) == 2


@pytest.mark.parametrize(("name", "old", "new", "fragment"), [
    ("용어.md", "| 기능 | 한 가지 일 |", "| 기능 | |", "비울 수 없습니다"),
    ("용어.md", "## 헷갈리기", "## 자주 헷갈리기", "'## 헷갈리기 쉬운 말'"),
    (SEARCH_REQ_100_PATH, "# REQ-100: 제목으로 찾기", "제목으로 찾기", "first heading after front matter"),
    (SEARCH_REQ_100_PATH, "# REQ-100: 제목으로 찾기", "# REQ-101: 제목으로 찾기", "H1 must be '# REQ-100"),
    (SEARCH_REQ_100_PATH, "# REQ-100: 제목으로 찾기", "# REQ-100: 제목으로 찾기\n```", "unclosed code fence"),
    (SEARCH_REQ_100_PATH, "../2-메모-저장/2-메모-저장.md", "../2-메모-저장/missing.md", "broken link"),
    (SEARCH_REQ_100_PATH, "../2-메모-저장/2-메모-저장.md", "../../../brief.md", "existing file or heading"),
    (SEARCH_REQ_100_PATH, "../2-메모-저장/2-메모-저장.md", "/etc/hosts", "stay inside spec/"),
    (SEARCH_REQ_100_PATH, "../2-메모-저장/2-메모-저장.md", "file:///etc/hosts", "stay inside spec/"),
    (SEARCH_REQ_100_PATH, "# REQ-100: 제목으로 찾기", "# REQ-100: 제목으로 찾기\n[ref]: nowhere.md", "broken link"),
    (SEARCH_REQ_100_PATH, "# REQ-100: 제목으로 찾기", "# REQ-100: 제목으로 찾기\n## REQ-100: 중복", "malformed REQ heading"),
    (SEARCH_RULE_1_PATH, "# 기준-1-01: 한도", "한도", "first heading after front matter"),
    (SEARCH_RULE_1_PATH, "(기준-1-02-순서.md)", "(gone.md)", "broken link"),
    (SEARCH_RULE_1_PATH, "[순서](기준-1-02-순서.md)", "", "기준-1-02-순서.md: not reachable"),
    (SEARCH_DOC_PATH, "tags: [층/기능]", "tags: [층/요구사항]", "tags must be"),
    (SEARCH_DOC_PATH, "# 1. 검색", "# 1. 다른 이름", "H1 must be '# 1. 검색'"),
    (SAVE_DOC_PATH, "- [REQ-200: 저장](REQ-200-저장.md)", "", "must link to REQ-200-저장.md"),
])
def test_outline_failures(project, name, old, new, fragment):
    write(project, "brief.md", "https://example.invalid/issue/1\n")
    replace(project, f"spec/{name}", old, new)
    assert_outline_failure(project, fragment)


def test_ignored_links_and_resolvable_forms(project):
    write(project, f"spec/{SEARCH_REQ_100_PATH}", SEARCH_REQ_100 + """
[외부](https://example.invalid/a) [메일](mailto:a@example.invalid) [절](#req-100-제목으로-찾기)
`[예시](missing.md)` 그리고 [`save-note`](../2-메모-저장/REQ-200-저장.md "저장")
[상위](../../개요.md)
```
[코드](missing.md)
# REQ-100: 코드 안의 예시
```
""")
    assert specs.outline_check(project) == []


def test_listing_reachability_and_extra_files(project):
    write(project, "spec/기능/3-기타/3-기타.md",
          feature_doc(3, "기타", fid="extra", band=(300, 399), summary="기타."))
    assert_outline_failure(project, "spec/기능/3-기타/: not listed in 개요.md")
    assert_outline_failure(project, "spec/기능/3-기타/3-기타.md: not reachable")
    (project / "spec/기능/3-기타/3-기타.md").unlink()
    (project / "spec/기능/3-기타").rmdir()

    # REQ outside its feature's band fails outline_check.
    write(project, f"spec/{SEARCH_DIR}/REQ-300-범위-밖.md",
          req_doc("REQ-300", "범위 밖", "근거: 개요 1장\n"))
    replace(project, f"spec/{SEARCH_DOC_PATH}", "REQ-101-빈-결과.md)", "REQ-101-빈-결과.md)\n- [REQ-300](REQ-300-범위-밖.md)")
    assert_outline_failure(project, "outside search's band REQ-100..REQ-199")
    (project / f"spec/{SEARCH_DIR}/REQ-300-범위-밖.md").unlink()
    replace(project, f"spec/{SEARCH_DOC_PATH}", "\n- [REQ-300](REQ-300-범위-밖.md)", "")

    # Missing feature document listed in Outline fails.
    (project / f"spec/{SAVE_DOC_PATH}").unlink()
    assert_outline_failure(project, f"spec/{SAVE_DOC_PATH}: ")


@pytest.mark.parametrize("path", [
    "notes.md",
    "기능/1-검색.md",
    "기능/1-검색/other.md",
    "기능/1-검색/REQ-0-영번.md",
    "기능/1-검색/기준/other.md",
    "기능/1-검색/기준/기준-2-01-다른-기능.md",
    "기능/1-검색/deep/a.md",
    "기능/0-영/0-영.md",
    "기능/1-검색/a.txt",
])
def test_only_four_level_paths_are_allowed(project, path):
    write(project, f"spec/{path}", "# 참고\n")
    assert_outline_failure(project, f"spec/{path}: not an allowed path")


def test_disallowed_characters_in_path_are_rejected(project):
    write(project, "spec/기능/1-검색_밑줄/1-검색_밑줄.md", "# 참고\n")
    assert_outline_failure(project, "may only use Hangul, ASCII letters, digits and hyphens")


@pytest.mark.parametrize("path", ["개요.md", "용어.md", SEARCH_DOC_PATH])
def test_required_documents(project, path):
    (project / "spec" / path).unlink()
    assert_outline_failure(project, f"spec/{path}: ")
    assert any("missing" in failure for failure in specs.outline_check(project))


def test_outline_must_link_terms_even_when_reachable(project):
    replace(project, "spec/개요.md", "- [용어](용어.md): 이 프로젝트에서 쓰는 말.\n", "")
    replace(project, f"spec/{SEARCH_REQ_100_PATH}", "근거: 개요 1장", "[용어](../../용어.md)\n근거: 개요 1장")
    assert specs.outline_check(project) == ["spec/개요.md: must link to 용어.md"]


def test_missing_documents_and_links_out_of_spec(project, tmp_path):
    (project / "spec/용어.md").unlink()
    assert_outline_failure(project, "spec/용어.md: missing")
    (project / "spec/개요.md").unlink()
    assert_outline_failure(project, "spec/개요.md: missing")
    outside = write(tmp_path, "outside.md", ONTOLOGY)
    (project / "spec/용어.md").symlink_to(outside)
    assert_outline_failure(project, "found link or special file")
    assert specs.outline_check(tmp_path / "absent")
    (tmp_path / "linked").symlink_to(project)
    assert_outline_failure(tmp_path / "linked", "symbolic link")


def test_day1_skeleton_feature_without_reqs_passes_outline_check(project):
    (project / f"spec/{SAVE_REQ_200_PATH}").unlink()
    write(project, f"spec/{SAVE_DOC_PATH}",
          feature_doc(2, "메모 저장", fid="save-note", band=(200, 299), summary="메모를 남깁니다."))
    assert specs.outline_check(project) == []


@pytest.mark.parametrize("damage", ["## REQ-100 제목", "# REQ-101: 중복", "```"])
def test_feature_requirements_fail_closed(project, damage):
    write(project, f"spec/{SEARCH_REQ_100_PATH}", SEARCH_REQ_100 + damage + "\n")
    with pytest.raises(ValueError):
        specs.feature_requirements(project, "search")


@pytest.mark.parametrize(("text", "gap"), [
    (SEARCH_REQ_101, False),
    (SEARCH_REQ_101.replace("- AC-101-1: 없으면 빈 목록이 나옵니다.\n  - Verify: 목록 길이가 0입니다.\n", ""), True),
    (SEARCH_REQ_101.replace("Verify: 목록 길이가 0입니다.", "Verify: ` `"), True),
    (SEARCH_REQ_101.replace("  - Verify: 목록 길이가 0입니다.", "```\n  - Verify: 예시\n```"), True),
    (SEARCH_REQ_101.replace("AC-101-1", "AC-100-2"), True),
    (SEARCH_REQ_101 + "\n```\n# REQ-900: 예시\n```\n", False),
])
def test_feature_text_has_ac_gap(text, gap):
    assert specs.feature_text_has_ac_gap(text) is gap


def test_feature_ac_gaps_in_outline_order(project):
    assert specs.feature_ac_gaps(project) == []
    write(project, f"spec/{SAVE_REQ_200_PATH}", SAVE_REQ_200.split("- AC-")[0])
    assert specs.feature_ac_gaps(project) == ["save-note"]
    write(project, f"spec/{SEARCH_REQ_101_PATH}", SEARCH_REQ_101.replace("Verify: 목록 길이가 0입니다.", "Verify: "))
    assert specs.feature_ac_gaps(project) == ["search", "save-note"]


def test_feature_files(project):
    files = specs.feature_files(project, "search")
    assert [name for name, _ in files] == sorted([
        SEARCH_DOC_PATH, SEARCH_REQ_100_PATH, SEARCH_REQ_101_PATH, SEARCH_RULE_1_PATH, SEARCH_RULE_2_PATH,
    ])
    assert dict(files)[SEARCH_REQ_100_PATH] == SEARCH_REQ_100.encode("utf-8")
    for fid in ("missing", "../search", "Search"):
        with pytest.raises(ValueError):
            specs.feature_files(project, fid)


def test_reads_reject_symlinked_directories(project, tmp_path):
    outside = tmp_path / "outside"
    (project / f"spec/{SEARCH_DIR}").rename(outside)
    (project / f"spec/{SEARCH_DIR}").symlink_to(outside)
    with pytest.raises(ValueError, match="link or special file"):
        specs.feature_requirements(project, "search")
    with pytest.raises(ValueError):
        specs.feature_files(project, "search")
    assert_outline_failure(project, "found link or special file")


def test_feature_requirements_rejects_unknown_ids(project):
    for fid in ("../Outline", "missing", "Search"):
        with pytest.raises(ValueError):
            specs.feature_requirements(project, fid)


# --- Owner records --------------------------------------------------------------


def test_stories_sort_and_keep_owner_words(project):
    words = "첫 줄\n\n## Directives\n사용자가 쓴 제목\n  들여쓰기"
    fixtures.story(project, 10, status="반영-기다림", words=[words], tasks=["정렬한다.", "찾기를 고친다."])
    fixtures.story(project, 2, decision="로컬에 저장한다.")
    data = records.Records.from_dir(project)
    assert [item["n"] for item in data.work_items()] == [10]
    assert list(data.stories) == ["결정-002", "결정-010"]
    story = data.stories["결정-010"]
    assert story.words == (words,) and story.tasks == {1: "정렬한다.", 2: "찾기를 고친다."}


@pytest.mark.parametrize(("old", "new"), [
    ("status: 반영-기다림", "status: other"), ("features: []", "features: [0]"),
    ("---\nstatus", "status"), ("status: 반영-기다림\n", ""),
    ("features: []", "features: []\nextra: 1"), ("## 상황", "## 다른 제목"),
    ("## 소유자의 말", "## 사용자 말"), ("> 사용자가 한 말", "사용자가 한 말"),
    ("- 1: 검색을 먼저 만든다.\n", ""), ("- 1:", "- 0:"),
    ("- 1: 검색을 먼저 만든다.", "검색을 먼저 만든다."),
    ("- 1: 검색을 먼저 만든다.", "- 1: 하나\n- 1: 둘"),
])
def test_malformed_story(project, old, new):
    path = direction(project, 1, "adjust")
    replace(project, path.relative_to(project).as_posix(), old, new)
    with pytest.raises(ValueError, match="결정-001"):
        records.Records.from_dir(project)
    with pytest.raises(ValueError):
        records.apply_work_items(project, ["결정-001"])


def test_unexpected_record_names_and_links(project, tmp_path):
    valid = fixtures.story(project, 1, decision="기준.")
    other = write(project, "결정/note.md", "x")
    with pytest.raises(ValueError, match="파일 이름"):
        records.Records.from_dir(project)
    other.unlink()
    (project / "결정/결정-002-링크.md").symlink_to(valid)
    with pytest.raises(ValueError):
        records.Records.from_dir(project)
    assert not records.Records.from_dir(tmp_path / "absent").stories


def test_apply_reopening_status_does_not_rewrite_authored_words(project):
    path = fixtures.story(project, 3, status="반영-기다림", words=["status: 반영-기다림"], tasks=[records.REOPEN])
    before = path.read_bytes()
    assert records.apply_work_items(project, ["결정-003"]) == ["결정-003"]
    assert path.read_bytes() == before.replace("status: 반영-기다림".encode(), "status: 반영됨".encode(), 1)
    assert records.apply_work_items(project, ["결정-003"]) == ["결정-003"]
    assert list(path.parent.iterdir()) == [path]


def test_write_question_round_trip_and_retry(project):
    text = "어디에 저장할까요?\n\n선택지: 로컬, 원격"
    sid = records.record_question(project, text, "REQ-100", "spec_issue_finder", blocking=True)
    story = fixtures.read_story(project, sid)
    assert sid == "결정-001" and story.features == (1,) and story.blocking
    assert story.sections["질문"].strip() == text
    assert records.record_question(project, text, "REQ-100", "spec_issue_finder", blocking=True) == sid
    assert records.record_question(project, "다른 질문", "REQ-100", "spec_issue_finder", blocking=True) == "결정-002"


@pytest.mark.parametrize("raised_by", ["role: with colon", "true", '"quoted"', "line\u2028break"])
def test_write_question_keeps_origin_text(project, raised_by):
    sid = records.record_question(project, "질문", "REQ-1", raised_by, blocking=False)
    assert raised_by in fixtures.read_story(project, sid).sections["상황"]


def test_question_without_a_requirement(project):
    sid = records.record_question(project, "대상 사용자는 누구인가요?", "none", "spec_draft_full", blocking=True)
    assert fixtures.read_story(project, sid).features == ()
    assert specs.check_project(project) == []


@pytest.mark.parametrize("change", [
    {"requirement": "None"}, {"requirement": "REQ-0"}, {"requirement": "steering"},
    {"requirement": ""}, {"text": "  "}, {"role": None}, {"blocking": "true"},
])
def test_write_question_rejects_invalid_input(project, change):
    item = {"requirement": "REQ-1", "text": "질문", "blocking": True, "role": "writer", **change}
    with pytest.raises(ValueError):
        records.record_question(project, **item)
    assert not (project / records.DIRECTORY).exists()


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
         "text": "```\n## 기록\n```json\n줄\u2028바꿈 | 표"}]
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
    path = f"spec/{SEARCH_REQ_100_PATH}"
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
    assert "| `save-note` | Outline 변경 제안 |" in text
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
    fixtures.story(project, 0, words=["말"])
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    assert specs.main(["check", str(project)]) == 0
    assert capsys.readouterr().out == "OK\n"
    assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}


def test_cli_check_lists_every_error(project, capsys):
    write(project, "결정/결정-001-시험-이야기-1.md", "broken")
    write(project, "cycles/C-1.md", "broken")
    replace(project, f"spec/{SEARCH_REQ_100_PATH}", "../2-메모-저장/2-메모-저장.md", "../2-메모-저장/gone.md")
    assert specs.main(["check", str(project)]) == 1
    errors = capsys.readouterr().err
    for fragment in ("결정-001", "C-1.md", "gone.md"):
        assert fragment in errors


def test_cli_check_intake_before_outline(tmp_path):
    fixtures.story(tmp_path / "demo", 0, situation="첫 요청", words=["이슈 본문"])
    assert specs.main(["check", str(tmp_path / "demo")]) == 0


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
    (project / "spec" / "copy.md").symlink_to("개요.md")
    assert specs.main(["digest", str(project)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "specs digest failed: spec/copy.md" in captured.err


def test_cli_next_uses_separate_sequences(project, capsys):
    fixtures.approval(project, 4, "보류")
    fixtures.story(project, 11, decision="기준.")
    assert records.main([str(project), "next"]) == 0
    assert capsys.readouterr().out == "결정-012 승인-5\n"
