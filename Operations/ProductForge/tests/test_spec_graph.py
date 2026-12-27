"""The graph checks structure and prepares selective review without a checkout."""
from dataclasses import replace
from textwrap import dedent

import pytest

from productforge.spec_graph import (Node, build, bundle, changed, check, feature_basis,
                                     neighbours, node_document, outline, page_items, page_unchanged)


def test_page_neutral_only_wraps_the_confirmed_feature_names():
    base = "# 제품\n\n## 1. 글을 씁니다\n\n찾고 저장합니다.\n\n자세한 내용: 검색, [저장](features/save/index.md), 공유, 알림\\, 기록\n"
    linked = base.replace(": 검색", ": [검색](features/search/index.md)")
    both = linked.replace(", 공유", ", [공유](features/share/index.md)")
    planned = {"search": "검색"}
    assert page_unchanged(base, linked, planned) and page_unchanged(base, base, {})
    assert page_unchanged(base, both, {**planned, "share": "공유"}) and page_unchanged(base, linked, {**planned, "share": "공유"})
    assert page_unchanged(base, base.replace("알림\\, 기록", "[알림\\, 기록](features/log/index.md)"), {"log": "알림, 기록"})
    for before, after, rows in [
        ("", linked, planned), (base, linked, {}), (base, linked, {"search": "저장"}), (base, both, planned),
        (base, linked.replace("features/search/", "features/save/"), planned),
        (base, linked.replace("features/save/", "features/archive/"), planned),
        (base, linked.replace("찾고", "골라"), planned),
        (base, linked.replace("[검색]", "[찾기]"), planned), (base, linked.rstrip(), planned),
    ]:
        assert not page_unchanged(before, after, rows)


def test_chapters_own_features_decisions_and_situations():
    page = ("# 제품\n\n## 1. 글을 씁니다\n\n저장합니다.\n\n자세한 내용: [저장](features/save/index.md), 검색\n\n"
            "### 소유자가 정하는 것: 지울지\n\n고릅니다.\n\n#### 예외\n\n쉬는 날은 묻지 않습니다.\n\n"
            "### 문제가 생기면\n\n- **늦었다면,** 알립니다.\n  다시 묻지 않습니다.\n  - **하위** 목록\n\n  #### 다음 날\n\n  또 알립니다.\n\n"
            "### 참고\n\n자세한 내용: 항목이 아님\n\n"
            "## 더 읽을거리\n\n### 문제가 생기면\n\n- **항목이 아님** [지울지](#소유자가-정하는-것-지울지) [예외](#예외) [다음](#다음-날)\n")
    files = {"index.md": page.encode(), "features/save/index.md": "# 저장\n".encode(),
             "features/save/requirements.md": "# 요구\n\n## REQ-1: 저장\n\n근거: 저장\n근거: 지울지\n근거: 늦었다면\n".encode()}
    assert [(i.key, i.table, i.name) for i in page_items(files)] == [
        ("save", "기능", "저장"), ("검색", "기능", "검색"), ("지울지", "소유자가 정하는 것", "지울지"),
        ("늦었다면", "문제가 생기면", "늦었다면")]
    problems, _ = check(files)
    assert not [p for p in problems if p.rule == "b"], problems
    graph = build(files)
    assert {"page:save", "page:지울지", "page:늦었다면"} <= graph.nodes["REQ-1"].links
    assert "쉬는 날" in graph.nodes["page:지울지"].text and "다시 묻지" in graph.nodes["page:늦었다면"].text
    assert "항목이 아님" in graph.nodes["index.md#글을-씁니다"].text
    assert graph.nodes["index.md#더-읽을거리"].links == {"page:지울지", "page:늦었다면"}

    def revised(old, new):
        return build({**files, "index.md": page.replace(old, new).encode()})

    assert changed(graph, revised("## 1. 글을", "## 2. 글을")) == {}
    assert changed(graph, revised("쉬는 날은", "주말에는")) == {"page:지울지": "changed"}
    assert changed(graph, revised("다시 묻지", "더 묻지")) == {"page:늦었다면": "changed"}
    # The chapter explains its features, so its text reopens them.
    assert changed(graph, revised("저장합니다.", "보관합니다.")) == {"index.md#글을-씁니다": "changed"}
    assert neighbours(graph, graph, ["index.md#글을-씁니다"]) == ["page:save", "page:검색"]
    assert changed(graph, revised("또 알립니다", "그만둡니다")) == {"page:늦었다면": "changed"}
    # Moving a feature to another chapter changes who explains it.
    moved = page.replace(", 검색\n", "\n").replace("## 더 읽을거리", "## 2. 찾습니다\n\n자세한 내용: 검색\n\n## 더 읽을거리")
    assert changed(graph, build({**files, "index.md": moved.encode()})) == {
        "page:검색": "changed", "index.md#찾습니다": "added"}
    renamed = build({path: text.decode().replace("늦었다면", "지났다면").encode() for path, text in files.items()})
    assert changed(graph, renamed, renamed={"늦었다면": "지났다면"}) == {}


