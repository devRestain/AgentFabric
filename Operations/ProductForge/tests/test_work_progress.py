"""The feature order and state that a Spec Cycle Work shows the owner."""

import json

import pytest

from productforge import config, work_progress

WORK, RUN = "pf.demo.b3", "pf.demo.b3.r1"
GRAPH = f"{RUN}.s1"


def item(fid, label, goal="고친다."):
    return {"feature": fid, "label": label, "goal": goal}


ORDER = {"cycle": 7, "waves": [[item("search", "2 찾아보기"), item("audit", "3 기록 보기")], [item("auth", "1 로그인")]],
         "deferred": [{"item": "4 내보내기", "reason": "다음에 합니다."}]}


class State:
    def __init__(self, root):
        self.root = root
        self.directory = config.work_dir(WORK, root)
        (self.directory / "artifacts").mkdir(parents=True)
        (self.directory / "records/WorkRun").mkdir(parents=True)

    def put(self, name, data):
        (self.directory / "artifacts" / f"{name}.r1.json").write_text(json.dumps(data), encoding="utf-8")

    def run(self, state):
        (self.directory / "records/WorkRun/run.json").write_text(json.dumps(
            {"work_id": WORK, "work_spec_revision": 1, "revision": 1, "state": state}))

    def stage(self, *rows, tail=""):
        config.outbox_path(self.root).write_text("".join(json.dumps(
            {"kind": "intent", "phase": "start", "workflow_id": f"{graph}.feature.{fid}.n3", "node": node}) + "\n"
            for graph, fid, node in rows) + tail, encoding="utf-8")

    def show(self, **options):
        return work_progress.show(WORK, 1, 7, self.root, **options)

    def states(self):
        rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in self.show().splitlines() if line.startswith("| ")]
        return {row[1]: (row[0], row[-1]) for row in rows[1:]}


def test_a_line_cut_inside_a_korean_character_is_skipped(state):
    state.put(f"{GRAPH}.plan.result", {})
    state.put(f"{GRAPH}.order", ORDER)
    state.stage((GRAPH, "search", "fix"))
    with config.outbox_path(state.root).open("ab") as out:
        out.write(f'{{"workflow_id": "{GRAPH}.feature.audit'.encode() + "가".encode()[:2])
    assert state.states()["2 찾아보기"] == ("1", "고치는 중")


@pytest.fixture
def state(tmp_path):
    return State(tmp_path)


def test_order_and_state_follow_the_newest_cycle(state):
    assert state.show() == "C-7의 작업 순서는 아직 정해지지 않았습니다."
    state.put(f"{GRAPH}.plan.result", {})
    state.put(f"{GRAPH}.order", ORDER)
    state.run("running")
    assert state.states()["2 찾아보기"] == ("1", "기다림")  # nothing announced yet, and no outbox file
    state.stage((GRAPH, "search", "feature_detail"), (GRAPH, "search", "review"), (f"{RUN}.s2", "auth", "fix"),
                tail='{"kind": "intent", "workflow_id": "' + GRAPH + ".feature.audit")
    assert state.states() == {"2 찾아보기": ("1", "검토 중"), "3 기록 보기": ("1", "기다림"), "1 로그인": ("2", "기다림"),
                              "전체": ("마지막", "기다림")}
    text = state.show()
    assert text.startswith("C-7 작업 순서") and "이번에 하지 않는 것: 4 내보내기 - 다음에 합니다." in text

    state.put(f"{GRAPH}.feature.search.n3.result", {"result": "pass"})
    state.put(f"{GRAPH}.feature.search.n3.tree.result", {"files": {}})
    state.put(f"{GRAPH}.merge.n9.result", {})
    assert state.states()["2 찾아보기"] == ("1", "통과")
    assert state.states()["전체"] == ("마지막", "합치기 끝, 통합 검토 중")

    state.put(f"{RUN}.s2.plan.result", {})
    assert state.show() == "C-8의 작업 순서는 아직 정해지지 않았습니다."


def test_an_ended_work_never_looks_as_if_it_still_runs(state):
    state.run("failed")
    assert state.show(wait=600) == "이 작업은 실패했습니다.\n\nC-7의 작업 순서를 정하지 못했습니다."  # returns at once
    state.put(f"{GRAPH}.plan.result", {})
    state.put(f"{GRAPH}.order", ORDER)
    state.stage((GRAPH, "search", "review"))
    state.run("cancelled")
    assert state.show().startswith("이 작업은 취소됐습니다.")
    assert state.states()["2 찾아보기"] == ("1", "끝내지 못함") and state.states()["전체"][1] == "끝내지 못함"


def test_waiting_ends_when_the_order_is_settled(state, monkeypatch):
    state.run("running")

    def settle(_seconds):
        state.put(f"{GRAPH}.plan.result", {})
        state.put(f"{GRAPH}.order", ORDER)

    monkeypatch.setattr(work_progress, "sleep", settle)
    assert state.show(wait=600).startswith("C-7 작업 순서")
