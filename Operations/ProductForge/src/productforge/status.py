"""Render <project>/STATUS.md deterministically from Specs records (SPEC section 4).

The output is a generated Korean summary. It depends only on the records, the
spec/ files, the registered Cycle budget and the supplied source commit,
observation time and PR state.
Malformed records raise ValueError; unfinished spec/ documents are reported in
the summary instead.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

from productforge import integration_plan, registry, spec_graph, spec_graph_inputs, spec_layout, spec_scope, specs
from productforge.config import repo_root, validate_project_id
from productforge.gate import _digest, spec_digest
from productforge.modes import derive_mode

_HEADER = ("> 이 문서는 `productforge.status`가 명세 저장소의 기록으로 자동 생성한 요약입니다. "
           "판단의 근거가 되는 원본이 아니며, 직접 고치지 않습니다.")

_MODES = {
    "PARKED": "보류",
    "INTERVIEW": "질문 답변 대기",
    "PENDING": "PR 승인 대기",
    "APPROVED": "명세 승인 완료",
    "OUTLINE_REVIEW": "Outline 검토",
    "READY": "승인 요청 준비 완료",
    "HALTED": "자동 진행 멈춤",
    "CYCLE": "상세 작성·검증 사이클",
    "INTAKE": "아이디어 정리",
}

_NEXT_ACTIONS = {
    "resume_or_switch": "이 프로젝트를 다시 시작하려면 재개를 요청하세요. 아니면 다른 프로젝트로 넘어갑니다.",
    "interview": "blacksmith와 대화하며 열린 질문에 답해 주세요.",
    "wait_for_approval": "GitHub에서 명세 PR을 검토하고 승인·병합해 주세요.",
    "wait_for_build_request": "구현을 시작하려면 직접 요청해 주세요. 명세 변경 요청도 할 수 있습니다.",
    "outline_review": "`spec/`의 Outline을 읽고 수정 지시나 승인을 알려 주세요.",
    "outline_round": "확정된 수정 지시를 반영하는 Outline 작성을 시작합니다.",
    "mark_ready": "초안 PR을 검토 대기 상태로 바꿉니다.",
    "report_halt": "멈춘 이유를 확인하고 조정, Outline 수정, 사이클 한도 연장, 보류 중에서 정해 주세요.",
    "cycle": "다음 상세 작성·검증 사이클을 실행합니다.",
    "intake_or_outline": "필요하면 아이디어를 더 정리한 뒤 Outline 작성을 시작합니다.",
}


def _cell(value: str) -> str:
    return specs._inline(value) or "-"


def _pr(pr: dict | None) -> tuple[dict | None, str]:
    if pr is None:
        return None, ""
    if not isinstance(pr, dict):
        raise ValueError("pr must be an object")
    url = pr.get("url") or ""
    if not isinstance(url, str) or any(character.isspace() for character in url):
        raise ValueError("pr.url must be a single URL")
    return {key: value for key, value in pr.items() if key != "url"}, url


def _pr_lines(state: dict | None, url: str) -> list[str]:
    if state is None or state["state"] == "none":
        label = "아직 없음"
    elif state["state"] == "merged":
        label = "병합됨"
    elif state["draft"]:
        label = "초안(draft)"
    else:
        label = "검토 대기" + (" (승인됨, 병합 전)" if state["approved"] else "")
    lines = [f"- 상태: {label}"]
    if url:
        lines.append(f"- 링크: {url}")
    return lines


def _approval_lines(mode: dict, directions: list[dict]) -> list[str]:
    by_id = {item["id"]: item for item in directions}
    if mode["outline_approval"]:
        approval = by_id[mode["outline_approval"]]
        lines = [f"- 승인됨: {approval['id']} ({approval['date']})"]
    else:
        lines = ["- 현재 Outline은 아직 승인되지 않았습니다."]
    for identifier in mode["pending_directions"]:
        item = by_id[identifier]
        state = "대화 중" if item["status"] == "draft" else "확정, 반영 전"
        lines.append(f"- Outline 수정 지시 {identifier} ({state})")
        lines.extend(f"  - {specs._inline(directive)}" for directive in item["directives"])
    return lines


def _outline_edit_lines(tree) -> list[str]:
    """List only approvals that actually approved an Outline, in record order."""
    from productforge.spec_admission import approved_outline

    approved = []
    before = None
    while row := approved_outline(tree, before=before, historical=True):
        approved.append(row)
        before = row["n"]
    lines = []
    for row in list(reversed(approved))[1:]:
        if row["kind"] == "outline_approve":
            lines.append(f"- {row['id']} ({row['date']}): Outline 전체를 다시 승인")
            continue
        lines.append(f"- {row['id']} ({row['date']})")
        for old, new in row["outline_edits"]:
            lines += [f"  - 이전: {specs._inline(old)}", f"    이후: {specs._inline(new) or '(지움)'}"]
    return lines


def _feature_lines(project_dir: Path, cycles: list[dict], directions: list[dict], *,
                   authority_snapshot: dict | None) -> list[str]:
    if not (project_dir / "spec" / spec_layout.OUTLINE_PATH).exists():
        return ["아직 Outline이 없습니다."]
    try:
        layout = spec_layout.from_project_dir(project_dir)
        title = layout.title
    except ValueError as error:
        return ["기능 목록을 읽을 수 없습니다. 아래 오류를 먼저 고쳐야 합니다.", "", f"- {specs._inline(str(error))}"]
    sliced = layout.sliced
    lines = [f"제목: {specs._inline(title)}", "",
             "| 기능 | REQ 대역 | 요구사항 수 | 최근 검증 결과 | 설명 |" + (" 목표 권위 |" if sliced else ""),
             "|---|---|---|---|---|" + ("---|" if sliced else "")]
    latest_slice = {}
    if sliced:
        for direction in directions:
            if direction["status"] in {"confirmed", "applied"} and "slice_plan" in direction:
                for fid in direction["slice_plan"]["transfers"]:
                    latest_slice[fid] = direction
    observed = authority_snapshot or {}
    states = []
    for feature in layout.features:
        feature_id = feature.id
        try:
            count = str(len(specs.feature_requirements(project_dir, feature_id)))
        except ValueError:
            count = "읽을 수 없음"
        outcome = None
        for cycle in cycles:
            result = cycle["features"].get(feature_id)
            if result is not None:
                outcome = f"C-{cycle['cycle']} {specs.RESULT_LABELS[result['result']]}"
            elif outcome is not None and feature_id in cycle["detail"]["changed_features"]:
                # Pre-cycle edits can invalidate verification even when Detail was skipped.
                outcome = f"C-{cycle['cycle']} 재검증 대기"
        low, high = feature.band
        lines.append(f"| `{feature_id}` | REQ-{low}..REQ-{high} | {count} | {outcome or '아직 검증 전'} | "
                     f"{_cell(feature.summary)} |" + (f" `{feature.authority}` |" if sliced else ""))
        if sliced:
            active = observed.get("features", {}).get(feature_id, {})
            direction = latest_slice.get(feature_id, {})
            approved = observed.get("specs_approvals", {}).get(direction.get("id"), {})
            if active.get("authority") == "specs":
                states.append(f"- `{feature_id}`: 현재 권위 `{active['ref']}` (`{active['activation_commit']}`에서 활성화)")
            elif active.get("authority") == "target":
                states.append(f"- `{feature_id}`: 현재 권위 `target` (기본 브랜치 `{observed['commit']}`)")
            else:
                states.append(f"- `{feature_id}`: 기본 브랜치의 현재 권위가 확인되지 않았습니다.")
            if approved and feature_id in direction.get("abandoned", ()) and active.get("authority") == feature.authority:
                states.append(f"- `{feature_id}`: 권위 이전 철회 ({direction['id']})")
            elif approved and active and active["authority"] != feature.authority == direction["slice_plan"]["transfers"][feature_id]:
                pending = "승격" if feature.authority == "specs" else "강등"
                states.append(f"- `{feature_id}`: {pending} 대기 ({approved['merged_at']})")
    return lines + (["", *states] if states else [])


def _cycle_lines(cycles: list[dict]) -> list[str]:
    if not cycles:
        return ["아직 실행한 사이클이 없습니다."]
    lines = ["| 사이클 | 결정 | 통과 기능 | 통과하지 못한 기능 | 통합 검토 | 승인 요청 조건 |",
             "|---|---|---|---|---|---|"]
    for cycle in cycles:
        decision = specs.DECISION_LABELS[cycle["decision"]]
        if cycle["stop_reason"]:
            decision += f": {specs.STOP_LABELS[cycle['stop_reason']]}"
        features = sorted(cycle["features"].items())
        passed = ", ".join(fid for fid, item in features if item["result"] == "pass")
        failed = ", ".join(f"{fid}({specs.RESULT_LABELS[item['result']]})"
                           for fid, item in features if item["result"] != "pass")
        gate = cycle["gate"]
        lines.append(
            f"| C-{cycle['cycle']} | {decision} | {passed or '-'} | {failed or '-'} | "
            f"{specs.VERDICT_LABELS[cycle['integrated']['verdict']]} | "
            f"{'충족' if gate['ready'] else '미충족 ' + str(len(gate['failures'])) + '건'} |")
    latest = cycles[-1]
    lines += ["", f"### 최근 사이클 C-{latest['cycle']}", "",
              specs._inline(latest["summary"]) or "요약이 없습니다."]
    kept = [(fid, item) for fid, item in sorted(latest["features"].items())
            if item["result"] != "pass" and item["branch"]]
    if kept:
        lines += ["", "보관 중인 작업 브랜치:", ""]
        lines.extend(f"- `{fid}`: `{item['branch']}` ({len(item['findings'])}건의 지적)" for fid, item in kept)
    if latest["integrated"]["findings"]:
        lines += ["", "통합 검토 지적:", ""]
        for finding in latest["integrated"]["findings"]:
            level = "Outline" if finding["level"] == "outline" else "상세"
            where = " ".join(part for part in (finding["feature"], finding["requirement"]) if part)
            lines.append(f"- [{level}/{specs._inline(finding['severity'])}] {specs._inline(where)}: "
                         f"{specs._inline(finding['text'])}")
    if latest["detail"]["outline_proposals"]:
        lines += ["", "Outline 변경 제안:", ""]
        lines.extend(f"- {specs._inline(proposal)}" for proposal in latest["detail"]["outline_proposals"])
    return lines


def decided_directions(cycles: list[dict], directions=(), *, merged=frozenset()) -> dict[str, str]:
    """Choices still in effect: judged resolved, not replaced by an adjust, outside the merged cycles."""
    candidates: dict[str, str] = {}
    resolved: dict[str, str] = {}
    for cycle in cycles:
        review = cycle["integrated"]
        for row in review.get("previous", []):
            did = row["id"]
            if row["status"] == "resolved" and did in candidates and cycle["cycle"] not in merged:
                resolved[did] = candidates[did]
            elif row["status"] == "obsolete":
                resolved.pop(did, None)
        for packet in (review, cycle.get("final", {})):
            for row in packet.get("directions", []):
                if choice := row.get("decided"):
                    candidates[row["id"]] = choice
    replaced = integration_plan.replaced_choices(integration_plan.carried_out_adjustments(cycles, directions))
    return {did: choice for did, choice in resolved.items() if did not in replaced}


def _decided_lines(cycles: list[dict], directions, *, merged=frozenset()) -> list[str]:
    return [f"- {did}: {specs._inline(choice)}"
            for did, choice in decided_directions(cycles, directions, merged=merged).items()]


def _final_lines(cycle: dict) -> list[str]:
    final = cycle.get("final")
    if not final:
        return []
    scope = "전체 읽기" if not final["base_commit"] else "변경 검토"
    result = f"- C-{cycle['cycle']}: {specs.VERDICT_LABELS[final['verdict']]} ({scope}, 대상 노드 {len(final['changed_nodes'])}개)"
    summary = specs._inline(final["summary"])
    return [result + (f". {summary}" if summary else "")]


def _short(value: str, limit: int = 100) -> str:
    text = specs._inline(value)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _integration_lines(cycles: list[dict], mode: dict, directions: list[dict]) -> list[str]:
    if not cycles:
        return []
    latest = cycles[-1]
    opened = integration_plan.open_directions(cycles)
    review = latest["integrated"]
    if not (opened or "directions" in review or latest["inputs"].get("plan") or latest["inputs"].get("bootstrap")):
        return []
    statuses = {"unresolved": "미해결", "partial": "일부 반영"}
    lines = [f"- 열린 통합 방향: {len(opened)}건"]
    for did, direction in opened.items():
        lines.append(f"  - `{did}` ({statuses[direction['status']]}): {_short(direction['rule'])}")
    for previous in review.get("previous", []):
        if previous["status"] == "obsolete":
            lines.append(f"- 종료된 통합 방향 `{previous['id']}`: {_short(previous['note'])}")
    if approval := mode["outline_approval"]:
        limit = registry.spec_cycle_allowance()
        slice_id = next((row["slice_plan"]["slice_id"] for row in reversed(directions)
                         if row["status"] in ("confirmed", "applied") and "slice_plan" in row), "")
        consumed, _ = spec_scope.cycle_budget_history(cycles, outline_approval=approval, adjustments=[], slice_id=slice_id)
        lines.append(f"- 남은 사이클 예산: {max(0, limit - consumed)}회")
    for record in reversed(cycles):
        if plan := record["inputs"].get("plan"):
            lines.append(f"- 최근 배분: C-{record['cycle']}")
            for row in plan["assignments"]:
                lines.append(f"  - `{row['feature']}` 목표: {_short(row['goal'])}")
            pending = {*opened, *integration_plan.open_adjust_directives(specs.queued_adjustments(directions), cycles)}
            for row in plan["deferred"]:
                if row["item"] in pending or "findings" in row:
                    lines.append(f"  - `{row['item']}` 보류: {_short(row['reason'])}")
            break
    return lines


def _question_lines(questions: list[dict]) -> list[str]:
    opened = [item for item in questions if item["status"] == "open"]
    if not opened:
        return ["열린 질문이 없습니다."]
    return [f"- {item['id']} ({'진행을 막는 질문' if item['blocking'] else '참고 질문'}, "
            f"{'관련 요구사항 없음' if item['requirement'] == 'none' else item['requirement']}): "
            f"{specs._inline(item['text'])}" for item in opened]


def _adjustment_lines(mode: dict, directions: list[dict], cycles: list[dict]) -> list[str]:
    queued = [item for item in directions if item["id"] in mode["queued_adjustments"]]
    if not queued:
        return ["대기 중인 조정이 없습니다."]
    latest = {did: (cycle["cycle"], state) for cycle in cycles
              for did, state in cycle.get("adjustments_status", {}).items()}
    labels = {"applied": "반영됨", "not_needed": "반영 불필요", "not_applied": "미반영"}
    lines = []
    for item in queued:
        replaced = f", {item['replaces']} 대신 반영" if item.get("replaces") else ""
        lines.append(f"- {item['id']} ({item['date']}{replaced})")
        lines.extend(f"  - {specs._inline(directive)}" for directive in item["directives"])
        number, state = latest.get(item["id"], (None, {}))
        if state.get("status") == "queued" and state["features"]:
            features = ", ".join(f"`{fid}` {specs._inline(labels.get(value, value))}"
                                 for fid, value in sorted(state["features"].items()))
            lines.append(f"  - C-{number} 기능별 반영 상태: {features}")
    return lines


def _decision_lines(decisions: list[dict]) -> list[str]:
    if not decisions:
        return ["아직 결정 기록이 없습니다."]
    labels = {"proposed": "제안", "accepted": "확정", "superseded": "대체됨"}
    return [f"- {item['id']} ({labels[item['status']]}, {item['source_question']}에서)"
            + (f": {specs._inline(item['title'])}" if item["title"] else "")
            + f": {specs._inline(item['text'])}" for item in decisions]


def _brief_lines(project_dir: Path) -> tuple[list[str], str]:
    """Return the intake summary line and the brief's own conversation resume note."""
    path = project_dir / "brief.md"
    if not (path.exists() or path.is_symlink()):
        return ["- 아이디어 정리 문서(`brief.md`): 없음"], ""
    lines = specs._ordinary_text(path).splitlines()
    spans = specs._section_spans(lines, "대화 재개 지점")
    note = "\n".join(lines[spans[0][0]:spans[0][1]]).strip() if spans else ""
    return ["- 아이디어 정리 문서(`brief.md`): 있음"], note


