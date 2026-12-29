"""The project's terms (`<project>/spec/용어.md`): read at a pinned Specs commit, checked, and given to every model turn."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path
import re

from productforge import spec_layout, specs
from productforge.source_pin import _git

MAX_BYTES = 5 * 1024
HEADER = ("쓰는 말", "뜻", "쓰지 않는 말", "이어지는 말", "코드")
AMBIGUOUS = "헷갈리기 쉬운 말"
NO_TERMS = "없음"

_ALNUM = "0-9A-Za-z"
_QUOTED = re.compile(rf"\"[^\"\n]*\"|“[^”\n]*”|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』|(?<![{_ALNUM}])'[^'\n]*'(?![{_ALNUM}])")
_LINK_TARGET = re.compile(r"(?<=\])\((?:<[^<>\n]*>|[^()\n]|\([^()\n]*\))*\)|https?://[^\s)>\]]+")


class TermsError(ValueError):
    """The terms are missing or invalid, so no model turn may start."""


@dataclass(frozen=True)
class Terms:
    """The exact text a turn receives and the digest that names that version."""

    project: str
    text: str
    digest: str

    @property
    def key(self) -> str:
        """Names the brief and agent files, so two projects or versions never share one."""
        return f"{self.project}-{self.digest.removeprefix('sha256:')[:12]}" if self.text else f"{self.project}-none"


def none(project: str) -> Terms:
    """The recorded absence, allowed only before the first Outline approval or without a pinned specification."""
    return Terms(project, "", NO_TERMS)


def _body_with_offset(text: str) -> tuple[list[str], int]:
    """Strip YAML front matter if present and return (body_lines, 0-based line offset)."""
    raw = text.replace("\r\n", "\n")
    if raw.startswith("---\n"):
        try:
            _, body, start = spec_layout.split_front_matter(f"spec/{spec_layout.TERMS_PATH}", raw)
            return body.split("\n"), start - 1
        except ValueError:
            pass
    return raw.splitlines(), 0


def _parse_rows(text: str) -> tuple[dict[str, tuple[str, ...]], dict[str, int], list[tuple[str, tuple[str, ...], list[str], str]]]:
    """Parse the table once, retaining the original rows for pass reuse."""
    source = f"spec/{spec_layout.TERMS_PATH}"
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"{source}: 5 KB를 넘습니다. 뜻을 짧게 줄여 주세요.")
    lines, offset = _body_with_offset(text)
    visible, _ = specs._markdown(lines)
    blocks: list[list[tuple[int, str]]] = []
    for number, line in visible:
        if line.lstrip().startswith("|"):
            if blocks and blocks[-1][-1][0] == number - 1:
                blocks[-1].append((number, line))
            else:
                blocks.append([(number, line)])
    if len(blocks) != 1 or len(blocks[0]) < 3 or tuple(specs._cells(blocks[0][0][1], source)) != HEADER or not all(
            re.fullmatch(r":?-+:?", cell) for cell in specs._cells(blocks[0][1][1], source)):
        raise ValueError(f"{source}: '{' | '.join(HEADER)}' 표가 하나 있어야 합니다.")
    if (len(spans := specs._section_spans(lines, AMBIGUOUS)) != 1
            or spans[0][0] <= blocks[0][-1][0]):
        raise ValueError(f"{source}: 표 다음에 '## {AMBIGUOUS}' 절이 하나 있어야 합니다.")
    problems: list[str] = []
    words: dict[str, tuple[str, ...]] = {}
    codes: dict[str, int] = {}
    rows: list[tuple[str, tuple[str, ...], list[str], str]] = []
    for number, line in blocks[0][2:]:
        file_line = number + offset
        cells = specs._cells(line, source)
        if len(cells) != len(HEADER) or not cells[0] or not cells[1]:
            problems.append(f"{source}:{file_line}: 칸은 다섯 개여야 하고 '쓰는 말'과 '뜻'은 비울 수 없습니다.")
            continue
        if cells[0] in words:
            problems.append(f"{source}:{file_line}: '{cells[0]}'을(를) 두 번 적었습니다.")
        words[cells[0]] = tuple(word for part in cells[2].split(",") if (word := part.strip()))
        row_codes = [name for match in specs._INLINE_CODE.finditer(cells[4]) if (name := match[2].strip())]
        rows.append((cells[0], words[cells[0]], row_codes, line))
        for name in row_codes:
            if name in codes:
                problems.append(f"{source}:{file_line}: 코드 이름 '{name}'을(를) 두 번 적었습니다.")
            else:
                codes[name] = file_line
    for word in sorted(words.keys() & {unused for row in words.values() for unused in row}):
        problems.append(f"{source}: '{word}'이(가) 쓰는 말과 쓰지 않는 말에 모두 있습니다.")
    if problems:
        raise ValueError("\n".join(problems))
    return words, codes, rows


def used_rows(content: bytes, feature_files: Iterable[bytes]) -> bytes:
    """Return just the rows whose words or code names occur in the feature's files."""
    if not content:
        return b""
    _, _, rows = _parse_rows(content.decode("utf-8"))
    text = "\n".join(data.decode("utf-8", "replace") for data in feature_files)
    return "\n".join(sorted(line for word, unused, codes, line in rows
                            if any(_pattern(w).search(text) for w in (word, *unused))
                            or any(re.search(rf"(?<![{_ALNUM}_]){re.escape(code)}(?![{_ALNUM}_])", text) for code in codes))).encode()


