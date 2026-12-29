"""Single authority for the four-level specification layout under `<project>/spec/`.

Layout:
  Outline.md                                 tags: [층/outline]
  용어.md                                    tags: [층/용어]
  외부-규칙.md                               tags: [층/외부-규칙]
  features/<n>-<이름>/
    <n>-<이름>.md                            id, reqs, [authority], tags: [층/기능]
    REQ-<m>-<이름>.md                        tags: [층/요구사항]
    기준/기준-<n>-<nn>-<이름>.md             tags: [층/기준]

Every other module asks this module for spec paths, feature metadata and legacy
cycle path mapping instead of building or matching spec paths itself.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
import posixpath
import re
import unicodedata
from urllib.parse import unquote

OUTLINE_PATH = "Outline.md"
TERMS_PATH = "용어.md"
EXTERNAL_PATH = "외부-규칙.md"
FEATURES_DIR = "features"
RULES_SUBDIR = "기준"

NUMBER = r"[1-9][0-9]*"
FEATURE_ID_PATTERN = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
FEATURE_ID_RE = re.compile(rf"\A{FEATURE_ID_PATTERN}\Z")
SEGMENT_RE = re.compile(r"\A[가-힣A-Za-z0-9-]+\Z")
REQ_ID_RE = re.compile(rf"\AREQ-({NUMBER})\Z")
RULE_ID_RE = re.compile(rf"\A기준-({NUMBER})-(0[1-9]|[1-9][0-9]+)\Z")
BAND_RE = re.compile(rf"\AREQ-({NUMBER})\s*(?:\.\.|–|—|-|~)\s*REQ-({NUMBER})\Z")
OUTLINE_FEATURE_HEADER = ("기능", "하는 일", "위치")
SOFT_REQ_LIMIT_BYTES = 30 * 1024

TAGS = {
    "outline": "층/outline",
    "terms": "층/용어",
    "external": "층/외부-규칙",
    "feature": "층/기능",
    "req": "층/요구사항",
    "rule": "층/기준",
}

_FEATURE_DIR_RE = re.compile(rf"\A({NUMBER})-([가-힣A-Za-z0-9-]+)\Z")
_REQ_STEM_RE = re.compile(rf"\A(REQ-({NUMBER}))-([가-힣A-Za-z0-9-]+)\Z")
_RULE_STEM_RE = re.compile(rf"\A(기준-({NUMBER})-(0[1-9]|[1-9][0-9]+))-([가-힣A-Za-z0-9-]+)\Z")
_CHAPTER_HEADING_RE = re.compile(rf"\A## ({NUMBER})\.\s+(\S.*?)\s*\Z")
_FEATURE_MENTION_RE = re.compile(rf"(?<![0-9가-힣A-Za-z_-])기능\s+({NUMBER})(?![0-9])")
_FEATURE_LINK_RE = re.compile(rf"\A\[({NUMBER})\.\s+([^\]]+)\]\(([^()\s]+)\)\Z")
_H1_RE = re.compile(r"\A# (\S.*?)\s*\Z")
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_LEGACY_TOP = {"index": OUTLINE_PATH, "ontology": TERMS_PATH, "external": EXTERNAL_PATH}
_LEGACY_FEATURE_RE = re.compile(rf"\Aspec/{FEATURES_DIR}/({FEATURE_ID_PATTERN})(?:\.md|/.+)\Z")
_LEGACY_FACT_ID_RE = re.compile(rf"\A({FEATURE_ID_PATTERN})/F-({NUMBER})\Z")


@dataclass(frozen=True)
class ParsedPath:
    kind: str  # "outline" | "terms" | "external" | "feature" | "req" | "rule"
    path: str
    feature_number: int | None = None
    feature_dir: str | None = None
    feature_slug: str | None = None
    req_id: str | None = None
    req_number: int | None = None
    rule_id: str | None = None
    rule_number: int | None = None
    title_slug: str | None = None


@dataclass(frozen=True)
class OutlineFeatureRow:
    number: int
    title: str
    link: str
    summary: str
    location: str
    line: int
    raw_line: str


@dataclass(frozen=True)
class OutlineChapter:
    number: int
    title: str
    line: int
    end_line: int
    text: str
    features_mentioned: frozenset[int]


@dataclass(frozen=True)
class FeatureLayout:
    number: int
    title: str
    id: str
    directory: str
    document: str
    req_files: tuple[str, ...]
    rule_files: tuple[str, ...]
    band: tuple[int, int]
    authority: str | None
    summary: str
    location: str
    outline_line: int
    outline_row: str

    @property
    def prefix(self) -> str:
        return f"{self.directory}/"

    @property
    def all_files(self) -> tuple[str, ...]:
        return (self.document, *self.req_files, *self.rule_files)


@dataclass(frozen=True)
class SpecLayout:
    title: str
    features: tuple[FeatureLayout, ...]
    sliced: bool
    by_id: Mapping[str, FeatureLayout]
    by_number: Mapping[int, FeatureLayout]
    by_dir: Mapping[str, FeatureLayout]
    req_paths: Mapping[str, str]
    rule_paths: Mapping[str, str]
    chapters: Mapping[int, OutlineChapter]

    def feature(self, fid: str) -> FeatureLayout:
        if fid not in self.by_id:
            raise ValueError(f"unknown feature id {fid!r}")
        return self.by_id[fid]

    def feature_by_number(self, number: int) -> FeatureLayout:
        if number not in self.by_number:
            raise ValueError(f"unknown feature number {number}")
        return self.by_number[number]

    def feature_of_path(self, path: str) -> str | None:
        rel = strip_spec_prefix(path) if path.startswith("spec/") else path
        if not rel or not rel.startswith(f"{FEATURES_DIR}/"):
            return None
        parts = rel.split("/")
        if len(parts) < 3:
            return None
        feat = self.by_dir.get(f"{parts[0]}/{parts[1]}")
        return feat.id if feat is not None else None

    def feature_dir(self, fid: str) -> str:
        return self.feature(fid).directory

    def feature_prefix(self, fid: str) -> str:
        return self.feature(fid).prefix

    def feature_doc(self, fid: str) -> str:
        return self.feature(fid).document

    def req_files(self, fid: str) -> tuple[str, ...]:
        return self.feature(fid).req_files

    def rule_files(self, fid: str) -> tuple[str, ...]:
        return self.feature(fid).rule_files

    def feature_files(self, fid: str) -> tuple[str, ...]:
        return self.feature(fid).all_files

    def req_path(self, req_id: str) -> str | None:
        return self.req_paths.get(req_id)

    def rule_path(self, rule_id: str) -> str | None:
        return self.rule_paths.get(rule_id)

    def is_allowed_feature_relpath(self, fid: str, rel: str) -> bool:
        feat = self.feature(fid)
        parsed = classify(f"{feat.directory}/{rel}")
        return parsed is not None and parsed.feature_number == feat.number

    def untouched_target_features(self) -> set[str]:
        return {f.id for f in self.features if f.authority == "target" and not f.req_files}


# --- Path validation and construction -------------------------------------------


def is_nfc(text: str) -> bool:
    return unicodedata.normalize("NFC", text) == text


def slugify(title: str) -> str:
    """Turn a display title into an NFC Hangul/ASCII/digit/hyphen filename segment."""
    clean = unicodedata.normalize("NFC", title.strip())
    clean = re.sub(r"\s+", "-", clean)
    clean = re.sub(r"[^가-힣A-Za-z0-9-]", "", clean)
    clean = re.sub(r"-{2,}", "-", clean).strip("-")
    if not clean or not SEGMENT_RE.fullmatch(clean):
        raise ValueError(f"cannot turn title into a valid filename segment: {title!r}")
    return clean


def strip_spec_prefix(path: str) -> str | None:
    return path[5:] if path.startswith("spec/") else None


def path_error(rel_path: str) -> str | None:
    """Return why a spec/-relative path is rejected, or None if valid."""
    if not isinstance(rel_path, str) or not rel_path:
        return "empty spec path"
    if not is_nfc(rel_path):
        return f"spec/{rel_path}: path must be Unicode NFC"
    if "\\" in rel_path or rel_path.startswith("/") or ".." in rel_path.split("/"):
        return f"spec/{rel_path}: not an allowed path"
    if not rel_path.endswith(".md"):
        return f"spec/{rel_path}: not an allowed path"
    parts = rel_path.split("/")
    for idx, part in enumerate(parts):
        stem = part[:-3] if idx == len(parts) - 1 else part
        if not SEGMENT_RE.fullmatch(stem):
            return f"spec/{rel_path}: filename segment {part!r} may only use Hangul, ASCII letters, digits and hyphens"
    if classify(rel_path) is None:
        return f"spec/{rel_path}: not an allowed path"
    return None


def classify(rel_path: str) -> ParsedPath | None:
    """Classify one spec/-relative path under the four-level layout, or return None."""
    if not isinstance(rel_path, str) or not rel_path or not is_nfc(rel_path) or not rel_path.endswith(".md"):
        return None
    if rel_path == OUTLINE_PATH:
        return ParsedPath("outline", rel_path)
    if rel_path == TERMS_PATH:
        return ParsedPath("terms", rel_path)
    if rel_path == EXTERNAL_PATH:
        return ParsedPath("external", rel_path)
    parts = rel_path.split("/")
    if len(parts) not in (3, 4) or parts[0] != FEATURES_DIR:
        return None
    fdir = _FEATURE_DIR_RE.fullmatch(parts[1])
    if not fdir:
        return None
    fnum, fslug = int(fdir[1]), fdir[2]
    directory = f"{FEATURES_DIR}/{parts[1]}"
    stem = parts[-1][:-3]
    if not SEGMENT_RE.fullmatch(stem):
        return None
    if len(parts) == 3:
        if stem == parts[1]:
            return ParsedPath("feature", rel_path, feature_number=fnum, feature_dir=directory, feature_slug=fslug,
                              title_slug=fslug)
        if req := _REQ_STEM_RE.fullmatch(stem):
            return ParsedPath("req", rel_path, feature_number=fnum, feature_dir=directory, feature_slug=fslug,
                              req_id=req[1], req_number=int(req[2]), title_slug=req[3])
        return None
    if parts[2] == RULES_SUBDIR:
        if rule := _RULE_STEM_RE.fullmatch(stem):
            if int(rule[2]) != fnum:
                return None
            return ParsedPath("rule", rel_path, feature_number=fnum, feature_dir=directory, feature_slug=fslug,
                              rule_id=rule[1], rule_number=int(rule[3]), title_slug=rule[4])
    return None


def is_spec_path(rel_path: str) -> bool:
    return classify(rel_path) is not None


def is_shared_spec_path(project_rel_path: str) -> bool:
    """Editable shared files outside Outline.md and feature directories: 용어.md and 외부-규칙.md."""
    rel = strip_spec_prefix(project_rel_path)
    return rel in (TERMS_PATH, EXTERNAL_PATH)


def is_feature_spec_path(project_rel_path: str) -> bool:
    rel = strip_spec_prefix(project_rel_path)
    parsed = classify(rel) if rel is not None else None
    return parsed is not None and parsed.kind in ("feature", "req", "rule")


def is_feature_path_prefix(project_rel_path: str) -> bool:
    """Recognize feature paths in both the current layout and recorded legacy cycles."""
    return isinstance(project_rel_path, str) and project_rel_path.startswith(f"spec/{FEATURES_DIR}/")


def feature_dir_path(number: int, title: str) -> str:
    if type(number) is not int or number < 1:
        raise ValueError(f"feature number must be a positive integer: {number!r}")
    return f"{FEATURES_DIR}/{number}-{slugify(title)}"


def feature_doc_path(number: int, title: str) -> str:
    directory = feature_dir_path(number, title)
    return f"{directory}/{number}-{slugify(title)}.md"


def req_file_path(feature_dir: str, req_number: int, title: str) -> str:
    if type(req_number) is not int or req_number < 1:
        raise ValueError(f"REQ number must be a positive integer: {req_number!r}")
    return f"{feature_dir}/REQ-{req_number}-{slugify(title)}.md"


def rule_file_path(feature_dir: str, feature_number: int, rule_number: int, title: str) -> str:
    if type(feature_number) is not int or feature_number < 1 or type(rule_number) is not int or rule_number < 1:
        raise ValueError(f"invalid 기준 numbers: {feature_number!r}, {rule_number!r}")
    return f"{feature_dir}/{RULES_SUBDIR}/기준-{feature_number}-{rule_number:02d}-{slugify(title)}.md"


# --- Front matter and Markdown helpers ------------------------------------------


def _visible_lines(lines: list[str]) -> list[tuple[int, str]]:
    visible: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(lines, 1):
        marker = _FENCE_RE.match(line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            continue
        visible.append((number, line))
    return visible


def _cells(line: str, source: str) -> list[str]:
    line = line.strip()
    if len(line) < 2 or not line.endswith("|") or line.endswith("\\|"):
        raise ValueError(f"{source}: table row must start and end with '|': {line}")
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line[1:-1])]


def _parse_tag_list(raw: str) -> list[str] | None:
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("\"'") for item in inner.split(",")]
    return None


def split_front_matter(path: str, text: str) -> tuple[dict[str, object], str, int]:
    """Parse spec YAML front matter and return (fields, body, 1-based body_start_line)."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0] != "---":
        raise ValueError(f"{path}: missing front matter opening ---")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError(f"{path}: missing front matter closing ---") from None
    fields: dict[str, object] = {}
    i = 1
    while i < end:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        match = re.fullmatch(r"([a-z_]+):\s*(.*?)\s*", line)
        if not match:
            raise ValueError(f"{path}: malformed front matter line: {line!r}")
        key, value = match.groups()
        if key in fields:
            raise ValueError(f"{path}: duplicate front matter field {key}")
        if key == "tags":
            if value:
                parsed = _parse_tag_list(value)
                if parsed is None:
                    raise ValueError(f"{path}: tags must be a YAML list such as [층/기능]")
                fields[key] = parsed
                i += 1
            else:
                items: list[str] = []
                i += 1
                while i < end and re.match(r"^\s*-\s+", lines[i]):
                    items.append(re.sub(r"^\s*-\s+", "", lines[i]).strip().strip("\"'"))
                    i += 1
                fields[key] = items
        else:
            fields[key] = value.strip("\"'")
            i += 1
    return fields, "\n".join(lines[end + 1:]), end + 2


