"""Tests for pure bounded Scope validation and exact line-span enforcement."""

from __future__ import annotations

import copy
import pytest

from productforge import spec_layout
from productforge.spec_boundary import _parse_spec_path, check_text_scope, validate_scope
from spec_tree import spec_tree

BASE = "a1b2c3d4e5f6" * 3 + "1234"
AUTH_DOC = "spec/features/1-인증/1-인증.md"
AUTH_REQ = "spec/features/1-인증/REQ-1-로그인.md"
AUTH_RULE = "spec/features/1-인증/기준/기준-1-01-한도.md"
EXPORT_REQ = "spec/features/2-내보내기/REQ-21-저장.md"
DIRS = {"auth": "features/1-인증", "export": "features/2-내보내기"}


def _edit(path: str = AUTH_REQ, start: int = 2, end: int = 4, issue: str = "fix ac") -> dict:
    return {"path": path, "start": start, "end": end, "issue": issue}


def _scope(
    *,
    mode: str = "focused",
    base_commit: str = BASE,
    edits: list[dict] | None = None,
    verify: dict[str, str] | None = None,
) -> dict:
    return {
        "mode": mode,
        "base_commit": base_commit,
        "edits": [_edit()] if edits is None else edits,
        "verify": {"auth": "recheck"} if verify is None else verify,
    }


def test_validate_scope_normalizes_and_copies() -> None:
    raw = {
        "mode": "focused",
        "base_commit": BASE.upper(),
        "edits": [
            {"path": "spec/용어.md", "start": 10, "end": 12, "issue": "  clarify term  "},
            {"path": AUTH_REQ, "start": 1, "end": 1, "issue": "fix verify"},
        ],
        "verify": {"auth": "  edited feature  ", "export": "contract impact"},
    }
    snapshot = copy.deepcopy(raw)
    result = validate_scope(raw, feature_dirs=DIRS)

    assert raw == snapshot
    assert result == {
        "mode": "focused",
        "base_commit": BASE,
        "edits": [
            {"path": "spec/용어.md", "start": 10, "end": 12, "issue": "clarify term"},
            {"path": AUTH_REQ, "start": 1, "end": 1, "issue": "fix verify"},
        ],
        "verify": {"auth": "edited feature", "export": "contract impact"},
    }

    result["edits"][0]["start"] = 999
    result["verify"]["extra"] = "mutated"
    assert raw["edits"][0]["start"] == 10
    assert "extra" not in raw["verify"]


def test_validate_scope_focused_allows_verify_only_and_shared_only() -> None:
    verify_only = validate_scope(_scope(mode="focused", edits=[], verify={"auth": "reverify"}))
    assert verify_only["edits"] == []
    assert verify_only["verify"] == {"auth": "reverify"}

    for shared in ("spec/Outline.md", "spec/용어.md", "spec/외부-규칙.md"):
        shared_only = validate_scope(
            _scope(mode="focused", edits=[_edit(path=shared, start=1, end=3)], verify={})
        )
        assert shared_only["edits"][0]["path"] == shared
        assert shared_only["verify"] == {}


def test_validate_scope_micro_allows_single_feature_with_multiple_disjoint_spans() -> None:
    result = validate_scope(
        _scope(
            mode="micro",
            edits=[
                _edit(path=AUTH_REQ, start=12, end=15, issue="second"),
                _edit(path=AUTH_REQ, start=3, end=5, issue="first"),
            ],
            verify={"auth": "micro check"},
        ),
        feature_dirs=DIRS,
    )
    assert len(result["edits"]) == 2
    assert result["verify"] == {"auth": "micro check"}


def test_validate_scope_allows_adjacent_non_overlapping_and_cross_file_same_lines() -> None:
    result = validate_scope(
        _scope(
            mode="focused",
            edits=[
                _edit(path=AUTH_REQ, start=2, end=3, issue="part 1"),
                _edit(path=AUTH_REQ, start=4, end=5, issue="part 2"),
                _edit(path="spec/외부-규칙.md", start=2, end=3, issue="shared"),
            ],
            verify={"auth": "edited"},
        ),
        feature_dirs=DIRS,
    )
    assert len(result["edits"]) == 3


@pytest.mark.parametrize(
    "bad_raw",
    [
        None,
        [],
        "scope",
        123,
        {"mode": "focused", "base_commit": BASE, "edits": []},
        {"mode": "focused", "base_commit": BASE, "edits": [], "verify": {"a": "r"}, "extra": 1},
    ],
)
def test_validate_scope_rejects_bad_top_level_shape(bad_raw) -> None:
    with pytest.raises(ValueError):
        validate_scope(bad_raw)


@pytest.mark.parametrize("bad_mode", ["", "full", "outline", "FOCUSED", " focused", None, 1])
def test_validate_scope_rejects_bad_mode(bad_mode) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(mode=bad_mode))