def md(text):
    return dedent(text).lstrip("\n").encode()


LOAN = "features/loan/requirements.md"
NOTICE = "features/notice/requirements.md"
FACTS = "features/loan/facts.md"
PIN = "gateway/retry"
ADR = {"decisions/ADR-2.md": md('''
    ---
    status: accepted
    decision: 전송은 아침까지 미룬다.
    ---
    # ADR-2: 발송 시점
    ''')}


@pytest.fixture
def spec():
    return {
        "index.md": md('''
            # 도서 대여 알림
            책을 빌리면 돌아올 날을 알려 준다.

            ## 한눈에 보기

            먼저 책을 빌리고 그 뒤에 알림을 받는다.

            ## 1. 책을 빌려준다

            돌아올 날을 알린다.

            자세한 내용: [**대여**](features/loan/index.md), [알림](features/notice/index.md), **운영**

            ### 소유자가 정하는 것: 대여 기간

            [14일](features/loan/facts.md#f-1)로 한다.

            ### 문제가 생기면

            - **늦으면, 밤에는,** 아침에 알린다.

            ## 이번 버전의 범위

            | 이번에 만듭니다 | 하지 않습니다 |
            | --- | --- |
            | **밤\\|낮** | 결제 |
            '''),
        "map.md": md('''
            # 도서 대여 기능 지도
            ## 기능 지도
            | 기능 | 파일 | REQ 대역 | 설명 |
            | --- | --- | --- | --- |
            | `loan` | [대여](features/loan/index.md) | REQ-1..REQ-10 | 책을 빌린다. |
            | `notice` | [알림](features/notice/index.md) | REQ-11..REQ-20 | 돌아올 날을 알린다. |
            '''),
        "features/loan/index.md": md('''
            # 대여
            ## 개요
            책을 빌린다.
            '''),
        "features/notice/index.md": md('''
            # 알림
            ## 개요
            돌아올 날을 알린다.
            '''),
        LOAN: md('''
            # 대여 요구사항
            ## REQ-1: 대여 접수
            책을 빌리면 반납 예정일을 정한다.
            근거: 대여
            근거: 대여 기간

            - AC-1-1: [대여 기간](facts.md#f-1)에 따라 `due_at`을 정한다.
              - Verify: 대여 한 건을 접수해 달력을 확인한다.
            '''),
        NOTICE: md('''
            # 알림 요구사항
            ## REQ-11: 반납 알림
            반납하기 전에 연락한다.
            근거: 알림
            근거: 늦으면, 밤에는

            - AC-11-1: [대여 기간](../loan/facts.md#f-1)을 기준으로 연락한다.
              - Verify: 첫 발송 날짜를 확인한다.
            '''),
        FACTS: md('''
            # 대여 사실
            ### F-1
            **반납 예정일.** 대여일로부터 14일 뒤에 반납한다.
            별명: `due_at`, 반납일
            '''),
    }


def append(files, path, text):
    return {**files, path: files.get(path, b"") + md(text)}


