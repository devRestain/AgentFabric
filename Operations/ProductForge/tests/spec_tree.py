"""Build small valid spec/ trees for the tests."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re


def feature_map(features: Mapping[str, tuple[int, int]], summary: str = "{fid} 기능") -> str:
    """map.md for features given as ID -> REQ band."""
    return ("# 기능 지도\n\n## 기능 지도\n\n| 기능 | 파일 | REQ 대역 | 설명 |\n|---|---|---|---|\n" + "".join(
        f"| `{fid}` | [features/{fid}/index.md](features/{fid}/index.md) | REQ-{low}..REQ-{high} "
        f"| {summary.format(fid=fid)} |\n" for fid, (low, high) in features.items()))


def ground_requirements(text: str, owner_item: str) -> str:
    chunks = re.split(r"(?m)(?=^## )", text)
    return "".join(block if not re.match(r"## REQ-[1-9][0-9]*: ", block) or re.search(r"(?m)^근거:", block)
                   else block.rstrip("\n") + f"\n근거: {owner_item}\n" for block in chunks)


def spec_tree(features: Mapping[str, tuple[int, int, str]], *, title: str = "데모",
              contracts: str = "오류 형식을 통일합니다.") -> dict[str, str]:
    """spec/-relative documents for features given as ID -> (REQ low, REQ high, requirements.md)."""
    documents = {
        "index.md": f"# {title}\n\n[지도](map.md) [선택](choices.md) [용어](ontology.md) [공유 계약](contracts/index.md)\n\n"
                    + "## 기능\n\n| 기능 | 설명 |\n|---|---|\n"
                    + "".join(f"| [{fid}](features/{fid}/index.md) | {fid} 기능 |\n" for fid in features),
        "map.md": feature_map({fid: (low, high) for fid, (low, high, _) in features.items()}),
        "choices.md": "# 설계 선택\n\n## 설계 선택\n\n없음\n",
        "ontology.md": "# 용어집\n\n## 용어\n기능: 한 가지 일\n\n## 관계\n기능을 조합합니다.\n",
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
