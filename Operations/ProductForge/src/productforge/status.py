"""Render the current owner view and the PR body from the same story summary."""
from __future__ import annotations

import argparse
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from productforge import integration_plan, modes, records, slice_plan, spec_admission, spec_graph, spec_layout, specs
from productforge.config import repo_root, validate_project_id
from productforge.gate import _digest
from productforge.source_pin import _git, _text

_ACTIONS = {
    "intake_or_outline": "처음 요청을 기록하고 개요를 조정합니다.",
    "interview": "막고 있는 질문에 먼저 답합니다.",
    "outline_round": "확정한 이야기대로 개요를 다시 조정합니다.",
    "outline_review": "개요를 읽고 승인합니다.",
    "cycle": "다음 Cycle에서 대기 중인 할 일과 지난 검토를 확인합니다.",
    "mark_ready": "명세 PR에 검토를 요청합니다.",
    "wait_for_approval": "소유자가 명세 PR을 확인하고 병합할 때까지 기다립니다.",
    "wait_for_build_request": "소유자가 구현을 요청할 때까지 기다립니다.",
    "resume_or_switch": "다시 시작할 때까지 기다립니다.",
    "report_halt": "멈춘 이유를 확인하고 다시 시작할지 정합니다.",
}
_STATE = {"INTAKE": "처음 요청", "INTERVIEW": "답을 기다리는 중", "OUTLINE_REVIEW": "개요 확인 중",
          "CYCLE": "명세 검토 준비", "READY": "검토 요청 가능", "PENDING": "병합을 기다리는 중",
          "APPROVED": "명세 병합됨", "BUILD": "구현 준비", "PARKED": "보류", "HALTED": "멈춤"}


# Why the latest Cycle stopped, and what helps next.
_STOPS = {
    "outline": ("개요와 어긋나는 내용이 나와 멈췄습니다", "개요를 고칠지 그대로 둘지 정합니다."),
    "question": ("소유자의 답을 기다리느라 멈췄습니다", "받은 답을 반영해 Cycle을 다시 시작합니다."),
    "no_progress": ("같은 문제가 남고 나아지지 않아 멈췄습니다", "남은 문제를 보고 수정 방향을 새로 정합니다."),
    "cycle_budget": ("정해 둔 Cycle 예산을 다 써서 멈췄습니다", "남은 문제를 보고 수정 방향과 추가 Cycle을 정합니다."),
    "error": ("검토 결과를 받지 못해 멈췄습니다", "Cycle을 다시 실행합니다."),
    "invalid_directions": ("통합 검토가 쓸 수 있는 수정 지시를 내지 못해 멈췄습니다", "전체 Cycle을 다시 실행할지 정합니다."),
    "final_review": ("최종 검토를 통과하지 못해 멈췄습니다", "최종 검토의 지적을 보고 수정 방향을 정합니다."),
    "slice_scope": ("승인한 범위 밖의 수정이 필요해 멈췄습니다", "작업 범위를 다시 정합니다."),
    integration_plan.USAGE_LIMITED: ("모델 사용량 한도에 걸려 멈췄습니다", "사용량이 다시 찬 뒤 Cycle을 다시 시작합니다."),
    integration_plan.INTERRUPTED: ("기능의 실행이 끊겨 멈췄습니다", "연결과 실행 환경을 확인한 뒤 Cycle을 다시 시작합니다."),
}


def _standing(data: records.Records, cycles: list[dict], mode: dict) -> tuple[str, str]:
    now, following = _STATE[mode["mode"]], _ACTIONS.get(mode["next_action"], mode["next_action"])
    latest = cycles[-1] if cycles else None
    if (not latest or latest["decision"] != "stop" or mode["mode"] not in {"HALTED", "CYCLE", "OUTLINE_REVIEW", "INTERVIEW"}
            or data.resolve(latest["outline_approval"]) != mode.get("outline_approval")):
        return now, following
    reason = latest["stop_reason"]
    if mode["mode"] == "HALTED" and reason == "outline":
        reason = "cycle_budget"  # The owner kept the Outline, but no Cycle is left.
    why, helps = _STOPS[reason]
    if reason == integration_plan.INTERRUPTED:
        why = f"{', '.join(integration_plan.interrupted_features(latest))} {why}"
    if mode["mode"] == "HALTED" or ((reason, mode["mode"]) in {
            ("question", "CYCLE"), (integration_plan.USAGE_LIMITED, "CYCLE"), (integration_plan.INTERRUPTED, "CYCLE"), ("outline", "OUTLINE_REVIEW")}
            and not (mode.get("queued_adjustments") or mode.get("pending_directions"))):
        following = helps
    return f"{now} — C-{latest['cycle']}에서 {why}.", following


