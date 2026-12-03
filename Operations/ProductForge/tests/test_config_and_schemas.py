"""Tests for ProductForge runtime binding, paths, and node schemas."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from productforge.config import (
    executors_path,
    load_runtime_binding,
    notify_route_path,
    notify_runtime_dir,
    operation_root,
    outbox_path,
    prompts_dir,
    repo_root,
    results_dir,
    runtime_binding_path,
    state_root,
    validate_project_id,
    validate_workflow_id,
)
from productforge.schemas import load_and_validate_result, schema_json, validate_node_result
from productforge.worker import parse_args


def test_paths_derived_from_package_location() -> None:
    op_root = operation_root()
    root = repo_root()
    assert op_root.name == "ProductForge"
    assert op_root.parent.name == "Operations"
    assert op_root == root / "Operations" / "ProductForge"
    assert runtime_binding_path() == op_root / "config" / "runtime-binding.json"
    assert executors_path() == op_root / "config" / "executors.json"
    assert state_root(root) == root / "States" / "Operations" / "productforge"
    assert outbox_path(root) == root / "States" / "Operations" / "productforge" / "outbox.jsonl"
    assert notify_route_path(root) == root / "States" / "Operations" / "productforge" / "notify.json"
    assert notify_runtime_dir(root) == root / "Runtimes" / "Notify-runtime"
    assert prompts_dir("wf-1", root) == root / "States" / "Operations" / "productforge" / "runs" / "wf-1" / "prompts"
    assert results_dir("wf-1", root) == root / "States" / "Operations" / "productforge" / "runs" / "wf-1" / "results"


def test_runtime_binding_and_worker_defaults(tmp_path: Path) -> None:
    binding = load_runtime_binding()
    assert binding.address == "127.0.0.1:7233"
    assert binding.namespace == "productforge"
    assert binding.task_queue == "productforge"
    assert binding.checkpointer == "in_memory"
    assert binding.packages == {
        "temporalio": "1.37.0",
        "temporalio-langgraph": "1.0.0",
        "langgraph": "1.2.24",
        "langchain-core": "1.8.5",
    }

    args = parse_args([], binding=binding)
    assert args.address == "127.0.0.1:7233"
    assert args.namespace == "productforge"
    assert args.task_queue == "productforge"

    override = parse_args(["--address", "127.0.0.1:17233", "--namespace", "test-ns", "--task-queue", "tq-1"])
    assert override.address == "127.0.0.1:17233"
    assert override.namespace == "test-ns"
    assert override.task_queue == "tq-1"

    bad_binding = tmp_path / "bad-binding.json"
    bad_binding.write_text(
        json.dumps(
            {
                "temporal": {"address": "127.0.0.1:7233", "namespace": "productforge"},
                "task_queue": "productforge",
                "checkpointer": "postgres",
                "packages": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="in_memory"):
        load_runtime_binding(bad_binding)


def test_id_validation() -> None:
    assert validate_project_id("atlas") == "atlas"
    assert validate_project_id("demo-app-2") == "demo-app-2"
    for bad in ("", "main", "wt", "../etc", "BadName", "a/b"):
        with pytest.raises(ValueError):
            validate_project_id(bad)

    assert validate_workflow_id("pf-demo-r1") == "pf-demo-r1"
    for bad in ("", ".", "..", "a/b", "a\\b", "bad\x00id"):
        with pytest.raises(ValueError):
            validate_workflow_id(bad)


def test_schema_validation_all_nodes() -> None:
    digest = "sha256:" + hashlib.sha256(b"spec-bytes").hexdigest()

    assert validate_node_result(
        "draft",
        {
            "summary": "핵심 요구사항 초안을 작성했습니다.",
            "files": ["demo/spec/core.md"],
            "needs_human": False,
            "questions": [],
        },
    )["files"] == ["demo/spec/core.md"]

    assert validate_node_result(
        "find_issues",
        {
            "summary": "중요한 모호함을 하나 찾았습니다.",
            "issues": [
                {
                    "id": "ISS-1",
                    "severity": "high",
                    "requirement": "REQ-1",
                    "text": "Missing error exit code",
                    "needs_human": False,
                }
            ],
        },
    )["issues"][0]["id"] == "ISS-1"

    assert validate_node_result(
        "revise",
        {
            "summary": "오류 종료 동작을 명확히 했습니다.",
            "files": ["demo/spec/core.md"],
            "addressed": ["ISS-1"],
            "needs_human": False,
            "questions": [],
        },
    )["addressed"] == ["ISS-1"]

    assert validate_node_result(
        "review",
        {
            "summary": "모든 기준이 완전하며 검증 가능합니다.",
            "verdict": "pass",
            "findings": [],
            "needs_human": False,
        },
    )["verdict"] == "pass"

    assert validate_node_result(
        "macro_review",
        {
            "summary": "통합 명세에 모순이 없습니다.",
            "verdict": "pass",
            "digest": digest,
            "findings": [],
        },
        expected_digest=digest,
    )["digest"] == digest

    # Schema JSON renders cleanly for prompts.
    for node in ("draft", "find_issues", "revise", "review", "macro_review"):
        parsed = json.loads(schema_json(node))
        assert parsed["type"] == "object"


def test_schema_validation_rejects_bad_payloads() -> None:
    fake_hash = hashlib.sha256(b"nope").hexdigest()
    # Prose summary must not be a hash.
    with pytest.raises(ValueError, match="plain prose"):
        validate_node_result(
            "find_issues",
            {"summary": f"sha256:{fake_hash}", "issues": []},
        )

    # needs_human=True on draft requires at least one question.
    with pytest.raises(ValueError, match="at least one question"):
        validate_node_result(
            "draft",
            {"summary": "사용자 답변이 필요합니다.", "files": [], "needs_human": True, "questions": []},
        )

    # Invalid severity enum.
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result(
            "find_issues",
            {
                "summary": "문제 심각도를 확인했습니다.",
                "issues": [
                    {
                        "id": "ISS-1",
                        "severity": "blocker",
                        "requirement": "REQ-1",
                        "text": "x",
                        "needs_human": False,
                    }
                ],
            },
        )

    # Extra unknown property rejected.
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result(
            "review",
            {
                "summary": "검토 결과를 작성했습니다.",
                "verdict": "pass",
                "findings": [],
                "needs_human": False,
                "digest": "not-allowed",
            },
        )

    # macro_review digest mismatch rejected.
    d1 = "sha256:" + "a" * 64
    d2 = "sha256:" + "b" * 64
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_node_result(
            "macro_review",
            {"summary": "명세가 변경되었습니다.", "verdict": "pass", "digest": d1, "findings": []},
            expected_digest=d2,
        )


def test_load_and_validate_writer_scope_enforcement(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    spec_file = wt / "demo" / "spec" / "core.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("## REQ-1: Core\n", encoding="utf-8")

    res_file = tmp_path / "draft_r1.json"
    res_file.write_text(
        json.dumps(
            {
                "summary": "핵심 초안을 작성했습니다.",
                "files": [str(spec_file)],
                "needs_human": False,
                "questions": [],
            }
        ),
        encoding="utf-8",
    )
    data, err = load_and_validate_result("draft", res_file, worktree=wt, project="demo")
    assert err is None
    assert data is not None
    assert data["files"] == ["demo/spec/core.md"]

    # Out-of-scope file under questions/ must be rejected.
    bad_file = wt / "demo" / "questions" / "Q-1.md"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("bad", encoding="utf-8")
    res_file.write_text(
        json.dumps(
            {
                "summary": "질문 파일을 작성했습니다.",
                "files": ["demo/questions/Q-1.md"],
                "needs_human": False,
                "questions": [],
            }
        ),
        encoding="utf-8",
    )
    data, err = load_and_validate_result("draft", res_file, worktree=wt, project="demo")
    assert data is None
    assert err is not None and "outside allowed directory" in err


@pytest.mark.parametrize("node,extra", [
    ("draft", {"files": [], "needs_human": False, "questions": []}),
    ("find_issues", {"issues": []}),
    ("revise", {"files": [], "addressed": [], "needs_human": False, "questions": []}),
    ("review", {"verdict": "pass", "findings": [], "needs_human": False}),
    ("macro_review", {"verdict": "pass", "findings": [], "digest": "sha256:" + "a" * 64}),
    ("outline", {"files": [], "needs_human": False, "questions": [], "directives_applied": [], "proposals": []}),
    ("detail", {"files": [], "needs_human": False, "questions": [], "outline_proposals": []}),
    ("feature_issues", {"issues": []}),
    ("feature_revise", {"files": [], "addressed": [], "needs_human": False, "questions": []}),
    ("fix", {"files": [], "addressed": [], "needs_human": False, "questions": []}),
    ("feature_review", {"verdict": "pass", "findings": [], "needs_human": False, "questions": []}),
    ("integrated_review", {"verdict": "pass", "findings": [], "digest": "sha256:" + "a" * 64}),
])
@pytest.mark.parametrize("summary,valid", [
    ("검토를 마쳤습니다.", True), ("가" * 300, True), ("가" * 301, False),
    ("English only.", False), ("ㄱㅏ", False), ("\uabff", False),
    ("\ud7a4", False), ("\uac00", True), ("\ud7a3", True), ("  \n ", False),
])
def test_shared_summary_requires_hangul_and_at_most_300_characters(node, extra, summary, valid):
    payload = {"summary": summary, **extra}
    if valid:
        assert validate_node_result(node, payload)["summary"] == summary
    else:
        with pytest.raises(ValueError, match="summary"):
            validate_node_result(node, payload)


def test_v2_schema_validation_all_nodes() -> None:
    digest = "sha256:" + hashlib.sha256(b"v2-spec").hexdigest()

    assert validate_node_result(
        "outline",
        {
            "summary": "개요와 기능 지도를 작성했습니다.",
            "files": ["demo/spec/index.md", "demo/spec/ontology.md", "demo/spec/features/search.md"],
            "needs_human": False,
            "questions": [],
            "directives_applied": [
                {"directive": "D-1/D1", "applied": True, "note": "검색 기능 추가"}
            ],
            "proposals": ["인증 기능 분리 제안"],
        },
    )["directives_applied"][0]["directive"] == "D-1/D1"

    assert validate_node_result(
        "outline-fix",
        {
            "summary": "개요 점검 오류를 수정했습니다.",
            "files": ["demo/spec/index.md"],
            "needs_human": False,
            "questions": [],
            "directives_applied": [],
            "proposals": [],
        },
    )["files"] == ["demo/spec/index.md"]

    assert validate_node_result(
        "detail-b1",
        {
            "summary": "검색 기능의 상세 기준을 작성했습니다.",
            "files": ["demo/spec/features/search.md"],
            "needs_human": False,
            "questions": [],
            "outline_proposals": ["공유 에러 코드 표 확장 필요"],
        },
    )["outline_proposals"] == ["공유 에러 코드 표 확장 필요"]

    assert validate_node_result(
        "feature_issues",
        {
            "summary": "누락된 경계 조건을 찾았습니다.",
            "issues": [
                {
                    "id": "ISS-1",
                    "severity": "high",
                    "requirement": "REQ-100",
                    "text": "빈 검색어 처리 기준이 없습니다.",
                    "needs_human": False,
                }
            ],
        },
    )["issues"][0]["requirement"] == "REQ-100"

    for writer_node in ("feature_revise", "fix"):
        assert validate_node_result(
            writer_node,
            {
                "summary": "검색 기능 문서를 보완했습니다.",
                "files": ["demo/spec/features/search.md"],
                "addressed": ["ISS-1"],
                "needs_human": False,
                "questions": [],
            },
        )["addressed"] == ["ISS-1"]

    assert validate_node_result(
        "feature_review",
        {
            "summary": "기능 명세가 검증 기준을 충족합니다.",
            "verdict": "pass",
            "findings": [],
            "needs_human": False,
            "questions": [],
        },
    )["verdict"] == "pass"

    assert validate_node_result(
        "integrated_review",
        {
            "summary": "통합 명세에 교차 충돌이 없습니다.",
            "verdict": "fail",
            "digest": digest,
            "findings": [
                {
                    "level": "outline",
                    "feature": "search",
                    "severity": "high",
                    "requirement": "REQ-100",
                    "text": "공유 계약과 검색 응답 스키마가 불일치합니다.",
                }
            ],
        },
        expected_digest=digest,
    )["findings"][0]["level"] == "outline"

    for node in (
        "outline",
        "detail",
        "feature_issues",
        "feature_revise",
        "fix",
        "feature_review",
        "integrated_review",
    ):
        parsed = json.loads(schema_json(node))
        assert parsed["type"] == "object"

    # Reject bad level enum and digest mismatch on integrated_review.
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result(
            "integrated_review",
            {
                "summary": "잘못된 레벨 값입니다.",
                "verdict": "fail",
                "digest": digest,
                "findings": [
                    {
                        "level": "macro",
                        "feature": "search",
                        "severity": "high",
                        "requirement": "REQ-100",
                        "text": "bad",
                    }
                ],
            },
        )
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_node_result(
            "integrated_review",
            {"summary": "다이제스트 불일치입니다.", "verdict": "pass", "digest": digest, "findings": []},
            expected_digest="sha256:" + "0" * 64,
        )
    # needs_human without questions rejected across v2 nodes.
    for node, payload in [
        ("outline", {"summary": "질문 필요.", "files": [], "needs_human": True, "questions": [], "directives_applied": [], "proposals": []}),
        ("detail", {"summary": "질문 필요.", "files": [], "needs_human": True, "questions": [], "outline_proposals": []}),
        ("feature_revise", {"summary": "질문 필요.", "files": [], "addressed": [], "needs_human": True, "questions": []}),
        ("fix", {"summary": "질문 필요.", "files": [], "addressed": [], "needs_human": True, "questions": []}),
        ("feature_review", {"summary": "질문 필요.", "verdict": "fail", "findings": [], "needs_human": True, "questions": []}),
    ]:
        with pytest.raises(ValueError, match="at least one question"):
            validate_node_result(node, payload)

    # Revision 2 question requirement must match ^(REQ-[1-9][0-9]*|none)$ (impl.md §9.4).
    for valid_req in ("REQ-1", "REQ-100", "none"):
        q = {"requirement": valid_req, "text": "확인 필요", "blocking": True}
        assert validate_node_result(
            "outline",
            {"summary": "질문 있음.", "files": [], "needs_human": True, "questions": [q], "directives_applied": [], "proposals": []},
        )["questions"][0]["requirement"] == valid_req
        assert validate_node_result(
            "feature_issues",
            {"summary": "문제 있음.", "issues": [{"id": "ISS-1", "severity": "high", "requirement": valid_req, "text": "x", "needs_human": True}]},
        )["issues"][0]["requirement"] == valid_req

    for bad_req in ("REQ-0", "REQ-abc", "general", "shared", "NONE", ""):
        q = {"requirement": bad_req, "text": "확인 필요", "blocking": True}
        for node, payload in [
            ("outline", {"summary": "질문 있음.", "files": [], "needs_human": True, "questions": [q], "directives_applied": [], "proposals": []}),
            ("detail", {"summary": "질문 있음.", "files": [], "needs_human": True, "questions": [q], "outline_proposals": []}),
            ("feature_revise", {"summary": "질문 있음.", "files": [], "addressed": [], "needs_human": True, "questions": [q]}),
            ("fix", {"summary": "질문 있음.", "files": [], "addressed": [], "needs_human": True, "questions": [q]}),
            ("feature_review", {"summary": "질문 있음.", "verdict": "fail", "findings": [], "needs_human": True, "questions": [q]}),
            ("feature_issues", {"summary": "문제 있음.", "issues": [{"id": "ISS-1", "severity": "high", "requirement": bad_req, "text": "x", "needs_human": True}]}),
        ]:
            with pytest.raises(ValueError, match="Schema validation failed"):
                validate_node_result(node, payload)


def test_v2_writer_scope_validation(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / "demo" / "spec" / "features").mkdir(parents=True)
    (wt / "demo" / "spec" / "index.md").write_text("# 데모\n", encoding="utf-8")
    (wt / "demo" / "spec" / "ontology.md").write_text("# 용어\n", encoding="utf-8")
    (wt / "demo" / "spec" / "features" / "search.md").write_text("# 검색\n", encoding="utf-8")
    (wt / "demo" / "spec" / "features" / "auth.md").write_text("# 인증\n", encoding="utf-8")
    (wt / "demo" / "questions").mkdir(parents=True)
    (wt / "demo" / "questions" / "Q-1.md").write_text("q\n", encoding="utf-8")

    res_file = tmp_path / "res.json"

    # outline may write spec/** only.
    res_file.write_text(json.dumps({
        "summary": "개요를 작성했습니다.",
        "files": ["demo/spec/index.md", "demo/spec/ontology.md", "demo/spec/features/search.md"],
        "needs_human": False,
        "questions": [],
        "directives_applied": [],
        "proposals": [],
    }), encoding="utf-8")
    data, err = load_and_validate_result("outline", res_file, worktree=wt, project="demo")
    assert err is None and data is not None and len(data["files"]) == 3

    res_file.write_text(json.dumps({
        "summary": "잘못된 경로입니다.",
        "files": ["demo/questions/Q-1.md"],
        "needs_human": False,
        "questions": [],
        "directives_applied": [],
        "proposals": [],
    }), encoding="utf-8")
    data, err = load_and_validate_result("outline", res_file, worktree=wt, project="demo")
    assert data is None and err is not None and "outside allowed directory" in err

    # detail may write spec/features/*.md only (never index.md or ontology.md).
    res_file.write_text(json.dumps({
        "summary": "기능 상세를 작성했습니다.",
        "files": ["demo/spec/features/search.md", "demo/spec/features/auth.md"],
        "needs_human": False,
        "questions": [],
        "outline_proposals": [],
    }), encoding="utf-8")
    data, err = load_and_validate_result("detail", res_file, worktree=wt, project="demo")
    assert err is None and data is not None

    for forbidden in ("demo/spec/index.md", "demo/spec/ontology.md", "demo/questions/Q-1.md"):
        res_file.write_text(json.dumps({
            "summary": "금지된 파일을 적었습니다.",
            "files": [forbidden],
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }), encoding="utf-8")
        data, err = load_and_validate_result("detail", res_file, worktree=wt, project="demo")
        assert data is None and err is not None and "spec/features/*.md" in err

    # feature_revise and fix may write ONLY their own feature file.
    for node in ("feature_revise", "fix"):
        res_file.write_text(json.dumps({
            "summary": "검색 기능을 수정했습니다.",
            "files": ["demo/spec/features/search.md"],
            "addressed": ["ISS-1"],
            "needs_human": False,
            "questions": [],
        }), encoding="utf-8")
        data, err = load_and_validate_result(node, res_file, worktree=wt, project="demo", feature="search")
        assert err is None and data is not None

        res_file.write_text(json.dumps({
            "summary": "다른 기능을 수정했습니다.",
            "files": ["demo/spec/features/auth.md"],
            "addressed": ["ISS-1"],
            "needs_human": False,
            "questions": [],
        }), encoding="utf-8")
        data, err = load_and_validate_result(node, res_file, worktree=wt, project="demo", feature="search")
        assert data is None and err is not None and "demo/spec/features/search.md" in err