def test_korean_spec_and_owner_keys(spec):
    problems, notes = check(spec)
    assert problems == []
    assert {note.node for note in notes} == {"page:운영", "page:밤|낮", "page:결제"}
    items = page_items(spec)
    assert [(i.key, i.name, i.feature) for i in items[:3]] == [
        ("loan", "대여", "loan"), ("notice", "알림", "notice"), ("운영", "운영", ""),
    ]
    assert items[4].name == "늦으면, 밤에는"
    assert items[5].name == "밤|낮"
    graph = build(spec)
    assert graph.users("loan/F-1") == ["REQ-1", "REQ-11", "page:대여 기간"]
    assert graph.nodes["REQ-1"].links == {"loan/F-1", "page:loan", "page:대여 기간"}
    assert "AC-1-1" not in graph.nodes
    summary = outline(graph)
    assert spec["index.md"].decode().strip() in summary
    assert "REQ-1: 대여 접수 — 책을 빌리면 반납 예정일을 정한다." in summary
    assert "loan/F-1: 반납 예정일 — 대여일로부터 14일 뒤에 반납한다." in summary
    assert "Verify:" not in summary


@pytest.mark.parametrize("mutation, expected", [
    (lambda s: append(s, LOAN, "\n[잘못된 파일](nowhere.md)"), "existing file or heading"),
    (lambda s: {**s, LOAN: s[LOAN].replace(b"#f-1", b"#f-9")}, "existing file or heading"),
    (lambda s: {**s, LOAN: s[LOAN].replace(b"REQ-1:", b"REQ-30:")}, "inside the REQ band"),
    (lambda s: append(s, LOAN, "## REQ-1: 중복"), "unique ID"),
    (lambda s: append(s, FACTS, "### F-1\n**다른 값.** 선반에 둔다."), "unique ID"),
    (lambda s: append(s, "index.md", "## 한눈에 보기\n두 번째 흐름"), "unique ID"),
    (lambda s: append(s, "choices.md", "[범위 밖](../../outside.md)"), "existing file or heading"),
    (lambda s: append(s, "choices.md", "ADR-9에 따릅니다."), "Unknown ADR: ADR-9"),
])
def test_rule_a_links_bands_and_duplicate_ids(spec, mutation, expected):
    assert any(p.rule == "a" and expected in p.message for p in check(mutation(spec))[0])
    assert check(spec)[0] == []


def test_rule_a_fragment_and_markdown_boundaries(spec):
    spec["background/window(old(new)).md"] = md('''
        # 달력 안내
        ## 반납 시각 (예정)
        반납하는 날을 표시한다.
        ### 도움말
        설명
        ### 도움말
        두 번째 설명
        ''')
    spec = append(spec, LOAN, '''
        [안내 (예정)](../..//background/window(old(new)).md#반납-시각-예정 "내용")
        [둘째 도움말](<../../background/window(old(new)).md#도움말-1>)
        [요구사항](#req-1)
        ``[예시](bad.md)``와 \\[화면](missing.md)은 링크가 아니다.
        ~~~~md
        ## REQ-1: 예시
        [예시](bad.md#missing)
        ```
        ~~~
        ~~~~ trailing text is not a closer
        [예시](bad.md)
        ~~~~

        - 목록에 있는 예시:
            ```json
            [예시](bad.md)
            ```

        > ```markdown
        > [예시](bad.md)
        > ```
        ''')
    graph = build(spec)
    assert graph.nodes["REQ-1"].links >= {"background/window(old(new)).md#반납-시각-예정", "REQ-1"}
    assert check(spec)[0] == []
    crlf = {name: data.replace(b"\n", b"\r\n") for name, data in spec.items()}
    assert check(crlf) == check(spec)
    assert build(crlf).nodes == graph.nodes
    assert page_items(crlf) == page_items(spec)
    bad = append(spec, "choices.md", "```md\n## 가짜 제목\n")
    assert [p.rule for p in check(bad)[0]] == ["a"]


def test_rule_a_bad_utf8_is_located_and_build_still_works(spec):
    spec["choices.md"] = b"# Title\n\xff"
    problems, _ = check(spec, adrs={"ADR-3.md": b"\xff"})
    assert [(p.rule, p.path, p.line) for p in problems] == [("a", "choices.md", 2)]
    assert "REQ-1" in build(spec).nodes
    assert page_items({"index.md": b"\xff"}) == []


