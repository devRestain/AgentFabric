"""The terms document: its form, the pinned read and the words a turn may not add."""

import pytest

from productforge import terms
from spec_tree import TERMS

HEAD = "# 용어\n\n| 쓰는 말 | 뜻 | 쓰지 않는 말 | 이어지는 말 | 코드 |\n|---|---|---|---|---|\n"
TAIL = "\n## 헷갈리기 쉬운 말\n\n- 분리: 저장 공간을 나누는 일\n"
ROWS = ("| 경험 기록 | 겪은 일 하나 | Experience, 경험 | 받음 | `experience` |\n"
        "| 받음 | 근거로 쓸 수 있게 됨 | 수락, 채택 | 반대는 거절 | `accepted` |\n"
        "| 적용 | 릴리스를 쓰게 하는 일 | 채택 | | |\n")
TEXT = HEAD + ROWS + TAIL
WORDS = terms.parse(TEXT)


def test_form():
    assert WORDS == {"경험 기록": ("Experience", "경험"), "받음": ("수락", "채택"), "적용": ("채택",)}
    assert terms.failures(TERMS.encode()) == []


@pytest.mark.parametrize(("text", "message"), [
    (HEAD + "| 받음 | | 수락 | | |\n" + TAIL, "비울 수 없습니다"),
    (HEAD + "| | 뜻 | 수락 | | |\n" + TAIL, "비울 수 없습니다"),
    (HEAD + "| 받음 | 뜻 | 수락 |\n" + TAIL, "다섯 개"),
    (HEAD + "| 받음 | 뜻 | | | |\n| 받음 | 뜻 | | | |\n" + TAIL, "두 번"),
    (HEAD + "| 받음 | 뜻 | 수락 | | |\n| 수락 | 뜻 | | | |\n" + TAIL, "모두 있습니다"),
    (HEAD + TAIL, "표가 하나"),
    (HEAD + ROWS, "헷갈리기 쉬운 말"),
    (HEAD + ROWS + TAIL + "가" * 1800, "5 KB"),
    (HEAD.replace("코드", "기타") + ROWS + TAIL, "표가 하나"),
])
def test_refused_forms(text, message):
    with pytest.raises(ValueError, match=message):
        terms.parse(text)


@pytest.mark.parametrize(("line", "count"), [
    ("경험 기록을 받음", 0), ("경험을 받음", 1), ("새 Experience를 봅니다", 1), ("ExperienceLog", 0), ("무경험", 0),
    ("`경험`과 [글](경험.md)", 0), ("[경험](a.md)", 1), ("'경험'이라고 하면", 0), ("“경험”", 0), ("> 경험", 0),
    ("[a]: 경험.md", 0), ("https://example.com/경험", 0),
])
def test_words_in_added_text(line, count):
    assert len(terms.added_uses(WORDS, "spec/a.md", "# a\n", f"# a\n{line}\n")) == count


def test_checks_whole_words_outside_code_and_quotes():
    words = {"기준": (), "표": ("기준표",), "실행": ("시행",)}
    issues = terms.added_uses(words, "spec/a.md", "", '시행기는 통과\n    시행\n“인용\n시행”\n기준표는 수정\n')
    assert issues == ["spec/a.md:5: '기준표' 대신 '표'을(를) 쓰세요."]


def test_report_and_existing_text():
    before = "# a\n경험을 봅니다.\n끝\n"
    assert terms.added_uses(WORDS, "spec/a.md", before, before + "더 적음\n") == []
    assert terms.added_uses(WORDS, "spec/a.md", before, before.replace("봅니다", "읽습니다")) == []
    assert terms.added_uses(WORDS, "spec/a.md", before, before.replace("끝", "채택은")) == [
        "spec/a.md:3: '채택' 대신 '받음' 또는 '적용'을(를) 쓰세요."]
    assert len(terms.added_uses(WORDS, "spec/a.md", before, before.replace("경험을 봅니다", "경험을 경험으로 봅니다"))) == 1


def test_check_uses_the_terms_the_turn_leaves():
    before = {"용어.md": TEXT.encode(), "Outline.md": b"# a\n"}
    after = {**before, "Outline.md": "# a\n수락을\n".encode()}
    assert terms.added_failures(before, after) == ["spec/Outline.md:2: '수락' 대신 '받음'을(를) 쓰세요."]
    assert terms.added_failures(before, {**after, "용어.md": TEXT.replace("수락, ", "").encode()}) == []


def test_a_shorter_preferred_word_does_not_hide_a_longer_unused_one():
    words = {"검토": (), "공개": ("검토 승인",), "기준표": (), "표": ("기준",)}
    assert len(terms.added_uses(words, "spec/a.md", "", "검토 승인을 기다립니다.\n")) == 1
    assert terms.added_uses(words, "spec/a.md", "", "검토를 기다립니다. 기준표는 그대로입니다.\n") == []