def validate_front_matter(path: str, kind: str, fields: Mapping[str, object]) -> dict[str, object]:
    """Validate allowed front matter keys and values for a spec file kind."""
    if kind not in TAGS:
        raise ValueError(f"{path}: unknown spec kind {kind!r}")
    required = {"tags", "id", "reqs"} if kind == "feature" else {"tags"}
    optional = {"authority"} if kind == "feature" else set()
    keys = set(fields.keys())
    if missing := sorted(required - keys):
        raise ValueError(f"{path}: missing front matter field(s): {', '.join(missing)}")
    if extra := sorted(keys - (required | optional)):
        raise ValueError(f"{path}: disallowed front matter field(s): {', '.join(extra)}")
    expected_tag = [TAGS[kind]]
    if fields["tags"] != expected_tag:
        raise ValueError(f"{path}: tags must be [{TAGS[kind]}]")
    result: dict[str, object] = {"tags": expected_tag}
    if kind == "feature":
        fid = str(fields["id"])
        if not FEATURE_ID_RE.fullmatch(fid):
            raise ValueError(f"{path}: feature id must be lowercase kebab-case, got {fid!r}")
        band_match = BAND_RE.fullmatch(str(fields["reqs"]))
        if not band_match or int(band_match[1]) > int(band_match[2]):
            raise ValueError(f"{path}: reqs must be REQ-<lo>..REQ-<hi> with lo <= hi, got {fields['reqs']!r}")
        result["id"] = fid
        result["band"] = (int(band_match[1]), int(band_match[2]))
        if "authority" in fields:
            auth = str(fields["authority"])
            if auth not in ("specs", "target"):
                raise ValueError(f"{path}: authority must be specs or target, got {auth!r}")
            result["authority"] = auth
        else:
            result["authority"] = None
    return result