def test_rule_b_owner_grounding_and_slice_relaxation(spec):
    spec[LOAN] = spec[LOAN].replace(md("근거: 대여\n근거: 대여 기간\n"), md("근거: 대여, 대여 기간\n"))
    spec[NOTICE] = spec[NOTICE].replace(md("근거: 늦으면, 밤에는\n"), b"")
    assert {p.node for p in check(spec)[0] if p.rule == "b"} == {
        "REQ-1", "page:loan", "page:대여 기간", "page:늦으면, 밤에는",
    }
    problems, notes = check(spec, sliced=True)
    assert {p.node for p in problems} == {"REQ-1", "page:loan"}
    assert {n.node for n in notes} >= {"page:대여 기간", "page:늦으면, 밤에는"}
    spec[LOAN] = spec[LOAN].replace(md("근거: 대여, 대여 기간"), md("근거: 대여\n근거: 대여 기간"))
    assert check(spec, sliced=True)[0] == []


def test_rule_b_names_the_plain_grounding_line(spec):
    spec[LOAN] = spec[LOAN].replace(md("근거: 대여\n근거: 대여 기간\n"), md("- 근거: 대여\n"))
    assert [p.message for p in check(spec)[0] if p.node == "REQ-1"] == [
        "Write `근거: <이름>` on its own plain line.",
    ]


def test_rule_c_names_and_aliases_share_one_namespace(spec):
    bad = append(spec, "contracts/index.md", '''
        # 공유 규칙
        ### F-1
        **반납 예정일.** 관리자가 날짜를 바꾼다.
        별명: `due_at`
        ''')
    problems, _ = check(bad)
    assert [p.rule for p in problems] == ["c", "c"]
    assert all("loan/F-1" in p.message and "shared/F-1" in p.message for p in problems)
    good = {**bad, "contracts/index.md": md('''
        # 공유 규칙
        ### F-1
        **예약 만료일.** 관리자가 날짜를 바꾼다.
        별명: `expiry_at`
        ''')}
    problems, notes = check(good)
    assert problems == []
    assert any(note.node == "shared/F-1" for note in notes)


@pytest.mark.parametrize("bad, good", [
    ("- `due_at`을 받는다.\n- [기간](../loan/facts.md#f-1)을 표시한다.",
     "- `due_at`을 받는다.\n  [기간](../loan/facts.md#f-1)을 표시한다."),
    ("| `due_at` | 저장 |\n| [기간](../loan/facts.md#f-1) | 표시 |",
     "| `due_at` | [기간](../loan/facts.md#f-1) |"),
    ("`due_at`을 받는다.\n\n[기간](../loan/facts.md#f-1)을 표시한다.",
     "`due_at`을 받는다.\n[기간](../loan/facts.md#f-1)을 표시한다."),
    ("[`due_at`](#req-11)을 받는다.", "[`due_at`](../loan/facts.md#f-1)을 받는다."),
    ("필드 | 값\n--- | ---\n`due_at` | 표시\n[기간](../loan/facts.md#f-1) | 예",
     "필드 | 값\n--- | ---\n`due_at` | [기간](../loan/facts.md#f-1)"),
])
def test_rule_d_same_block_link(spec, bad, good):
    for content, rules in [(bad, ["d"]), (good, [])]:
        assert [p.rule for p in check(append(spec, NOTICE, "\n" + content))[0]] == rules


def test_rule_e_uses_in_two_features_and_exemptions(spec):
    text = "`receipt_status`, `true`, `false`, `null`, `[]`, `25`, `loan`, `allowed_name`\n"
    files = append(spec, LOAN, "\n" + text)
    files = append(files, "features/notice/details/fields.md", "## 결과\n" + text)
    problems, _ = check(files, contract_names=iter(["allowed_name"]))
    assert len(problems) == 2
    assert all(p.rule == "e" and "receipt_status" in p.message and "or drop the backticks" in p.message
               for p in problems)
    files["features/notice/details/fields.md"] = files["features/notice/details/fields.md"].replace(b"`receipt_status`", b"receipt_status")
    assert check(files, contract_names=["allowed_name"])[0] == []


