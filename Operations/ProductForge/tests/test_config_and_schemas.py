"""Tests for ProductForge runtime binding, paths, and node schemas."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from operationkit.work import COMPILE_RULES_VERSION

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
from productforge.schemas import NODE_SCHEMAS, load_and_validate_result, schema_json, validate_node_result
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
    assert binding.engine_id == "agentfabric.operation.temporal_langgraph"
    assert binding.compile_rules_version == COMPILE_RULES_VERSION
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


@pytest.mark.parametrize("field", ["engine_id", "compile_rules_version"])
def test_runtime_binding_rejects_mismatched_compile_pin(tmp_path, field):
    raw = json.loads(runtime_binding_path().read_text())
    raw[field] = "0.0.0"
    path = tmp_path / "binding.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match=field):
        load_runtime_binding(path)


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


@pytest.mark.parametrize("node,extra", [
    ("outline", {"files": [], "needs_human": False, "questions": [], "directives_applied": [], "proposals": []}),
    ("detail", {"needs_human": False, "questions": [], "outline_proposals": []}),
    ("find_fix", {"issues": [], "needs_human": False, "questions": []}),
    ("fix", {"needs_human": False, "questions": []}),
    ("feature_review", {"verdict": "pass", "findings": [], "needs_human": False, "questions": []}),
    ("integrated_review", {"verdict": "pass", "findings": [], "digest": "sha256:" + "a" * 64,
                           "directions": [], "previous": []}),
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
        "detail",
        {
            "summary": "검색 기능의 상세 기준을 작성했습니다.",
            "needs_human": False,
            "questions": [],
            "outline_proposals": ["공유 에러 코드 표 확장 필요"],
            "adjustments": [{"directive": "D-3/D1", "status": "not_needed", "reason": "이미 반영됨"}],
            "findings_status": [
                {"feature": "search", "requirement": "REQ-100", "status": "applied", "note": "수정"}
            ],
            "sources": ["src/a.py"],
            "evidence_requests": ["src/b.py"],
        },
    )["outline_proposals"] == ["공유 에러 코드 표 확장 필요"]

    fixed = validate_node_result(
        "find_fix",
        {
            "summary": "누락된 경계 조건을 찾아 고쳤습니다.",
            "issues": [
                {
                    "id": "ISS-1",
                    "severity": "high",
                    "requirement": "REQ-100",
                    "text": "빈 검색어 처리 기준이 없습니다.",
                    "status": "fixed",
                    "evidence": ["src/search.py:10"],
                }
            ],
            "needs_human": False,
            "questions": [],
        },
    )
    assert fixed["issues"][0]["requirement"] == "REQ-100"

    assert validate_node_result(
        "fix",
        {
            "summary": "검색 기능 문서를 보완했습니다.",
            "addressed": ["REQ-100"],
            "needs_human": False,
            "questions": [],
        },
    )["addressed"] == ["REQ-100"]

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
            "directions": [],
            "previous": [],
        },
        expected_digest=digest,
    )["findings"][0]["level"] == "outline"

    for node in (
        "outline",
        "detail",
        "find_fix",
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
                "directions": [],
                "previous": [],
            },
        )
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_node_result(
            "integrated_review",
            {"summary": "다이제스트 불일치입니다.", "verdict": "pass", "digest": digest,
             "findings": [], "directions": [], "previous": []},
            expected_digest="sha256:" + "0" * 64,
        )
    # needs_human without questions rejected across v2 nodes.
    for node, payload in [
        ("outline", {"summary": "질문 필요.", "files": [], "needs_human": True, "questions": [], "directives_applied": [], "proposals": []}),
        ("detail", {"summary": "질문 필요.", "needs_human": True, "questions": [], "outline_proposals": []}),
        ("find_fix", {"summary": "질문 필요.", "issues": [], "needs_human": True, "questions": []}),
        ("fix", {"summary": "질문 필요.", "needs_human": True, "questions": []}),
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
            "find_fix",
            {"summary": "문제 있음.", "needs_human": False, "questions": [],
             "issues": [{"id": "ISS-1", "severity": "high", "requirement": valid_req, "text": "x", "status": "open"}]},
        )["issues"][0]["requirement"] == valid_req

    for bad_req in ("REQ-0", "REQ-abc", "general", "shared", "NONE", ""):
        q = {"requirement": bad_req, "text": "확인 필요", "blocking": True}
        for node, payload in [
            ("outline", {"summary": "질문 있음.", "files": [], "needs_human": True, "questions": [q], "directives_applied": [], "proposals": []}),
            ("detail", {"summary": "질문 있음.", "needs_human": True, "questions": [q], "outline_proposals": []}),
            ("find_fix", {"summary": "질문 있음.", "issues": [], "needs_human": True, "questions": [q]}),
            ("fix", {"summary": "질문 있음.", "needs_human": True, "questions": [q]}),
            ("feature_review", {"summary": "질문 있음.", "verdict": "fail", "findings": [], "needs_human": True, "questions": [q]}),
            ("find_fix", {"summary": "문제 있음.", "needs_human": False, "questions": [],
                          "issues": [{"id": "ISS-1", "severity": "high", "requirement": bad_req, "text": "x", "status": "open"}]}),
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

    # Per-feature nodes run in their own working folder: they declare no files, the commit
    # Activity decides what changed.
    for node in ("detail", "find_fix", "fix"):
        assert "files" not in NODE_SCHEMAS[node]["properties"]
        res_file.write_text(json.dumps({
            "summary": "범위를 선언했습니다.",
            "files": ["demo/spec/features/search.md"],
            "issues": [],
            "needs_human": False,
            "questions": [],
            "outline_proposals": [],
        }), encoding="utf-8")
        data, err = load_and_validate_result(node, res_file, worktree=wt, project="demo")
        assert data is None and err is not None and "Schema validation failed" in err


def _review(verdict: str, findings: list[dict], **extra: object) -> dict:
    return {"summary": "검토 결과입니다.", "verdict": verdict, "findings": findings,
            "needs_human": False, "questions": [], **extra}


def test_feature_review_findings_carry_optional_judgment_aids_and_stay_consistent() -> None:
    rich = {
        "severity": "medium", "requirement": "REQ-100", "text": "빈 검색어 기준이 없다.",
        "kind": "unresolved", "evidence": ["work/search.md:12"], "expected": "빈 목록을 돌려준다.",
        "replacement": "빈 검색어는 빈 목록을 돌려준다.",
    }
    assert validate_node_result("feature_review", _review("fail", [rich]))["findings"][0]["kind"] == "unresolved"
    # The build review finding schema is untouched.
    from productforge.schemas import _FINDING_SCHEMA
    assert set(_FINDING_SCHEMA["properties"]) == {"severity", "requirement", "text"}
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result("feature_review", _review("fail", [{**rich, "kind": "style"}]))
    # pass only without high/medium findings; low never fails a review.
    low = {"severity": "low", "requirement": "REQ-100", "text": "문장이 길다."}
    assert validate_node_result("feature_review", _review("pass", [low]))["verdict"] == "pass"
    for severity in ("high", "medium"):
        with pytest.raises(ValueError, match="verdict pass"):
            validate_node_result("feature_review", _review("pass", [{**low, "severity": severity}]))
    with pytest.raises(ValueError, match="at least one finding"):
        validate_node_result("feature_review", _review("fail", []))
    with pytest.raises(ValueError, match="preexisting_high"):
        validate_node_result("feature_review", _review("fail", [{**low, "kind": "preexisting_high"}]))
    high = {**low, "severity": "high", "kind": "preexisting_high"}
    assert validate_node_result("feature_review", _review("fail", [high]))["findings"] == [high]


def test_find_fix_issue_ids_are_unique_and_status_is_required() -> None:
    issue = {"id": "ISS-1", "severity": "medium", "requirement": "none", "text": "x", "status": "open"}
    base = {"summary": "점검했습니다.", "needs_human": False, "questions": []}
    with pytest.raises(ValueError, match="unique"):
        validate_node_result("find_fix", {**base, "issues": [issue, dict(issue)]})
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result("find_fix", {**base, "issues": [{k: v for k, v in issue.items() if k != "status"}]})
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result("find_fix", {**base, "issues": [{**issue, "status": "wontfix"}]})
    for removed in ("feature_issues", "feature_revise"):
        assert removed not in NODE_SCHEMAS


def test_detail_adjustment_and_findings_status_enums() -> None:
    base = {"summary": "작성했습니다.", "needs_human": False, "questions": [], "outline_proposals": []}
    for status in ("applied", "not_needed", "not_applied"):
        validate_node_result("detail", {**base, "adjustments": [{"directive": "D-3/D1", "status": status, "reason": "사유"}]})
    for bad in ({"directive": "D-3", "status": "applied", "reason": "x"},
                {"directive": "D-3/D1", "status": "done", "reason": "x"},
                {"directive": "D-3/D1", "status": "applied", "reason": ""}):
        with pytest.raises(ValueError, match="Schema validation failed"):
            validate_node_result("detail", {**base, "adjustments": [bad]})
    for status in ("applied", "already_resolved", "obsolete", "deferred"):
        validate_node_result("detail", {**base, "findings_status": [{"requirement": "REQ-1", "status": status, "note": ""}]})
    with pytest.raises(ValueError, match="Schema validation failed"):
        validate_node_result("detail", {**base, "findings_status": [{"requirement": "REQ-1", "status": "fixed", "note": ""}]})