def body_h1(body: str, body_start_line: int = 1) -> tuple[int, str] | None:
    """Return (1-based line, H1 title) for the first non-empty line of a document body."""
    for offset, line in enumerate(body.replace("\r\n", "\n").split("\n")):
        if not line.strip():
            continue
        match = _H1_RE.fullmatch(line)
        return (body_start_line + offset, match[1]) if match else None
    return None


def h1_title(text: str) -> str | None:
    """Return the H1 title of a Markdown document, skipping YAML front matter if present."""
    if text.startswith("---\n") or text.startswith("---\r\n"):
        try:
            _, body, start = split_front_matter("document", text)
            found = body_h1(body, start)
            return found[1] if found else None
        except ValueError:
            return None
    found = body_h1(text, 1)
    return found[1] if found else None


def _body_lines_with_numbers(text: str) -> tuple[list[tuple[int, str]], int]:
    """Return visible (1-based file line, text) after front matter, or from line 1 if no front matter."""
    raw = text.replace("\r\n", "\n")
    if raw.startswith("---\n"):
        try:
            _, body, start = split_front_matter(OUTLINE_PATH, raw)
            visible = [(start + n - 1, line) for n, line in _visible_lines(body.split("\n"))]
            return visible, start
        except ValueError:
            pass
    return _visible_lines(raw.split("\n")), 1