def external(spec):
    return {**spec, "external.md": md('''
        # 외부 계약
        위임: gateway의 나머지 규칙은 계약을 따른다.

        | ID | 계약 위치 | 규칙 | 처리 |
        | --- | --- | --- | --- |
        | X-1 | `gateway/retry` | 다시 보낸다. | [발송](features/notice/requirements.md#req-11) |
        ''')}


def test_rule_f_pointer_and_graph_target(spec):
    files = external(spec)
    assert [(p.rule, p.node) for p in check(files)[0]] == [("f", "X-1")]
    pin = {PIN: b"3"}
    assert check(files, contracts=pin)[0] == []
    wrong = {**files, "external.md": files["external.md"].replace(b"#req-11", b"#typo")}
    assert {p.rule for p in check(wrong, contracts=pin)[0]} == {"a", "f"}
    assert check(files, contracts={PIN: b"\xff"})[0][0].rule == "a"


def test_h4_other_sections_and_adrs_are_visible(spec):
    spec["ontology.md"] = md('''
        # 말 뜻
        ## 반납
        책을 돌려준다.
        ''')
    spec["features/loan/details/window.md"] = md("# 달력\n## 날짜\n오늘을 기준으로 한다.\n")
    spec["choices.md"] = md("# 설계\n## 시작\n신청 순서대로 한다.\n")
    spec["background/library.md"] = md("# 배경\n## 지원\n도서관 한 곳.\n")
    spec = append(spec, NOTICE, "\nADR-2에 따라 발송한다.")
    before = build(spec, adrs=ADR)
    modified = {**spec}
    for path, before_text, after_text in [
        ("index.md", "먼저 책을", "우선 책을"), ("ontology.md", "돌려준다", "반납한다"),
        ("features/loan/index.md", "빌린다", "빌려준다"),
        ("features/loan/details/window.md", "오늘", "내일"),
        ("choices.md", "신청", "도착"), ("background/library.md", "한 곳", "두 곳"),
        ("map.md", "책을 빌린다", "책을 빌려준다"),
    ]:
        modified[path] = spec[path].replace(before_text.encode(), after_text.encode())
    head = build(modified, adrs={key: data.replace("아침".encode(), "점심".encode()) for key, data in ADR.items()})
    assert changed(before, head) == dict.fromkeys([
        "ADR-2", "index.md#한눈에-보기", "ontology.md#반납", "features/loan/index.md#개요",
        "features/loan/details/window.md#날짜", "choices.md#시작", "background/library.md#지원", "map.md#기능-지도",
    ], "changed")
    assert neighbours(before, head, ["ADR-2"]) == ["REQ-11"]
    assert check(spec, adrs=ADR)[0] == []
    block = {key: data.replace(b"status: accepted", b"status: |\n  accepted") for key, data in ADR.items()}
    assert "ADR-2" in build(spec, adrs=block).nodes["REQ-11"].links
    proposed = {key: data.replace(b"accepted", b"proposed") for key, data in ADR.items()}
    assert check(spec, adrs=proposed)[0] == []
    assert "ADR-2" not in build(spec, adrs=proposed).nodes
    assert "ADR-2" not in build(spec, adrs=proposed).nodes["REQ-11"].links
    linked = append(spec, NOTICE, "\n[결정](../../../decisions/ADR-2.md#세부-규칙)\n")
    records = append(ADR, "decisions/ADR-2.md", "\n## 세부 규칙\n[질문](../questions/Q-1.md)\n")
    assert check(linked, adrs=records)[0] == []
    assert build(linked, adrs=records).nodes["ADR-2"].links == frozenset()
    packet, = bundle(before, head, ["choices.md#시작"], max_chars=20_000)
    assert "neighbours.md" not in packet.files
    assert any("도착 순서" in v for p, v in packet.files.items() if p.startswith("changed/"))


