"""Tests for pure bounded Scope validation and exact line-span enforcement."""

from __future__ import annotations

import copy
import pytest

from productforge.spec_boundary import _parse_spec_path, check_text_scope, validate_scope

BASE = "a1b2c3d4e5f6" * 3 + "1234"


def _edit(path: str = "spec/features/auth/requirements.md", start: int = 2, end: int = 4, issue: str = "fix ac") -> dict:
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


# --------------------------------------------------------------------------- validate_scope: valid


def test_validate_scope_normalizes_and_copies() -> None:
    raw = {
        "mode": "focused",
        "base_commit": BASE.upper(),
        "edits": [
            {"path": "spec/ontology.md", "start": 10, "end": 12, "issue": "  clarify term  "},
            {"path": "spec/features/save-note/requirements.md", "start": 1, "end": 1, "issue": "fix verify"},
        ],
        "verify": {"save-note": "  edited feature  ", "export": "contract impact"},
    }
    snapshot = copy.deepcopy(raw)
    result = validate_scope(raw)

    assert raw == snapshot
    assert result == {
        "mode": "focused",
        "base_commit": BASE,
        "edits": [
            {"path": "spec/ontology.md", "start": 10, "end": 12, "issue": "clarify term"},
            {"path": "spec/features/save-note/requirements.md", "start": 1, "end": 1, "issue": "fix verify"},
        ],
        "verify": {"save-note": "edited feature", "export": "contract impact"},
    }

    result["edits"][0]["start"] = 999
    result["verify"]["extra"] = "mutated"
    assert raw["edits"][0]["start"] == 10
    assert "extra" not in raw["verify"]


def test_validate_scope_focused_allows_verify_only_and_shared_only() -> None:
    verify_only = validate_scope(_scope(mode="focused", edits=[], verify={"auth": "reverify"}))
    assert verify_only["edits"] == []
    assert verify_only["verify"] == {"auth": "reverify"}

    for shared in ("spec/index.md", "spec/contracts/index.md", "spec/ontology.md"):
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
                _edit(path="spec/features/auth/requirements.md", start=12, end=15, issue="second"),
                _edit(path="spec/features/auth/requirements.md", start=3, end=5, issue="first"),
            ],
            verify={"auth": "micro check"},
        )
    )
    assert len(result["edits"]) == 2
    assert result["verify"] == {"auth": "micro check"}


def test_validate_scope_allows_adjacent_non_overlapping_and_cross_file_same_lines() -> None:
    result = validate_scope(
        _scope(
            mode="focused",
            edits=[
                _edit(path="spec/features/auth/requirements.md", start=2, end=3, issue="part 1"),
                _edit(path="spec/features/auth/requirements.md", start=4, end=5, issue="part 2"),
                _edit(path="spec/contracts/index.md", start=2, end=3, issue="shared"),
            ],
            verify={"auth": "edited"},
        )
    )
    assert len(result["edits"]) == 3


# --------------------------------------------------------------------------- validate_scope: invalid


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
    [
        "",
        "a" * 39,
        "a" * 41,
        "g" * 40,
        f"sha256:{BASE}",
        f" {BASE}",
        f"{BASE}\n",
        None,
        123,
    ],
)
def test_validate_scope_rejects_bad_commit(bad_commit) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(base_commit=bad_commit))


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        " ",
        "index.md",
        "contracts.md",
        "ontology.md",
        "features/auth.md",
        "./spec/index.md",
        "spec/./index.md",
        "spec//index.md",
        "spec/../spec/index.md",
        "/spec/index.md",
        "spec/index.md/",
        "spec\\index.md",
        "spec/index.md\x00",
        "spec/index.md\n",
        "spec/other.md",
        "spec/README.md",
        "brief.md",
        "STATUS.md",
        "spec/features//index.md",
        "spec/features/Auth/index.md",
        "spec/features/a_b/index.md",
        "spec/features/a--b/index.md",
        "spec/features/-a/index.md",
        "spec/features/1a/index.md",
        "spec/features/a/b.md",
        "spec/features/auth/index.txt",
        "spec/features/auth.md",
        "spec/contracts.md",
        None,
        42,
    ],
)
def test_validate_scope_rejects_unsafe_or_disallowed_paths(bad_path) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[_edit(path=bad_path)], verify={"auth": "r"}))


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (0, 1),
        (-1, 2),
        (3, 2),
        (True, 2),
        (1, False),
        (1.0, 2),
        ("1", 2),
        (None, 2),
    ],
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
        [{"path": "spec/index.md", "start": 1, "end": 2}],
        [{"path": "spec/index.md", "start": 1, "end": 2, "issue": "x", "extra": 1}],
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
        validate_scope(_scope(mode="focused", edits=[_edit(path="spec/features/auth/requirements.md")], verify={}))
    with pytest.raises(ValueError):
        validate_scope(
            _scope(mode="focused", edits=[_edit(path="spec/features/auth/requirements.md")], verify={"export": "only"})
        )