def parse_outline_features(text: str) -> list[OutlineFeatureRow]:
    """Read the `## 기능` table from Outline.md (`기능 | 하는 일 | 위치`)."""
    source = f"spec/{OUTLINE_PATH}"
    visible, _ = _body_lines_with_numbers(text)
    headings = [(n, line.rstrip()) for n, line in visible if re.match(r"#{1,2}\s", line)]
    spans: list[tuple[int, int]] = []
    for idx, (line_no, heading) in enumerate(headings):
        if heading == "## 기능":
            end = headings[idx + 1][0] if idx + 1 < len(headings) else (visible[-1][0] + 1 if visible else line_no + 1)
            spans.append((line_no, end))
    if len(spans) != 1:
        raise ValueError(f"{source}: expected exactly one '## 기능' section")
    start, end = spans[0]
    tables: list[list[tuple[int, str]]] = []
    previous = None
    for number, line in visible:
        if start < number < end and line.lstrip().startswith("|"):
            if previous != number - 1:
                tables.append([])
            tables[-1].append((number, line))
            previous = number
    if len(tables) != 1:
        raise ValueError(f"{source}: '## 기능' must contain exactly one table")
    table = tables[0]
    if len(table) < 3:
        raise ValueError(f"{source}: '## 기능' table must list at least one feature")
    header = _cells(table[0][1], source)
    if tuple(header) != OUTLINE_FEATURE_HEADER:
        raise ValueError(f"{source}: '## 기능' header must be '| {' | '.join(OUTLINE_FEATURE_HEADER)} |'")
    sep = _cells(table[1][1], source)
    if len(sep) != 3 or not all(re.fullmatch(r":?-+:?", cell) for cell in sep):
        raise ValueError(f"{source}: '## 기능' table needs a 3-column separator row")
    rows: list[OutlineFeatureRow] = []
    seen_numbers: set[int] = set()
    for line_no, raw_line in table[2:]:
        cells = _cells(raw_line, source)
        if len(cells) != 3:
            raise ValueError(f"{source}:{line_no}: feature row must have 3 cells")
        link_match = _FEATURE_LINK_RE.fullmatch(cells[0])
        if not link_match:
            raise ValueError(
                f"{source}:{line_no}: feature cell must be '[<n>. <이름>](features/<n>-<이름>/<n>-<이름>.md)': {cells[0]}"
            )
        fnum = int(link_match[1])
        title = link_match[2].strip()
        target = posixpath.normpath(unquote(link_match[3]))
        parsed = classify(target)
        if parsed is None or parsed.kind != "feature" or parsed.feature_number != fnum:
            raise ValueError(
                f"{source}:{line_no}: feature {fnum} link must target features/{fnum}-<이름>/{fnum}-<이름>.md, got {link_match[3]!r}"
            )
        if fnum in seen_numbers:
            raise ValueError(f"{source}:{line_no}: duplicate feature number {fnum}")
        seen_numbers.add(fnum)
        if not cells[1]:
            raise ValueError(f"{source}:{line_no}: feature {fnum} needs a non-empty '하는 일' summary")
        if not cells[2]:
            raise ValueError(f"{source}:{line_no}: feature {fnum} needs a non-empty '위치' chapter reference")
        rows.append(OutlineFeatureRow(fnum, title, target, cells[1], cells[2], line_no, raw_line))
    return rows


