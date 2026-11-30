"""Tests for ProductForge runtime binding, paths, executors registry, and node schemas."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from productforge.config import (
    executors_path,
    get_executor_command,
    load_executors,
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


def test_executors_registry_matches_contract() -> None:
    executors = load_executors()
    assert get_executor_command("spec_writer") == [
        "agy",
        "--model",
        "gemini-4-neon-xhigh",
        "--dangerously-skip-permissions",
    ]
    assert get_executor_command("issue_finder") == [
        "codex",
        "--no-daemon",
        "-m",
        "gpt-6.1-sol",
        "-c",
        "model_reasoning_effort=high",
        "--dangerously-bypass-approvals-and-sandbox",
    ]
    assert get_executor_command("round_reviewer") == [
        "claude",
        "--dangerously-skip-permissions",
        "--model",
        "sonnet",
    ]
    assert get_executor_command("macro_reviewer") == [
        "claude",
        "--dangerously-skip-permissions",
        "--model",
        "opus",
    ]
    assert get_executor_command("interviewer") == [
        "claude",
        "--dangerously-skip-permissions",
        "--model",
        "opus",
    ]
    for tier in ("low", "medium", "high"):
        assert get_executor_command(f"pi-worker-{tier}") == [
            "pi",
            "--provider",
            "openai-codex",
            "--model",
            "gpt-6.1-sol",
            "--thinking",
            tier,
        ]
    assert executors["system1"].provider == "typesafe"
    assert executors["system1"].mode == "api"
    assert executors["system1"].model == "jev-1.14.0"
    assert executors["system1"].credential == "States/Operations/productforge/typesafe.json"
    assert executors["system1"].command is None
    with pytest.raises(RuntimeError, match="uses an API"):
        get_executor_command("system1")
    with pytest.raises(KeyError):
        get_executor_command("unknown-role")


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


@pytest.mark.parametrize("change", [
    {"mode": "batch"},
    {"command": ["typesafe"]},
    {"model": None},
    {"model": 42},
    {"credential": None},
    {"credential": ""},
    {"credential": "/tmp/key.json"},
    {"credential": "../key.json"},
])
def test_invalid_api_executor(tmp_path: Path, change: dict) -> None:
    entry = {
        "provider": "typesafe", "mode": "api", "command": None,
        "model": "jev-1.14.0", "credential": "States/Operations/productforge/typesafe.json",
    }
    registry = tmp_path / "executors.json"
    registry.write_text(json.dumps({"roles": {"system1": entry | change}}))
    with pytest.raises(ValueError):
        load_executors(registry)


@pytest.mark.parametrize("node,extra", [
    ("draft", {"files": [], "needs_human": False, "questions": []}),
    ("find_issues", {"issues": []}),
    ("revise", {"files": [], "addressed": [], "needs_human": False, "questions": []}),
    ("review", {"verdict": "pass", "findings": [], "needs_human": False}),
    ("macro_review", {"verdict": "pass", "findings": [], "digest": "sha256:" + "a" * 64}),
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
