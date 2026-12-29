"""Show or apply one sentence change of an approved Outline: exact old and new text, confirmed by its number."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys

from productforge import config, spec_admission, spec_graph, specs, terms
from productforge.git_ops import _parse_porcelain_z
from productforge.source_pin import _git, _text

_ENDED = {"completed", "failed", "blocked", "cancelled"}


def open_works(project: str, root: Path | None = None) -> list[str]:
    """Return the project's admitted Works, SPEC or BUILD, whose last run has not ended."""
    from productforge.work_activities import _latest_run

    works = sorted(path.name for path in config.work_root(root).glob(f"pf.{project}.b*"))
    return [work for work in works if (_latest_run(work, root) or {}).get("state") not in _ENDED]


def replace(text: str, pairs: list[tuple[str, str]]) -> str:
    """Apply every pair to the original text; each old text occurs once and no two overlap."""
    spans = []
    for n, (old, new) in enumerate(pairs, 1):
        start = text.find(old)
        if start < 0:
            raise ValueError(f"{n}번 이전 글이 Outline에 없습니다: {old!r}")
        if text.find(old, start + 1) >= 0:
            raise ValueError(f"{n}번 이전 글이 Outline에 여러 번 나옵니다. 앞뒤 글을 더 넣어 주세요: {old!r}")
        spans.append((start, start + len(old), new, n))
    spans.sort()
    for (_, end, _, n), (start, _, _, m) in zip(spans, spans[1:]):
        if start < end:
            raise ValueError(f"{n}번과 {m}번 이전 글이 겹칩니다. 한 쌍으로 합쳐 주세요.")
    for start, end, new, _ in reversed(spans):
        text = text[:start] + new + text[end:]
    return text


def prepare(project_dir: Path, did: str, *, root: Path | None = None) -> tuple[dict, bytes]:
    """Return the draft change and the resulting Outline, or say why it cannot be applied now."""
    repo, project = project_dir.parent, config.validate_project_id(project_dir.name)
    if works := open_works(project, root):
        raise ValueError(f"끝나지 않은 작업이 있어 Outline을 바꿀 수 없습니다: {', '.join(works)}")
    record = f"{project}/directions/{did}.md"
    changed = _parse_porcelain_z(_git(repo, "status", "--porcelain=v1", "-z", "-uall", check=True).stdout)
    if others := sorted(set(changed) - {record}):
        raise ValueError(f"커밋하지 않은 다른 변경이 있습니다: {', '.join(others)}")
    row = next((row for row in specs.parse_directions(project_dir) if row["id"] == did), None)
    if row is None or row["kind"] != "outline_edit" or row["status"] != "draft":
        raise ValueError(f"{did}는 아직 반영하지 않은 outline_edit 기록이 아닙니다.")
    tree = spec_admission._ProjectTree(repo, project, _text(_git(repo, "rev-parse", "HEAD", check=True).stdout))
    approval = spec_admission.require_approved_outline(tree)
    if row["n"] < approval["n"]:
        raise ValueError(f"{did}는 마지막 승인 {approval['id']}보다 먼저 쓴 기록입니다. 새 번호로 다시 써 주세요.")

    before = dict(spec_admission.project_spec_files(tree))
    # Bytes, not text files: line endings outside the pairs stay as they are.
    old = before[specs.OUTLINE_PATH].decode("utf-8")
    after = {**before, specs.OUTLINE_PATH: replace(old, row["outline_edits"]).encode("utf-8")}
    if _features(before) != _features(after):
        raise ValueError("문장 수정으로는 기능 목록을 바꿀 수 없습니다. Outline을 다시 조정하세요.")
    known = {_message(text) for text in _failures(tree, before)}
    failures = [text for text in _failures(tree, after) if _message(text) not in known]
    if failures := failures + terms.added_failures(before, after):
        raise ValueError("바꾼 Outline에 고칠 것이 있습니다: " + "; ".join(failures))
    return row, after[specs.OUTLINE_PATH]


def _failures(tree: spec_admission._ProjectTree, files: dict[str, bytes]) -> list[str]:
    records = [name for name in tree.files if name.startswith(("directions/", "decisions/", "questions/", "cycles/"))]
    known = specs.record_ids(records, files.values(), [raw for _, _, raw in tree.records("cycles", "C")])
    return [*specs._outline_failures(list(files.items())), *specs.owner_page_failures(files[specs.OUTLINE_PATH], None, known)]


def _message(failure: str) -> str:
    return re.sub(r"^(spec/[^:]*):\d+:", r"\1:", failure)  # Line numbers move with the change.


def _features(files: dict[str, bytes]) -> list[tuple[str, str]]:
    return [(item.name, item.feature) for item in spec_graph.page_items(files) if item.table == spec_graph.FEATURE]


def show(project_dir: Path, did: str, *, root: Path | None = None) -> str:
    row, _ = prepare(project_dir, did, root=root)
    lines = [f"Outline 문장 수정 {did}"]
    for n, (old, new) in enumerate(row["outline_edits"], 1):
        lines += ["", f"{n}. 이전", old, "", f"{n}. 이후", new or "(지움)"]
    lines += ["", f"이대로 바꾸려면 {did}라고 번호를 적어 답해 주세요. 답하시면 바뀐 Outline이 승인됩니다."]
    return "\n".join(lines)


def apply(project_dir: Path, did: str, answer: str, *, root: Path | None = None, now: datetime | None = None) -> str:
    """Commit the record with the owner's answer and the changed Outline together."""
    if not re.search(rf"(?<!\d){did.removeprefix('D-')}(?!\d)", answer):
        raise ValueError(f"소유자의 답에 {did}의 번호가 없습니다. 이 변경을 번호로 확인받으세요.")
    _, outline = prepare(project_dir, did, root=root)
    path = project_dir / "directions" / f"{did}.md"
    text = specs._ordinary_text(path)
    date = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    head, body = text.split("\n---\n", 1)
    head = re.sub(r"(?m)^status:.*$", "status: confirmed", re.sub(r"(?m)^date:.*$", f"date: {date}", head))
    # The last Directives heading ends the owner's words, as in the record parser.
    body, marker, rest = body.rpartition("\n## Directives")
    text = f"{head}\n---\n{body.rstrip()}\n\n{answer.strip()}\n{marker}{rest}"
    specs._parse_direction(path.name, int(did.removeprefix("D-")), text)

    repo, project = project_dir.parent, project_dir.name
    path.write_text(text, encoding="utf-8")
    (project_dir / "spec" / specs.OUTLINE_PATH).write_bytes(outline)
    paths = [f"{project}/directions/{did}.md", f"{project}/spec/{specs.OUTLINE_PATH}"]
    _git(repo, "add", "--", *paths, check=True)
    _git(repo, "commit", "-q", "-m", f"spec({project}): Outline 문장 수정 {did}", "--", *paths, check=True)
    return _text(_git(repo, "rev-parse", "HEAD", check=True).stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.outline_change", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("show", "print the numbered old and new text for the owner"),
                       ("apply", "commit the change after the owner confirms its number")):
        command = commands.add_parser(name, help=text)
        command.add_argument("project_dir", type=Path)
        command.add_argument("direction", metavar="D-<n>")
        if name == "apply":
            command.add_argument("--answer", required=True, help="the owner's exact answer, which names the number")
    args = parser.parse_args(argv)
    project_dir = Path(os.path.abspath(args.project_dir))
    try:
        print(show(project_dir, args.direction) if args.command == "show"
              else apply(project_dir, args.direction, args.answer))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"outline_change {args.command} failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