def parse_outline_chapters(text: str) -> dict[int, OutlineChapter]:
    """Return numbered chapters (`## <k>. <제목>`) from Outline.md with full text and `기능 n` mentions."""
    raw_lines = text.replace("\r\n", "\n").split("\n")
    visible, _ = _body_lines_with_numbers(text)
    h2s = [(n, line.rstrip()) for n, line in visible if re.match(r"#{1,2}\s", line)]
    chapters: dict[int, OutlineChapter] = {}
    for idx, (line_no, heading) in enumerate(h2s):
        match = _CHAPTER_HEADING_RE.fullmatch(heading)
        if not match:
            continue
        cnum = int(match[1])
        if cnum in chapters:
            continue  # Duplicate chapter numbers are reported by owner_page_failures / layout checks.
        end_line = h2s[idx + 1][0] - 1 if idx + 1 < len(h2s) else len(raw_lines)
        chapter_text = "\n".join(raw_lines[line_no - 1:end_line]).strip() + "\n"
        # Mention scan ignores fenced code blocks.
        visible_body = "\n".join(line for n, line in visible if line_no <= n <= end_line)
        mentioned = frozenset(int(m[1]) for m in _FEATURE_MENTION_RE.finditer(visible_body))
        chapters[cnum] = OutlineChapter(cnum, match[2].strip(), line_no, end_line, chapter_text, mentioned)
    return chapters


def outline_feature_mentions(text: str) -> list[tuple[int, int]]:
    """Return (1-based line, feature_number) for every `기능 <n>` mention outside fences in Outline.md."""
    visible, _ = _body_lines_with_numbers(text)
    found: list[tuple[int, int]] = []
    for line_no, line in visible:
        # Ignore inline code spans when looking for prose mentions of `기능 <n>`.
        masked = re.sub(r"`[^`]*`", " ", line)
        for match in _FEATURE_MENTION_RE.finditer(masked):
            found.append((line_no, int(match[1])))
    return found


def is_skeleton_feature(text: str) -> bool:
    """True for a day-1 feature document holding `요구사항: 아직 없음`."""
    return bool(re.search(r"(?m)^\s*요구사항:\s*아직 없음\s*$", text))


def is_untouched_feature_text(text: str) -> bool:
    """True for an untouched sliced feature stating that existing behavior stays."""
    return is_skeleton_feature(text) or "기존 동작" in text or "기존 방식" in text


# --- Full SpecLayout assembly ---------------------------------------------------