def render(project_dir: Path, *, source_commit: str, observed_at: str, pr: dict | None = None,
           authority_snapshot: dict | None = None) -> str:
    """Return STATUS.md text; pr is {state, draft, approved[, url, merged_at]} or None."""
    project_dir = Path(project_dir)
    if (not isinstance(source_commit, str) or not source_commit
            or re.search(r"[\s`]", source_commit)):
        raise ValueError("source_commit must be a commit id")
    observed_at = specs._utc(observed_at)
    state, url = _pr(pr)
    mode = derive_mode(project_dir.parent, project_dir.name, spec_pr=state)
    directions = specs.parse_directions(project_dir)
    cycles = specs.parse_cycles(project_dir)
    questions = specs.parse_questions(project_dir)
    decisions = specs.parse_decisions(project_dir)
    try:
        digest = f"`{spec_digest(project_dir)}`" if (project_dir / "spec").exists() else "아직 없음"
    except (OSError, ValueError):
        digest = "계산할 수 없음"
    brief, note = _brief_lines(project_dir)
    legacy = (not (project_dir / "spec" / spec_layout.OUTLINE_PATH).exists()
              and any((project_dir / name).exists() for name in ("levels", "steering")))

    stage = [f"- 단계: {_MODES[mode['mode']]} (`{mode['mode']}`)",
             f"- 최근 사이클: {'C-' + str(mode['cycle']) if mode['cycle'] else '없음'}", *brief]
    if legacy:
        stage.append("- 이전 방식(`levels/`, `steering/`)의 기록만 있고 `spec/Outline.md`가 없습니다. "
                     "이전 기록은 이력으로 남겨 둡니다.")

    resume = [f"- 다음 할 일: {_NEXT_ACTIONS[mode['next_action']]} (`{mode['next_action']}`)"]
    blocking = [item["id"] for item in questions if item["blocking"] and item["status"] == "open"]
    if blocking:
        resume.append(f"- 답이 필요한 질문: {', '.join(blocking)}")
    if mode["pending_directions"]:
        resume.append(f"- 반영 전 Outline 수정 지시: {', '.join(mode['pending_directions'])}")
    if mode["queued_adjustments"]:
        resume.append(f"- 다음 사이클에 반영할 조정: {', '.join(mode['queued_adjustments'])}")
    if note and mode["mode"] in ("INTAKE", "PARKED"):
        resume += ["", "아이디어 정리 대화의 재개 지점:", ""]
        resume.extend(f"> {line}".rstrip() for line in note.splitlines())

    cycle_lines = _cycle_lines(cycles)
    if integration := _integration_lines(cycles, mode, directions):
        cycle_lines.extend(["", "### 통합 방향과 배분", "", *integration])
    last_final = next((cycle for cycle in reversed(cycles) if cycle.get("final")), None)
    decided = _decided_lines(cycles, directions)
    from productforge.spec_admission import _ProjectTree
    from productforge.source_pin import _git

    edited = []
    if source_commit and not _git(project_dir.parent, "cat-file", "-e", f"{source_commit}^{{commit}}").returncode:
        edited = _outline_edit_lines(_ProjectTree(project_dir.parent, project_dir.name, source_commit, missing_ok=True))
    sections = [
        ("현재 단계", stage),
        ("Outline 승인", _approval_lines(mode, directions)),
        *([("승인 뒤 바뀐 Outline 문장", edited)] if edited else []),
        ("기능 목록", _feature_lines(project_dir, cycles, directions, authority_snapshot=authority_snapshot)),
        ("사이클 결과", cycle_lines),
        *([("최종 검토", _final_lines(last_final))] if last_final else []),
        *([("대신 정한 것", decided)] if decided else []),
        ("열린 질문", _question_lines(questions)),
        ("대기 중인 조정", _adjustment_lines(mode, directions, cycles)),
        ("결정 기록", _decision_lines(decisions)),
        ("명세 PR", _pr_lines(state, url)),
        ("재개 지점", resume),
    ]
    output = [f"# {project_dir.name} 진행 상태", "", _HEADER, "",
              f"- 원본 커밋: `{source_commit}`",
              f"- 관찰 시각: {observed_at}",
              f"- `spec/` 다이제스트: {digest}"]
    for heading, lines in sections:
        output += ["", f"## {heading}", "", *lines]
    return "\n".join(output) + "\n"