@pytest.mark.parametrize(
    "bad_commit",
    ["", "a" * 39, "a" * 41, "g" * 40, f"sha256:{BASE}", f" {BASE}", f"{BASE}\n", None, 123],
)
def test_validate_scope_rejects_bad_commit(bad_commit) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(base_commit=bad_commit))


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        " ",
        "Outline.md",
        "용어.md",
        "./spec/Outline.md",
        "spec/../spec/Outline.md",
        "/spec/Outline.md",
        "spec/Outline.md/",
        "spec\\Outline.md",
        "spec/Outline.md\x00",
        "spec/Outline.md\n",
        "spec/other.md",
        "spec/README.md",
        "brief.md",
        "STATUS.md",
        "spec/features/auth/other.md",
        "spec/features/1-인증/other.md",
        "spec/features/1-인증/기준/기준-2-01-불일치.md",
        "spec/features/1-인증/REQ-1-로그인.txt",
        None,
        42,
    ],
)
def test_validate_scope_rejects_unsafe_or_disallowed_paths(bad_path) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[_edit(path=bad_path)], verify={"auth": "r"}))


@pytest.mark.parametrize(
    ("start", "end"),
    [(0, 1), (-1, 2), (3, 2), (True, 2), (1, False), (1.0, 2), ("1", 2), (None, 2)],
)
def test_validate_scope_rejects_invalid_ranges(start, end) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[_edit(start=start, end=end)]))


@pytest.mark.parametrize("bad_text", ["", "   ", "\n\t", "bad\x00text", None, 123])
def test_validate_scope_rejects_empty_or_nonsense_issue_and_verify_reason(bad_text) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[_edit(issue=bad_text)]))
    with pytest.raises(ValueError):
        validate_scope(_scope(verify={"auth": bad_text}))


@pytest.mark.parametrize("bad_fid", ["", "Auth", "a_b", "a--b", "1a", " auth", 123])
def test_validate_scope_rejects_invalid_verify_feature_ids(bad_fid) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[], verify={bad_fid: "reason"}))


@pytest.mark.parametrize(
    "bad_edits",
    [
        "not-a-list",
        ({},),
        ["not-a-dict"],
        [{"path": "spec/Outline.md", "start": 1, "end": 2}],
        [{"path": "spec/Outline.md", "start": 1, "end": 2, "issue": "x", "extra": 1}],
        [_edit(start=2, end=4, issue="a"), _edit(start=2, end=4, issue="b")],
        [_edit(start=2, end=5, issue="a"), _edit(start=4, end=7, issue="b")],
        [_edit(start=2, end=5, issue="a"), _edit(start=5, end=7, issue="b")],
        [_edit(start=5, end=8, issue="a"), _edit(start=2, end=5, issue="b")],
        [_edit(start=2, end=10, issue="a"), _edit(start=4, end=6, issue="b")],
    ],
)
def test_validate_scope_rejects_malformed_duplicate_or_overlapping_edits(bad_edits) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(mode="focused", edits=bad_edits, verify={"auth": "recheck"}))


def test_validate_scope_rejects_empty_plan_and_unverified_feature_edit() -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(mode="focused", edits=[], verify={}))
    with pytest.raises(ValueError):
        validate_scope(_scope(mode="focused", edits=[_edit(path=AUTH_REQ)], verify={}))
    with pytest.raises(ValueError):
        validate_scope(
            _scope(mode="focused", edits=[_edit(path=AUTH_REQ)], verify={"export": "only"}),
            feature_dirs=DIRS,
        )


@pytest.mark.parametrize(
    ("edits", "verify"),
    [
        ([], {"auth": "recheck"}),
        ([_edit(path="spec/용어.md")], {"auth": "recheck"}),
        ([_edit(path="spec/Outline.md")], {}),
        ([_edit(path=AUTH_REQ), _edit(path=EXPORT_REQ)], {"auth": "a", "export": "b"}),
        ([_edit(path=AUTH_REQ)], {}),
        ([_edit(path=AUTH_REQ)], {"export": "wrong"}),
        ([_edit(path=AUTH_REQ)], {"auth": "ok", "export": "extra"}),
    ],
)
def test_validate_scope_rejects_wrong_micro_shape(edits, verify) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(mode="micro", edits=edits, verify=verify), feature_dirs=DIRS)


def test_check_text_scope_allows_ordinary_inline_edits_and_noop() -> None:
    before = "# REQ-1: Login\n- AC-1-1: old text\n  - Verify: old cmd\n끝\n"
    edits = [_edit(path=AUTH_REQ, start=2, end=3)]

    check_text_scope(before, before, edits)
    check_text_scope(before, "# REQ-1: Login\n- AC-1-1: new text\n  - Verify: new cmd\n끝\n", edits)
    check_text_scope(
        before,
        "# REQ-1: Login\n- AC-1-1: new\n  - Verify: cmd\n- AC-1-2: more\n  - Verify: cmd2\n끝\n",
        edits,
    )
    check_text_scope(before, "# REQ-1: Login\n끝\n", edits)


