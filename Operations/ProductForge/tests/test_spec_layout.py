"""Tests for spec_layout: single authority for four-level spec paths, skeletons and legacy mapping."""

from __future__ import annotations

import unicodedata
import pytest

from productforge import spec_layout
from spec_tree import req_doc, rule_doc, spec_tree, write_spec


def test_classify_four_level_paths_and_rejects_bad_chars_and_nfd():
    assert spec_layout.classify("Outline.md").kind == "outline"
    assert spec_layout.classify("용어.md").kind == "terms"
    assert spec_layout.classify("외부-규칙.md").kind == "external"
    f = spec_layout.classify("features/1-기록-받기/1-기록-받기.md")
    assert f is not None and f.kind == "feature" and f.feature_number == 1 and f.feature_dir == "features/1-기록-받기"
    r = spec_layout.classify("features/1-기록-받기/REQ-3-사서함-읽기.md")
    assert r is not None and r.kind == "req" and r.req_id == "REQ-3" and r.req_number == 3
    g = spec_layout.classify("features/1-기록-받기/기준/기준-1-02-오류-코드.md")
    assert g is not None and g.kind == "rule" and g.rule_id == "기준-1-02" and g.rule_number == 2

    # Mismatched feature number in 기준 is rejected.
    assert spec_layout.classify("features/1-기록-받기/기준/기준-2-01-다른-기능.md") is None
    # Non-NFC Hangul is rejected.
    nfd = unicodedata.normalize("NFD", "features/1-기록-받기/1-기록-받기.md")
    assert spec_layout.classify(nfd) is None
    assert "Unicode NFC" in (spec_layout.path_error(nfd) or "")
    # Disallowed punctuation or spaces are rejected.
    for bad in (
        "features/1-기록 받기/1-기록 받기.md",
        "features/1-기록_받기/1-기록_받기.md",
        "features/1-기록-받기/REQ-0-영번.md",
        "features/1-기록-받기/other.md",
        "other.md",
    ):
        assert spec_layout.classify(bad) is None
        assert spec_layout.path_error(bad) is not None


def test_parse_layout_and_day1_skeletons(tmp_path):
    docs = spec_tree({"alpha": (1, 20, "# REQ-1: 저장\n- AC-1-1: 저장한다.\n  - Verify: 확인한다.\n")},
                     names={"alpha": "기록-받기"})
    # Remove the feature document to simulate Outline before skeletons are created.
    fdoc = "features/1-기록-받기/1-기록-받기.md"
    docs_only_outline = {
        "Outline.md": docs["Outline.md"],
        "용어.md": docs["용어.md"],
    }
    write_spec(tmp_path, docs_only_outline)
    created = spec_layout.ensure_feature_skeletons(tmp_path)
    assert created == [fdoc]
    text = (tmp_path / "spec" / fdoc).read_text(encoding="utf-8")
    assert "tags: [층/기능]" in text and "요구사항: 아직 없음" in text and "# 1. 기록-받기" in text
    layout = spec_layout.from_project_dir(tmp_path)
    assert len(layout.features) == 1
    assert layout.features[0].number == 1 and layout.features[0].document == fdoc
    assert spec_layout.layout_failures(
        [(p.relative_to(tmp_path / "spec").as_posix(), p.read_bytes())
         for p in sorted((tmp_path / "spec").rglob("*.md"))]
    ) == []


def test_sliced_untouched_skeleton_says_existing_behavior_stays(tmp_path):
    docs = spec_tree(
        {"alpha": (1, 20, "# REQ-1: 저장\n- AC-1-1: 저장한다.\n  - Verify: 확인한다.\n"),
         "beta": (21, 40, "")},
        names={"alpha": "기록-받기", "beta": "검토"},
        authorities={"alpha": "specs", "beta": "target"},
    )
    write_spec(tmp_path, docs)
    layout = spec_layout.from_project_dir(tmp_path)
    assert layout.sliced is True
    assert layout.untouched_target_features() == {"beta"}
    assert "기존 동작을 그대로 유지합니다." in (tmp_path / "spec" / layout.feature_doc("beta")).read_text(encoding="utf-8")


def test_legacy_cycle_id_and_path_mapping():
    docs = spec_tree(
        {
            "mailbox-intake": (1, 20, "# REQ-1: 읽기\n- AC-1-1: 읽는다.\n  - Verify: 확인.\n"),
            "release-review": (61, 80, "# REQ-61: 검토\n- AC-61-1: 검토한다.\n  - Verify: 확인.\n"),
        },
        names={"mailbox-intake": "기록-받기", "release-review": "검토와-공개"},
    )
    docs["features/2-검토와-공개/기준/기준-2-05-승인-상태.md"] = rule_doc("기준-2-05", "승인 상태", "승인 상태를 구분한다.")
    docs["features/2-검토와-공개/2-검토와-공개.md"] += "\n- [기준-2-05](기준/기준-2-05-승인-상태.md)\n"
    raw = {k: v.encode("utf-8") for k, v in docs.items()}
    layout = spec_layout.parse(raw)

    other = "features/2-검토와-공개/기준/기준-2-06-재검토.md"
    raw[other] = rule_doc("기준-2-06", "재검토", "다시 검토한다.").encode()
    layout = spec_layout.parse(raw)
    facts = "spec/features/release-review/facts.md"
    row = {"path": facts, "feature": "release-review", "requirement": "REQ-61"}
    changes = spec_layout.map_legacy_direction(layout, {"authority": {}, "references": [], "changes": [
        {**row, "action": "F-5와 F-6을 고친다. mailbox-intake/F-15에 링크한다."},
        {**row, "action": "다음 빈 번호로 기준을 추가한다."},
    ]}, files=raw)["changes"]
    assert [item["path"] for item in changes] == [
        "spec/features/2-검토와-공개/기준/기준-2-05-승인-상태.md", f"spec/{other}",
        "spec/features/2-검토와-공개/2-검토와-공개.md",
    ]
    assert all(item["requirement"] == "none" for item in changes)
    # Legacy feature path with F-5 heading maps to the exact 기준 file.
    legacy_feat_path = "spec/features/release-review/legacy.md"
    assert spec_layout.map_legacy_path(layout, legacy_feat_path, heading="F-5", files=raw) == (
        "spec/features/2-검토와-공개/기준/기준-2-05-승인-상태.md"
    )
    assert spec_layout.map_legacy_path(layout, legacy_feat_path, requirement="REQ-61", files=raw) == (
        "spec/features/2-검토와-공개/REQ-61-검토.md"
    )
    # Dropped top-level path stays unmapped so obsolete_directions closes it.
    assert spec_layout.map_legacy_path(layout, "spec/old-dir/scope.md", files=raw) == "spec/old-dir/scope.md"