def decided_directions(cycles: list[dict], directions=(), *, merged=frozenset(), since: str = "") -> dict[str, str]:
    """Choices still in effect: judged resolved, not replaced by a task story, outside the merged cycles."""
    candidates: dict[str, tuple[str, str]] = {}
    resolved: dict[str, str] = {}
    for cycle in cycles:
        review = cycle["integrated"]
        for row in review.get("previous", []):
            did = row["id"]
            if row["status"] == "resolved" and did in candidates and cycle["cycle"] not in merged:
                choice, date = candidates[did]
                if _after(date, since):
                    resolved[did] = choice
            elif row["status"] == "obsolete":
                resolved.pop(did, None)
        for packet in (review, cycle.get("final", {})):
            for row in packet.get("directions", []):
                if choice := row.get("decided"):
                    candidates[row["id"]] = (choice, cycle.get("date", ""))
    replaced = integration_plan.replaced_choices(integration_plan.carried_out_adjustments(cycles, directions))
    return {did: choice for did, choice in resolved.items() if did not in replaced}


def _cell(value: str) -> str:
    return specs._inline(value).replace("|", "\\|")


def _link(story: records.Story, prefix: str = "") -> str:
    return f"[{story.title}]({prefix}{story.path})"


def _after(date: str, anchor: str) -> bool:
    return not anchor or bool(date and datetime.fromisoformat(date) > datetime.fromisoformat(anchor))


def _difference(old: str, new: str) -> tuple[str, str]:
    before, after = old.split(), new.split()
    changes = [part for part in SequenceMatcher(None, before, after, autojunk=False).get_opcodes() if part[0] != "equal"]
    if not changes:
        return "공백 또는 줄바꿈", "공백 또는 줄바꿈 변경"

    def excerpt(words, start, end):
        first, last = max(0, start - 2), min(len(words), end + 2)
        if not words:
            return "없음"
        middle = words[first:last]
        if len(middle) > 12:
            middle = [*middle[:7], "…", *middle[-4:]]
        text = " ".join(middle)
        if len(text) > 85:
            text = text[:57] + "…" + text[-25:]
        return ("… " if first else "") + text + (" …" if last < len(words) else "")

    _, i, _, k, _ = changes[0]
    _, _, j, _, end = changes[-1]
    return excerpt(before, i, j), excerpt(after, k, end)


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?。])\s+", specs._inline(text), maxsplit=1)[0]


def _outline_changes(data: records.Records, tree, cutoff):
    commit = records.approval_commit(tree.repo, tree.project, tree.pin, cutoff) if cutoff and tree else None
    for story in data.stories.values():
        if not (pairs := story.changed_sentences()):
            continue
        if cutoff:
            applied = records.story_commit(tree, story, applied=True) if tree else ""
            if commit and applied and applied != commit:
                if _git(tree.repo, "merge-base", "--is-ancestor", commit, applied).returncode:
                    continue
            elif cutoff.old and not story.old:
                pass
            elif not _after(story.change_date, cutoff.date):
                continue
        yield story, pairs


