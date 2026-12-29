"""Build small valid four-level spec/ trees for the tests."""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
import re

from productforge import spec_layout
from productforge.terms import Terms

TERMS = """---
tags: [층/용어]
---
# 용어

| 쓰는 말 | 뜻 | 쓰지 않는 말 | 이어지는 말 | 코드 |
|---|---|---|---|---|
| 기능 | 한 가지 일 | 피처 | 여러 기능을 조합함 | `feature` |

## 헷갈리기 쉬운 말

- 저장: 파일에 쓰는 일과 화면에 남기는 일을 나누어 적습니다.
"""
TERMS_DIGEST = f"sha256:{sha256(TERMS.encode()).hexdigest()}"
DEMO_TERMS = Terms("demo", TERMS, TERMS_DIGEST)


def feature_dir(number: int, name: str) -> str:
    return spec_layout.feature_dir_path(number, name)


def feature_doc_path(number: int, name: str) -> str:
    return spec_layout.feature_doc_path(number, name)


def req_doc(req_id: str, title: str, body: str, *, ground: str = "Outline 1장") -> str:
    lines = [f"---\ntags: [{spec_layout.TAGS['req']}]\n---\n# {req_id}: {title}\n"]
    if not re.search(r"(?m)^근거:", body):
        lines.append(f"\n근거: {ground}\n")
    if body.strip():
        lines.append("\n" + body.strip() + "\n")
    return "".join(lines)


def rule_doc(rule_id: str, title: str, body: str, *, code_names: tuple[str, ...] = ()) -> str:
    extra = f"\n코드 이름: {', '.join(f'`{c}`' for c in code_names)}\n" if code_names else ""
    return f"---\ntags: [{spec_layout.TAGS['rule']}]\n---\n# {rule_id}: {title}\n\n{body.strip()}\n{extra}"


def feature_doc(
    number: int,
    title: str,
    *,
    fid: str,
    band: tuple[int, int],
    summary: str,
    req_links: list[tuple[str, str]] = (),
    rule_links: list[tuple[str, str]] = (),
    authority: str | None = None,
    extra_body: str = "",
) -> str:
    auth_line = f"authority: {authority}\n" if authority is not None else ""
    lines = [
        "---",
        f"id: {fid}",
        f"reqs: REQ-{band[0]}..REQ-{band[1]}",
        *([auth_line.rstrip("\n")] if auth_line else []),
        f"tags: [{spec_layout.TAGS['feature']}]",
        "---",
        f"# {number}. {title}",
        "",
        summary,
        "",
    ]
    if req_links or rule_links:
        for label, target in req_links:
            lines.append(f"- [{label}]({target})")
        for label, target in rule_links:
            lines.append(f"- [{label}]({target})")
    elif authority == "target":
        lines.append("기존 동작을 그대로 유지합니다.")
    else:
        lines.append("요구사항: 아직 없음")
    if extra_body:
        lines += ["", extra_body.strip()]
    return "\n".join(lines) + "\n"


def split_reqs(text: str) -> list[tuple[int, str, str]]:
    """Split a block of `# REQ-<n>: <title>` (or `## REQ-<n>: <title>`) items into (num, title, body)."""
    matches = list(re.finditer(r"(?m)^#{1,2} REQ-([1-9][0-9]*): (\S[^\n]*)\n?", text))
    if not matches:
        return []
    out: list[tuple[int, str, str]] = []
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out.append((int(m[1]), m[2].strip(), text[start:end].strip()))
    return out