def render_pr_body(repo: Path, project: str, head: str) -> str:
    """Render review evidence from one immutable Specs tree."""
    from productforge import slice_plan
    from productforge.spec_admission import (_ProjectTree, project_cycles, project_directions, project_spec_files,
                                             require_approved_outline, require_no_blocking_questions, review_gap)

    tree = _ProjectTree(repo, project, head)
    path = f"spec/{spec_layout.OUTLINE_PATH}"
    approval = require_approved_outline(tree)
    text = specs._decode(path, approval["outline"])
    directions = project_directions(tree)
    cycles = project_cycles(tree)
    if not cycles or cycles[-1]["outline_approval"] != approval["id"]:
        raise ValueError("현재 Outline을 승인한 뒤 실행한 상세 검증 기록이 없습니다.")
    latest = cycles[-1]
    reached = None
    if binding := latest["inputs"].get("slice"):
        plan = slice_plan.select_plan(directions, binding["direction_id"], stage="cycle")["slice_plan"]
        reached = slice_plan.writable_features(plan) | set(plan["verify_only_features"])
    require_no_blocking_questions(tree, reached)
    title = specs._title(text.splitlines()) or project
    sections = [f"# {specs._inline(title)}", "", f"명세 커밋: `Specs@{head}`", "",
                specs._inline(latest["summary"])]
    if flow := specs.owner_flowchart(text):
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", flow)), default=0))
        sections.extend(["", "## 한눈에 보기", "", f"{fence}mermaid", flow, fence])
    if final := latest.get("final"):
        labels = {"met": "충족", "partial": "일부 충족", "missing": "미충족"}
        by_id = {f"page:{item.key}": item for item in spec_graph.page_items(dict(project_spec_files(tree)))}
        if final["items"]:
            sections.extend(["", "## Outline과 근거", "", "| 항목 | 결과 | 근거 | 설명 |", "|---|---|---|---|"])
            for row in final["items"]:
                item = by_id.get(row["id"])
                name = f"{item.table}: {item.name}" if item else row["id"]
                evidence = ", ".join(row["evidence"])
                sections.append(f"| {_cell(name)} | {labels[row['status']]} | {_cell(evidence)} | {_cell(row['note'])} |")
    if edited := _outline_edit_lines(tree):
        sections.extend(["", "## 승인 뒤 바뀐 Outline 문장", "", *edited])
    # Choices of an earlier merged spec were already shown for its approval.
    main = _ProjectTree(repo, project, "refs/heads/main", missing_ok=True)
    merged = {n for n, _, _ in main.records("cycles", "C")}
    if decided := _decided_lines(cycles, directions, merged=merged):
        sections.extend(["", "## 대신 정한 것", "", *decided])
    findings = [*latest["integrated"]["findings"], *(final["findings"] if final else [])]
    findings.extend(finding for feature in latest["features"].values() for finding in feature["findings"])
    lows = list(dict.fromkeys(specs._inline(finding["text"]) for finding in findings if finding["severity"] == "low"))
    if lows:
        sections.extend(["", "## 남은 가벼운 지적", "", *(f"- {text}" for text in lows)])
    gap = review_gap(tree, latest, _digest(project_spec_files(tree)))
    sections.extend(["", "## 확인한 것", "", f"- Outline 승인: {approval['id']}",
                     f"- 상세 검증 기록: C-{latest['cycle']}",
                     f"- 통합 검토: {specs.VERDICT_LABELS[latest['integrated']['verdict']]}",
                     f"- 승인 요청 조건: {'미충족' if gap else '충족'}"])
    sections.extend(f"  - {specs._inline(failure)}" for failure in latest["gate"]["failures"])
    if final:
        sections.extend(f"- 최종 검토 {line.removeprefix('- ')}" for line in _final_lines(latest))
    else:
        sections.append("- 최종 검토: 기록 없음")
    if not gap:
        sections.extend(["", "내용이 맞으면 병합해 주세요. 소유자가 병합하면 명세가 승인됩니다. "
                         "GitHub에서 Create a merge commit을 선택하고, squash나 rebase로 병합하지 마세요."])
    else:
        sections.extend(["", gap, "아직 승인 조건이 남아 있습니다. 초안으로 두고 남은 검토를 마치세요."])
    return "\n".join(sections) + "\n"