def _summary(data: records.Records, tree, cycles, mode, *, full=False, prefix="", facts=()) -> list[str]:
    now, following = _standing(data, cycles, mode)
    lines = [f"- 지금: {now}", f"- 다음: {following}"]
    if approval := mode.get("outline_approval"):
        lines.append(f"- 개요 승인: {approval}")
    if cycles:
        lines.append(f"- 최근 기록: C-{cycles[-1]['cycle']}")
    lines.extend(facts)
    cutoff = next((row for row in reversed(data.approvals) if row.kind == "개요 전체"), None)
    changes = list(_outline_changes(data, tree, cutoff))
    choices = decided_directions(cycles, data.work_items(), since=cutoff.date if cutoff else "")
    waiting = [f"- {_link(story, prefix)} — {story.status.replace('-', ' ')}" + (" (작업을 멈춤)" if story.blocking else "")
               for story in sorted(data.waiting(), key=lambda story: (not story.blocking, story.number))]
    if not mode.get("outline_approval") and mode["mode"] == "OUTLINE_REVIEW":
        waiting.insert(0, "- 개요 전체 승인")
    edits = []
    for story, pairs in changes:
        for old, new in pairs:
            if full:
                fence = "`" * max(3, 1 + max(map(len, re.findall(r"`+", old + new)), default=0))
                edits.append(f"### {_link(story, prefix)}\n\n이전\n{fence}text\n{old}\n{fence}\n\n이후\n{fence}text\n{new}\n{fence}")
            else:
                before, after = _difference(old, new)
                edits.append(f"- {_link(story, prefix)}: {before} → {after}")
    decisions = [f"- C-{did.split('-')[1]} ({did}): {text if full else _first_sentence(text)}"
                 for did, text in choices.items()]
    for title, entries, limit in (("## 기다리는 일", waiting, 8), ("## 바뀐 개요 문장", edits, 7),
                                   (records.TEAM_DECISIONS, decisions, 8)):
        shown = entries if full else entries[:limit]
        if not full and len(entries) > limit:
            shown = [*shown, f"- 외 {len(entries) - limit}건 (해당 기록이나 PR 본문 참조)"]
        lines.extend(["", title, "", *(shown or ["- 없음"])])
    return lines


def _authority_events(data, project_dir, observed):
    latest = {}
    for row in data.work_items():
        if row["status"] in {"confirmed", "applied"} and "slice_plan" in row:
            for fid in row["slice_plan"]["transfers"].keys() | set(row.get("abandoned", ())):
                latest[fid] = row
    if not latest:
        return []
    layout = spec_layout.parse(dict(specs._snapshot(project_dir)))
    events = []
    for feature in layout.features:
        fid = feature.id
        if not (row := latest.get(fid)) or not (approval := observed.get("specs_approvals", {}).get(row["id"])):
            continue
        active = observed.get("features", {}).get(fid, {}).get("authority")
        if not active:
            continue
        if fid in row.get("abandoned", ()) and active == feature.authority:
            events.append(f"{feature.title}: 권위 이전 철회 ({row['id']})")
        elif active != feature.authority == row["slice_plan"]["transfers"].get(fid):
            pending = "승격" if feature.authority == "specs" else "강등"
            events.append(f"{feature.title}: {pending} 대기 ({approval['merged_at']})")
    return events


def render(project_dir: Path, *, source_commit: str, observed_at: str, pr: dict | None = None,
           authority_snapshot: dict | None = None, root: Path | None = None) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit):
        raise ValueError("source_commit must be an exact Specs SHA")
    if pr is not None and not isinstance(pr, dict):
        raise ValueError("PR facts must be an object")
    if pr is not None and "url" in pr:
        url = pr["url"]
        if (not isinstance(url, str) or any(char.isspace() for char in url)
                or (parsed := urlsplit(url)).scheme not in {"http", "https"} or not parsed.netloc):
            raise ValueError("PR link must be an HTTP(S) URL")
    data = records.Records.from_dir(project_dir)
    cycles = specs.parse_cycles(project_dir)
    mode = modes.derive_mode(project_dir.parent, project_dir.name,
                             spec_pr={k: v for k, v in pr.items() if k != "url"} if pr is not None else None, root=root)
    head = _git(project_dir.parent, "rev-parse", "HEAD")
    tree = spec_admission._ProjectTree(project_dir.parent, project_dir.name, _text(head.stdout), missing_ok=True) if not head.returncode else None
    facts = []
    if pr and pr.get("url"):
        facts.append(f"- 명세 검토: {pr['url']}")
    if authority_snapshot:
        events = _authority_events(data, project_dir, authority_snapshot)
        if events:
            facts.append("- 대상 권위: " + "; ".join(events[:2]) + (f" 외 {len(events) - 2}건" if len(events) > 2 else ""))
    lines = ["# 현재 상태", "", *_summary(data, tree, cycles, mode, facts=facts)]
    lines.extend(["", f"명세 커밋: `{source_commit}` · {specs._utc(observed_at)}"])
    return "\n".join(lines) + "\n"