def owner_page(
    features: Mapping[str, str] | list[tuple[int, str, str]],
    *,
    title: str = "데모",
    extra_links: str = "",
) -> str:
    """An Outline.md in the four-level authoring format."""
    if isinstance(features, Mapping):
        rows = [(idx, fid, name) for idx, (fid, name) in enumerate(features.items(), 1)]
    else:
        rows = list(features)
    table_lines = [
        "| 기능 | 하는 일 | 위치 |",
        "| --- | --- | --- |",
        *(
            f"| [{num}. {name}]({spec_layout.feature_doc_path(num, name)}) | {name} 일을 맡습니다. | 1장 |"
            for num, _fid, name in rows
        ),
    ]
    mentions = ", ".join(f"기능 {num}" for num, _, _ in rows)
    extra = f"\n{extra_links.strip()}\n" if extra_links.strip() else ""
    return (
        f"---\ntags: [{spec_layout.TAGS['outline']}]\n---\n"
        f"# {title}\n\n"
        "사용자가 기능을 씁니다.\n\n"
        "예를 들어 사용자가 기록을 남기면 제품이 정리해 보여 줍니다.\n\n"
        "## 한눈에 보기\n\n"
        "```mermaid\nflowchart LR\n  A[시작] --> B[완료]\n```\n\n"
        "## 기능\n\n"
        + "\n".join(table_lines)
        + "\n\n"
        f"## 1. 기능을 씁니다\n\n처음부터 끝까지 {mentions}이 한 번에 처리합니다.\n\n"
        "## 이번 버전의 범위\n\n"
        "| 이번에 만듭니다 | 하지 않습니다 |\n| --- | --- |\n| 전체 과정 | 그 밖의 일 |\n\n"
        "## 더 읽을거리\n\n"
        "- [용어](용어.md): 문서에 나오는 말의 뜻을 확인합니다.\n"
        + extra
    )


def spec_tree(
    features: Mapping[str, tuple[int, int, str]],
    *,
    title: str = "데모",
    names: Mapping[str, str] | None = None,
    authorities: Mapping[str, str] | None = None,
    external: str | None = None,
) -> dict[str, str]:
    """spec/-relative documents for features given as ID -> (REQ low, REQ high, requirements text)."""
    display = {fid: (names[fid] if names and fid in names else fid) for fid in features}
    extra_links = "- [외부 규칙](외부-규칙.md): 외부 계약 규칙을 확인합니다." if external is not None else ""
    documents: dict[str, str] = {
        spec_layout.OUTLINE_PATH: owner_page(display, title=title, extra_links=extra_links),
        spec_layout.TERMS_PATH: TERMS,
    }
    if external is not None:
        documents[spec_layout.EXTERNAL_PATH] = external
    for idx, (fid, (low, high, requirements)) in enumerate(features.items(), 1):
        name = display[fid]
        fdir = spec_layout.feature_dir_path(idx, name)
        fdoc = spec_layout.feature_doc_path(idx, name)
        req_entries = split_reqs(requirements)
        req_links: list[str] = []
        for rnum, rtitle, rbody in req_entries:
            rpath = spec_layout.req_file_path(fdir, rnum, rtitle)
            rname = rpath.removeprefix(f"{fdir}/")
            documents[rpath] = req_doc(f"REQ-{rnum}", rtitle, rbody)
            req_links.append(f"- [REQ-{rnum}: {rtitle}]({rname})")
        auth_line = f"authority: {authorities[fid]}\n" if authorities and fid in authorities else ""
        if req_links:
            req_section = "\n".join(req_links)
        elif authorities and authorities.get(fid) == "target":
            req_section = "기존 동작을 그대로 유지합니다."
        else:
            req_section = "요구사항: 아직 없음"
        documents[fdoc] = (
            f"---\nid: {fid}\nreqs: REQ-{low}..REQ-{high}\n{auth_line}tags: [{spec_layout.TAGS['feature']}]\n---\n"
            f"# {idx}. {name}\n\n"
            f"{name} 일을 맡습니다.\n\n"
            f"{req_section}\n"
        )
    return documents


def write_spec(project: Path, documents: Mapping[str, str]) -> None:
    """Write spec/-relative documents below <project>/spec/."""
    for name, text in documents.items():
        path = project / "spec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