def test_h5_pin_changes_the_x_node_and_its_users_basis(spec):
    files = append(external(spec), NOTICE, "\n[게이트웨이 재시도](../../external.md#x-1)\n")
    base, head = (build(files, contracts={PIN: raw}) for raw in (b"three", b"four"))
    assert changed(base, head) == {"X-1": "changed"}
    assert neighbours(base, head, ["X-1"]) == ["REQ-11"]
    assert feature_basis(base, "notice") != feature_basis(head, "notice")
    assert feature_basis(base, "loan") == feature_basis(head, "loan")


@pytest.mark.parametrize(("path", "anchor", "hashed"), [
    ("contracts/index.md", "shared", True),
    ("contracts/window.md", "shared", True),
    ("choices.md", "shared", False),
    (LOAN, "req-1", False),
])
def test_m1_only_linked_contract_sections_add_to_the_basis(spec, path, anchor, hashed):
    section = b"Text to change."
    if path == LOAN:
        spec[path] += b"\n" + section + b"\n"
    else:
        spec[path] = b"# Title\n\n## Shared\n" + section + b"\n\n## Unlinked\nOther text.\n"
    spec = append(spec, NOTICE, f"\n[Rule](../../{path}#{anchor})\n")
    graph = build(spec)
    assert check(spec)[0] == []
    basis = feature_basis(graph, "notice")
    edited = {**spec, path: spec[path].replace(section, b"New rule text.")}
    assert (feature_basis(build(edited), "notice") != basis) == hashed
    if hashed:
        unlinked = {**spec, path: spec[path].replace(b"Other text.", b"Changed unrelated text.")}
        assert feature_basis(build(unlinked), "notice") == basis


def test_m1_links_compare_by_id_and_fact_moves_do_not_mark_users(spec):
    same = {**spec, LOAN: spec[LOAN].replace(b"facts.md#f-1", b"./facts.md#f-1")}
    assert changed(build(spec), build(same)) == {}
    moved = {path: data for path, data in spec.items() if path != FACTS}
    moved["contracts/index.md"] = spec[FACTS]
    for path, old, new in [
        ("index.md", b"features/loan/facts.md", b"contracts/index.md"),
        (LOAN, b"facts.md", b"../../contracts/index.md"),
        (NOTICE, b"../loan/facts.md", b"../../contracts/index.md"),
    ]:
        moved[path] = moved[path].replace(old + b"#f-1", new + b"#f-1")
    assert check(moved)[0] == []
    assert changed(build(spec), build(moved)) == {
        "loan/F-1": "deleted", "features/loan/facts.md#": "deleted",
        "shared/F-1": "added", "contracts/index.md#": "added",
    }
    old_anchor = {**spec, LOAN: spec[LOAN].replace(b"#f-1", "#f-1-반납-예정일".encode())}
    assert [p.rule for p in check(old_anchor)[0]] == ["a", "d"]


def test_page_rename_ignores_only_name_and_ground_rewrite(spec):
    new = {path: data.replace("늦으면, 밤에는".encode(), "늦으면, 새벽에는".encode()) for path, data in spec.items()}
    renamed = {"늦으면, 밤에는": "늦으면, 새벽에는"}
    assert changed(build(spec), build(new), renamed=renamed) == {}
    assert changed(build(spec), build(new)) == {
        "REQ-11": "changed", "page:늦으면, 밤에는": "deleted", "page:늦으면, 새벽에는": "added",
    }
    new["index.md"] = new["index.md"].replace("아침에 알린다".encode(), "즉시 알린다".encode())
    assert changed(build(spec), build(new), renamed=renamed) == {"page:늦으면, 새벽에는": "changed"}


def test_visible_owner_value_cannot_change_silently(spec):
    new = {**spec, "index.md": spec["index.md"].replace("[14일]".encode(), "[15일]".encode())}
    assert changed(build(spec), build(new)) == {"page:대여 기간": "changed"}
    renamed = {path: data.replace("**대여**".encode(), "**대출**".encode()).replace(
        "근거: 대여\n".encode(), "근거: 대출\n".encode()) for path, data in spec.items()}
    assert changed(build(spec), build(renamed)) == {"page:loan": "changed"}
    assert changed(build(spec), build(renamed), renamed={"대여": "대출"}) == {}