@pytest.mark.parametrize(
    ("edits", "verify"),
    [
        ([], {"auth": "recheck"}),
        ([_edit(path="spec/contracts/index.md")], {"auth": "recheck"}),
        ([_edit(path="spec/index.md")], {}),
        ([_edit(path="spec/features/auth/requirements.md"), _edit(path="spec/features/export/requirements.md")], {"auth": "a", "export": "b"}),
        ([_edit(path="spec/features/auth/requirements.md")], {}),
        ([_edit(path="spec/features/auth/requirements.md")], {"export": "wrong"}),
        ([_edit(path="spec/features/auth/requirements.md")], {"auth": "ok", "export": "extra"}),
    ],
)
def test_validate_scope_rejects_wrong_micro_shape(edits, verify) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(mode="micro", edits=edits, verify=verify))


# --------------------------------------------------------------------------- check_text_scope: valid


def test_check_text_scope_allows_ordinary_inline_edits_and_noop() -> None:
    before = "## REQ-1: Login\n- AC-1-1: old text\n  - Verify: old cmd\n## REQ-2: Logout\n"
    edits = [_edit(path="spec/features/auth/requirements.md", start=2, end=3)]

    check_text_scope(before, before, edits)

    replaced = "## REQ-1: Login\n- AC-1-1: new text\n  - Verify: new cmd\n## REQ-2: Logout\n"
    check_text_scope(before, replaced, edits)

    expanded = (
        "## REQ-1: Login\n"
        "- AC-1-1: new text\n"
        "  - Verify: new cmd\n"
        "- AC-1-2: second ac\n"
        "  - Verify: second cmd\n"
        "## REQ-2: Logout\n"
    )
    check_text_scope(before, expanded, edits)

    shrunk = "## REQ-1: Login\n## REQ-2: Logout\n"
    check_text_scope(before, shrunk, edits)


def test_check_text_scope_allows_multiple_disjoint_and_adjacent_spans() -> None:
    before = "L1\nL2\nL3\nL4\nL5\nL6\n"
    disjoint = [
        _edit(path="spec/index.md", start=5, end=5, issue="second"),
        _edit(path="spec/index.md", start=2, end=2, issue="first"),
    ]
    check_text_scope(before, "L1\nL2-a\nL2-b\nL3\nL4\nL5-new\nL6\n", disjoint)

    adjacent = [
        _edit(path="spec/index.md", start=2, end=3, issue="a"),
        _edit(path="spec/index.md", start=4, end=4, issue="b"),
    ]
    check_text_scope(before, "L1\nMERGED\nL5\nL6\n", adjacent)


def test_check_text_scope_allows_start_end_and_full_file_spans() -> None:
    before = "first\nmiddle\nlast\n"
    check_text_scope(before, "FIRST\nmiddle\nlast\n", [_edit(start=1, end=1)])
    check_text_scope(before, "first\nmiddle\nLAST\n", [_edit(start=3, end=3)])
    check_text_scope(before, "completely-new", [_edit(start=1, end=3)])


def test_check_text_scope_preserves_arbitrary_unchanged_text() -> None:
    # CRLF, lone CR, unicode line separator U+2028, Hangul, trailing spaces, no final LF.
    before = "헤더  \r\n본문\u2028유지\r\n수정 대상\r\n끝\r내용"
    edits = [_edit(path="spec/ontology.md", start=3, end=3)]

    after_valid = "헤더  \r\n본문\u2028유지\r\n바뀐 내용\r\n끝\r내용"
    check_text_scope(before, after_valid, edits)

    # Changing CRLF to LF on unchanged line 1 must fail.
    after_crlf_changed = "헤더  \n본문\u2028유지\r\n바뀐 내용\r\n끝\r내용"
    with pytest.raises(ValueError):
        check_text_scope(before, after_crlf_changed, edits)


def test_check_text_scope_empty_edits_requires_identical_text() -> None:
    check_text_scope("same\ntext\n", "same\ntext\n", [])
    check_text_scope("", "", [])
    with pytest.raises(ValueError):
        check_text_scope("same\ntext\n", "changed\ntext\n", [])


# --------------------------------------------------------------------------- check_text_scope: violations


