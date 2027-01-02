"""The four-level graph checks structure, basis, soft limits and selective review without a checkout."""
from dataclasses import replace
from textwrap import dedent

import pytest

from productforge.spec_graph import (
    Node,
    build,
    bundle,
    changed,
    check,
    feature_basis,
    feature_dependencies,
    neighbours,
    node_document,
    outline,
    page_items,
    stage_feature_dependency,
)
from spec_tree import TERMS, rule_doc, spec_tree


def md(text: str) -> bytes:
    return dedent(text).lstrip("\n").encode("utf-8")


LOAN_DOC = "기능/1-대여/1-대여.md"
LOAN_REQ = "기능/1-대여/REQ-1-대여-접수.md"
LOAN_RULE = "기능/1-대여/기준/기준-1-01-반납-예정일.md"
NOTICE_DOC = "기능/2-알림/2-알림.md"
NOTICE_REQ = "기능/2-알림/REQ-11-반납-알림.md"
PIN = "gateway/retry"
from productforge import records

STORIES = dict([records.render_story("결정-002", "발송 시점", status="유효", situation="발송 조건을 정합니다.",
                                     decision="전송은 아침까지 미룬다.", features=[2])])



@pytest.fixture
def spec() -> dict[str, bytes]:
    docs = {
        "개요.md": dedent("""
            ---
            tags: [구조/계약]
            ---
            # 도서 대여 알림

            책을 빌리면 돌아올 날을 알려 줍니다.

            예를 들어 회원이 책을 빌리면 기능 1이 기록하고 기능 2가 반납 전날 알립니다.

            ## 한눈에 보기

            ```mermaid
            flowchart LR
              A[대여] --> B[알림]
            ```

            ## 기능

            | 기능 | 하는 일 | 위치 |
            | --- | --- | --- |
            | [1. 대여](기능/1-대여/1-대여.md) | 책을 빌리고 예정일을 남깁니다. | 1장 |
            | [2. 알림](기능/2-알림/2-알림.md) | 돌아올 날을 알려 줍니다. | 2장 |

            ## 1. 책을 빌려줍니다

            기능 1이 대여를 접수합니다.

            ### 소유자가 정하는 것: 대여 기간

            기본 대여 기간은 14일로 합니다.

            ## 2. 돌아올 날을 알립니다

            기능 2가 반납 전날 알립니다.

            ### 문제가 생기면

            - **늦으면, 밤에는,** 아침에 알립니다.

            ## 이번 버전의 범위

            | 이번에 만듭니다 | 하지 않습니다 |
            | --- | --- |
            | 대여와 알림 | 결제 |

            ## 더 읽을거리

            - [용어](용어.md): 말의 뜻을 확인합니다.
        """).lstrip("\n"),
        "용어.md": TERMS,
        LOAN_DOC: dedent("""
            ---
            id: loan
            reqs: REQ-1..REQ-10
            tags: [구조/기능]
            ---
            # 1. 대여

            책을 빌리고 예정일을 남깁니다.

            - [REQ-1: 대여 접수](REQ-1-대여-접수.md)
            - [기준-1-01](기준/기준-1-01-반납-예정일.md)
        """).lstrip("\n"),
        NOTICE_DOC: dedent("""
            ---
            id: notice
            reqs: REQ-11..REQ-20
            tags: [구조/기능]
            ---
            # 2. 알림

            돌아올 날을 알려 줍니다.

            - [REQ-11: 반납 알림](REQ-11-반납-알림.md)
        """).lstrip("\n"),
        LOAN_REQ: dedent("""
            ---
            tags: [구조/요구사항]
            ---
            # REQ-1: 대여 접수

            책을 빌리면 반납 예정일을 정한다.
            근거: 개요 1장

            - AC-1-1: [반납 예정일](기준/기준-1-01-반납-예정일.md)에 따라 `due_at`을 정한다.
              - Verify: 대여 한 건을 접수해 달력을 확인한다.
        """).lstrip("\n"),
        NOTICE_REQ: dedent("""
            ---
            tags: [구조/요구사항]
            ---
            # REQ-11: 반납 알림

            반납하기 전에 연락한다.
            근거: 개요 2장

            - AC-11-1: [반납 예정일](../1-대여/기준/기준-1-01-반납-예정일.md)을 기준으로 연락한다.
              - Verify: 첫 발송 날짜를 확인한다.
        """).lstrip("\n"),
        LOAN_RULE: rule_doc(
            "기준-1-01",
            "반납 예정일",
            "대여일로부터 14일 뒤에 반납한다.",
            code_names=("due_at",),
        ),
    }
    return {k: v.encode("utf-8") for k, v in docs.items()}


def append(files: dict[str, bytes], path: str, text: str) -> dict[str, bytes]:
    return {**files, path: files.get(path, b"") + md(text)}


