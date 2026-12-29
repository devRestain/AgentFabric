"""Build small valid spec/ trees for the tests."""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
import re

from productforge.terms import Terms

TERMS = """# 용어

| 쓰는 말 | 뜻 | 쓰지 않는 말 | 이어지는 말 | 코드 |
|---|---|---|---|---|
| 기능 | 한 가지 일 | 피처 | 여러 기능을 조합함 | `feature` |

## 헷갈리기 쉬운 말

- 저장: 파일에 쓰는 일과 화면에 남기는 일을 나누어 적습니다.
"""
TERMS_DIGEST = f"sha256:{sha256(TERMS.encode()).hexdigest()}"
DEMO_TERMS = Terms("demo", TERMS, TERMS_DIGEST)


def feature_map(features: Mapping[str, tuple[int, int]], summary: str = "{fid} 기능") -> str:
    """map.md for features given as ID -> REQ band."""
    return ("# 기능 지도\n\n## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n" + "".join(
        f"| `{fid}` | [features/{fid}/index.md](features/{fid}/index.md) | REQ-{low}..REQ-{high} "
        f"| {summary.format(fid=fid)} |\n" for fid, (low, high) in features.items()))


def ground_requirements(text: str, owner_item: str) -> str:
    chunks = re.split(r"(?m)(?=^## )", text)
    return "".join(block if not re.match(r"## REQ-[1-9][0-9]*: ", block) or re.search(r"(?m)^근거:", block)
                   else block.rstrip("\n") + f"\n근거: {owner_item}\n" for block in chunks)


def owner_page(features: Mapping[str, str], *, title: str = "데모") -> str:
    """A page in the current authoring format; tests add owner items after its feature line."""
    links = ", ".join(f"[{name}](features/{fid}/index.md)" for fid, name in features.items())
    return (f"# {title}\n\n사용자가 기능을 씁니다.\n\n"
            "## 한눈에 보기\n\n```mermaid\nflowchart LR\n  A[시작] --> B[완료]\n```\n\n"
            f"## 1. 기능을 씁니다\n\n처음부터 끝까지 한 번에 씁니다.\n\n자세한 내용: {links}\n\n"
            "## 이번 버전의 범위\n\n| 이번에 만듭니다 | 하지 않습니다 |\n|---|---|\n| 전체 과정 | 그 밖의 일 |\n\n"
            "## 더 읽을거리\n\n"
            "[지도](map.md) [선택](choices.md) [용어](용어.md) [공유 계약](contracts/index.md)\n")


def spec_tree(features: Mapping[str, tuple[int, int, str]], *, title: str = "데모",
              contracts: str = "오류 형식을 통일합니다.") -> dict[str, str]:
    """spec/-relative documents for features given as ID -> (REQ low, REQ high, requirements.md)."""
    documents = {
        "Outline.md": f"# {title}\n\n[지도](map.md) [선택](choices.md) [용어](용어.md) [공유 계약](contracts/index.md)\n\n"
                    + "## 기능\n\n자세한 내용: " + ", ".join(f"[{fid}](features/{fid}/index.md)" for fid in features) + "\n",
        "map.md": feature_map({fid: (low, high) for fid, (low, high, _) in features.items()}),
        "choices.md": "# 설계 선택\n\n## 설계 선택\n\n없음\n",
        "용어.md": TERMS,
        "contracts/index.md": f"# 공통 규칙\n\n## 공유 계약\n\n{contracts}\n",
    }
    for fid, (_, _, requirements) in features.items():
        documents[f"features/{fid}/index.md"] = f"# {fid}\n\n{fid} 기능을 소개합니다.\n\n[요구사항](requirements.md)\n"
        documents[f"features/{fid}/requirements.md"] = ground_requirements(requirements, fid)
    return documents


def write_spec(project: Path, documents: Mapping[str, str]) -> None:
    """Write spec/-relative documents below <project>/spec/."""
    for name, text in documents.items():
        path = project / "spec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
