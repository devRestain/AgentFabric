"""Show the owner which features a Spec Cycle Work handles, in what order and how far each one is."""

from __future__ import annotations

import json
from pathlib import Path
import re
from time import monotonic, sleep

from productforge import config
from productforge.integration_plan import feature_label, INTERRUPTED, PREREQUISITE_FAILED, USAGE_LIMITED

_STAGES = {"feature_detail": "쓰는 중", "find_fix": "고치는 중", "review": "검토 중", "fix": "고치는 중"}
_RESULTS = {"pass": "통과", "budget_exhausted": "검토 한도에 도달", "needs_human": "답을 기다림", "outline_proposal": "개요 제안",
            USAGE_LIMITED: "사용량 한도로 멈춤", INTERRUPTED: "연결이 끊겨 멈춤", PREREQUISITE_FAILED: "앞 기능이 통과하지 못해 시작하지 않음"}


def _stages(graph_id: str, root: Path) -> dict[str, str]:
    """The last stage that each feature's loop announced."""
    stages = {}
    prefix = f"{graph_id}.feature."
    with config.outbox_path(root).open(encoding="utf-8") as lines:
        for line in lines:
            if prefix not in line:
                continue
            row = json.loads(line)
            if row.get("kind") == "intent" and row.get("phase") == "start" and row["workflow_id"].startswith(prefix):
                if stage := _STAGES.get(row.get("node")):
                    stages[row["workflow_id"].removeprefix(prefix).rsplit(".", 1)[0]] = stage
    return stages


def render(run_id: str, artifacts: Path, first_cycle: int, root: Path) -> str | None:
    """Describe the newest Cycle of this WorkRun, or nothing until its order is known."""
    pattern = re.compile(re.escape(run_id) + r"\.s([0-9]+)\.plan\.result\.r1\.json")
    segments = [int(match[1]) for path in artifacts.glob("*.plan.result.r1.json") if (match := pattern.fullmatch(path.name))]
    if not segments:
        return None
    graph_id = f"{run_id}.s{max(segments)}"
    plan = json.loads((artifacts / f"{graph_id}.plan.result.r1.json").read_bytes())
    allocated = artifacts / f"{graph_id}.allocation.r1.json"
    prepared = any(artifacts.glob(f"{graph_id}.prepare.n*.result.r1.json"))
    if not allocated.exists() and not prepared:
        return None
    allocation = json.loads(allocated.read_bytes()) if allocated.exists() else {"assignments": [], "deferred": []}
    goals = {row["feature"]: row["goal"] for row in allocation["assignments"]}
    # A Work from before waves were recorded ran its features in this order.
    waves = allocation.get("waves") or [[fid] for fid in allocation.get("order", [])]
    if checked := [fid for fid in plan["verify_scope"] if fid not in goals]:
        waves = [[*(waves[0] if waves else []), *checked], *waves[1:]]

    stages = _stages(graph_id, root)

    def state(fid: str) -> str:
        for path in artifacts.glob(f"{graph_id}.feature.{fid}.n*.result.r1.json"):
            if not path.name.endswith(".tree.result.r1.json"):
                result = json.loads(path.read_bytes()).get("result", "")
                return _RESULTS.get(result, result or "결과를 확인하지 못함")
        return stages.get(fid, "기다림")

    def label(fid: str) -> str:
        return feature_label(plan.get("feature_dirs", {}), fid)

    merged = any(artifacts.glob(f"{graph_id}.merge.n*.result.r1.json"))
    lines = [f"C-{first_cycle + max(segments) - 1} 작업 순서입니다. 같은 단계의 기능은 함께 진행합니다.", "",
             "| 단계 | 기능 | 이번에 하는 일 | 상태 |", "|---|---|---|---|"]
    for number, wave in enumerate(waves, 1):
        lines.extend(f"| {number} | {label(fid)} | {goals.get(fid, '고친 내용 없이 다시 확인').replace('|', '/')} | {state(fid)} |" for fid in wave)
    lines.append(f"| 마지막 | 전체 | 합치기와 통합 검토 | {'합치기 끝, 통합 검토 차례' if merged else '기다림'} |")
    for row in allocation["deferred"]:
        item = row["item"]
        lines.append(f"\n이번에 하지 않는 것: {label(item)} - {row['reason']}")
    return "\n".join(lines)


def wait(run_id: str, artifacts: Path, first_cycle: int, root: Path, *, limit: float) -> str | None:
    """Return the order as soon as the Manager's allocation is retained."""
    deadline = monotonic() + limit
    while (text := render(run_id, artifacts, first_cycle, root)) is None and monotonic() < deadline:
        sleep(5)
    return text
