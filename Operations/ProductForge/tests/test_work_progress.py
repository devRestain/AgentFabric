"""The feature order and state that a running Spec Cycle Work shows the owner."""

import json

import pytest

from productforge import config, work_progress

RUN = "pf.demo.b3.r1"
GRAPH = f"{RUN}.s1"
DIRS = {"auth": "기능/1-로그인", "search": "기능/2-찾아보기", "audit": "기능/3-기록-보기"}


@pytest.fixture
def run(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()

    def put(name, data):
        (artifacts / f"{name}.r1.json").write_text(json.dumps(data), encoding="utf-8")

    def notices(*rows):
        path = config.outbox_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps({"kind": "intent", "phase": "start", "workflow_id": f"{graph}.feature.{fid}.n3",
                                            "node": node}) + "\n" for graph, fid, node in rows), encoding="utf-8")

    notices()
    return put, notices, lambda: work_progress.render(RUN, artifacts, 7, tmp_path)


def rows(text):
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("| ")][1:]


def test_order_and_state_follow_the_newest_cycle(run):
    put, notices, show = run
    assert show() is None
    plan = {"verify_scope": list(DIRS), "feature_dirs": DIRS}
    put(f"{GRAPH}.plan.result", plan)
    assert show() is None  # the Manager has not answered yet
    put(f"{GRAPH}.allocation", {
        "assignments": [{"feature": fid, "goal": f"{fid}를 고친다."} for fid in ("auth", "search")],
        "order": ["search", "auth"], "waves": [["search"], ["auth"]],
        "deferred": [{"item": "audit", "reason": "다음에 합니다."}]})
    notices((GRAPH, "search", "feature_detail"), (GRAPH, "search", "review"), (f"{RUN}.s2", "auth", "fix"))
    text = show()
    assert text.startswith("C-7 작업 순서")
    # audit has no new edits and is only checked again, so it waits for nothing.
    assert rows(text) == [["1", "2 찾아보기", "search를 고친다.", "검토 중"], ["1", "3 기록 보기", "고친 내용 없이 다시 확인", "기다림"],
                          ["2", "1 로그인", "auth를 고친다.", "기다림"], ["마지막", "전체", "합치기와 통합 검토", "기다림"]]
    assert "이번에 하지 않는 것: 3 기록 보기 - 다음에 합니다." in text

    put(f"{GRAPH}.feature.search.n3.result", {"result": "pass"})
    put(f"{GRAPH}.feature.search.n3.tree.result", {"files": {}})
    put(f"{GRAPH}.merge.n9.result", {})
    done = rows(show())
    assert done[0][-1] == "통과" and done[-1][-1] == "합치기 끝, 통합 검토 차례"

    put(f"{RUN}.s2.plan.result", plan)
    assert show() is None  # the next Cycle has begun and its order is open again


def test_a_cycle_without_a_manager_runs_every_feature_together(run):
    put, _, show = run
    put(f"{GRAPH}.plan.result", {"verify_scope": list(DIRS), "feature_dirs": DIRS})
    put(f"{GRAPH}.prepare.n1.result", {})
    assert [row[0] for row in rows(show())] == ["1", "1", "1", "마지막"]
