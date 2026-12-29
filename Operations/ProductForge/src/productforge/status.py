"""Render the current owner view and the PR body from the same story summary."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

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


def _cell(value: str) -> str:
    return specs._inline(value).replace("|", "\\|")


def _link(story: records.Story, prefix: str = "") -> str:
    return f"[{story.title}]({prefix}{story.path})"


def _summary(data: records.Records, layout, cycles, mode, *, merged=frozenset(), prefix="") -> list[str]:
    lines = [f"- 현재: {_STATE[mode['mode']]}", f"- 다음: {_ACTIONS.get(mode['next_action'], mode['next_action'])}"]
    if approval := mode.get("outline_approval"):
        lines.append(f"- 개요 승인: {approval}")
    if waiting := data.waiting():
        lines.extend(["", "## 답이나 반영을 기다리는 것", ""])
        lines.extend(f"- {_link(story, prefix)} — {story.status.replace('-', ' ')}" + (" (작업을 멈춤)" if story.blocking else "")
                     for story in waiting)
    changes = [(story, pairs) for story in data.valid() if (pairs := story.changed_sentences())]
    if changes:
        lines.extend(["", "## 승인 뒤 바뀐 개요 문장", "", "<details>",
                      f"<summary>{sum(len(pairs) for _, pairs in changes)}곳</summary>", ""])
        for story, pairs in changes:
            lines.append(f"- {_link(story, prefix)}")
            for old, new in pairs:
                fence = "`" * (1 + max(map(len, re.findall(r"`+", old + new)), default=0))
                shown = [f"{fence} {value.replace(chr(10), ' ↵ ')} {fence}" if value else "없음" for value in (old, new)]
                lines.append(f"  - 이전: {shown[0]} → 이후: {shown[1]}")
        lines.extend(["", "</details>"])
    choices = decided_directions(cycles, data.work_items(), merged=merged)
    if choices:
        lines.extend(["", records.TEAM_DECISIONS, "", "<details>", f"<summary>{len(choices)}건</summary>", "",
                      *(f"- {did}: {specs._inline(choice)}" for did, choice in choices.items()), "", "</details>"])
    if layout:
        whole = [_link(story, prefix) for story in data.valid() if not story.features]
        lines.extend(["", records.VALID_DECISIONS, "", "<details>", "<summary>기능별로 보기</summary>", ""])
        if whole:
            lines.append(f"- 전체: {', '.join(whole)}")
        for feature in layout.features:
            specific = [_link(story, prefix) for story in data.valid(feature.number) if story.features]
            lines.append(f"- {feature.number}. {feature.title}: {', '.join(specific) if specific else '없음'}")
        lines.extend(["", "</details>"])
    return lines


def render(project_dir: Path, *, source_commit: str, observed_at: str, pr: dict | None = None,
           authority_snapshot: dict | None = None, root: Path | None = None) -> str:
    data = records.Records.from_dir(project_dir)
    cycles = specs.parse_cycles(project_dir)
    mode = modes.derive_mode(project_dir.parent, project_dir.name, spec_pr={k: v for k, v in pr.items() if k != "url"} if pr else None, root=root)
    try:
        layout = spec_layout.from_project_dir(project_dir)
    except (ValueError, OSError):
        layout = None
    lines = ["# 현재 상태", "", *_summary(data, layout, cycles, mode)]
    if pr and pr.get("url"):
        lines.extend(["", f"명세 검토: {pr['url']}"])
    if authority_snapshot:
        lines.extend(["", "대상 권위는 관찰한 기본 브랜치 기준입니다."])
    lines.extend(["", f"명세 커밋: `{source_commit}` · {specs._utc(observed_at)}"])
    return "\n".join(lines) + "\n"


def render_pr_body(repo: Path, project: str, head: str) -> str:
    tree = spec_admission._ProjectTree(repo, project, head)
    data = records.Records.from_tree(tree)
    cycles = spec_admission.project_cycles(tree)
    files = dict(spec_admission.project_spec_files(tree))
    layout = spec_layout.parse(files)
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
    mode = {"mode": "READY" if not gap else "CYCLE" if approval else "OUTLINE_REVIEW",
            "next_action": "mark_ready" if not gap else "cycle" if approval else "outline_review",
            "outline_approval": approval["id"] if approval else None}
    main_ref = _git(repo, "rev-parse", "--verify", "refs/heads/main")
    main = spec_admission._ProjectTree(repo, project, "refs/heads/main", missing_ok=True) if not main_ref.returncode else None
    merged = {n for n, _, _ in main.records("cycles", "C")} if main else set()
    title = specs._title(files[spec_layout.OUTLINE_PATH].decode().splitlines()) or project
    lines = [f"# {title}", "", f"명세 커밋: `Specs@{head}`", "",
             *_summary(data, layout, cycles, mode, merged=merged, prefix=f"{project}/")]
    if matching and (final := matching.get("final")) and final["items"]:
        labels = {"met": "충족", "partial": "일부 충족", "missing": "미충족"}
        names = {f"page:{row.key}": row.name for row in spec_graph.page_items(files)}
        lines.extend(["", "## 최종 검토", "", "| 항목 | 결과 | 근거 | 설명 |", "| --- | --- | --- | --- |"])
        for row in final["items"]:
            lines.append(f"| {_cell(names.get(row['id'], row['id']))} | {labels[row['status']]} | "
                         f"{_cell(', '.join(row['evidence']))} | {_cell(row['note'])} |")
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
        print(f"STATUS render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
