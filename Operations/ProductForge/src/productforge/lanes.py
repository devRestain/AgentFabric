"""Route System 1 judgments to proposed change levels."""

from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from itertools import product
import json
import math
from pathlib import Path
import re
import sys
from typing import Any
from uuid import uuid4

from productforge import spec_layout, system_one, terms
from productforge.acceptance import acceptance_sources, authority_layout
from productforge.config import repo_root, state_root, validate_project_id
from productforge.executors import api_role


YES_THRESHOLD = 0.7
NO_THRESHOLD = 0.3
QUESTIONS = {
    "outline_changes": {
        "type": "noul",
        "instructions": "Does `request` change the product decisions shown in the Outline or the mapped feature list?",
        "criteria": {
            "true": "The request changes a product promise or owner decision, or adds, removes or replaces a mapped feature.",
            "false": "The existing product promises, owner decisions and feature list stay intact, even if internal shared rules, terms or REQ bands change.",
        },
    },
    "spec_content_changes": {
        "type": "noul",
        "instructions": "Does `request` call for changing the specification itself?",
        "criteria": {
            "true": "The request adds an uncovered capability or explicitly changes scoped specification content such as a shared rule, term or REQ band.",
            "false": "The request fits the specified capabilities and does not ask to change specification content, as with an implementation bug fix or refactor.",
        },
    },
    "behavior_changes": {
        "type": "noul",
        "instructions": "Does `request` ask to change what users can observe the program do?",
        "criteria": {
            "true": "Users would observe different outputs or interactions, including a corrected bug.",
            "false": "Internal code or dependencies change while users see the same behavior.",
        },
    },
    "already_specified": {
        "type": "noul",
        "instructions": "Do `criteria` already describe the behavior wanted in `request`?",
        "criteria": {
            "true": "The listed acceptance criteria describe the requested behavior, including a bug's expected outcome.",
            "false": "The wanted behavior needs acceptance criteria to be added or changed.",
        },
    },
}


class ChangeLevelError(RuntimeError):
    """A failed change-level classification."""


def route_answers(probabilities: dict[str, float]) -> dict:
    """Propose the largest possible level when an answer can change the outcome."""
    answers = {}
    for question in QUESTIONS:
        value = probabilities[question]
        if type(value) not in {float, int} or not math.isfinite(value) or not 0 <= value <= 1:
            raise ChangeLevelError("System 1 returned an invalid probability")
        answers[question] = {
            "p": value,
            "reading": "yes" if value > YES_THRESHOLD else "no" if value < NO_THRESHOLD else "unsettled",
        }
    candidates = set()
    possibilities = [
        [True, False] if answer["reading"] == "unsettled" else [answer["reading"] == "yes"]
        for answer in answers.values()
    ]
    levels = {
        "none": "관찰 가능한 동작이 바뀌지 않거나 기존 수용 기준이 요청한 동작을 이미 정의합니다.",
        "detail": "Outline과 기능 목록은 그대로 두고 상세 명세를 바꿉니다.",
        "outline": "Outline의 결정이나 기능 목록을 바꾸는 요청입니다.",
    }
    for outline, spec_content, behavior, specified in product(*possibilities):
        if outline:
            candidates.add("outline")
        elif spec_content or (behavior and not specified):
            candidates.add("detail")
        else:
            candidates.add("none")
    level = next(level for level in reversed(levels) if level in candidates)
    uncertain = len(candidates) > 1
    reason = levels[level]
    if uncertain:
        reason = f"판정에 필요한 답변이 확정되지 않아 가능한 경로 중 더 큰 변경 수준인 {level}을 제안합니다."
    return {"change_level": level, "ask_user": uncertain, "answers": answers, "reasons_ko": [reason]}


def _validated_state(state: dict) -> dict:
    if not isinstance(state, dict) or set(state) != {"request", "terms", "requirements", "criteria"}:
        raise ValueError("state must contain request, terms, requirements and criteria")
    for key in ("request", "terms"):
        if not isinstance(state[key], str) or not state[key].strip():
            raise ValueError(f"{key} must be non-empty text")
    for key, fields, pattern in (
        ("requirements", {"id", "title"}, r"REQ-[1-9][0-9]*"),
        ("criteria", {"id", "text", "verify"}, r"AC-[1-9][0-9]*-[1-9][0-9]*"),
    ):
        if not isinstance(state[key], list):
            raise ValueError(f"{key} must be a list")
        seen = set()
        for item in state[key]:
            if (not isinstance(item, dict) or set(item) != fields
                    or any(not isinstance(value, str) or not value.strip() for value in item.values())
                    or not re.fullmatch(pattern, item["id"]) or item["id"] in seen):
                raise ValueError(f"invalid or duplicate {key} entry")
            seen.add(item["id"])
    return deepcopy(state)