def test_four_level_nodes_outline_and_page_items(spec):
    problems, notes = check(spec)
    assert problems == []
    assert notes == []
    items = page_items(spec)
    assert [(i.key, i.table, i.feature) for i in items[:2]] == [
        ("loan", "기능", "loan"),
        ("notice", "기능", "notice"),
    ]
    assert any(i.table == "소유자가 정하는 것" and i.name == "대여 기간" for i in items)
    assert any(i.table == "문제가 생기면" and i.name == "늦으면, 밤에는" for i in items)

    graph = build(spec)
    assert graph.users("기준-1-01") == ["REQ-1", "REQ-11", "feature:loan"]
    assert "기준-1-01" in graph.nodes["REQ-1"].links
    assert "AC-1-1" not in graph.nodes
    summary = outline(graph)
    assert "도서 대여 알림" in summary
    assert "REQ-1: 대여 접수" in summary
    assert "기준-1-01: 반납 예정일" in summary
    assert "Verify:" not in summary


@pytest.mark.parametrize("mutation, expected", [
    (lambda s: append(s, LOAN_REQ, "\n[잘못된 파일](nowhere.md)"), "existing file or heading"),
    (lambda s: {**s, LOAN_REQ: s[LOAN_REQ].replace("기준-1-01-반납-예정일.md".encode(), "기준-1-01-반납-예정일.md#missing".encode())}, "existing file or heading"),
    (lambda s: {**s, LOAN_REQ: s[LOAN_REQ].replace(b"# REQ-1:", b"# REQ-2:")}, "does not match"),
    (lambda s: {**s, "기능/1-대여/REQ-30-다른-요구.md": s[LOAN_REQ].replace(b"# REQ-1:", b"# REQ-30:")}, "outside the band"),
    (lambda s: append(s, LOAN_REQ, "\n[범위 밖](../../../outside.md)"), "existing file or heading"),
    (lambda s: append(s, LOAN_REQ, "\n결정-009에 따릅니다."), "Unknown story: 결정-009"),
])
def test_rule_a_links_bands_and_adrs(spec, mutation, expected):
    assert any(p.rule == "a" and expected in p.message for p in check(mutation(spec))[0])
    assert check(spec)[0] == []


def test_rule_b_req_grounding_and_uncited_chapter(spec):
    # Missing 근거: line on REQ-1 and uncited 개요 1장.
    missing = {**spec, LOAN_REQ: spec[LOAN_REQ].replace("근거: 개요 1장\n".encode(), b"")}
    b_probs = [p for p in check(missing)[0] if p.rule == "b"]
    assert any(p.node == "REQ-1" for p in b_probs)
    assert any(p.rule == "chapter-coverage" and "1장" in p.message for p in check(missing)[0])

    # 근거: accepts 개요 <n>장 and accepted ADR-<n>.
    with_adr = {**spec, LOAN_REQ: spec[LOAN_REQ].replace("근거: 개요 1장".encode(), "근거: 개요 1장, 결정-002".encode())}
    assert check(with_adr, story_files=STORIES)[0] == []
    # Unknown story on 근거: is refused.
    bad_adr = {**spec, LOAN_REQ: spec[LOAN_REQ].replace("근거: 개요 1장".encode(), "근거: 개요 1장, 결정-099".encode())}
    assert any(p.rule in ("a", "b") and "결정-099" in p.message for p in check(bad_adr, story_files=STORIES)[0])


def test_rule_c_duplicate_code_names_and_single_user_rule_note(spec):
    # Duplicate code name across 용어.md `코드` and 기준 `코드 이름:` fails rule c.
    dup_terms = {**spec, LOAN_RULE: spec[LOAN_RULE].replace(b"`due_at`", b"`feature`")}
    c_probs = [p for p in check(dup_terms)[0] if p.rule == "c"]
    assert c_probs and any("feature" in p.message for p in c_probs)

    # 기준 used by < 2 REQs produces a Note("c"), not an error.
    single_user = {**spec, NOTICE_REQ: spec[NOTICE_REQ].replace(
        "[반납 예정일](../1-대여/기준/기준-1-01-반납-예정일.md)을".encode(), "날짜를".encode()
    )}
    probs, notes = check(single_user)
    assert probs == []
    assert any(n.rule == "c" and n.node == "기준-1-01" for n in notes)


def test_soft_limit_req_over_30kb_is_note_never_failure(spec):
    big = {**spec, LOAN_REQ: spec[LOAN_REQ] + ("\n## 세부\n\n" + "가" * 12_000 + "\n").encode("utf-8")}
    probs, notes = check(big)
    assert probs == []
    assert any(n.rule == "size" and n.node == "REQ-1" and "30 KB" in n.message for n in notes)