def _to_bytes_map(files: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> dict[str, bytes]:
    if isinstance(files, Mapping):
        return dict(files)
    items = list(files)
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("ambiguous Spec snapshot: duplicate paths")
    return result


def parse(files: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> SpecLayout:
    """Turn a spec/ file map into a validated SpecLayout (features, paths, bands, chapters)."""
    contents = _to_bytes_map(files)
    if OUTLINE_PATH not in contents:
        raise ValueError(f"spec/{OUTLINE_PATH}: missing")
    try:
        outline_text = contents[OUTLINE_PATH].decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"spec/{OUTLINE_PATH}: must be UTF-8") from None
    title = h1_title(outline_text)
    if title is None:
        raise ValueError(f"spec/{OUTLINE_PATH}: missing '# <title>'")
    rows = parse_outline_features(outline_text)
    chapters = parse_outline_chapters(outline_text)

    # Index all REQ and 기준 files by feature directory.
    reqs_by_dir: dict[str, list[tuple[int, str, str]]] = {}
    rules_by_dir: dict[str, list[tuple[int, str, str]]] = {}
    for path in sorted(contents):
        parsed = classify(path)
        if parsed is None:
            continue
        if parsed.kind == "req" and parsed.feature_dir and parsed.req_number is not None and parsed.req_id:
            reqs_by_dir.setdefault(parsed.feature_dir, []).append((parsed.req_number, parsed.req_id, path))
        elif parsed.kind == "rule" and parsed.feature_dir and parsed.rule_number is not None and parsed.rule_id:
            rules_by_dir.setdefault(parsed.feature_dir, []).append((parsed.rule_number, parsed.rule_id, path))

    features: list[FeatureLayout] = []
    by_id: dict[str, FeatureLayout] = {}
    by_number: dict[int, FeatureLayout] = {}
    by_dir: dict[str, FeatureLayout] = {}
    req_paths: dict[str, str] = {}
    rule_paths: dict[str, str] = {}
    authorities: set[bool] = set()

    for row in rows:
        doc_path = row.link
        if doc_path not in contents:
            raise ValueError(f"spec/{doc_path}: listed in Outline.md but missing")
        try:
            doc_text = contents[doc_path].decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"spec/{doc_path}: must be UTF-8") from None
        raw_fm, _, _ = split_front_matter(f"spec/{doc_path}", doc_text)
        fm = validate_front_matter(f"spec/{doc_path}", "feature", raw_fm)
        fid = str(fm["id"])
        band = fm["band"]
        assert isinstance(band, tuple)
        authority = fm["authority"]
        assert authority is None or isinstance(authority, str)
        if fid in by_id:
            raise ValueError(f"spec/{doc_path}: duplicate feature id {fid!r}")
        for other in features:
            if band[0] <= other.band[1] and other.band[0] <= band[1]:
                raise ValueError(f"spec/{doc_path}: REQ band of {fid} overlaps {other.id}")
        authorities.add(authority is not None)
        directory = posixpath.dirname(doc_path)
        f_reqs = sorted(reqs_by_dir.get(directory, ()))
        f_rules = sorted(rules_by_dir.get(directory, ()))
        for _, rid, rpath in f_reqs:
            if rid in req_paths:
                raise ValueError(f"spec/{rpath}: duplicate {rid}")
            req_paths[rid] = rpath
        for _, gid, gpath in f_rules:
            if gid in rule_paths:
                raise ValueError(f"spec/{gpath}: duplicate {gid}")
            rule_paths[gid] = gpath
        feat = FeatureLayout(
            number=row.number,
            title=row.title,
            id=fid,
            directory=directory,
            document=doc_path,
            req_files=tuple(rpath for _, _, rpath in f_reqs),
            rule_files=tuple(gpath for _, _, gpath in f_rules),
            band=band,
            authority=authority,
            summary=row.summary,
            location=row.location,
            outline_line=row.line,
            outline_row=row.raw_line,
        )
        features.append(feat)
        by_id[fid] = feat
        by_number[row.number] = feat
        by_dir[directory] = feat

    if len(authorities) > 1:
        raise ValueError("spec/: either every feature sets authority (sliced project) or none does")

    return SpecLayout(
        title=title,
        features=tuple(features),
        sliced=authorities == {True},
        by_id=by_id,
        by_number=by_number,
        by_dir=by_dir,
        req_paths=req_paths,
        rule_paths=rule_paths,
        chapters=chapters,
    )


def from_project_dir(project_dir: Path) -> SpecLayout:
    from productforge.gate import _files

    project_dir = Path(project_dir)
    if project_dir.is_symlink():
        raise ValueError(f"{project_dir.name}: project directory must not be a symbolic link")
    return parse(_files(project_dir / "spec"))


def from_tree(tree) -> SpecLayout:
    files = {
        path.removeprefix("spec/"): tree.blob(path)
        for path in sorted(tree.files)
        if path.startswith("spec/")
    }
    return parse(files)


def is_sliced(files: Mapping[str, bytes] | Iterable[tuple[str, bytes]]) -> bool:
    try:
        return parse(files).sliced
    except ValueError:
        return False


