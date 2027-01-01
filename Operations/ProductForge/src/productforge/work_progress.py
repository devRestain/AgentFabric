"""Show the owner which features a Spec Cycle Work handles, in what order and how far each one is."""

from __future__ import annotations

import json
from pathlib import Path
import re
from time import monotonic, sleep

from productforge import config
from productforge.integration_plan import INTERRUPTED, PREREQUISITE_FAILED, USAGE_LIMITED
from productforge.work_activities import latest_run_row

_STAGES = {"feature_detail": "쓰는 중", "find_fix": "고치는 중", "review": "검토 중", "fix": "고치는 중"}
_RESULTS = {"pass": "통과", "budget_exhausted": "검토 한도에 도달", "needs_human": "답을 기다림", "outline_proposal": "개요 제안",
            "scope_violation": "범위 문제로 멈춤", USAGE_LIMITED: "사용량 한도로 멈춤", INTERRUPTED: "연결이 끊겨 멈춤",
            PREREQUISITE_FAILED: "앞 기능이 통과하지 못해 시작하지 않음"}
_ENDED = {"completed": "끝났습니다", "blocked": "멈췄습니다", "failed": "실패했습니다", "cancelled": "취소됐습니다"}


def _stages(graph_id: str, root: Path) -> dict[str, str]:
    """The last stage that each feature's loop announced."""
    stages: dict[str, str] = {}
    path = config.outbox_path(root)
    if not path.is_file():
        return stages
    prefix = f"{graph_id}.feature."
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if prefix not in line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue  # the line being written now
            if row.get("kind") == "intent" and row.get("phase") == "start" and row["workflow_id"].startswith(prefix):
                if stage := _STAGES.get(row.get("node")):
                    stages[row["workflow_id"].removeprefix(prefix).rsplit(".", 1)[0]] = stage
    return stages


def _table(graph_id: str, artifacts: Path, root: Path, *, ended: bool) -> str:
    order = json.loads((artifacts / f"{graph_id}.order.r1.json").read_bytes())
    stages = _stages(graph_id, root)

    def state(fid: str) -> str:
        for path in artifacts.glob(f"{graph_id}.feature.{fid}.n*.result.r1.json"):
            if not path.name.endswith(".tree.result.r1.json"):
                result = json.loads(path.read_bytes()).get("result", "")
                return _RESULTS.get(result, result or "결과를 확인하지 못함")
        return "끝내지 못함" if ended else stages.get(fid, "기다림")

    merged = any(artifacts.glob(f"{graph_id}.merge.n*.result.r1.json"))
    last = ("합치기 끝" if ended else "합치기 끝, 통합 검토 중") if merged else "끝내지 못함" if ended else "기다림"
    lines = [f"C-{order['cycle']} 작업 순서입니다. 같은 단계의 기능은 함께 진행합니다.", "",
             "| 단계 | 기능 | 이번에 하는 일 | 상태 |", "|---|---|---|---|"]
    lines.extend(f"| {number} | {row['label']} | {row['goal'].replace('|', '/')} | {state(row['feature'])} |"
                 for number, wave in enumerate(order["waves"], 1) for row in wave)
    lines.append(f"| 마지막 | 전체 | 합치기와 통합 검토 | {last} |")
    lines.extend(f"\n이번에 하지 않는 것: {row['item']} - {row['reason']}" for row in order["deferred"])
    return "\n".join(lines)


def show(work_id: str, revision: int, first_cycle: int, root: Path, *, wait: float = 0) -> str:
    """Describe the newest Cycle. With `wait`, hold until its order is settled or the Work has ended."""
    run_id = f"{work_id}.r{revision}"
    artifacts = config.work_dir(work_id, root) / "artifacts"
    pattern = re.compile(re.escape(run_id) + r"\.s([0-9]+)\.plan\.result\.r1\.json")
    deadline = monotonic() + wait
    while True:
        run = latest_run_row(work_id, root, revision=revision)
        ended = _ENDED.get(run["state"]) if run else None
        newest = max((int(match[1]) for path in artifacts.glob("*.plan.result.r1.json")
                      if (match := pattern.fullmatch(path.name))), default=1)
        graph_id = f"{run_id}.s{newest}"
        cycle = f"C-{first_cycle + newest - 1}"
        ready = (artifacts / f"{graph_id}.order.r1.json").exists()
        if ready or ended or monotonic() >= deadline:
            break
        sleep(5)
    text = _table(graph_id, artifacts, root, ended=bool(ended)) if ready else (
        f"{cycle}의 작업 순서를 정하지 못했습니다." if ended else f"{cycle}의 작업 순서는 아직 정해지지 않았습니다.")
    return f"이 작업은 {ended}.\n\n{text}" if ended else text
