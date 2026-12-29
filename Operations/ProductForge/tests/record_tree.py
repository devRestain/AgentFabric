"""Test builders for real story, approval and review files, not legacy record readers."""

import json
from pathlib import Path

from productforge import gate, records

STAMP = "2026-12-04T01:02:03Z"


def sid(n: int) -> str:
    return f"결정-{n:03}"


def aid(n: int) -> str:
    return f"승인-{n}"


def write(project: Path, relative: str, raw: str | bytes) -> Path:
    path = project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw.encode() if isinstance(raw, str) else raw)
    return path


def approval(project: Path, n: int, kind="개요 전체", *, date=STAMP, words="승인합니다.") -> Path:
    rows = records.Records.from_dir(project).approvals
    assert n > len(rows), "a fixture cannot rewrite an approval"
    # Preserve fixed IDs in scenario fixtures without inventing another whole-Outline approval.
    rows.extend(records.Approval(aid(i), date, "Work 시작", "다른 작업 시작") for i in range(len(rows) + 1, n))
    rows.append(records.Approval(aid(n), date, kind, words))
    return write(project, records.APPROVALS, records.APPROVAL_HEADER + "".join(row.line() for row in rows))


def story(project: Path, n: int, *, status="유효", title=None, situation="저장 위치를 정합니다.",
          words=(), question="", decision="", features=(), blocking=False, tasks=(),
          plan=None, abandonment=None, replaced_by=None, changes="", old=()) -> Path:
    task_text = tasks if isinstance(tasks, str) else "\n".join(f"- {i}: {task}" for i, task in enumerate(tasks, 1))
    if plan is not None:
        task_text += f"\n\n```slice\n{json.dumps(plan, ensure_ascii=False, indent=2)}\n```"
    if abandonment is not None:
        task_text += f"\n\n```abandon\n{json.dumps(abandonment, ensure_ascii=False)}\n```"
    if title is None:
        title = "처음 요청" if n == 0 else f"시험 이야기 {n}"
    relative, raw = records.render_story(sid(n), title, status=status, situation=situation, words=words,
                                         question=question, decision=decision, features=features, blocking=blocking,
                                         tasks=task_text, replaced_by=replaced_by, changes=changes, old=old)
    prior = list((project / records.DIRECTORY).glob(f"{sid(n)}-*.md"))
    if prior and prior[0] != project / relative:
        prior[0].unlink()
    return write(project, relative, raw)


def path(project: Path, n: int | str) -> Path:
    return project / records.Records.from_dir(project).stories[sid(n) if isinstance(n, int) else n].path


def read_story(project: Path, n: int | str) -> records.Story:
    return records.Records.from_dir(project).stories[sid(n) if isinstance(n, int) else n]


def open_question(project: Path, n=1, *, blocking=True, text="어디에 저장할까요?", features=(1,)) -> Path:
    return story(project, n, status="답-기다림", question=text, features=features, blocking=blocking)


def answer_question(project: Path, n=1, *, words=("로컬에 저장합니다.",), decision="동기화는 없습니다.", features=None) -> Path:
    earlier = read_story(project, n)
    relative = records.write_story(project, earlier.id, earlier.title, status="유효", situation=earlier.sections["상황"].strip(),
                                   question=earlier.sections["질문"].strip(), words=words, decision=decision,
                                   features=earlier.features if features is None else features)
    return project / relative


def review_pins(project: Path, *, approval_id: str | None = None, commit="a" * 40, digest: str | None = None,
                tasks=()) -> dict:
    data = records.Records.from_dir(project)
    return {"outline_approval": approval_id or next(row.id for row in reversed(data.approvals) if row.kind == "개요 전체"),
            "outline_commit": commit, "outline_digest": digest or gate.spec_digest(project),
            "stories": data.review_stories(), "tasks": {name: data.stories[name].digest for name in tasks}}