def _pushed_pr_body(project: str) -> str:
    from productforge.admission import _git_text, _spec_target

    root = repo_root()
    repo = root / "Vaults" / "Specs"
    head = _git_text(repo, "rev-parse", "--verify", f"refs/heads/{project}")
    target = _spec_target(repo, project, root, head)
    checkout = Path(target["integration_worktree"])
    upstream = _git_text(checkout, "rev-parse", "--symbolic-full-name", "@{upstream}")
    if (_git_text(checkout, "status", "--porcelain") or not upstream.startswith("refs/remotes/")
            or _git_text(checkout, "rev-parse", upstream) != head):
        raise ValueError("PR 본문을 만들려면 프로젝트 작업 폴더를 정리하고 게시된 커밋과 일치하는지 확인하세요.")
    return render_pr_body(repo, project, head)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.status", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("render", help="render one project's STATUS.md")
    command.add_argument("--specs", type=Path, required=True, help="Specs checkout holding <project>/")
    command.add_argument("--project", required=True)
    command.add_argument("--source-commit", required=True)
    command.add_argument("--observed-at", required=True)
    command.add_argument("--pr-url")
    command.add_argument("--pr-state", choices=["none", "open", "merged"])
    command.add_argument("--pr-draft", choices=["true", "false"])
    command.add_argument("--pr-approved", choices=["true", "false"])
    command.add_argument("--pr-merged-at")
    command.add_argument("--observe-authority", action="store_true", help="verify slice authority with current GitHub facts")
    command.add_argument("--write", action="store_true", help="write <project>/STATUS.md instead of printing")
    commands.add_parser("pr-body", help="render the review description at the clean pushed head").add_argument("project")
    args = parser.parse_args(argv)
    if args.command == "pr-body":
        try:
            sys.stdout.write(_pushed_pr_body(validate_project_id(args.project)))
        except (OSError, ValueError) as error:
            print(f"PR 본문을 만들지 못했습니다: {error}", file=sys.stderr)
            return 1
        return 0
    extras = (args.pr_url, args.pr_draft, args.pr_approved, args.pr_merged_at)
    if args.pr_state is None and any(value is not None for value in extras):
        parser.error("--pr-state is required with other --pr-* options")
    if args.pr_state == "open" and args.pr_draft is None:
        parser.error("--pr-draft is required for an open PR")
    pr = None
    if args.pr_state is not None:
        pr = {"state": args.pr_state, "draft": args.pr_draft == "true",
              "approved": args.pr_approved == "true"}
        if args.pr_url:
            pr["url"] = args.pr_url
        if args.pr_merged_at:
            pr["merged_at"] = args.pr_merged_at
    try:
        project_dir = args.specs / validate_project_id(args.project)
        if not project_dir.is_dir():
            raise ValueError(f"{args.project}: project directory not found under {args.specs}")
        authority = None
        if args.observe_authority:
            from productforge import admission, config

            head = admission._git_text(args.specs, "rev-parse", "HEAD")
            if head != args.source_commit or admission._git_text(args.specs, "status", "--porcelain", "--", args.project):
                raise ValueError("authority observation needs a clean project at the exact source commit")
            authority = admission.observe_slice_status(config.repo_root(), args.specs, args.project, head, admission._gh)
        text = render(project_dir, source_commit=args.source_commit, observed_at=args.observed_at, pr=pr, authority_snapshot=authority)
        if args.write:
            target = project_dir / "STATUS.md"
            if target.is_symlink():
                raise ValueError("STATUS.md must not be a symbolic link")
            specs._write_atomic(target, text.encode("utf-8"))
            print(target)
        else:
            sys.stdout.write(text)
    except (OSError, ValueError) as error:
        print(f"STATUS render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