def layout_failures(files: Iterable[tuple[str, bytes]]) -> list[str]:
    """Mechanical four-level layout checks over an in-memory spec/ snapshot."""
    items = list(files)
    contents = dict(items)
    failures: list[str] = []
    documents: dict[str, str] = {}

    for name in sorted(contents):
        if error := path_error(name):
            failures.append(error)
        if name.endswith(".md"):
            try:
                documents[name] = contents[name].decode("utf-8")
            except UnicodeDecodeError:
                failures.append(f"spec/{name}: Markdown must be UTF-8")

    for required in (OUTLINE_PATH, TERMS_PATH):
        if required not in contents:
            failures.append(f"spec/{required}: missing")

    parsed_by_path: dict[str, ParsedPath] = {}
    stems: dict[str, list[str]] = {}
    req_seen: dict[str, str] = {}
    rule_seen: dict[str, str] = {}
    for name, text in sorted(documents.items()):
        parsed = classify(name)
        if parsed is None:
            continue
        parsed_by_path[name] = parsed
        stem = posixpath.basename(name)[:-3]
        stems.setdefault(stem, []).append(name)
        try:
            raw_fm, body, start = split_front_matter(f"spec/{name}", text)
            validate_front_matter(f"spec/{name}", parsed.kind, raw_fm)
        except ValueError as error:
            failures.append(str(error))
            continue
        h1 = body_h1(body, start)
        if h1 is None:
            failures.append(f"spec/{name}: first heading after front matter must be '# <title>'")
            continue
        _, title = h1
        if parsed.kind == "req" and parsed.req_id:
            if not re.fullmatch(rf"{re.escape(parsed.req_id)}:\s+\S.*", title):
                failures.append(f"spec/{name}: H1 must be '# {parsed.req_id}: <제목>'")
            if parsed.req_id in req_seen:
                failures.append(f"spec/{name}: duplicate {parsed.req_id} (already in spec/{req_seen[parsed.req_id]})")
            else:
                req_seen[parsed.req_id] = name
        elif parsed.kind == "rule" and parsed.rule_id:
            if not re.fullmatch(rf"{re.escape(parsed.rule_id)}:\s+\S.*", title):
                failures.append(f"spec/{name}: H1 must be '# {parsed.rule_id}: <제목>'")
            if parsed.rule_id in rule_seen:
                failures.append(f"spec/{name}: duplicate {parsed.rule_id} (already in spec/{rule_seen[parsed.rule_id]})")
            else:
                rule_seen[parsed.rule_id] = name

    for stem, paths in sorted(stems.items()):
        if len(paths) > 1:
            failures.append(f"spec/: duplicate file stem {stem!r}: {', '.join(paths)}")

    layout: SpecLayout | None = None
    if OUTLINE_PATH in documents:
        try:
            layout = parse(contents)
        except ValueError as error:
            failures.append(str(error))

    if layout is not None:
        listed_dirs = set(layout.by_dir)
        actual_dirs = {
            f"{FEATURES_DIR}/{name.split('/')[1]}"
            for name in contents
            if name.startswith(f"{FEATURES_DIR}/") and name.count("/") >= 2
        }
        for extra_dir in sorted(actual_dirs - listed_dirs):
            failures.append(f"spec/{extra_dir}/: not listed in Outline.md")
        for feat in layout.features:
            if feat.document in documents:
                try:
                    _, body, start = split_front_matter(f"spec/{feat.document}", documents[feat.document])
                    h1 = body_h1(body, start)
                    expected = f"{feat.number}. {feat.title}"
                    if h1 is not None and h1[1] != expected:
                        failures.append(f"spec/{feat.document}: H1 must be '# {expected}'")
                except ValueError:
                    pass
            low, high = feat.band
            for rpath in feat.req_files:
                parsed = parsed_by_path.get(rpath)
                if parsed and parsed.req_number is not None and not low <= parsed.req_number <= high:
                    failures.append(
                        f"spec/{rpath}: {parsed.req_id} is outside {feat.id}'s band REQ-{low}..REQ-{high}"
                    )
    return failures


# --- Day-1 feature skeleton creation (Outline time) -----------------------------


def skeleton_feature_doc(
    row: OutlineFeatureRow,
    *,
    fid: str,
    band: tuple[int, int],
    authority: str | None = None,
    untouched: bool = False,
) -> str:
    """Render a minimal valid feature document so Outline links open on day 1."""
    fm_lines = [
        "---",
        f"id: {fid}",
        f"reqs: REQ-{band[0]}..REQ-{band[1]}",
        *([f"authority: {authority}"] if authority is not None else []),
        f"tags: [{TAGS['feature']}]",
        "---",
    ]
    summary = row.summary.rstrip()
    if untouched:
        body = f"# {row.number}. {row.title}\n\n{summary}\n\n기존 동작을 그대로 둡니다.\n"
    else:
        body = f"# {row.number}. {row.title}\n\n{summary} (관련 위치: {row.location})\n\n요구사항: 아직 없음\n"
    return "\n".join(fm_lines) + "\n\n" + body


def _next_free_band(used: list[tuple[int, int]], *, step: int = 100) -> tuple[int, int]:
    start = 1
    while any(start <= hi and lo <= start + step - 1 for lo, hi in used):
        start += step
    return start, start + step - 1