def test_check_text_scope_rejects_out_of_range_edits() -> None:
    with pytest.raises(ValueError):
        check_text_scope("a\nb\n", "a\nb\n", [_edit(start=2, end=3)])
    with pytest.raises(ValueError):
        check_text_scope("", "", [_edit(start=1, end=1)])


def test_check_text_scope_rejects_unauthorized_line_same_file() -> None:
    before = (
        "## REQ-1: Login\n"
        "- AC-1-1: old\n"
        "  - Verify: cmd1\n"
        "## REQ-2: Logout\n"
        "- AC-2-1: keep\n"
        "  - Verify: cmd2\n"
    )
    edits = [_edit(path="spec/features/auth/requirements.md", start=2, end=3)]

    # Unauthorized modification in REQ-2 of the same file.
    after_req2 = (
        "## REQ-1: Login\n"
        "- AC-1-1: new\n"
        "  - Verify: cmd1\n"
        "## REQ-2: Logout\n"
        "- AC-2-1: TAMPERED\n"
        "  - Verify: cmd2\n"
    )
    with pytest.raises(ValueError):
        check_text_scope(before, after_req2, edits)

    # Unauthorized insertion in protected header before REQ-1.
    after_insert_before = "INTRUDER\n" + before
    with pytest.raises(ValueError):
        check_text_scope(before, after_insert_before, edits)

    # Unauthorized insertion at EOF after REQ-2.
    after_insert_after = before + "INTRUDER\n"
    with pytest.raises(ValueError):
        check_text_scope(before, after_insert_after, edits)


@pytest.mark.parametrize(
    ("before", "edits", "after"),
    [
        # Delete crossing start boundary (deletes line 1 and line 2 when only 2..3 allowed).
        ("L1\nL2\nL3\nL4\n", [_edit(start=2, end=3)], "L3\nL4\n"),
        # Delete crossing end boundary (deletes line 3 and line 4).
        ("L1\nL2\nL3\nL4\n", [_edit(start=2, end=3)], "L1\nL2\n"),
        # Replace crossing boundary across protected middle gap (lines 2..4 collapsed).
        ("L1\nL2\nL3\nL4\nL5\n", [_edit(start=2, end=2), _edit(start=4, end=4)], "L1\nNEW\nL5\n"),
        # Insert inside protected middle gap.
        ("L1\nL2\nL3\nL4\nL5\n", [_edit(start=2, end=2), _edit(start=5, end=5)], "L1\nL2\nL3\nBAD\nL4\nL5\n"),
    ],
)
def test_check_text_scope_rejects_insert_delete_crossing_boundary(before, edits, after) -> None:
    with pytest.raises(ValueError):
        check_text_scope(before, after, edits)


@pytest.mark.parametrize(
    ("before", "edits", "after"),
    [
        # Two identical '---' boundaries collapse into one '---'.
        ("---\ntarget\n---\nkeep\n", [_edit(start=2, end=2)], "---\nkeep\n"),
        # Overlapping prefix/suffix palindrome collapses middle 'A' and boundary 'B'.
        ("A\nB\nA\nB\nA\n", [_edit(start=3, end=3)], "A\nB\nA\n"),
        # Duplicate 'A' collapses so one protected 'A' is lost.
        ("A\nA\nA\nB\n", [_edit(start=2, end=2)], "A\nB\n"),
        # Newline collapse merges allowed line 2 into protected line 3.
        ("L1\nL2\nL3\n", [_edit(start=2, end=2)], "L1\nL2L3\n"),
        # Newline collapse merges protected line 1 into allowed line 2.
        ("L1\nL2\nL3\n", [_edit(start=2, end=2)], "L1L2\nL3\n"),
        # Deleting line 2 without trailing newline must not strip line 1's newline.
        ("L1\nL2", [_edit(start=2, end=2)], "L1"),
        # Editing line 1 must not strip trailing newline from protected line 2.
        ("L1\nL2\n", [_edit(start=1, end=1)], "L1-new\nL2"),
        # Duplicate separator in suffix must not mask deleted middle separator gap.
        ("keep0\nX\nSEP\nY\nSEP\nkeep2\n", [_edit(start=2, end=2), _edit(start=4, end=4)], "keep0\nX2\nSEP\nkeep2\n"),
    ],
)
def test_check_text_scope_rejects_collapsed_boundary_weirdness(before, edits, after) -> None:
    with pytest.raises(ValueError):
        check_text_scope(before, after, edits)


