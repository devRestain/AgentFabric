"""ProductForge's owner records: decision stories and the append-only approval table."""

from __future__ import annotations

import argparse
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html import escape, unescape
import json
from pathlib import Path
import posixpath
import re
import sys
from tempfile import TemporaryDirectory
from textwrap import shorten
import unicodedata
from urllib.parse import unquote

DIRECTORY = "결정"
INTAKE = "결정-000"
APPROVALS = f"{DIRECTORY}/승인.md"
STATUS_PATH = "현재-상태.md"
STORY_ID = r"결정-[0-9]{3,}"
APPROVAL_ID = r"승인-[1-9][0-9]*"
OLD_ID = r"(?:Q|ADR|D)-[1-9][0-9]*"
STORY_FILE = re.compile(rf"({STORY_ID})-([가-힣A-Za-z0-9-]+)\.md")
STATES = {"답-기다림", "반영-기다림", "반영됨", "유효", "바뀜"}
KINDS = ("개요 전체", "Work 시작", "보류", "다시 시작")
REOPEN = "개요 다시 조정"
TEAM_DECISIONS = "## 대신 정한 것"
VALID_DECISIONS = "## 지금 유효한 결정"
APPROVAL_HEADER = (
    "# 승인\n\n| 번호 | 날짜 | 무엇을 | 소유자의 말 | 이전 번호 |\n"
    "| --- | --- | --- | --- | --- |\n"
)
TAGS = "tags: [운영/결정]"
_TASK = re.compile(r"- ([1-9][0-9]*)(?: \((모든 기능|기능 [1-9][0-9]*(?:, [1-9][0-9]*)*)\))?: (\S.*)")
_SECTIONS = ("상황", "질문", "소유자의 말", "에이전트의 말", "결정", "할 일", "바뀐 것")
# What an agent said for the owner names the agent, so that it never reads as the owner's own words.
_AGENT_WORDS = re.compile(r"에이전트 [a-z][a-z0-9-]*:\s*\S")
_FROM_AGENT = re.compile(r"[\s\ufeff>]*에이전트 [A-Za-z][A-Za-z0-9-]*\s*:")  # also when the form is not exact


def _number(sid: str) -> int:
    number = int(sid.split("-")[1])
    if sid != f"결정-{number:03}":
        raise ValueError(f"{sid}: 결정 번호는 세 자리 이상으로 적으세요.")
    return number


def _slug(title: str) -> str:
    name = re.sub(r"[^가-힣A-Za-z0-9]+", "-", unicodedata.normalize("NFC", title)).strip("-")
    if not name:
        raise ValueError("제목에는 한글이나 영문, 숫자가 있어야 합니다.")
    return name


def _path(sid: str, title: str) -> str:
    if not re.fullmatch(STORY_ID, sid):
        raise ValueError(f"{sid}: 결정 번호가 아닙니다.")
    _number(sid)
    return f"{DIRECTORY}/{sid}-{_slug(title)}.md"


def _scan(text: str) -> tuple[list[tuple[str, bool]], str | None]:
    """Mark each line that is outside fenced code; also return a fence left open. Only a line feed ends a line."""
    rows, fence = [], None
    for line in re.findall(r"[^\n]*\n|[^\n]+", text):
        match = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        rows.append((line, fence is None and not match))
        if match and fence is None:
            fence = match[1]
        elif match and match[1].startswith(fence) and not match[2].strip():
            fence = None
    return rows, fence