async def classify(state: dict, *, client: Any = None, log_dir: Path | None = None) -> dict:
    """Bundle four Nouls in one call and log its exact JSON body before sending.

    An injected client belongs to its caller. Production clients come only from
    system_one.client(), which binds credentials and model from configuration.
    Logs contain the request body, never client configuration or HTTP headers.
    """
    state = _validated_state(state)
    model = api_role("system1").model
    if not model:
        raise ChangeLevelError("System 1 has no configured model")
    payload = {"model": model, "state": state, "questions": deepcopy(QUESTIONS)}
    directory = state_root() / "lanes" if log_dir is None else Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # Exclusive names retain every call, including failed calls and concurrent intakes.
    with (directory / f"{uuid4().hex}.json").open("x", encoding="utf-8") as target:
        json.dump(payload, target, ensure_ascii=False, allow_nan=False, indent=2)
        target.write("\n")
    try:
        if client is None:
            async with system_one.client() as api:
                response = await api.system_one(**payload)
        else:
            response = await client.system_one(**payload)
        return route_answers({name: response.nouls[name].noul for name in QUESTIONS})
    except Exception as error:
        # SDK exception messages/metadata may contain credentials; never relay them.
        raise ChangeLevelError(f"System 1 classification failed ({system_one._error_summary(error)})") from None


def _requirements(files: list[tuple[str, bytes]]) -> list[dict]:
    """Read requirement titles using the gate's heading and code-fence grammar."""
    requirements = {}
    for name, content in files:
        if not name.endswith(".md"):
            continue
        text = content.decode("utf-8")
        try:
            _, body, _ = spec_layout.split_front_matter(name, text)
        except ValueError:
            body = text
        fence = None
        for line in body.splitlines():
            marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
            if fence is not None:
                if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            match = re.fullmatch(r"# (REQ-[1-9][0-9]*): (\S.*)", line)
            if match:
                if match[1] in requirements:
                    raise ValueError("duplicate requirement")
                requirements[match[1]] = {"id": match[1], "title": match[2]}
            elif re.match(r"\s*#{1,6}\s*REQ-", line):
                raise ValueError("malformed requirement heading")
        if fence:
            raise ValueError("unclosed Markdown code fence")
    return list(requirements.values())


def _cli_state(args: argparse.Namespace, *, with_authority: bool = False) -> dict | tuple[dict, bool]:
    from productforge.acceptance import load_spec_files, parse_acceptance

    validate_project_id(args.project)
    if not re.fullmatch(r"[0-9a-fA-F]{40}", args.spec_sha):
        raise ValueError("spec-sha must be a 40-hex commit id")
    files = load_spec_files(args.specs_root, args.spec_sha, args.project)
    requirements = _requirements(acceptance_sources(files))
    criteria = parse_acceptance(files)
    req_ids = {value for group in args.req for value in group} if args.req else {item["id"] for item in requirements}
    # Without a citation send titles only: a whole specification exceeds the model's context.
    ac_ids = {value for group in args.ac for value in group} if args.ac else {
        key for key, item in criteria.items() if args.req and item["req"] in req_ids
    }
    if req_ids - {item["id"] for item in requirements} or ac_ids - criteria.keys():
        raise ValueError("unknown cited requirement or acceptance criterion")
    if any(criteria[key]["req"] not in req_ids for key in ac_ids):
        raise ValueError("cited acceptance criterion is outside the selected requirements")
    state = {
        "request": args.request_file.read_text(encoding="utf-8"),
        "terms": terms.read(args.specs_root, args.project, args.spec_sha.lower()).text,
        "requirements": [item for item in requirements if item["id"] in req_ids],
        "criteria": [{"id": item["id"], "text": item["text"], "verify": " ".join(
                         [item["verify"], *(["운영 승인 뒤 실제 환경:", item["live"]] if "live" in item else [])])}
                     for identifier, item in criteria.items() if identifier in ac_ids],
    }
    return (state, authority_layout(files) is not None) if with_authority else state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    command = commands.add_parser("classify")
    command.add_argument("--project", required=True)
    command.add_argument("--spec-sha", required=True)
    command.add_argument("--request-file", required=True, type=Path)
    command.add_argument("--req", action="append", nargs="+")
    command.add_argument("--ac", action="append", nargs="+")
    command.add_argument("--specs-root", type=Path, default=repo_root() / "Vaults" / "Specs")
    args = parser.parse_args(argv)
    try:
        state, opted_in = _cli_state(args, with_authority=True)
        result = asyncio.run(classify(state))
        # This CLI reads only a Specs pin. The map records destination, not effective authority.
        if opted_in and result["change_level"] == "none":
            result.update(change_level="detail", ask_user=True,
                          reasons_ko=["대상의 기본 브랜치에서 규범 기준을 확인하기 전에는 명세 변경 없는 작업으로 분류하지 않습니다."])
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as error:
        detail = str(error) if isinstance(error, (ChangeLevelError, terms.TermsError)) else type(error).__name__
        print(f"Change-level classification failed ({detail})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