def test_check_text_scope_rejects_malformed_or_mixed_path_edits() -> None:
    with pytest.raises(ValueError):
        check_text_scope(
            "a\nb\n",
            "a\nb\n",
            [_edit(path="spec/index.md", start=1, end=1), _edit(path="spec/contracts/index.md", start=2, end=2)],
        )
    with pytest.raises(ValueError):
        check_text_scope(
            "a\nb\n",
            "a\nb\n",
            [_edit(start=1, end=2), _edit(start=2, end=2)],
        )
    with pytest.raises(ValueError):
        check_text_scope(b"a\n", "a\n", [])  # type: ignore[arg-type]


# --------------------------------------------------------------------------- spec tree paths


@pytest.mark.parametrize(
    "shared_path",
    [
        "spec/index.md",
        "spec/map.md",
        "spec/choices.md",
        "spec/ontology.md",
        "spec/contracts/index.md",
        "spec/contracts/auth-rules.md",
        "spec/background/sources.md",
        "spec/background/flow-v2.md",
    ],
)
def test_validate_scope_accepts_shared_paths_in_focused_and_rejects_in_micro(
    shared_path: str,
) -> None:
    assert _parse_spec_path(shared_path) == (shared_path, None)
    focused = validate_scope(_scope(mode="focused", edits=[_edit(path=shared_path)], verify={}))
    assert focused["edits"][0]["path"] == shared_path
    with pytest.raises(ValueError, match="micro scope cannot edit shared"):
        validate_scope(_scope(mode="micro", edits=[_edit(path=shared_path)], verify={"auth": "recheck"}))


@pytest.mark.parametrize(
    ("feature_path", "expected_fid"),
    [
        ("spec/features/auth/index.md", "auth"),
        ("spec/features/auth/requirements.md", "auth"),
        ("spec/features/auth/details/limits.md", "auth"),
        ("spec/features/save-note/details/edge-cases.md", "save-note"),
    ],
)
def test_validate_scope_accepts_feature_paths_and_maps_fid(
    feature_path: str, expected_fid: str
) -> None:
    assert _parse_spec_path(feature_path) == (feature_path, expected_fid)
    res = validate_scope(
        _scope(
            mode="micro",
            edits=[_edit(path=feature_path, start=1, end=2)],
            verify={expected_fid: "check overview"},
        )
    )
    assert res["edits"][0]["path"] == feature_path
    assert res["verify"] == {expected_fid: "check overview"}


def test_validate_scope_multi_file_same_feature_in_micro_and_unverified_rejected() -> None:
    edits = [
        _edit(path="spec/features/auth/index.md", start=1, end=2, issue="update overview"),
        _edit(path="spec/features/auth/requirements.md", start=3, end=4, issue="fix ac"),
        _edit(path="spec/features/auth/details/limits.md", start=2, end=3, issue="fix limit"),
    ]
    res = validate_scope(_scope(mode="micro", edits=edits, verify={"auth": "all auth files"}))
    assert [e["path"] for e in res["edits"]] == [e["path"] for e in edits]

    with pytest.raises(ValueError, match="missing auth"):
        validate_scope(_scope(mode="focused", edits=[edits[2]], verify={}))

    with pytest.raises(ValueError, match="exactly one feature"):
        validate_scope(
            _scope(
                mode="micro",
                edits=[
                    _edit(path="spec/features/auth/details/limits.md"),
                    _edit(path="spec/features/export/requirements.md"),
                ],
                verify={"auth": "a", "export": "b"},
            )
        )


@pytest.mark.parametrize(
    "bad_path",
    [
        "spec/features/auth/",
        "spec/features/auth/other.md",
        "spec/features/auth/details/.md",
        "spec/features/auth/details/Bad.md",
        "spec/features/auth/details/sub/file.md",
        "spec/contracts/.md",
        "spec/contracts/Bad.md",
        "spec/contracts/sub/rule.md",
        "spec/background/.md",
        "spec/background/sub/note.md",
        "spec/map.md\n",
        "spec/choices.md/",
    ],
)
def test_validate_scope_rejects_disallowed_tree_paths(bad_path: str) -> None:
    with pytest.raises(ValueError):
        validate_scope(_scope(edits=[_edit(path=bad_path)], verify={"auth": "r"}))


def test_check_text_scope_works_on_detail_paths() -> None:
    before = "# 한도\n\n최대 10개\n"
    edits = [_edit(path="spec/features/auth/details/limits.md", start=3, end=3)]
    check_text_scope(before, "# 한도\n\n최대 20개\n", edits)
    with pytest.raises(ValueError):
        check_text_scope(before, "# 바뀜\n\n최대 20개\n", edits)
