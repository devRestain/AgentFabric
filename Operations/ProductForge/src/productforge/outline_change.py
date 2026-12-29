"""Show and apply an exact, separately confirmed Outline sentence change."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys

from productforge import admission, config, records, spec_admission, spec_layout, specs, terms
from productforge.git_ops import _parse_porcelain_z
from productforge.source_pin import _git, _text

_ENDED = {"completed", "failed", "blocked", "cancelled"}


def open_works(project: str, root: Path | None = None) -> list[str]:
    from productforge.work_activities import _latest_run

    works = sorted(path.name for path in config.work_root(root).glob(f"pf.{project}.b*"))
    return [work for work in works if (_latest_run(work, root) or {}).get("state") not in _ENDED]


def confirm_digest(authored: bytes, outline: bytes) -> str:
    h = sha256(b"outline-story-v1\0")
    for part in (authored, outline):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()[:12]


def replace(text: str, pairs) -> str:
    spans = []
    for n, (old, new) in enumerate(pairs, 1):
        start = text.find(old)
        if start < 0:
            raise ValueError(f"{n}번 이전 글이 개요에 없습니다: {old!r}")
        if text.find(old, start + 1) >= 0:
            raise ValueError(f"{n}번 이전 글이 개요에 여러 번 나옵니다: {old!r}")
        spans.append((start, start + len(old), new, n))
    spans.sort()
    for (_, end, _, n), (start, _, _, m) in zip(spans, spans[1:]):
        if start < end:
            raise ValueError(f"{n}번과 {m}번 이전 글이 겹칩니다. 한 쌍으로 합쳐 주세요.")
    for start, end, new, _ in reversed(spans):
        text = text[:start] + new + text[end:]
    return text


def sentence_change(raw: bytes, row: dict) -> bytes:
    old = raw.decode("utf-8")
    new = replace(old, row["outline_edits"])

    def headings(text):
        return [line.strip() for _, line in specs._markdown(text.splitlines())[0]
                if re.match(r" {0,3}#{1,6}(?:\s|$)", line)]

    if headings(old) != headings(new):
        raise ValueError("문장 수정으로는 제목을 바꿀 수 없습니다. 개요를 다시 조정하세요.")
    if spec_layout.parse_outline_features(old) != spec_layout.parse_outline_features(new):
        # Number, links and meaning must stay fixed; physical row numbers can move.
        def rows(text):
            return [(row.number, row.title, row.link, row.summary, row.location)
                    for row in spec_layout.parse_outline_features(text)]
        if rows(old) != rows(new):
            raise ValueError("문장 수정으로는 기능 목록을 바꿀 수 없습니다. 개요를 다시 조정하세요.")
    return new.encode("utf-8")


def prepare(project_dir: Path, sid: str, *, root: Path | None = None):
    repo, project = project_dir.parent, config.validate_project_id(project_dir.name)
    if works := open_works(project, root):
        raise ValueError(f"끝나지 않은 작업이 있어 개요를 바꿀 수 없습니다: {', '.join(works)}")
    if changed := _parse_porcelain_z(_git(repo, "status", "--porcelain=v1", "-z", check=True).stdout):
        raise ValueError("먼저 결정 이야기를 커밋하고 작업 폴더를 정리하세요: " + ", ".join(sorted(changed)))
    tip = _text(_git(repo, "rev-parse", "HEAD", check=True).stdout)
    tree = spec_admission._ProjectTree(repo, project, tip)
    data = records.Records.from_tree(tree)
    story = data.stories.get(sid)
    if story is None or not story.outline_edits:
        raise ValueError(f"{sid}: 바꿀 개요 문장이 없습니다.")
    if story.status != "반영-기다림":
        raise ValueError(f"{sid}: 아직 반영하지 않은 이야기만 보여 줄 수 있습니다.")
    approval = spec_admission.require_approved_outline(tree)
    before = dict(spec_admission.project_spec_files(tree))
    raw = approval["outline"]
    digest = confirm_digest(story.authored.encode(), raw)
    after = {**before, spec_layout.OUTLINE_PATH: sentence_change(raw, {"outline_edits": story.outline_edits})}

    def failures(files):
        return {re.sub(r"^(spec/[^:]*):\d+:", r"\1:", text) for text in (
            *specs._outline_failures(list(files.items())),
            *specs.owner_page_failures(files[spec_layout.OUTLINE_PATH], set(data.stories), files=files),
        )}

    if errors := sorted(failures(after) - failures(before)) + terms.added_failures(before, after):
        raise ValueError("바꾼 개요에 고칠 것이 있습니다: " + "; ".join(errors))
    return story, after[spec_layout.OUTLINE_PATH], digest, tip


def confirms(sid: str, answer: str) -> bool:
    return answer.strip() in {f"{sid} 승인", f"{sid} 승인."}


def show(project_dir: Path, sid: str, *, root: Path | None = None) -> str:
    records.settle_commit(project_dir.parent)
    story, _, digest, _ = prepare(project_dir, sid, root=root)
    lines = [f"개요 문장 수정 {sid}", f"확인 값: {digest}"]
    for n, (old, new) in enumerate(story.outline_edits, 1):
        lines += ["", f"{n}. 이전", old, "", f"{n}. 이후", new or "(지움)"]
    lines += ["", f"이대로 바꾸려면 ‘{sid} 승인’이라고만 답해 주세요. 답하시면 바뀐 개요가 승인됩니다."]
    return "\n".join(lines)


def apply(project_dir: Path, sid: str, answer: str, *, digest: str, root: Path | None = None) -> str:
    if not confirms(sid, answer):
        raise ValueError(f"‘{sid} 승인’이라고만 답해야 반영합니다.")
    with admission.admission_lock(root):
        repo, project = project_dir.parent, project_dir.name
        records.settle_commit(repo)
        base = _text(_git(repo, "rev-parse", "HEAD", check=True).stdout)
        tree = spec_admission._ProjectTree(repo, project, base)
        existing = records.Records.from_tree(tree).stories.get(sid)
        if existing and existing.status == "반영됨" and existing.outline_edits and existing.words and existing.words[-1].strip() == answer.strip():
            tip = records.story_commit(tree, existing, applied=True)
            before = spec_admission._ProjectTree(repo, project, f"{tip}^")
            draft = records.Records.from_tree(before).stories[sid]
            if confirm_digest(draft.authored.encode(), before.blob(spec_admission.OUTLINE)) == digest:
                return tip
        story, outline, actual, base = prepare(project_dir, sid, root=root)
        if digest != actual:
            raise ValueError("확인 값이 맞지 않습니다. show로 다시 보여 드리고 확인을 받으세요.")
        parts = []
        for old, new in story.outline_edits:
            fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", old + new)), default=0))
            parts.append(f"이전\n{fence}text\n{old}\n{fence}\n이후\n{fence}text\n{new}\n{fence}")
        text = records.revise_state(story, "반영됨", changes="\n\n".join(parts), confirmation=answer)
        paths = [f"{project}/{story.path}", f"{project}/{spec_admission.OUTLINE}"]
        return records.commit_files(repo, base, dict(zip(paths, (text, outline), strict=True)),
                                    f"spec({project}): 개요 문장 수정 {sid}")



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("show", "apply"):
        command = commands.add_parser(name)
        command.add_argument("project_dir", type=Path)
        command.add_argument("story", metavar="결정-<nnn>")
        if name == "apply":
            command.add_argument("--digest", required=True)
            command.add_argument("--answer", required=True)
    args = parser.parse_args(argv)
    try:
        print(show(args.project_dir.resolve(), args.story) if args.command == "show" else
              apply(args.project_dir.resolve(), args.story, args.answer, digest=args.digest))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"개요 문장 수정: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