@pytest.mark.parametrize("bad, good", [
    ("- `due_at`을 받는다.\n- [예정일](../1-대여/기준/기준-1-01-반납-예정일.md)을 표시한다.",
     "- `due_at`을 받는다.\n  [예정일](../1-대여/기준/기준-1-01-반납-예정일.md)을 표시한다."),
    ("| `due_at` | 저장 |\n| [예정일](../1-대여/기준/기준-1-01-반납-예정일.md) | 표시 |",
     "| `due_at` | [예정일](../1-대여/기준/기준-1-01-반납-예정일.md) |"),
])
def test_rule_d_same_block_link(spec, bad, good):
    for content, rules in [(bad, ["d"]), (good, [])]:
        assert [p.rule for p in check(append(spec, NOTICE_REQ, "\n" + content))[0]] == rules


def test_rule_e_uses_in_two_features_and_exemptions(spec):
    text = "`receipt_status`, `true`, `false`, `null`, `[]`, `25`, `loan`, `allowed_name`\n"
    files = append(append(spec, LOAN_REQ, "\n" + text), NOTICE_REQ, "\n" + text)
    problems, _ = check(files, contract_names=["allowed_name"])
    assert len(problems) == 2
    assert all(p.rule == "e" and "receipt_status" in p.message for p in problems)
    files[NOTICE_REQ] = files[NOTICE_REQ].replace(b"`receipt_status`", b"receipt_status")
    assert check(files, contract_names=["allowed_name"])[0] == []


def with_external(spec: dict[str, bytes]) -> dict[str, bytes]:
    ext = md("""
        ---
        tags: [구조/계약]
        ---
        # 외부 규칙

        위임: gateway의 나머지 규칙은 계약을 따른다.

        | ID | 계약 위치 | 규칙 | 처리 |
        | --- | --- | --- | --- |
        | X-1 | `gateway/retry` | 다시 보낸다. | [발송](기능/2-알림/REQ-11-반납-알림.md) |
    """)
    return {
        **spec,
        "개요.md": spec["개요.md"] + "\n- [외부 규칙](외부-규칙.md): 외부 계약 규칙을 확인합니다.\n".encode(),
        "외부-규칙.md": ext,
    }


def test_rule_f_external_pointer_and_target(spec):
    files = with_external(spec)
    assert [(p.rule, p.node) for p in check(files)[0]] == [("f", "X-1")]
    pin = {PIN: b"3"}
    assert check(files, contracts=pin)[0] == []
    wrong = {**files, "외부-규칙.md": files["외부-규칙.md"].replace(b"REQ-11", b"REQ-99")}
    assert {p.rule for p in check(wrong, contracts=pin)[0]} == {"a", "f"}


def test_feature_basis_tracks_cited_chapter_own_row_rules_terms_decisions_not_other_chapters(spec):
    base_spec = append(spec, NOTICE_REQ, "\n결정-002에 따라 발송한다.\n")
    base = build(base_spec, story_files=STORIES)
    b_loan = feature_basis(base, "loan")
    b_notice = feature_basis(base, "notice")

    # Editing Outline chapter 1 changes ONLY loan's basis (REQ-1 cites 개요 1장), NOT notice's basis!
    ch1_edit = {**base_spec, "개요.md": base_spec["개요.md"].replace("대여를 접수합니다.".encode(), "대여를 바로 접수합니다.".encode())}
    g_ch1 = build(ch1_edit, story_files=STORIES)
    assert feature_basis(g_ch1, "loan") != b_loan
    assert feature_basis(g_ch1, "notice") == b_notice

    # Editing Outline chapter 2 changes ONLY notice's basis, NOT loan's!
    ch2_edit = {**base_spec, "개요.md": base_spec["개요.md"].replace("반납 전날 알립니다.".encode(), "반납 이틀 전 알립니다.".encode())}
    g_ch2 = build(ch2_edit, story_files=STORIES)
    assert feature_basis(g_ch2, "loan") == b_loan
    assert feature_basis(g_ch2, "notice") != b_notice

    # Editing loan's own row in ## 기능 changes ONLY loan's basis!
    row_edit = {**base_spec, "개요.md": base_spec["개요.md"].replace("예정일을 남깁니다.".encode(), "기한을 남깁니다.".encode())}
    g_row = build(row_edit, story_files=STORIES)
    assert feature_basis(g_row, "loan") != b_loan
    assert feature_basis(g_row, "notice") == b_notice

    # Editing linked 기준-1-01 changes both loan (owner) and notice (linker).
    rule_edit = {**base_spec, LOAN_RULE: base_spec[LOAN_RULE].replace(b"14", b"21")}
    g_rule = build(rule_edit, story_files=STORIES)
    assert feature_basis(g_rule, "loan") != b_loan
    assert feature_basis(g_rule, "notice") != b_notice

    # Editing external contract excerpt pinned by X-1 changes notice (user), NOT loan!
    ext_spec = with_external(base_spec)
    ext_a = build(ext_spec, story_files=STORIES, contracts={PIN: b"three"})
    ext_b = build(ext_spec, story_files=STORIES, contracts={PIN: b"four"})
    assert feature_basis(ext_a, "notice") != feature_basis(ext_b, "notice")
    assert feature_basis(ext_a, "loan") == feature_basis(ext_b, "loan")