def test_check_text_scope_allows_multiple_disjoint_and_adjacent_spans() -> None:
    before = "L1\nL2\nL3\nL4\nL5\nL6\n"
    disjoint = [
        _edit(path="spec/Outline.md", start=5, end=5, issue="second"),
        _edit(path="spec/Outline.md", start=2, end=2, issue="first"),
    ]
    check_text_scope(before, "L1\nL2-a\nL2-b\nL3\nL4\nL5-new\nL6\n", disjoint)
    adjacent = [
        _edit(path="spec/Outline.md", start=2, end=3, issue="a"),
        _edit(path="spec/Outline.md", start=4, end=4, issue="b"),
    ]
    check_text_scope(before, "L1\nMERGED\nL5\nL6\n", adjacent)


def test_check_text_scope_preserves_arbitrary_unchanged_text() -> None:
    before = "헤더  \r\n본문\u2028유지\r\n수정 대상\r\n끝\r내용"
    edits = [_edit(path="spec/용어.md", start=3, end=3)]
    check_text_scope(before, "헤더  \r\n본문\u2028유지\r\n바뀐 내용\r\n끝\r내용", edits)
    with pytest.raises(ValueError):
        check_text_scope(before, "헤더  \n본문\u2028유지\r\n바뀐 내용\r\n끝\r내용", edits)


def test_check_text_scope_empty_edits_requires_identical_text() -> None:
    check_text_scope("same\ntext\n", "same\ntext\n", [])
    check_text_scope("", "", [])
    with pytest.raises(ValueError):
        check_text_scope("same\ntext\n", "changed\ntext\n", [])


@pytest.mark.parametrize(
    ("before", "edits", "after"),
    [
        ("L1\nL2\nL3\nL4\n", [_edit(start=2, end=3)], "L3\nL4\n"),
        ("L1\nL2\nL3\nL4\n", [_edit(start=2, end=3)], "L1\nL2\n"),
        ("L1\nL2\nL3\nL4\nL5\n", [_edit(start=2, end=2), _edit(start=4, end=4)], "L1\nNEW\nL5\n"),
        ("---\ntarget\n---\nkeep\n", [_edit(start=2, end=2)], "---\nkeep\n"),
        ("A\nA\nA\nB\n", [_edit(start=2, end=2)], "A\nB\n"),
        ("L1\nL2\nL3\n", [_edit(start=2, end=2)], "L1\nL2L3\n"),
        ("L1\nL2", [_edit(start=2, end=2)], "L1"),
        ("L1\nL2\n", [_edit(start=1, end=1)], "L1-new\nL2"),
    ],
)
def test_check_text_scope_rejects_boundary_violations(before, edits, after) -> None:
    with pytest.raises(ValueError):
        check_text_scope(before, after, edits)


def test_check_text_scope_rejects_mixed_path_edits() -> None:
    with pytest.raises(ValueError):
        check_text_scope(
            "a\nb\n",
            "a\nb\n",
            [_edit(path="spec/Outline.md", start=1, end=1), _edit(path="spec/용어.md", start=2, end=2)],
        )


@pytest.mark.parametrize("shared_path", ["spec/Outline.md", "spec/용어.md", "spec/외부-규칙.md"])
def test_validate_scope_accepts_shared_paths_in_focused_and_rejects_in_micro(shared_path: str) -> None:
    assert _parse_spec_path(shared_path) == (shared_path, None)
    focused = validate_scope(_scope(mode="focused", edits=[_edit(path=shared_path)], verify={}))
    assert focused["edits"][0]["path"] == shared_path
    with pytest.raises(ValueError, match="micro scope cannot edit shared"):
        validate_scope(_scope(mode="micro", edits=[_edit(path=shared_path)], verify={"auth": "recheck"}))


@pytest.mark.parametrize("feature_path", [AUTH_DOC, AUTH_REQ, AUTH_RULE])
def test_validate_scope_accepts_four_level_feature_paths_and_maps_fid(feature_path: str) -> None:
    assert _parse_spec_path(feature_path, feature_dirs=DIRS) == (feature_path, "auth")
    res = validate_scope(
        _scope(mode="micro", edits=[_edit(path=feature_path, start=1, end=2)], verify={"auth": "check"}),
        feature_dirs=DIRS,
    )
    assert res["edits"][0]["path"] == feature_path
    assert res["verify"] == {"auth": "check"}


def test_validate_scope_multi_file_same_feature_with_layout() -> None:
    docs = spec_tree(
        {"auth": (1, 10, "# REQ-1: 로그인\n- AC-1-1: 된다.\n  - Verify: 확인.\n"),
         "export": (11, 20, "# REQ-11: 저장\n- AC-11-1: 된다.\n  - Verify: 확인.\n")},
        names={"auth": "인증", "export": "내보내기"},
    )
    layout = spec_layout.parse({k: v.encode() for k, v in docs.items()})
    edits = [
        _edit(path=AUTH_DOC, start=1, end=2, issue="update doc"),
        _edit(path=AUTH_REQ, start=3, end=4, issue="fix ac"),
        _edit(path=AUTH_RULE, start=2, end=3, issue="fix rule"),
    ]
    res = validate_scope(_scope(mode="micro", edits=edits, verify={"auth": "all auth files"}), layout=layout)
    assert [e["path"] for e in res["edits"]] == [e["path"] for e in edits]
    with pytest.raises(ValueError, match="missing auth"):
        validate_scope(_scope(mode="focused", edits=[edits[2]], verify={}), layout=layout)