def _split_markdown_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Split top-level '## ' sections outside fenced code blocks."""
    sections: list[tuple[str, str]] = []
    prefix = text
    current: str | None = None
    start, offset = 0, 0
    rows, fence = _scan(text)
    for line, outside in rows:
        if outside and (match := re.fullmatch(r"## (.+)\n?", line)):
            if current is None:
                prefix = text[:offset]
            else:
                sections.append((current, text[start:offset]))
            current, start = match[1], offset + len(line)
        offset += len(line)
    if fence is not None:
        raise ValueError("닫지 않은 코드 블록이 있습니다.")
    if current is not None:
        sections.append((current, text[start:]))
    return prefix, sections


def _join_markdown_sections(prefix: str, sections: Iterable[tuple[str, str]]) -> str:
    return prefix + "".join(f"## {heading}\n{content}" for heading, content in sections)


# What Obsidian reads as a tag, with the backslashes already before it. A bare number such as #15 is none.
_HASHTAG = re.compile(r"""(?<![\w&/#\\])(?<!\]\()(?<!=["'])(\\*)(?=#[\w/-]*[^\W\d][\w/-]*|#[\d/-]*[/-])""")


def _outside_code(text: str, change) -> str:
    """Change the backslashes before each would-be tag, but nothing in fenced or inline code."""
    def prose(line: str) -> str:
        parts = re.split(r"((`+)(?!`).*?(?<!`)\2(?!`))", line)
        return "".join(part if index % 3 else _HASHTAG.sub(lambda m: "\\" * change(len(m[1])), part)
                       for index, part in enumerate(parts) if index % 3 != 2)

    return "".join(prose(line) if outside else line for line, outside in _scan(text)[0])


def plain(text: str) -> str:
    """Keep `#15를` in written text from becoming a tag."""
    return _outside_code(text, lambda n: n if n % 2 else n + 1)


def _escape_words(text: str) -> str:
    """Like `plain`, but `_unescape_words` gives back the owner's exact words, backslashes included."""
    return _outside_code(text, lambda n: 2 * n + 1)


def _unescape_words(text: str) -> str:
    return _outside_code(text, lambda n: (n - 1) // 2 if n % 2 else n)


def _split_sections(body: str) -> dict[str, str]:
    """Split only top-level headings, not text in quotes or fences."""
    prefix, pairs = _split_markdown_sections(body)
    if prefix.strip():
        raise ValueError("제목 다음에는 상황부터 적으세요.")
    sections: dict[str, str] = {}
    for current, content in pairs:
        if current not in _SECTIONS or current in sections:
            raise ValueError(f"결정 이야기의 절이 아니거나 중복됩니다: {current}")
        sections[current] = content
    if "상황" not in sections or not sections["상황"].strip() or list(sections) != sorted(sections, key=_SECTIONS.index):
        raise ValueError("상황을 먼저 적고 정해진 순서로 절을 적으세요.")
    return sections


def quote(text: str) -> str:
    if not text.strip():
        raise ValueError("빈 소유자 발언은 기록할 수 없습니다.")
    return "\n".join("> " + line if line else ">" for line in _escape_words(text).split("\n"))


def _words(section: str) -> tuple[str, ...]:
    messages = []
    for block in re.split(r"\n{2,}", section.strip("\n")) if section.strip("\n") else ():
        lines = block.split("\n")
        if any(line != ">" and not line.startswith("> ") for line in lines):
            raise ValueError("소유자의 발언은 한 번에 인용문 하나로 적으세요.")
        text = "\n".join(line.removeprefix("> ") if line != ">" else "" for line in lines)
        if not text.strip():
            raise ValueError("빈 소유자 발언은 기록할 수 없습니다.")
        messages.append(_unescape_words(text))
    return tuple(messages)


def _sequence(value: str) -> tuple[str, ...]:
    if not value.startswith("[") or not value.endswith("]"):
        raise ValueError("목록을 대괄호 안에 적으세요.")
    return tuple(part.strip() for part in value[1:-1].split(",")) if value[1:-1].strip() else ()


@dataclass(frozen=True)
class Story:
    path: str
    id: str
    title: str
    status: str
    features: tuple[int, ...]
    blocking: bool
    old: tuple[str, ...]
    replaced_by: str | None
    body: str
    sections: Mapping[str, str]
    words: tuple[str, ...]
    agent_words: tuple[str, ...]
    tasks: Mapping[int, str]
    task_features: Mapping[int, tuple[int, ...]]  # only items that name features; empty means every feature
    newline: str = "\n"

    @property
    def number(self) -> int:
        return _number(self.id)

    @property
    def authored(self) -> str:
        """The text that is delivered and pinned: a replaced item only says which story decides it now."""
        shown = dict(self.sections)
        if dropped := self.dropped:
            shown["할 일"] = "".join(
                f"- {match[1]}: 이제 {dropped[int(match[1])]}에서 정합니다.\n"
                if outside and (match := _TASK.match(line)) and int(match[1]) in dropped else line
                for line, outside in _scan(shown["할 일"])[0])
        sections = "".join(f"## {heading}\n{text}" for heading, text in shown.items() if heading != "바뀐 것")
        return f"# {self.id}: {self.title}\n{sections.rstrip(chr(10))}\n"

    @property
    def digest(self) -> str:
        """Exclude mutable front matter and generated changes."""
        return sha256(self.authored.encode()).hexdigest()

    @property
    def dropped(self) -> dict[int, str]:
        """Items that a later story replaced before any Cycle carried them out."""
        if self.outline_edits:
            return {}
        return {int(n): sid for n, sid in re.findall(
            rf"(?m)^- 할 일 ([1-9][0-9]*): 반영하지 않고 이제 ({STORY_ID})에서 정합니다\.$", self.sections.get("바뀐 것", ""))}

    @property
    def valid(self) -> bool:
        return self.id != INTAKE and (self.status == "유효" or
            self.status == "반영됨" and bool(self.sections.get("결정", "").strip()))

    @property
    def reopens(self) -> bool:
        return tuple(self.tasks.values()) == (REOPEN,)

    @property
    def outline_edits(self) -> tuple[tuple[str, str], ...]:
        text = self.sections.get("할 일", "")
        blocks = re.findall(r"(?ms)^(`{3,})(old|new)\n(.*?)\n\1[ \t]*$", text)
        if not blocks:
            return ()
        if [kind for _, kind, _ in blocks] != ["old", "new"] * (len(blocks) // 2):
            raise ValueError(f"{self.id}: 문장 수정은 이전과 이후를 짝지어 적으세요.")
        pairs = tuple(zip((raw for _, _, raw in blocks[::2]), (raw for _, _, raw in blocks[1::2])))
        if any(not old or old == new for old, new in pairs):
            raise ValueError(f"{self.id}: 바꿀 문장과 바뀐 문장이 같거나 이전 문장이 비었습니다.")
        return pairs

    @property
    def change_date(self) -> str:
        """Original change time, only needed when the story was imported together with the table."""
        match = re.search(r"(?m)^- 원래 반영 시각: (\S+)$", self.sections.get("바뀐 것", ""))
        return match[1] if match else ""

    def changed_sentences(self) -> list[tuple[str, str]]:
        pattern = r"(?ms)^이전\n(`{3,})text\n(.*?)\n\1\n이후\n(`{3,})text\n(.*?)\n\3[ \t]*$"
        return [(match[2], match[4]) for match in re.finditer(pattern, self.sections.get("바뀐 것", ""))]

    def fenced_json(self, label: str):
        text = self.sections.get("할 일", "")
        blocks = re.findall(rf"(?ms)^(`{{3,}}){label}\n(.*?)\n\1[ \t]*$", text)
        if len(blocks) > 1:
            raise ValueError(f"{self.id}: {label} 블록이 두 개 이상입니다.")
        if blocks:
            from productforge.specs import _unique_object

            return json.loads(blocks[0][1], object_pairs_hook=_unique_object)
        return None


def parse(path: str, raw: bytes) -> Story:
    match = STORY_FILE.fullmatch(Path(path).name)
    if not match or Path(path).parent.as_posix() != DIRECTORY:
        raise ValueError(f"{path}: 결정 이야기 파일 이름이 아닙니다.")
    sid = match[1]
    try:
        text = raw.decode("utf-8")
        newline = "\r\n" if text.startswith("---\r\n") else "\n"
        if newline != "\n":
            text = text.replace(newline, "\n")
        meta, delimiter, body = text.removeprefix("---\n").partition("\n---\n")
        if not delimiter or not text.startswith("---\n"):
            raise ValueError("앞머리를 ---로 감싸세요.")
        values = {}
        for line in meta.splitlines():
            field, sep, value = line.partition(": ")
            if not sep or field in values or field not in {"tags", "status", "blocking", "features", "old", "replaced_by"}:
                raise ValueError(f"잘못된 앞머리 항목: {line}")
            if field == "tags" and line != TAGS:
                raise ValueError(f"태그는 {TAGS}로 적으세요.")
            values[field] = value
        status = values.get("status")
        blocking = values.get("blocking")
        if status not in STATES or (blocking is not None and (blocking != "true" or status != "답-기다림")):
            raise ValueError("결정 상태나 막는 질문 표시가 맞지 않습니다.")
        features = _sequence(values.get("features", "[]"))
        old = _sequence(values.get("old", "[]"))
        replaced_by = values.get("replaced_by")
        if not all(re.fullmatch(r"[1-9][0-9]*", n) for n in features) or len(set(features)) != len(features):
            raise ValueError("기능은 서로 다른 양의 번호로 적으세요.")
        if not all(re.fullmatch(OLD_ID, ident) for ident in old) or len(set(old)) != len(old):
            raise ValueError("옛 번호에는 서로 다른 Q, ADR, D 번호만 적으세요.")
        if (status == "바뀜") != bool(replaced_by) or (replaced_by and (replaced_by == sid or not re.fullmatch(STORY_ID, replaced_by))):
            raise ValueError("바뀐 결정에는 대신하는 다른 결정 번호가 필요합니다.")
        heading, _, rest = body.partition("\n")
        title = heading.removeprefix(f"# {sid}: ")
        if heading == title or _path(sid, title) != path:
            raise ValueError("제목과 파일 이름이 맞지 않습니다.")
        sections = _split_sections(rest)
        words, agent_words = (_words(sections.get(name, "")) for name in ("소유자의 말", "에이전트의 말"))
        if any(map(_FROM_AGENT.match, words)) or not all(map(_AGENT_WORDS.match, agent_words)):
            raise ValueError("에이전트의 말은 '에이전트 <이름>: …'으로 시작하고, 소유자의 말과 나누어 적으세요.")
        if status == "답-기다림" and (not sections.get("질문", "").strip() or words):
            raise ValueError("답을 기다리는 이야기는 질문을 적고 답은 비워 두세요.")
        if status not in {"답-기다림", "바뀜"} and sections.get("질문", "").strip() and not words:
            raise ValueError("답한 질문에는 소유자의 말을 기록하세요.")
        tasks, task_features = {}, {}
        for line, outside in _scan(sections.get("할 일", ""))[0]:
            if outside and line.strip():
                found = _TASK.fullmatch(line.rstrip("\n"))
                if not found or int(found[1]) in tasks:
                    raise ValueError("할 일은 '- 1: …'이나 '- 1 (기능 1, 3): …'처럼 서로 다른 번호로 적으세요.")
                tasks[int(found[1])] = found[3]
                if found[2]:
                    named = tuple(map(int, re.findall(r"[0-9]+", found[2])))
                    if len(set(named)) != len(named):
                        raise ValueError("할 일의 기능은 서로 다른 번호로 적으세요.")
                    task_features[int(found[1])] = named
        if status == "반영-기다림" and not tasks:
            raise ValueError("반영을 기다리는 결정에는 할 일이 있어야 합니다.")
        if tasks and status in {"유효", "답-기다림"}:
            raise ValueError("이 상태에는 할 일을 적지 않습니다.")
        story = Story(path, sid, title, status, tuple(map(int, features)), bool(blocking), old,
                      replaced_by, body, sections, words, agent_words, tasks, task_features, newline)
        if story.outline_edits and len(tasks) > 1:
            raise ValueError("개요 문장 수정은 할 일 하나로만 적고, 다른 할 일은 새 이야기로 적으세요.")
        return story
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from None


def render_story(sid: str, title: str, *, status: str, situation: str,
                 question: str = "", words: Iterable[str] = (), agent_words: Iterable[str] = (),
                 decision: str = "", tasks: str = "", changes: str = "", features: Iterable[int] = (), blocking: bool = False,
                 old: Iterable[str] = (), replaced_by: str | None = None) -> tuple[str, bytes]:
    path = _path(sid, title)
    head = [TAGS, f"status: {status}"]
    if blocking:
        head.append("blocking: true")
    head.append(f"features: [{', '.join(map(str, features))}]")
    if replaced_by:
        head.append(f"replaced_by: {replaced_by}")
    if values := tuple(old):
        head.append(f"old: [{', '.join(values)}]")
    parts = (plain(situation), plain(question), *("\n\n".join(map(quote, said)) for said in (words, agent_words)),
             *map(plain, (decision, tasks, changes)))
    body = f"# {sid}: {title}\n\n" + "\n\n".join(
        f"## {section}\n{value}" for section, value in zip(_SECTIONS, parts) if value
    ) + "\n"
    raw = ("---\n" + "\n".join(head) + "\n---\n" + body).encode()
    parse(path, raw)
    return path, raw


@dataclass(frozen=True)
class Approval:
    id: str
    date: str
    kind: str
    words: str
    old: str = ""

    def line(self) -> str:
        # Markdown table syntax must not split multiline owner text or literal pipes.
        words = escape(_escape_words(self.words), quote=False).replace("|", "&#124;").replace("\r", "&#13;").replace("\n", "<br>")
        return f"| {self.id} | {self.date} | {self.kind} | {words} | {self.old} |\n"


def parse_approvals(raw: bytes) -> list[Approval]:
    if not raw:
        return []
    text = raw.decode("utf-8").removeprefix(f"---\n{TAGS}\n---\n")
    if not text.startswith(APPROVAL_HEADER):
        raise ValueError(f"{APPROVALS}: 승인 표의 머리글이 맞지 않습니다.")
    rows = []
    last = None
    for line in re.findall(r"[^\n]*\n|[^\n]+", text.removeprefix(APPROVAL_HEADER)):
        match = re.fullmatch(r"\| (.*?) \| (.*?) \| (.*?) \| (.*?) \| (.*?) \|\n", line)
        if not match:
            raise ValueError(f"{APPROVALS}: 승인 한 건은 한 행에 적으세요.")
        aid, date, kind, shown, old = match.groups()
        timestamp = datetime.fromisoformat(date)
        words = _unescape_words(unescape(shown.replace("&#13;", "\r").replace("<br>", "\n")))
        row = Approval(aid, date, kind, words, old)
        if (aid != f"승인-{len(rows) + 1}" or timestamp.utcoffset() != timezone.utc.utcoffset(timestamp)
                or (last is not None and timestamp < last) or kind not in KINDS or not words.strip()
                or (old and not re.fullmatch(r"D-[1-9][0-9]*", old)) or row.line() != line):
            raise ValueError(f"{APPROVALS}: 승인 행이 잘못되었습니다: {aid}")
        rows.append(row)
        last = timestamp
    return rows


class Records:
    """One view over working files or the exact committed tree supplied by a caller."""

    def __init__(self, files: Mapping[str, bytes]):
        self.stories: dict[str, Story] = {}
        self.approvals = parse_approvals(files[APPROVALS]) if APPROVALS in files else []
        self.old = {row.old: row.id for row in self.approvals if row.old}
        if len(self.old) != sum(bool(row.old) for row in self.approvals):
            raise ValueError("승인 표에 중복된 이전 번호가 있습니다.")
        for path, raw in sorted(files.items()):
            if path == APPROVALS:
                continue
            story = parse(path, raw)
            if story.id in self.stories:
                raise ValueError(f"{path}: 결정 번호가 중복됩니다.")
            self.stories[story.id] = story
            for old in story.old:
                if old in self.old:
                    raise ValueError(f"{old}: 옛 번호가 두 곳에 적혀 있습니다.")
                self.old[old] = story.id
        for story in self.stories.values():
            target = story.replaced_by
            if target and target not in self.stories:
                raise ValueError(f"{story.id}: 대신하는 이야기 {target}이 없습니다.")
            seen = {story.id}
            while target:
                if target in seen:
                    raise ValueError(f"{story.id}: 바뀐 결정이 자기 결정으로 돌아옵니다.")
                seen.add(target)
                target = self.stories[target].replaced_by

    @classmethod
    def from_dir(cls, project: Path) -> Records:
        return cls(directory_files(project))

    @classmethod
    def from_tree(cls, tree) -> Records:
        return cls(tree_files(tree))

    def resolve(self, ident: str) -> str:
        return self.old.get(ident, ident)

    def next_number(self) -> int:
        return max((story.number for story in self.stories.values()), default=0) + 1

    def valid(self, feature: int | None = None) -> list[Story]:
        return sorted((story for story in self.stories.values() if story.valid and
                       (feature is None or not story.features or feature in story.features)), key=lambda s: s.number)

    def waiting(self, feature: int | None = None) -> list[Story]:
        return sorted((story for story in self.stories.values() if story.status in {"답-기다림", "반영-기다림"}
                       and (feature is None or not story.features or feature in story.features)), key=lambda s: s.number)

    def for_feature(self, number: int, fid: str, pinned: Collection[str], delivered: Mapping[str, Collection[str]]) -> list[str]:
        """The stories that every turn of a feature reads and its pass rests on.

        These are its valid decisions and the waiting stories `pinned` for this Cycle that name it, as a whole or in
        one item, or gave it an item. `delivered` maps the stories of earlier Cycles to the features with an item:
        such a story stays after it is applied, so closing it does not undo the pass that carried it out.
        """
        def concerns(story: Story) -> bool:
            return (not story.features or number in story.features or fid in delivered.get(story.id, ())
                    or any(not named or number in named for n, named in story.task_features.items() if n not in story.dropped))

        return [story.id for story in sorted(self.stories.values(), key=lambda s: s.number) if concerns(story) and (
            story.valid or story.status == "반영-기다림" and story.id in pinned
            or story.status == "반영됨" and story.id in delivered)]

    def cited(self, texts: Iterable[bytes]) -> set[str]:
        """Applied stories that the specification names as a source, or that replaced one, also without a `결정` section."""
        named = {sid for text in texts for sid in re.findall(rf"(?<![A-Za-z0-9_-]){STORY_ID}(?!\d)", unquote(text.decode("utf-8")))}
        for sid in list(named):
            while (story := self.stories.get(sid)) and (sid := story.replaced_by) and sid not in named:
                named.add(sid)
        return {sid for sid in named if sid in self.stories and self.stories[sid].status == "반영됨"}

    def blocking(self, features: set[int] | None = None) -> list[Story]:
        return [story for story in self.waiting() if story.blocking and
                (features is None or not story.features or features.intersection(story.features))]

    def work_items(self) -> list[dict]:
        """The cycle ledger's execution view; free text and parsing stay in the stories."""
        rows = []
        for story in sorted(self.stories.values(), key=lambda row: row.number):
            if not story.tasks or story.outline_edits or story.status == "답-기다림":
                continue
            plan = story.fenced_json("slice") if story.reopens else None
            abandoned = story.fenced_json("abandon") if plan else None
            if plan is not None:
                from productforge.slice_plan import validate_plan

                plan = validate_plan(plan)
                if abandoned is not None and (not isinstance(abandoned, list) or set(abandoned) != plan["transfers"].keys()
                                              or plan["slice_id"] == story.id):
                    raise ValueError(f"{story.id}: 포기는 원래 슬라이스에서 되돌릴 기능을 모두 적으세요.")
            rows.append({"id": story.id, "n": story.number, "path": story.path, "digest": story.digest, "old": story.old,
                         "kind": "outline_revise" if story.reopens else "adjust",
                         "status": {"반영-기다림": "confirmed" if story.reopens else "queued",
                                    "반영됨": "applied", "바뀜": "superseded"}[story.status],
                         "directives": [f"D{n}: {text}" for n, text in story.tasks.items() if n not in story.dropped],
                         "features": list(story.features),
                         "directive_features": {f"D{n}": list(named) for n, named in story.task_features.items()
                                                if n not in story.dropped},
                         **({"slice_plan": plan} if plan is not None else {}),
                         **({"abandoned": abandoned} if abandoned else {})})
        return rows

    def queued(self) -> list[dict]:
        return [row for row in self.work_items() if row["kind"] == "adjust" and row["status"] == "queued"]

    def pending_outline_edits(self) -> list[Story]:
        return sorted((story for story in self.stories.values()
                       if story.status == "반영-기다림" and story.outline_edits),
                      key=lambda story: story.number)

    def review_stories(self) -> dict[str, str]:
        return {story.id: story.digest for story in self.valid()}

    def to_carry_out(self, ident: str, pinned: Collection[str]) -> bool:
        """An answer is work while its story is a decision, or waits and is `pinned` for this Cycle; not once applied."""
        story = self.stories.get(ident)
        return bool(story) and (story.status == "유효" or story.status == "반영-기다림" and story.id in pinned)

    def answers(self, candidates: Iterable[str], features: Mapping[int, str],
                pinned: Collection[str]) -> tuple[dict[str, list[str]], list[dict]]:
        selected: dict[str, list[str]] = {}
        answers = []
        for ident in dict.fromkeys(candidates):
            story = self.stories.get(self.resolve(ident))
            if not story or not self.to_carry_out(story.id, pinned) or not story.words or not story.sections.get("질문"):
                continue
            placed = [features[number] for number in story.features if number in features]
            for fid in placed or [""]:
                if fid:
                    selected.setdefault(fid, []).append(f"{story.id} 반영")
                answers.append({"question": ident, "requirement": "none", "feature": fid, "adr": story.id})
        return selected, answers


def directory_files(project: Path) -> dict[str, bytes]:
    directory = project / DIRECTORY
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError(f"{DIRECTORY}/: 일반 디렉터리여야 합니다.")
    files = {}
    for path in directory.iterdir() if directory.is_dir() else ():
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"{DIRECTORY}/{path.name}: 일반 파일이어야 합니다.")
        files[f"{DIRECTORY}/{path.name}"] = path.read_bytes()
    return files


def tree_files(tree) -> dict[str, bytes]:
    if DIRECTORY in tree.files:
        raise ValueError(f"{DIRECTORY}/: 일반 디렉터리여야 합니다.")
    return {path: tree.blob(path) for path in tree.files if path.startswith(f"{DIRECTORY}/")}


def feature_list(text: str, feature_path: str, stories: Iterable[Story]) -> str:
    """Replace the generated section without changing the authored sections around it."""
    heading_name = VALID_DECISIONS.removeprefix("## ")
    rows = [f"- [{story.title}]({posixpath.relpath(story.path, posixpath.dirname(feature_path))})"
            for story in stories]
    body = "\n" + "\n".join(rows or ["- 없음"])
    prefix, pairs = _split_markdown_sections(text)
    for index, (heading, _) in enumerate(pairs):
        if heading.rstrip(" \t") == heading_name:
            trailing = "\n\n" if index + 1 < len(pairs) else "\n"
            pairs[index] = (heading_name, body + trailing)
            return _join_markdown_sections(prefix, pairs)
    if pairs:
        last_heading, last_content = pairs[-1]
        pairs[-1] = (last_heading, last_content.rstrip("\n") + "\n\n")
    else:
        prefix = prefix.rstrip() + "\n\n"
    pairs.append((heading_name, body + "\n"))
    return _join_markdown_sections(prefix, pairs)


def authored_spec(name: str, raw: bytes) -> bytes:
    """A spec file (path under spec/) as its authors wrote it, without the generated decision list."""
    if not re.fullmatch(r"기능/([^/]+)/\1\.md", name):
        return raw
    try:
        prefix, pairs = _split_markdown_sections(raw.decode("utf-8"))
    except ValueError:
        return raw
    kept = [row for row in pairs if row[0].rstrip(" \t") != VALID_DECISIONS.removeprefix("## ")]
    return (_join_markdown_sections(prefix, kept).rstrip() + "\n").encode()


def revise_state(story: Story, status: str, *, changes: str | None = None, replaced_by: str | None = None,
                 confirmation: str | None = None, blocking: bool | None = None) -> bytes:
    """Keep authored bytes intact, appending a separately supplied confirmation if present."""
    is_blocking = story.blocking if blocking is None else blocking
    head = [TAGS, f"status: {status}", f"features: [{', '.join(map(str, story.features))}]"]
    if is_blocking and status == "답-기다림":
        head.append("blocking: true")
    if story.old:
        head.append(f"old: [{', '.join(story.old)}]")
    if replaced_by or story.replaced_by:
        head.append(f"replaced_by: {replaced_by or story.replaced_by}")
    heading, _, rest = story.body.partition("\n")
    prefix, pairs = _split_markdown_sections(rest)
    sections = dict(pairs)
    touched: set[str] = set()
    if changes is not None:
        sections["바뀐 것"] = f"{plain(changes)}\n"
        touched.add("바뀐 것")
    if confirmation is not None:
        addition = quote(confirmation)
        if "소유자의 말" in sections:
            sections["소유자의 말"] = f"{sections['소유자의 말'].rstrip(chr(10))}\n\n{addition}"
        else:
            sections["소유자의 말"] = addition
        touched.add("소유자의 말")
    ordered = [(name, sections[name]) for name in _SECTIONS if name in sections]
    if touched:
        for index, (name, content) in enumerate(ordered):
            next_name = ordered[index + 1][0] if index + 1 < len(ordered) else None
            if name in touched:
                trailing = "\n\n" if next_name is not None else "\n"
                if name == "소유자의 말":
                    ordered[index] = (name, content.rstrip("\n") + trailing)
            elif next_name in touched and not content.endswith("\n\n"):
                ordered[index] = (name, content.rstrip("\n") + "\n\n")
    body = f"{heading}\n" + _join_markdown_sections(prefix, ordered)
    raw = f"---\n{chr(10).join(head)}\n---\n{body}".replace("\n", story.newline).encode()
    parse(story.path, raw)
    return raw


def apply_work_items(project: Path, ids: Iterable[str]) -> list[str]:
    from productforge import spec_layout
    from productforge.specs import parse_cycles

    current = Records.from_dir(project)
    selected = [current.stories[ident] for ident in dict.fromkeys(ids)]
    cycles = parse_cycles(project)
    try:
        numbers = {feat.id: str(feat.number) for feat in spec_layout.from_project_dir(project).features}
    except (OSError, ValueError):
        numbers = {}
    for story in selected:
        if story.status == "반영됨":
            continue
        if story.status != "반영-기다림" or not story.tasks or story.outline_edits:
            raise ValueError(f"{story.id}: 반영을 기다리는 Cycle 또는 개요 작업이 아닙니다.")
        states = [(row["cycle"], state) for row in cycles if (state := row.get("adjustments_status", {}).get(story.id))]
        cycle = next((number for number, state in reversed(states) if state["status"] == "applied"), None)
        old_changes = story.sections.get("바뀐 것", "").rstrip("\n")
        if cycle:
            items = [str(number) for number in story.tasks if number not in story.dropped]
            reported = sorted({numbers.get(fid, fid) for _, state in states
                               for fid, mark in state["features"].items() if mark == "applied"}, key=lambda n: (len(n), n))
            detail = f"- C-{cycle}: 할 일 {', '.join(items)} 반영 확인" + (f" (기능 {', '.join(reported)})" if reported else "") + "."
            old_changes = "\n".join(filter(None, (old_changes, detail)))
        _write(project / story.path, revise_state(story, "반영됨", changes=old_changes or None))
    return [story.id for story in selected]


def _write(path: Path, raw: bytes) -> None:
    from productforge.specs import _write_atomic

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, raw)


def write_story(project: Path, sid: str, title: str, **content) -> str:
    """Write shown text once, or answer and rename a still-open question once."""
    files = directory_files(project)
    if content.keys() & {"old", "changes", "replaced_by"}:
        raise ValueError("이전 번호와 반영 결과는 프로그램만 씁니다.")
    # A stopped answer may have written the new file before unlinking its old name.
    candidates = [parse(path, raw) for path, raw in files.items()
                  if (match := STORY_FILE.fullmatch(Path(path).name)) and match[1] == sid]
    retry = None
    if len(candidates) == 2 and sum(row.status == "답-기다림" for row in candidates) == 1:
        retry = next(row for row in candidates if row.status != "답-기다림")
        files.pop(retry.path)
    current = Records(files)
    prior = current.stories.get(sid)
    if prior is not None:
        content["old"] = prior.old
    path, raw = render_story(sid, title, **content)
    if retry and (path != retry.path or (project / path).read_bytes() != raw):
        raise ValueError(f"{sid}: 이름을 바꾸던 기록과 다시 쓰려는 내용이 다릅니다.")
    if prior is not None:
        if path == prior.path and (project / path).read_bytes() == raw:
            return path
        new = parse(path, raw)
        if (prior.status != "답-기다림" or new.status not in {"유효", "반영-기다림"}
                or new.sections["상황"].strip("\n") != prior.sections["상황"].strip("\n")
                or new.sections.get("질문", "").strip("\n") != prior.sections.get("질문", "").strip("\n")):
            raise ValueError(f"{sid}: 이미 기록한 이야기를 다시 쓸 수 없습니다.")
    elif sid != INTAKE and _number(sid) != current.next_number():
        raise ValueError(f"다음 이야기 번호는 결정-{current.next_number():03}입니다.")
    if not retry:
        _write(project / path, raw)
    if prior and path != prior.path:
        (project / prior.path).unlink()
    return path


def _question_situation(requirement: str, role: str) -> str:
    return f"{role} 검토에서 {requirement}에 답이 필요했다." if requirement != "none" else f"{role} 검토에서 답이 필요했다."


def _question_text(text: str) -> str:
    """Keep a reviewer's Markdown inside the question section."""
    rows, fence = _scan(text.strip())
    body = "".join("#" + line if outside and line.startswith("## ") else line for line, outside in rows)
    return body + (f"\n{fence}" if fence else "")


def match_questions(data: Records, question: dict) -> list[str]:
    situation = _question_situation(question["requirement"], question.get("raised_by") or "ProductForge")
    return [story.id for story in data.stories.values()
            if story.status != "바뀜"
            and story.sections["상황"].strip("\n") == plain(situation)
            and story.sections.get("질문", "").strip("\n") == plain(_question_text(question["text"])).strip("\n")]


def record_question(project: Path, text: str, requirement: str, role: str, *, blocking: bool) -> str:
    from productforge import spec_layout

    if not isinstance(requirement, str) or not re.fullmatch(r"REQ-[1-9][0-9]*|none", requirement):
        raise ValueError("질문의 근거는 REQ 번호나 none이어야 합니다.")
    if type(blocking) is not bool or any(not isinstance(value, str) or not value.strip() for value in (text, role)):
        raise ValueError("질문에는 내용, 작성자와 참·거짓의 막는 표시가 필요합니다.")
    features: tuple[int, ...] = ()
    if requirement != "none" and (project / "spec" / spec_layout.OUTLINE_PATH).is_file():
        number = int(requirement[4:])
        features = tuple(feat.number for feat in spec_layout.from_project_dir(project).features
                         if feat.band[0] <= number <= feat.band[1])
    data = Records.from_dir(project)
    existing = match_questions(data, {"requirement": requirement, "raised_by": role, "text": text, "blocking": blocking})
    if existing:
        story = data.stories[existing[-1]]
        if story.status == "답-기다림" and blocking and not story.blocking:
            _write(project / story.path, revise_state(story, story.status, blocking=True))
        return story.id
    situation = _question_situation(requirement, role)
    sid = f"결정-{data.next_number():03}"
    title = shorten(text, 40, placeholder="") or " ".join(text.split())[:40]
    if not re.search(r"[가-힣A-Za-z0-9]", unicodedata.normalize("NFC", title)):
        title = "검토에서 물을 것"
    write_story(project, sid, title, status="답-기다림", situation=situation, question=_question_text(text),
                features=features, blocking=blocking)
    return sid


def commit_files(repo: Path, base: str, files: Mapping[str, bytes], message: str) -> str:
    """Publish these exact files with a compare-and-swap; never commit the caller's staged changes."""
    from productforge.source_pin import _git, _text

    with TemporaryDirectory() as temp:
        index = Path(temp) / "index"

        def git(*args, **kw):
            return _text(_git(repo, *args, check=True, index=index, **kw).stdout)

        git("read-tree", base)
        for path, raw in files.items():
            oid = git("hash-object", "-w", "--stdin", data=raw)
            git("update-index", "--add", "--cacheinfo", f"100644,{oid},{path}")
        tip = git("commit-tree", git("write-tree"), "-p", base, "-m", message)
    _git(repo, "update-ref", "HEAD", tip, base, check=True)
    try:
        _git(repo, "restore", f"--source={tip}", "--staged", "--worktree", "--", *files, check=True)
    except ValueError as error:
        raise RuntimeError(f"커밋 {tip}은 반영됐지만 작업 폴더를 갱신하지 못했습니다: {error}") from error
    return tip


def settle_commit(repo: Path) -> None:
    """Finish a commit_files that stopped after moving HEAD: its files may still be the parent's in the folder or index."""
    from productforge.source_pin import _git, _text

    subject = _text(_git(repo, "log", "-1", "--format=%s", "HEAD").stdout)
    if not re.match(rf"spec\([^)]+\): (?:{APPROVAL_ID} |개요 문장 수정 {STORY_ID}$)", subject):
        return

    def blob(spec):
        found = _git(repo, "cat-file", "blob", spec)
        return None if found.returncode else found.stdout

    names = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", "HEAD", check=True).stdout.decode().split("\0")
    behind = []
    for name in filter(None, names):
        old, new = blob(f"HEAD^:{name}"), blob(f"HEAD:{name}")
        path = repo / name
        found = {path.read_bytes() if path.is_file() else None, blob(f":{name}")}
        if found != {new} and found <= {old, new}:
            behind.append(name)
    if behind:
        _git(repo, "restore", "--source=HEAD", "--staged", "--worktree", "--", *behind, check=True)


def refresh_feature_lists(project: Path) -> list[str]:
    from productforge import spec_layout

    data = Records.from_dir(project)
    layout = spec_layout.from_project_dir(project)
    paths = []
    for feat in layout.features:
        rel = f"spec/{feat.document}"
        path = project / rel
        before = path.read_bytes()
        raw = feature_list(before.decode(), rel, data.valid(feat.number)).encode()
        if raw != before:
            _write(path, raw)
            paths.append(rel)
    return paths


def annotate_replacement(project: Path, previous: str, successor: str, *, part: str | None = None) -> str:
    from productforge.specs import parse_cycles

    data = Records.from_dir(project)
    story = data.stories.get(previous)
    if not story or successor not in data.stories or previous == successor:
        raise ValueError("기존 결정과 대신하는 결정을 모두 적으세요.")
    item = re.fullmatch(r"할 일 ([1-9][0-9]*)", part or "")
    number = int(item[1]) if item else 0
    if story.replaced_by == successor or story.dropped.get(number) == successor:
        return story.path
    if story.replaced_by:
        raise ValueError(f"{previous}: 이미 {story.replaced_by}에서 정합니다.")
    if not part and story.status == "반영됨" and story.outline_edits:
        raise ValueError("이미 반영한 개요 문장 수정은 통째로 바꿀 수 없습니다. --part로 바뀐 부분만 적거나 새 문장 수정 또는 개요 다시 조정을 쓰세요.")
    if not part and story.status == "답-기다림" and not (data.stories[successor].words or data.stories[successor].status == "답-기다림"):
        raise ValueError(f"{previous}: 답을 기다리는 질문은 소유자의 말이 있는 결정으로만 대신할 수 있습니다.")
    status = story.status if part else "바뀜"
    dropped = ""
    if story.status == "반영-기다림" and (item or not part):
        from productforge.integration_plan import performed_items

        row = next((row for row in data.work_items() if row["id"] == previous), None)
        done = {int(key[1:]) for key in performed_items(parse_cycles(project), row)} if row else set()
        if not part and done:
            raise ValueError("Cycle에서 이미 반영한 할 일이 있습니다. 바뀐 부분만 적으세요.")
        if item:
            if number not in story.tasks or number in story.dropped:
                raise ValueError(f"{previous}: {part}은 바꿀 수 있는 할 일이 아닙니다.")
            if story.outline_edits or story.reopens:
                raise ValueError(f"{previous}: 개요를 바꾸는 할 일은 --part 없이 통째로 바꾸세요.")
            if number not in done:
                dropped = "반영하지 않고 "
                if story.tasks.keys() <= {number, *story.dropped, *done}:
                    status = "반영됨"
    notice = f"- {part}: {dropped}이제 {successor}에서 정합니다." if part else f"- 이제 {successor}에서 정합니다."
    prior = story.sections.get("바뀐 것", "").rstrip("\n")
    if notice in prior.splitlines():
        return story.path
    raw = revise_state(story, status, changes="\n".join(filter(None, (prior, notice))),
                       replaced_by=None if part else successor)
    Records({**directory_files(project), story.path: raw})
    _write(project / story.path, raw)
    return story.path


def record_approval(project: Path, aid: str, kind: str, words: str, *, now: datetime | None = None) -> str:
    """Commit one approval on a clean tree so that its exact Outline can be recovered."""
    from productforge import spec_layout
    from productforge.source_pin import _git, _text

    repo, project_id = project.parent, project.name
    settle_commit(repo)
    given, words = words, re.sub(r"\r?\n\Z", "", words)  # the end of the file it was read from
    relative = f"{project_id}/{APPROVALS}"
    base = _text(_git(repo, "rev-parse", "HEAD", check=True).stdout)
    current = Records.from_dir(project)
    rows = current.approvals
    if match := re.fullmatch(APPROVAL_ID, aid):
        number = int(match[0].split("-")[1])
    else:
        raise ValueError("승인 번호를 적으세요.")
    if number <= len(rows):
        prior = rows[number - 1]
        if prior.kind == kind and prior.words in (words, given):
            return approval_commit(repo, project_id, _text(_git(repo, "rev-parse", "HEAD", check=True).stdout), prior)
        raise ValueError(f"{aid}: 다른 말로 기록한 승인이 있습니다.")
    if number != len(rows) + 1:
        raise ValueError(f"다음 승인 번호는 승인-{len(rows) + 1}입니다.")
    if kind == KINDS[0] and _FROM_AGENT.match(words):
        raise ValueError("개요는 소유자만 승인할 수 있습니다. 에이전트의 말로는 승인을 기록하지 않습니다.")
    if kind == KINDS[0] and not (project / "spec" / spec_layout.OUTLINE_PATH).is_file():
        raise ValueError("승인할 개요가 없습니다.")
    if _git(repo, "status", "--porcelain=v1", "-z", check=True).stdout:
        raise ValueError("승인은 작업 폴더에 커밋하지 않은 변경이 없을 때만 기록합니다.")
    row = Approval(aid, (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), kind, words)
    raw = (f"---\n{TAGS}\n---\n{APPROVAL_HEADER}" + "".join(item.line() for item in [*rows, row])).encode()
    parse_approvals(raw)
    return commit_files(repo, base, {relative: raw}, f"spec({project_id}): {aid} {kind}")


def story_commit(tree, story: Story, *, applied: bool = False) -> str:
    from productforge.source_pin import _git, _text

    path = f"{tree.project}/{story.path}"
    commits = _text(_git(tree.repo, "log", "--full-history", "--reverse", "--topo-order", "--format=%H", tree.pin,
                        "--", path, check=True).stdout).splitlines()
    for commit in commits:
        found = _git(tree.repo, "cat-file", "blob", f"{commit}:{path}")
        if not found.returncode and (not applied or parse(story.path, found.stdout).status == "반영됨"):
            return commit
    return ""


def approval_commit(repo: Path, project: str, pin: str, row: Approval) -> str:
    from productforge.source_pin import _git, _text

    path = f"{project}/{APPROVALS}"
    commits = _text(_git(repo, "log", "--full-history", "--reverse", "--topo-order", "--format=%H", pin,
                        "--", path, check=True).stdout).splitlines()
    earlier: list[Approval] = []
    approved = ""
    for commit in commits:
        found = _git(repo, "cat-file", "blob", f"{commit}:{path}")
        rows = parse_approvals(found.stdout) if not found.returncode else []
        if rows[:len(earlier)] != earlier:
            raise ValueError(f"{APPROVALS}: 이미 적은 승인 행이 바뀌었습니다.")
        if not approved and row in rows:
            approved = commit
        earlier = rows
    if not approved:
        raise ValueError(f"{row.id}: 승인 행을 추가한 커밋이 없습니다.")
    return approved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_dir", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("next", help="show next decision and approval numbers")
    commands.add_parser("features", help="regenerate the decisions listed by each feature")
    question = commands.add_parser("question", help="record a returned Work question without an owner answer")
    question.add_argument("input", type=Path, help="one returned JSON question")
    change = commands.add_parser("replace", help="annotate full or partial replacement by another story")
    change.add_argument("previous")
    change.add_argument("successor")
    change.add_argument("--part")
    story = commands.add_parser("story", help="record the displayed story or answer an open question")
    story.add_argument("id")
    story.add_argument("input", type=Path, help="JSON with title, status, situation, and optional story sections")
    story.add_argument("--show", action="store_true", help="print the proposed file without writing it")
    approval = commands.add_parser("approval", help="commit the owner's exact approval on a clean tree")
    approval.add_argument("id")
    approval.add_argument("kind", choices=KINDS)
    approval.add_argument("words", type=Path, help="UTF-8 file containing only the owner's message")
    args = parser.parse_args(argv)
    try:
        settle_commit(args.project_dir.resolve().parent)
        if args.command == "next":
            rows = Records.from_dir(args.project_dir)
            print(f"결정-{rows.next_number():03} 승인-{len(rows.approvals) + 1}")
        elif args.command == "features":
            print("\n".join(refresh_feature_lists(args.project_dir)))
        elif args.command == "question":
            row = json.loads(args.input.read_bytes())
            print(record_question(args.project_dir, row["text"].strip(), row["requirement"],
                                  row.get("raised_by") or "ProductForge", blocking=row.get("blocking", True)))
        elif args.command == "replace":
            print(annotate_replacement(args.project_dir, args.previous, args.successor, part=args.part))
        elif args.command == "story":
            data = json.loads(args.input.read_bytes())
            if args.show:
                sys.stdout.buffer.write(render_story(args.id, **data)[1])
            else:
                print(write_story(args.project_dir, args.id, **data))
        else:
            from productforge import admission, config, outline_change

            project = args.project_dir.resolve()
            root = config.repo_root()
            text = args.words.read_bytes().decode()
            if project.parent.is_relative_to(root / "Tmp" / "worktrees" / "Vaults" / "Specs"):
                with admission.admission_lock(root):
                    if args.kind == "개요 전체" and outline_change.open_works(project.name, root):
                        raise ValueError("끝나지 않은 작업이 있어 개요를 승인할 수 없습니다.")
                    print(record_approval(project, args.id, args.kind, text))
            else:
                print(record_approval(project, args.id, args.kind, text))
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