def test_feature_basis_tracks_only_terms_its_files_use(spec):
    files = append(spec, LOAN_REQ, "\n반출을 기록하고 인계표를 출력합니다. `return_at`도 저장합니다.\n")
    base = build(files)
    loan = feature_basis(base, "loan")
    notice = feature_basis(base, "notice")
    for row, affects_loan in [
        ("| 영수증 | 증빙 | | | |", False),
        ("| 인계표 | 인계 내용 | | | |", True),
        ("| 빌려줌 | 밖으로 내줌 | 반출 | | |", True),
        ("| 반환일 | 돌려준 날 | | | `return_at` |", True),
    ]:
        terms = files["용어.md"].replace(b"\n\n## ", f"\n{row}\n\n## ".encode(), 1)
        head = build({**files, "용어.md": terms})
        assert (feature_basis(head, "loan") != loan) is affects_loan
        assert feature_basis(head, "notice") == notice


def test_bundle_and_stage_feature_dependency_compact_foreign_req(spec):
    long_req = append(
        spec,
        LOAN_REQ,
        "\n## 세부\n\n### 세부 규칙\n\n#### 필요한 부분\n\n핵심 내용.\n\n#### 관련 없는 긴 부분\n\n" + "가" * 4000 + "\n",
    )
    linked = append(
        long_req,
        NOTICE_REQ,
        "\n[필요한 부분](../1-대여/REQ-1-대여-접수.md#필요한-부분)을 따른다.\n",
    )
    graph = build(linked)
    deps = feature_dependencies(graph, "notice")
    req1_node = next(n for n in deps if n.id == "REQ-1")
    _, staged = stage_feature_dependency(graph, "notice", req1_node)
    assert "핵심 내용." in staged
    assert "관련 없는 긴 부분" not in staged
    basis = feature_basis(graph, "notice")
    assert feature_basis(build(append(linked, LOAN_REQ, "관계없는 추가\n")), "notice") == basis
    changed = {**linked, LOAN_REQ: linked[LOAN_REQ].replace("핵심 내용".encode(), "달라진 내용".encode())}
    assert feature_basis(build(changed), "notice") != basis

    base = build(spec)
    head = build({**spec, LOAN_RULE: spec[LOAN_RULE].replace(b"14", b"15")})
    packet, = bundle(base, head, ["기준-1-01"], max_chars=20_000)
    assert "대여 접수" in packet.files["neighbours.md"]
    assert packet.chars == sum(
        len(t) for p, t in packet.files.items() if not p.startswith("nodes/") and p != "all-nodes.tsv"
    )
    parts = bundle(None, head, ["REQ-11", "REQ-1"], max_chars=1)
    assert [part.features for part in parts] == [("loan",), ("notice",)]


def test_staged_node_names_fit_the_file_system():
    long = Node("very-long-" + "이름-" * 30, "req", "loan", "개요.md", 9, "제목", "본문", frozenset())
    names = [node_document(node)[0] for node in (long, replace(long, id="REQ-1", kind="req"), replace(long, id="기준-1-01", kind="rule"))]
    assert len(names[0].encode()) < 40 and names[1:] == ["REQ-1.md", "기준-1-01.md"]
    assert node_document(long)[1].startswith(f"<!-- {long.id} — spec/개요.md:9 -->")


def test_a_link_label_counts_as_an_edit_unless_it_is_the_title():
    def tree(title, label):
        return build({"개요.md": b"# x\n", "기능/1-a/REQ-1-x.md": f"# REQ-1: 가\n\n[{label}](기준/기준-1-01-x.md)대로 한다.\n".encode(),
                      "기능/1-a/기준/기준-1-01-x.md": f"# 기준-1-01: {title}\n\n값\n".encode()})

    from productforge.spec_graph import changed

    assert changed(tree("기한", "기한"), tree("기한", "기한을 금지")) == {"REQ-1": "changed"}
    assert "REQ-1" not in changed(tree("기한", "기한"), tree("반납 기한", "반납 기한"))
    here, moved = (build({f"기능/1-a/REQ-1-{name}.md": "# REQ-1: 가\n\n값\n".encode()}) for name in ("가", "나"))
    assert changed(here, moved) == {"REQ-1": "changed"}