def render_pr_body(repo: Path, project: str, head: str) -> str:
    tree = spec_admission._ProjectTree(repo, project, head)
    data = records.Records.from_tree(tree)
    cycles = spec_admission.project_cycles(tree)
    files = dict(spec_admission.project_spec_files(tree))
    spec_layout.parse(files)
    try:
        approval = spec_admission.require_approved_outline(tree)
    except spec_admission.OutlineApprovalRequired:
        approval = None
    latest = cycles[-1] if cycles else None
    matching = latest if latest and approval and data.resolve(latest["outline_approval"]) == approval["id"] else None
    gap = "현재 개요 승인 뒤에 완료한 Cycle이 없습니다."
    if matching:
        reach = None
        if binding := latest["inputs"].get("slice"):
            plan = slice_plan.select_plan(data.work_items(), binding["direction_id"], stage="cycle")["slice_plan"]
            reach = slice_plan.writable_features(plan) | set(plan["verify_only_features"])
        try:
            spec_admission.require_no_blocking_questions(tree, reach)
            gap = spec_admission.review_gap(tree, matching, _digest(list(files.items())))
        except ValueError as error:
            gap = str(error)
        if not gap and data.queued():
            gap = "반영을 기다리는 결정이 있습니다."
        waiting_edits = data.pending_outline_edits()
        if not gap and waiting_edits:
            gap = "승인을 기다리는 개요 문장 수정이 있습니다: " + ", ".join(story.id for story in waiting_edits)
    else:
        waiting_edits = []
    mode = {"mode": "READY" if not gap else "OUTLINE_REVIEW" if not approval or waiting_edits else "CYCLE",
            "next_action": "mark_ready" if not gap else "outline_review" if not approval or waiting_edits else "cycle",
            "outline_approval": approval["id"] if approval else None}
    title = specs._title(files[spec_layout.OUTLINE_PATH].decode().splitlines()) or project
    lines = [f"# {title}", "", f"명세 커밋: `Specs@{head}`", "",
             *_summary(data, tree, cycles, mode, full=True, prefix=f"{project}/")]
    if matching and (final := matching.get("final")) and final["items"]:
        labels = {"met": "충족", "partial": "일부 충족", "missing": "미충족"}
        names = {f"page:{row.key}": row.name for row in spec_graph.page_items(files)}
        lines.extend(["", "## 최종 검토", "", "| 항목 | 결과 | 근거 | 설명 |", "| --- | --- | --- | --- |"])
        carried = final.get("carried", {})
        for row in final["items"]:
            since = f" (C-{carried[row['id']]}에서 확인)" if row["id"] in carried else ""
            lines.append(f"| {_cell(names.get(row['id'], row['id']))} | {labels[row['status']]} | "
                         f"{_cell(', '.join(row['evidence']))} | {_cell(row['note'] + since)} |")
    if matching and (notes := integration_plan.open_notes(cycles)):
        titles = {feat.id: feat.title for feat in spec_layout.parse(files).features}
        lines.extend(["", "## 남은 참고 사항", "", "고치지 않아도 승인할 수 있습니다. BUILD 계획을 세울 때 함께 봅니다.", ""])
        lines.extend(f"- {titles.get(note['feature'], '공통')}: {specs._inline(note['text'])}" for note in notes)
    lines.extend(["", "## 확인한 것", "", f"- 승인 요청 조건: {'미충족' if gap else '충족'}"])
    if gap:
        lines.extend(["", gap, "아직 초안으로 둡니다."])
    else:
        lines.extend(["", "내용이 맞으면 Create a merge commit으로 병합해 주세요. 소유자가 병합하면 명세가 승인됩니다."])
    return "\n".join(lines) + "\n"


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
    command = commands.add_parser("render", help="render one project's 현재-상태.md")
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
    command.add_argument("--write", action="store_true", help="write <project>/현재-상태.md instead of printing")
    pr_body = commands.add_parser("pr-body", help="render the review description at the clean pushed head")
    pr_body.add_argument("project")
    pr_body.add_argument("--local", type=Path, help="render an offline draft at the local HEAD")
    args = parser.parse_args(argv)
    if args.command == "pr-body":
        try:
            project = validate_project_id(args.project)
            if args.local is None:
                text = _pushed_pr_body(project)
            else:
                head = _text(_git(args.local, "rev-parse", "HEAD", check=True).stdout)
                text = render_pr_body(args.local, project, head)
            sys.stdout.write(text)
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
            target = project_dir / records.STATUS_PATH
            if target.is_symlink():
                raise ValueError("현재-상태.md must not be a symbolic link")
            specs._write_atomic(target, text.encode("utf-8"))
            print(target)
        else:
            sys.stdout.write(text)
    except (OSError, ValueError) as error:
        print(f"현재-상태 render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