def parse(text: str) -> dict[str, tuple[str, ...]]:
    """Return each used word with its unused words, or raise ValueError with every problem."""
    return _parse_rows(text)[0]


def code_names(text: str) -> dict[str, int]:
    """Return {code_name: 1-based line} declared in the terms table, or {} when malformed."""
    try:
        return _parse_rows(text)[1]
    except ValueError:
        return {}


def failures(content: bytes) -> list[str]:
    """Structure problems of the terms file, for the Outline check."""
    try:
        parse(specs._decode(f"spec/{spec_layout.TERMS_PATH}", content))
    except ValueError as error:
        return str(error).splitlines()
    return []


def read(repo: str | Path, project: str, commit: str) -> Terms:
    """Return the terms at an exact Specs commit; missing or invalid terms stop the turn."""
    path = f"{project}/spec/{spec_layout.TERMS_PATH}"
    found = _git(repo, "--no-replace-objects", "cat-file", "blob", f"{commit}:{path}")
    if found.returncode:
        raise TermsError(f"용어 문서가 없어 작업을 시작하지 않았습니다: {commit[:12]}의 {path}")
    if problems := failures(found.stdout):
        raise TermsError("용어 문서에 문제가 있어 작업을 시작하지 않았습니다:\n" + "\n".join(problems))
    return Terms(project, found.stdout.decode("utf-8"), f"sha256:{sha256(found.stdout).hexdigest()}")


def read_for_outline(repo: str | Path, project: str, commit: str, *, approved: bool) -> Terms:
    """An Outline Work writes the first terms itself, so before any approval it may start without them."""
    try:
        return read(repo, project, commit)
    except TermsError:
        if approved:
            raise
        return none(project)


def render(terms: Terms) -> str:
    """The section appended to a turn's system instructions."""
    return (f"\n\n# 이 프로젝트의 용어\n\nUse these words in every text you write. Never write a word of the "
            f"`{HEADER[2]}` column.\n\n{terms.text.strip()}\n" if terms.text else "")


# --- Words a turn may not add -------------------------------------------------------


def _pattern(word: str) -> re.Pattern[str]:
    """Particles may follow a word; a letter of the same script before it makes another word."""
    before = f"(?<![{_ALNUM}가-힣])" if re.match("[가-힣]", word) else f"(?<![{_ALNUM}])"
    after = f"(?![{_ALNUM}])" if re.search(f"[{_ALNUM}]$", word) else ""
    return re.compile(before + re.escape(word) + after, re.IGNORECASE)


def _prose(text: str) -> dict[int, str]:
    """Lines outside front matter, fences and block quotes, without code spans, link targets and quotations."""
    lines, offset = _body_with_offset(text)
    prose = {}
    for number, line in specs._markdown(lines)[0]:
        if line.lstrip().startswith(">") or specs._DEFINITION.fullmatch(line):
            continue
        for pattern in (specs._INLINE_CODE, _LINK_TARGET, _QUOTED):
            line = pattern.sub(" ", line)
        prose[number + offset] = line
    return prose


def _uses(prose: Mapping[int, str], numbers: range, kept: re.Pattern[str], unused: re.Pattern[str]) -> Iterator[int]:
    for number in numbers:
        line = kept.sub(lambda match: "\0" * len(match[0]), prose.get(number, ""))
        for _ in unused.finditer(line):
            yield number


def added_uses(words: Mapping[str, tuple[str, ...]], path: str, before: str, after: str) -> list[str]:
    """Unused words in text the turn added; a word that the replaced lines already held is not reported."""
    if not words or before == after:
        return []
    instead: dict[str, list[str]] = {}
    for word, row in words.items():
        for unused in row:
            instead.setdefault(unused, []).append(word)
    kept = re.compile("|".join(_pattern(word).pattern for word in sorted(words, key=len, reverse=True)), re.IGNORECASE)
    old, new = _prose(before), _prose(after)
    hunks = [(range(a + 1, b + 1), range(c + 1, d + 1)) for tag, a, b, c, d in SequenceMatcher(
        None, before.splitlines(), after.splitlines(), autojunk=False).get_opcodes() if tag in ("replace", "insert")]
    found = []
    for unused, use in instead.items():
        pattern = _pattern(unused)
        for removed, added in hunks:
            uses = list(_uses(new, added, kept, pattern))
            for number in dict.fromkeys(uses[sum(1 for _ in _uses(old, removed, kept, pattern)):]):
                found.append((number, f"{path}:{number}: '{unused}' 대신 '{"' 또는 '".join(use)}'을(를) 쓰세요."))
    return [message for _, message in sorted(found)]


def added_failures(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> list[str]:
    """Check one turn's `spec/`-relative files against the terms of the tree it leaves."""
    if spec_layout.TERMS_PATH not in after or failures(after[spec_layout.TERMS_PATH]):
        return []  # The Outline check reports missing or invalid terms.
    words = parse(after[spec_layout.TERMS_PATH].decode("utf-8"))
    return [message for path, data in sorted(after.items())
            if path.endswith(".md") and path != spec_layout.TERMS_PATH and data != before.get(path)
            for message in added_uses(words, f"spec/{path}", before.get(path, b"").decode("utf-8", "replace"),
                                      data.decode("utf-8", "replace"))]