def test_m3_deletions_and_removed_edges_stage_old_text(spec):
    base = build(spec)
    files = {path: data for path, data in spec.items() if path != FACTS}
    files[LOAN] = files[LOAN].replace(md("[대여 기간](facts.md#f-1)에 따라 `due_at`을"), md("기한을"))
    files[NOTICE] = files[NOTICE].replace(md("[대여 기간](../loan/facts.md#f-1)을 기준으로"), md("기한에 맞춰"))
    head = build(files)
    assert changed(base, head)["loan/F-1"] == "deleted"
    assert neighbours(base, head, ["loan/F-1"]) == ["REQ-1", "REQ-11", "page:대여 기간"]
    packet, = bundle(base, head, ["loan/F-1", "REQ-11"], max_chars=20_000)
    assert not any(path == "changed/loan-F-1.md" for path in packet.files)
    assert "반납 예정일" in packet.files["before/loan-F-1.md"]
    assert "대여 기간" in packet.files["before/REQ-11.md"]
    assert "기한에 맞춰" in packet.files["changed/REQ-11.md"]
    assert "`due_at`" in packet.files["neighbours.md"]


def test_m4_neighbour_context_is_only_relevant_blocks_and_bundles_split(spec):
    base = build(spec)
    new = append(spec, LOAN, "\n관련 없는 수천 자: " + "나" * 3_000)
    new[FACTS] = new[FACTS].replace(b"14", b"15")
    head = build(new)
    packet, = bundle(base, head, ["loan/F-1"], max_chars=20_000)
    assert "대여 접수" in packet.files["neighbours.md"]
    assert "`due_at`" in packet.files["neighbours.md"]
    assert "관련 없는" not in packet.files["neighbours.md"]
    assert "Verify:" not in packet.files["neighbours.md"]
    assert "관련 없는" in packet.files["nodes/REQ-1.md"]
    assert packet.chars == sum(len(text) for path, text in packet.files.items()
                               if not path.startswith("nodes/") and path != "all-nodes.tsv")
    parts = bundle(None, head, ["REQ-11", "REQ-1"], max_chars=1)
    assert [part.features for part in parts] == [("loan",), ("notice",)]
    assert all(part.files["outline.md"] == packet.files["outline.md"] for part in parts)
    assert "nodes/REQ-11.md" in parts[0].files and "nodes/REQ-1.md" in parts[1].files


def test_feature_basis_tracks_own_bytes_and_only_linked_shared_nodes(spec):
    spec["ontology.md"] = md("# 말 뜻\n## 날짜\n반납 날짜.\n## 회원\n대여하는 사람.\n")
    spec = append(spec, NOTICE, "\n[날짜](../../ontology.md#날짜)와 ADR-2에 따라 보낸다.\n")
    spec["features/notice/details/raw.md"] = b"Only own file contents.\n"
    before = feature_basis(build(spec, adrs=ADR), "notice")
    spare = {**spec, "ontology.md": spec["ontology.md"].replace("대여하는 사람".encode(), "등록된 사람".encode())}
    assert feature_basis(build(spare, adrs=ADR), "notice") == before
    for path, old, new in [("ontology.md", "반납 날짜", "반납하는 날"), (FACTS, "14일", "15일"),
                           ("features/notice/details/raw.md", "Only", "Changed")]:
        modified = {**spec, path: spec[path].replace(old.encode(), new.encode())}
        assert feature_basis(build(modified, adrs=ADR), "notice") != before
    assert feature_basis(build(spec), "notice") != before
    assert feature_basis(build(dict(reversed(list(spec.items()))), adrs=ADR), "notice") == before


def test_staged_node_names_fit_the_file_system():
    long = Node("page:" + "책을 돌려받지 못했을 때 " * 6, "page", "loan", "index.md", 9, "제목", "본문", frozenset())
    names = [node_document(node)[0] for node in (long, replace(long, id="REQ-1", kind="req"), replace(long, id="loan/F-1", kind="fact"))]
    assert len(names[0].encode()) < 40 and names[1:] == ["REQ-1.md", "loan-F-1.md"]
    assert node_document(long)[1].startswith(f"<!-- {long.id} — spec/index.md:9 -->")