def ensure_feature_skeletons(
    project_dir: Path,
    *,
    sliced: bool = False,
    touched: set[str] | None = None,
    allowed_adds: set[str] | None = None,
) -> list[str]:
    """Create missing feature documents linked by Outline.md; return spec/-relative created paths."""
    spec_dir = Path(project_dir) / "spec"
    outline_file = spec_dir / OUTLINE_PATH
    if not outline_file.is_file():
        return []
    try:
        rows = parse_outline_features(outline_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    used_ids: set[str] = set()
    used_bands: list[tuple[int, int]] = []
    any_authority = sliced
    for row in rows:
        doc = spec_dir / row.link
        if doc.is_file():
            try:
                raw_fm, _, _ = split_front_matter(row.link, doc.read_text(encoding="utf-8"))
                fm = validate_front_matter(row.link, "feature", raw_fm)
                used_ids.add(str(fm["id"]))
                band = fm["band"]
                assert isinstance(band, tuple)
                used_bands.append(band)
                if fm["authority"] is not None:
                    any_authority = True
            except (OSError, UnicodeDecodeError, ValueError):
                pass
    created: list[str] = []
    for row in rows:
        doc = spec_dir / row.link
        if doc.exists():
            continue
        if allowed_adds is not None and f"spec/{row.link}" not in allowed_adds:
            continue
        fid = f"feature-{row.number}"
        suffix = 1
        while fid in used_ids:
            suffix += 1
            fid = f"feature-{row.number}-{suffix}"
        used_ids.add(fid)
        band = _next_free_band(used_bands)
        used_bands.append(band)
        authority = "target" if any_authority else None
        untouched = any_authority and (touched is not None and fid not in touched)
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(
            skeleton_feature_doc(row, fid=fid, band=band, authority=authority, untouched=untouched),
            encoding="utf-8",
        )
        created.append(row.link)
    return created


# --- Legacy cycle record path/ID mapping (one small function) -------------------


def is_outline_path_or_legacy(path: str) -> bool:
    """True for the Outline, including its path in historical cycle records."""
    rel = strip_spec_prefix(path)
    return rel == OUTLINE_PATH or (rel is not None and _LEGACY_TOP.get(rel.removesuffix(".md")) == OUTLINE_PATH
                                   and rel.endswith(".md"))


def legacy_feature_id(path: str) -> str | None:
    """Read the feature ID embedded in a historical cycle path."""
    match = _LEGACY_FEATURE_RE.fullmatch(path)
    return match[1] if match else None


def map_legacy_id(layout: SpecLayout, node_id: str) -> str:
    """Map an old node ID (`release-review/F-5`) through feature ID and number (`기준-4-05`)."""
    if match := _LEGACY_FACT_ID_RE.fullmatch(node_id):
        feat = layout.by_id.get(match[1])
        if feat is not None:
            return f"기준-{feat.number}-{int(match[2]):02d}"
    return node_id


def map_legacy_path(
    layout: SpecLayout,
    path: str,
    *,
    heading: str = "",
    requirement: str = "",
    files: Mapping[str, bytes] | None = None,
) -> str:
    """Map an old-layout path cited by a historical cycle record to the current layout path."""
    if not path.startswith("spec/"):
        return path
    rel = path[5:]
    if is_spec_path(rel):
        return path
    if "/" not in rel and rel.endswith(".md") and (mapped := _LEGACY_TOP.get(rel[:-3])):
        return f"spec/{mapped}"
    feat = layout.by_id.get(legacy_feature_id(path) or "")
    if feat is None:
        return path
    if fact := re.fullmatch(rf"F-({NUMBER})", heading.strip()):
        gid = f"기준-{feat.number}-{int(fact[1]):02d}"
        if gpath := layout.rule_path(gid):
            return f"spec/{gpath}"
    req_match = REQ_ID_RE.fullmatch(requirement.strip()) or re.match(rf"(REQ-{NUMBER})\b", heading.strip())
    if req_match:
        rid = req_match[0] if req_match[0].startswith("REQ-") else f"REQ-{req_match[1]}"
        if rpath := layout.req_path(rid):
            return f"spec/{rpath}"
    if heading.strip() and files is not None:
        needle = heading.strip()
        for candidate in (*feat.req_files, *feat.rule_files, feat.document):
            raw = files.get(candidate)
            if raw is None:
                continue
            for line in raw.decode("utf-8", errors="replace").splitlines():
                m = re.match(r" {0,3}#{1,6}[ \t]+(\S.*?)(?:[ \t]+#+)?[ \t]*$", line)
                if m and m[1] == needle:
                    return f"spec/{candidate}"
    return f"spec/{feat.document}"


def map_legacy_direction(
    layout: SpecLayout,
    direction: Mapping[str, object],
    *,
    files: Mapping[str, bytes] | None = None,
) -> dict:
    """Return a view of an open direction whose legacy paths are mapped to the current layout."""
    def _remap(row: dict) -> dict:
        old_path = str(row.get("path", ""))
        heading = str(row.get("heading", ""))
        new_path = map_legacy_path(layout, old_path, heading=heading, files=files)
        out = {**row, "path": new_path}
        if new_path != old_path and re.fullmatch(rf"F-({NUMBER})", heading.strip()):
            parsed = classify(strip_spec_prefix(new_path) or "")
            if parsed is not None and parsed.kind == "rule":
                out["heading"] = ""
        return out

    auth = dict(direction["authority"])  # type: ignore[index]
    if auth.get("kind") != "external" and auth.get("path"):
        auth = _remap(auth)
    refs = [_remap(dict(ref)) if str(ref.get("path", "")).startswith("spec/") else dict(ref)
            for ref in direction["references"]]  # type: ignore[index]
    changes = []
    for chg in direction["changes"]:  # type: ignore[index]
        row = dict(chg)
        if row.get("path", "").startswith("spec/"):
            row["path"] = map_legacy_path(
                layout, str(row["path"]), requirement=str(row.get("requirement", "")), files=files,
            )
        changes.append(row)
    return {**direction, "authority": auth, "references": refs, "changes": changes}
