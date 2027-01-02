"""Immutable ordinary BUILD plans and their deterministic Work drafts."""

import argparse
import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

from operationkit import core, work
from operationkit.canonical import canonical
from productforge import acceptance, admission, config, work_records

CRITERION = {"criterion_id": "build-partition", "description": "All approved criteria are assigned to verifiable, ordered results or explicitly held."}
POLICY = {"max_segments": 3, "max_repeated_gap_assessments": 3, "max_profile_invocations": 6}
# A code Work may close its remaining gaps once more on its own integrated head before it stops.
CODE_POLICY = {"max_segments": 2, "max_repeated_gap_assessments": 2, "max_profile_invocations": 4096}
EVIDENCE = {"repository": "local automated check", "isolated": "isolated browser/container check",
            "review": "independent judgment", "live": "live environment", "owner": "owner-only confirmation"}


def request(goal: str, spec: dict, target: dict, detail: dict | None = None) -> dict:
    return dict(target_kind="team", target_name="build_plan", objective=goal, acceptance_criteria=[CRITERION],
                continuation_policy=POLICY, input_references=[spec, target] + ([detail] if detail else []), method_contract_ref={
                    "owner_operation_id": admission._OWNER, "method_id": "build_plan", "method_version": "2.0.0"})


def directory(root: Path, project: str) -> Path:
    path = config.state_root(root) / "build-plans" / config.validate_project_id(project)
    if path.resolve() != path:
        raise ValueError("Build plan State must not traverse symlinks")
    return path


def plan_path(root: Path, project: str, digest: str, *, detail: bool = False) -> Path:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected a build plan digest (sha256:<64 hex>)")
    return directory(root, project) / (digest[7:] + (".detail.json" if detail else ".json"))


def draft(plan: dict, state: dict) -> dict:
    n, row = state["result"], state["row"]
    spec = {"kind": "specs", "ref": plan["pin"]}
    target = {"kind": "target", "repo": plan["target"]["repo"], "commit": state["head"]}
    ref = work_records.artifact_reference("build-plan", state["key"], canonical(plan))
    if row is None:
        return request(plan["goal"], spec, target, ref)
    return dict(target_kind="team", target_name="build", objective=row["goal"], constraints='{"change_level":"new"}',
                continuation_policy=CODE_POLICY,
                acceptance_criteria=[{"criterion_id": v["criterion"].lower()} for v in row["verify"]],
                input_references=[spec, target, ref],
                **({"after_work_ids": [state["done"][f"r{n}-{k}"] for k in row["after"]]} if row["after"] else {}))


def sample_id(project: str, n: int) -> str:
    """The longest Work ID, so that record sizes hold for any allocated number."""
    prefix = f"pf.{project}.b"
    return prefix + str(n).rjust(96 - len(prefix), "9")


def _evaluator(root: Path) -> str:
    reg = admission.registry.load_registry(op_root=root / "Operations/ProductForge")
    return admission.registry.executor_id(reg.executors.roles[reg.teams["build"]["evaluator_role"]].executors[0].ref)


def capacity(root: Path, project: str, spec: dict, criteria: dict) -> int:
    """How many criteria one planned Work can hold, by Admission's own size check."""
    rows = [{"criterion_id": cid.lower()} for cid in sorted(criteria, key=len, reverse=True)]
    return work_records.build_assessment_capacity(work_records.load_core(root), dict(
        spec, continuation_policy=CODE_POLICY, work_id=sample_id(project, 1), acceptance_criteria=rows), _evaluator(root))


def coverage(ids, criteria) -> list[str]:
    seen, errors = set(), []
    for cid in ids:
        if cid in seen or cid not in criteria:
            errors.append(f"중복 또는 알 수 없는 기준: {cid}")
        seen.add(cid)
    if missing := criteria.keys() - seen:
        errors.append("누락 기준: " + ", ".join(sorted(missing)))
    return errors


def outline_errors(outline: dict, criteria: dict) -> list[str]:
    held = outline["held"]
    return [f"{row['criterion']}: 시험 환경에서 확인할 부분이 있으므로 결과에 배정해야 합니다. 실제 환경 부분은 코드가 따로 남깁니다."
            for row in held if criteria.get(row["criterion"], {}).get("live")] + [f"{row['criterion']}: 보류에는 실제 환경 또는 소유자 확인이 필요합니다."
            for row in held if not {"live", "owner"}.intersection(row["kinds"])] + coverage(
        [cid for row in outline["results"] for cid in row["criteria"]] + [row["criterion"] for row in held], criteria)


def detail_errors(outline: dict, details: dict, criteria: dict, root: Path) -> list[str]:
    """Return all defects using the current pin, allocation and actual BUILD record limits."""
    target, project, base, n = outline["target"], outline["project"], details["base"], details["result"]
    repo, checkout = Path(target["repo"]), Path(target["integration_worktree"])
    roots = (target["integration_branch"], *admission._page_roots(target, base)) if target["kind"] == "agentfabric" else ()
    groups, moves = details["works"], details["moves"]
    errors = coverage([v["criterion"] for group in groups for v in group["verify"]] +
                      [move["criterion"] for move in moves], criteria)
    errors += [f"{m['criterion']}: 기준은 뒤에 있는 결과로만 옮길 수 있습니다."
               for m in moves if not n < m["to"] <= len(outline["results"])]
    ancestors, ids = {}, {}

    def path(key: str, raw: str, *, existing: bool = False) -> None:
        p = PurePosixPath(raw)
        if (raw != p.as_posix() or raw == "." or raw.startswith(":") or p.is_absolute()
                or any(part in {"..", ".git"} for part in p.parts) or any(ord(ch) < 32 or ch == "\\" for ch in raw) or (checkout / raw).resolve() != checkout / raw
                or (roots and not any(raw.startswith(prefix + "/") for prefix in roots))):
            errors.append(f"{key}: 대상의 일반 파일 범위 밖 경로: {raw!r}")
            return
        entries = admission._tree_entries(repo, base, raw, *(str(p) for p in p.parents if p != PurePosixPath(".")))
        if (any(mode not in {"040000", "100644", "100755"} for mode, _ in entries.values()) or
                entries.get(raw, (None,))[0] == "040000" or (existing and raw not in entries)):
            errors.append(f"{key}: 기준점에 있는 일반 파일이 아닙니다: {raw}")

    contract, evaluator = work_records.load_core(root), _evaluator(root)
    for group in groups:
        key, parents = group["id"], set(group["after"])
        if duplicate := key in ids:
            errors.append(f"{key}: 중복 Work")
        if later := parents - ids.keys():
            errors.append(f"{key}: 앞에 없는 선행 Work: " + ", ".join(sorted(later)))
        earlier = parents & ids.keys()
        ancestors[key] = earlier.union(*(ancestors[parent] for parent in earlier))
        for file in group["paths"]:
            path(key, file)
        for row in group["verify"]:
            provider = row["provider"]
            if "file" in provider:
                path(key, provider["file"], existing=True)
            elif provider["work"] != key and provider["work"] not in ancestors[key]:
                errors.append(f"{key}: {row['criterion']} 공급자는 이 Work 또는 선행 의존 Work여야 합니다.")
        sample = sample_id(project, len(ids) + 1)
        if not duplicate and not later and all(v["criterion"] in criteria for v in group["verify"]):
            content = draft(outline, dict(row=group, result=n, head=base, key=f"r{n}-{key}", done={
                f"r{n}-{k}": value for k, value in ids.items()}))
            for row in content["acceptance_criteria"]:
                row["description"] = acceptance.description(criteria[row["criterion_id"].upper()])
            content["input_references"][:2] = [admission._artifact_reference(ref, project, rev) for ref, rev in
                                               zip(content["input_references"], [outline["pin"][6:], base])]
            try:
                if invalid := work.validate_draft(content, work_id=sample):
                    raise ValueError("; ".join(invalid))
                admission._make_workspec(content, sample, contract, evaluator=evaluator)
            except ValueError as error:
                errors.append(f"{key}: Work 접수 한도 또는 형식 오류: {error}")
        ids[key] = sample
    return errors


def github_repo(target: dict) -> str:
    origin = admission._git_text(Path(target["repo"]), "config", "--local", "--get", "remote.origin.url")
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+)", origin)
    if not match:
        raise ValueError("대상 origin이 확인할 수 있는 GitHub 저장소가 아닙니다.")
    slug = match[1].removesuffix(".git").casefold()
    if target["kind"] == "agentfabric" and slug != admission._TARGET_REMOTE.casefold():
        raise ValueError("AgentFabric origin이 지정 저장소와 다릅니다.")
    return slug


def exact_head(target: dict, expected: str | None = None) -> str:
    if target.get("plan_remote") and github_repo(target) != target["plan_remote"]:
        raise ValueError("발주한 GitHub 대상 저장소가 바뀌었습니다.")
    checkout = Path(target["integration_worktree"])
    head = admission._git_text(checkout, "rev-parse", "HEAD")
    if (admission._git_root(checkout) != admission._git_root(Path(target["repo"]))
            or admission._git_text(checkout, "symbolic-ref", "--short", "HEAD") != target["integration_branch"]
            or admission._git_text(checkout, "for-each-ref", "refs/replace")
            or admission._git_text(checkout, "status", "--porcelain", "--untracked-files=all")
            or (expected is not None and head != expected)):
        raise ValueError(f"깨끗한 지정 브랜치와 정확한 HEAD가 필요합니다 (기록 {expected}, 현재 {head}).")
    return head


def collected(root: Path, work_id: str) -> dict | None:
    from productforge.work import _Work, _object

    work_run = _Work(work_id, 1, root=root)
    if not work_run.result_file.exists() and not work_run.result_file.is_symlink():
        return None
    result = _object(work_run.result_file)
    identity = work_run.retained_run_id()
    if not identity:
        raise ValueError(f"{work_id}: missing retained execution identity")
    work_run.verify_result(result, identity)
    return result


def stop_report(root: Path, work_id: str) -> dict:
    """Why a Work stopped, for the one who plans or composes its replacement: what it left open and what its last failed reviews found.

    It only informs, so a record that cannot be read is named and never blocks an allowed replacement.
    """
    from productforge.work_activities import latest_run_row

    report = dict(work=work_id, summary=None, gaps=[], findings=[], unreadable=[])
    folder = config.work_dir(work_id, root)

    def read(name, load, default):
        try:
            return load()
        except (OSError, ValueError, KeyError, TypeError):
            report["unreadable"].append(name)
            return default

    report["summary"] = read("result", lambda: (collected(root, work_id) or {}).get("summary"), None)
    run = read("run", lambda: latest_run_row(work_id, root, revision=1), None) or {}
    report["gaps"] = read("gaps", lambda: [
        gap for path in sorted((folder / "records/RemainingWork").glob("*.json"))
        if (row := admission._read(path))["assessment_id"] == run.get("latest_assessment_id") for gap in row["gaps"]], [])

    def reviews(graph):
        path = folder / "artifacts" / f"{core.core_id(graph + '.progress', 'pf-artifact')}.r1.json"
        rows = admission._read(path)["effects"] if path.is_file() else []
        return {row["node_id"]: row for row in rows if row.get("handler") == "review"}

    # The newest segment that reviewed anything.
    graphs = reversed(run.get("graph_run_ids", []))
    last = next(filter(None, (read(f"reviews of {graph}", lambda: reviews(graph), {}) for graph in graphs)), {})
    for node, row in last.items():
        report["findings"] += read(f"review {node}", lambda: admission._read(
            work_records.artifact_path(work_id, row["result_reference"], root))["findings"]
            if row["receipt"]["outcome"] == "failed" else [], [])
    return report


def latest(root: Path, project: str) -> str | None:
    """The newest plan whose independent evaluation was collected as complete."""
    found = [(admission._read(path), f"sha256:{path.stem}") for path in directory(root, project).glob("*.json")
             if re.fullmatch(r"[a-f0-9]{64}\.json", path.name)]
    for plan, digest in sorted(found, key=lambda row: int(row[0]["plan_work"].split(".b")[-1]), reverse=True):
        if (proof := collected(root, plan["plan_work"])) and proof["outcome"] == "complete":
            return digest
    return None


def load(root: Path, project: str, digest: str | None = None) -> tuple[str, dict]:
    digest = digest or latest(root, project)
    if digest is None:
        raise ValueError("아직 수집한 BUILD 계획이 없습니다.")
    plan = admission._read(plan_path(root, project, digest))
    proof = collected(root, plan["plan_work"])
    if (core.core_digest(plan) != digest or plan["project"] != project or not proof or proof["outcome"] != "complete"
            or proof.get("build_plan_digest") != digest or proof["integration_head"] != plan["base"]):
        raise ValueError("계획 파일과 수집한 독립 평가가 일치하지 않습니다.")
    return digest, plan


def authorization(root: Path, digest: str, plan: dict) -> dict | None:
    path = plan_path(root, plan["project"], digest).with_suffix(".authorization.json")
    if not path.exists() and not path.is_symlink():
        return None
    record = admission._read(path)
    target = plan["target"]
    fields = dict(plan_digest=digest, pin=plan["pin"], repo=target["repo"], github_repo=plan["github_repo"],
                  branch=target["integration_branch"], base=plan["base"])
    if record != dict(fields, owner_words=record["owner_words"], authorized_at=record["authorized_at"]) or not record["owner_words"].strip():
        raise ValueError("계획과 발주 기록이 일치하지 않습니다.")
    datetime.fromisoformat(record["authorized_at"])
    return record


@contextmanager
def project_lock(root: Path, project: str):
    path = directory(root, project)
    path.mkdir(parents=True, exist_ok=True)
    fd = os.open(path / ".lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("이 프로젝트의 다른 계획 명령이 실행 중입니다. 끝난 뒤 다시 실행해 주세요.") from None
        yield
    finally:
        os.close(fd)


def current_pin(specs: Path, project: str, gh) -> str:
    api = f"repos/{admission._SPECS_REMOTE}"
    remote = gh(f"{api}/branches/main")
    if remote.get("commit", {}).get("sha") != admission._git_text(specs, "rev-parse", "refs/heads/main"):
        raise admission.Unobserved("확인한 SpecHub main과 로컬 명세가 다릅니다. 먼저 동기화해 주세요.")
    pulls = admission._pages(gh("--paginate", "--slurp", "-X", "GET", f"{api}/pulls", "-f", "state=closed", "-f", "base=main",
                               "-f", f"head={admission._HUMAN_OWNER}:{project}", "-F", "per_page=100"))
    # The listed merge dates select the most recent merge, but never grant approval.
    merged = [item for item in pulls if item.get("merged_at")]
    if not merged:
        raise ValueError("승인한 최신 명세 PR을 확인하지 못했습니다.")
    row = max(merged, key=lambda entry: (datetime.fromisoformat(entry["merged_at"]), entry["number"]))
    pin = row["head"]["sha"]
    if not admission._SHA.fullmatch(pin):
        raise ValueError("Invalid GitHub Specs head")
    admission.merged_approval(specs, project, pin, gh)
    return f"Specs@{pin}"


STALE = "새 명세가 승인되었습니다. 이 계획을 멈추고 새 계획을 만들어 주세요."


def require_pin(root: Path, plan: dict, gh) -> None:
    if current_pin(root / "Vaults/Specs", plan["project"], gh) != plan["pin"]:
        raise ValueError(STALE)


def authorize(root: Path, project: str, digest: str, words: str, *, gh=None) -> dict:
    gh = admission._gh if gh is None else gh
    with project_lock(root, project):
        latest, plan = load(root, project)
        if latest != digest:
            raise ValueError("가장 최근 수집한 계획만 발주할 수 있습니다.")
        if not words.strip():
            raise ValueError("소유자의 발주 원문이 필요합니다.")
        require_pin(root, plan, gh)
        target = plan["target"]
        exact_head(dict(target, plan_remote=plan["github_repo"]), plan["base"])
        record = dict(plan_digest=digest, pin=plan["pin"], repo=target["repo"], github_repo=plan["github_repo"],
                      branch=target["integration_branch"], base=plan["base"],
                      owner_words=words, authorized_at=datetime.now(UTC).isoformat())
        work_records.publish_json(plan_path(root, project, digest).with_suffix(".authorization.json"), canonical(record))
        return record


def attempts(root: Path, project: str, digest: str) -> dict[tuple[str, str | None], list[str]]:
    found: dict[tuple[str, str | None], list[str]] = {}
    paths = config.work_root(root).glob(f"pf.{project}.b*/r1/receipt.json")
    for path in sorted(paths, key=lambda p: int(p.parents[1].name.split(".b")[-1])):
        marker = admission._read(path)["resolution"].get("planned", {})
        if marker.get("digest") == digest:
            work_id = path.parents[1].name
            if admission.show(work_id, root=root)["verification_errors"]:
                raise ValueError(f"{work_id}: invalid planned Work admission")
            found.setdefault((marker["id"], marker.get("detail")), []).append(work_id)
    return found


def merge_path(root: Path, project: str, digest: str, result: int) -> Path:
    return plan_path(root, project, digest).with_suffix(f".result-{result}.json")


def detail_record(root: Path, plan: dict, digest: str, n: int, work_id: str, proof: dict | None) -> dict | None:
    if not proof or not (ident := proof.get("build_plan_digest")):
        return None
    detail = admission._read(plan_path(root, plan["project"], ident, detail=True))
    if (core.core_digest(detail) != ident or (detail["outline"], detail["result"], detail["base"], detail["plan_work"])
            != (digest, n, proof["integration_head"], work_id)):
        raise ValueError("결과 상세 계획과 수집한 평가가 일치하지 않습니다.")
    return detail


def position(root: Path, digest: str, plan: dict) -> dict:
    """Walk verified details, code Works and merges, stopping at the first unmet boundary."""
    project = plan["project"]
    current = dict(head=plan["base"], done={}, merged=0, met=[], merged_criteria=[],
                   allocation=[list(row["criteria"]) for row in plan["results"]],
                   moves=[], works=[], works_total=0, criterion_notes=[], merge=None)
    saved = attempts(root, project, digest)

    def step(key, row=None, detail=None, *, new_base=False):
        ids = saved.get((key, detail), [])
        head = current["head"]
        if ids and new_base:
            receipt = admission.show(ids[-1], root=root)["receipt"]
            head = receipt["resolution"]["input_pins"]["target"]["commit"]
        return dict(current, result=n, key=key, row=row, attempts=ids, action="work", head=head,
                    proof=collected(root, ids[-1]) if ids else None)

    for n in range(1, len(plan["results"]) + 1):
        current.update(works=[], notes=[])
        planning = step(f"detail-{n}", new_base=True)
        proof = planning["proof"]
        if not proof or proof["outcome"] != "complete":
            return planning
        ident = proof["build_plan_digest"]
        detail = detail_record(root, plan, digest, n, planning["attempts"][-1], proof)
        allocation = [list(ids) for ids in current["allocation"]]
        for move in detail["moves"]:
            allocation[n - 1].remove(move["criterion"])
            allocation[move["to"] - 1].append(move["criterion"])
        current.update(head=planning["head"], allocation=allocation,
                       moves=current["moves"] + [dict(m, source=n) for m in detail["moves"]],
                       works=detail["works"], notes=detail["notes"], works_total=current["works_total"] + len(detail["works"]))
        for i, row in enumerate(detail["works"]):
            key = f"r{n}-{row['id']}"
            planned = step(key, row, ident, new_base=i == 0)
            proof = planned["proof"]
            if not proof or proof["outcome"] != "complete":
                return dict(planned, detail=ident, detail_moves=detail["moves"], first=i == 0,
                            replan=planning if i == 0 else None)
            current["done"][key] = planned["attempts"][-1]
            current["met"].extend(v["criterion"] for v in row["verify"])
            current["head"] = proof["integration_head"]
        path = merge_path(root, project, digest, n)
        if not path.exists() and not path.is_symlink():
            return dict(current, result=n, action="pr")
        observed = admission._read(path)
        repo = Path(plan["target"]["repo"])
        if (observed["result_head"] != current["head"] or not admission._SHA.fullmatch(observed["synchronized_head"])
                or not admission._ancestor(repo, current["head"], observed["synchronized_head"])):
            raise ValueError("결과와 병합 관측 기록이 일치하지 않습니다.")
        moved = {m["criterion"] for m in detail["moves"]}
        current["criterion_notes"].extend(note for note in detail["notes"] if note["subject"] in moved)
        current.update(head=observed["synchronized_head"], merged=n, merged_criteria=list(current["met"]),
                       merge=dict(result=n, head=observed["result_head"]), notes=[])
    return dict(current, action="done")


def later_work(root: Path, project: str, planned: dict) -> str:
    """What the plan gives to later Works, for those who build and review this one; empty for the last Work."""
    if "detail" not in planned:
        return ""
    digest, outline = load(root, project, planned["digest"])
    now = position(root, digest, outline)  # verifies the details and applies every accepted move
    n, works = now["result"], now["works"]
    here = next((i for i, row in enumerate(works) if f"r{n}-{row['id']}" == planned["id"]), None)
    if now.get("detail") != planned["detail"] or here is None:
        raise ValueError("실행 중인 Work가 계획의 현재 위치와 다릅니다.")
    rows = [dict(work=row["id"], goal=row["goal"], criteria=[v["criterion"] for v in row["verify"]],
                 needs_from_this_work=[dict(criterion=v["criterion"], observes=v["observes"]) for v in row["verify"]
                                       if v["provider"].get("work") == works[here]["id"]]) for row in works[here + 1:]]
    rows += [dict(result=k, title=row["title"], criteria=now["allocation"][k - 1])
             for k, row in enumerate(outline["results"][n:], n + 1)]
    if not rows:
        return ""
    return f"""

## Owned by later Works
{json.dumps(rows, ensure_ascii=False, indent=1)}
This Work proves its own cited criteria and provides what `needs_from_this_work` names. Do not build the rest of these rows, even where
a shared requirement text describes it: what is missing or coarse there is a `low` finding that names the later row, never a reason to fail.
An own criterion is never deferred. In what this Work itself does, a wrong acceptance, a blocked or lost valid input, a wrong write,
a false record or a regression still fails."""


def move_notice(root: Path, plan: dict, state: dict) -> Path:
    return plan_path(root, plan["project"], state["detail"], detail=True).with_suffix(".announced.json")


def move_text(move: dict, source: int) -> str:
    return f"이동 {move['criterion']}: 결과 {source} → {move['to']} — {move['reason']}"


def note_text(note: dict) -> str:
    return f"{note['subject'] or '전체'}: {note['problem']}"


def detail_notes(plan: dict, planning: dict) -> list[dict]:
    ids = planning["allocation"][planning["result"] - 1]
    return [note for note in plan["notes"] if note["subject"] is None or note["subject"] in ids] + [
        note for note in planning["criterion_notes"] if note["subject"] in ids]


def check_draft(root: Path, project: str, submitted: dict, target: dict, ref: dict, gh, replacement=None) -> dict:
    digest, plan = load(root, project)
    if ref.get("content_digest") != digest:
        raise ValueError("Work 초안이 현재 계획을 가리키지 않습니다.")
    if not authorization(root, digest, plan):
        raise ValueError("계획 발주 전에는 Work를 접수할 수 없습니다.")
    key = ref["source_revision"]
    stopped = current = position(root, digest, plan)
    replan = current.get("replan")
    if replacement and replan and replan["key"] == key:
        current = replan
    if current.get("key") != key:
        if not replacement and any(k == key for k, _ in attempts(root, project, digest)):
            raise ValueError(f"계획 Work {key}는 이미 접수했습니다.")
        raise ValueError("선행 계획 Work와 결과 PR의 병합을 먼저 확인해야 합니다.")
    if current["attempts"] and not replacement:
        raise ValueError(f"계획 Work {key}는 이미 접수했습니다.")
    if replacement:
        previous, words = replacement
        if not stopped["attempts"] or previous != stopped["attempts"][-1] or not words.strip():
            raise ValueError("교체하려면 종료한 Work 및 소유자의 말이 필요합니다.")
        require_replaceable(root, stopped)
        for work_id in set(stopped["attempts"] + current["attempts"]):
            marker = admission.show(work_id, root=root)["receipt"]["resolution"]["planned"]
            if marker.get("replacement", {}).get("owner_words") == words:
                raise ValueError("이 교체 지시는 이미 사용했습니다.")
    if target != plan["target"]:
        raise ValueError("제출한 Work 대상이 발주한 계획과 다릅니다.")
    require_pin(root, plan, gh)
    current = at_boundary(plan, digest, current, gh)
    row, head = current["row"], current["head"]
    if replacement and row is None and stopped["row"] is not None:
        # An owner-approved sync may follow putting the stopped commits aside. Never plan on them.
        abandoned = (stopped["proof"] or {}).get("integration_head")
        if carries(Path(target["repo"]), stopped["head"], abandoned, head) if abandoned else head != stopped["head"]:
            raise ValueError("중단한 구현 Work의 커밋을 따로 보관하고 기록 HEAD로 돌아가 주세요.")
    if canonical(submitted) != canonical(draft(plan, current)):
        raise ValueError("제출한 Work 초안이 발주한 계획에서 다시 만든 초안과 다릅니다.")
    exact_head(dict(target, plan_remote=plan["github_repo"]), head)
    marker = {"digest": digest, "id": key, "github_repo": plan["github_repo"]}
    if row is None:
        marker["planning"] = {key: current[key] for key in ("result", "allocation", "moves")}
        marker["planning"]["notes"] = detail_notes(plan, current)
    else:
        if current["detail_moves"] and not move_notice(root, plan, current).is_file():
            raise ValueError("구현 전에 advance로 기준 이동을 알려 주세요.")
        criteria = {v["criterion"] for v in row["verify"]}
        subjects = {w["id"] for w in current["works"]} | {v["criterion"] for w in current["works"] for v in w["verify"]}
        marker.update(detail=current["detail"], paths=row["paths"], notes=[
            note for note in current["notes"] if note["subject"] in criteria | {row["id"]} or note["subject"] not in subjects
        ] + [note for note in plan["notes"] if note["subject"] is None or note["subject"] in criteria]
          + [note for note in current["criterion_notes"] if note["subject"] in criteria])
    if replacement:
        marker["replacement"] = dict(prior_work=previous, owner_words=words, authorized_at=datetime.now(UTC).isoformat())
        if row is None:
            marker["replacement"]["prior_plan"] = current["attempts"][-1]
    return marker


def carries(repo: Path, start: str, abandoned: str, head: str) -> bool:
    """Whether head holds any commit the stopped Work brought in between start and abandoned, not only its last merge."""
    made = admission._git_text(repo, "rev-list", f"{start}..{abandoned}").split()
    return any(admission._ancestor(repo, commit, head) for commit in made)


def require_replaceable(root: Path, stopped: dict) -> None:
    from productforge.work_activities import _latest_run

    run = _latest_run(stopped["attempts"][-1], root, revision=1)
    if run and stopped["row"] is not None and run["unresolved_effect_ids"]:
        raise ValueError("확인되지 않은 효과가 기록된 구현 Work는 교체할 수 없으므로 새 계획이 필요합니다.")
    proof = stopped["proof"]
    if not run or not (run["state"] == "cancelled" or (
            proof and proof["outcome"] in {"failed", "return_to_director"} and run["state"] in {"failed", "blocked"})):
        raise ValueError("교체하려면 종료와 효과를 확인한 Work가 필요합니다.")


def pr_marker(digest: str, n: int) -> str:
    return f"ProductForge-Build: {digest}/{n}"


def observe_pr(plan: dict, digest: str, current: dict, gh) -> tuple[str, dict | None]:
    target, head, n = plan["target"], current["head"], current["result"]
    repo = Path(target["repo"])
    slug = plan["github_repo"]
    if github_repo(target) != slug:
        raise ValueError("발주한 GitHub 대상 저장소가 바뀌었습니다.")
    api = f"repos/{slug}"
    info = gh(api)
    if info["full_name"].casefold() != slug.casefold():
        raise ValueError("대상 GitHub 저장소가 바뀌었습니다.")
    default = info["default_branch"]
    if (not default or (target["kind"] == "agentfabric" and default != "main")):
        raise ValueError("대상 기본 브랜치를 확인하지 못했습니다.")
    marker = pr_marker(digest, n)
    pulls = admission._pages(gh("--paginate", "--slurp", "-X", "GET", f"{api}/pulls", "-f", "state=all",
                               "-f", f"base={default}", "-F", "per_page=100"))
    matches = [row["number"] for row in pulls if marker in (row.get("body") or "").splitlines()]
    if not matches:
        return f"결과 {n} 완료. 지금 PR 하나를 공개해 주세요. 본문: {marker}", None
    if len(matches) != 1 or type(matches[0]) is not int or matches[0] < 1:
        raise ValueError("같은 결과의 PR을 하나로 확인할 수 없습니다.")
    number = matches[0]
    pr = gh(f"{api}/pulls/{number}")
    candidate, base, state = pr["head"]["sha"], pr["base"], pr["state"]
    markers = [line for line in (pr.get("body") or "").splitlines() if line.startswith("ProductForge-Build:")]
    if (pr["number"] != number or markers != [marker] or base["ref"] != default
            or base["repo"]["full_name"].casefold() != slug.casefold() or not admission._SHA.fullmatch(candidate)
            or not admission._ancestor(repo, head, candidate)):
        raise ValueError("PR의 저장소, 본문 또는 head가 완료한 결과와 일치하지 않습니다.")
    if state == "open" and pr.get("merged") is False:
        return f"PR #{number}의 소유자 병합을 기다립니다.", None
    merger, merge = pr.get("merged_by") or {}, pr.get("merge_commit_sha")
    if (state != "closed" or pr.get("draft") is not False or pr.get("merged") is not True
            or merger.get("type") != "User" or merger.get("login", "").casefold() != admission._HUMAN_OWNER.casefold()
            or not isinstance(merge, str) or not admission._SHA.fullmatch(merge)):
        raise ValueError(f"PR #{number}이 소유자의 확인 가능한 병합으로 끝나지 않았습니다.")
    branch = gh(f"{api}/branches/{default}")
    synchronized = branch["commit"]["sha"]
    if not admission._SHA.fullmatch(synchronized) or branch["name"] != default:
        raise ValueError("GitHub 기본 브랜치의 정확한 SHA를 확인하지 못했습니다.")
    checked = exact_head(target)
    if checked != synchronized:
        return f"PR #{number} 병합 확인. 준비한 체크아웃을 기본 브랜치와 동기화해 주세요.", None
    if (not admission._ancestor(repo, candidate, merge)
            or not admission._ancestor(repo, merge, checked)):
        raise ValueError(f"PR #{number} 병합과 준비한 체크아웃이 일치하지 않습니다.")
    return "", dict(number=number, repository=slug, branch=default, pr_head=candidate, result_head=head,
                    merge_commit=merge, merged_by=merger["login"], synchronized_head=checked)


def at_boundary(plan: dict, digest: str, current: dict, gh) -> dict:
    if current["merge"] and (current["row"] is None or (current["first"] and not current["attempts"])):
        message, observed = observe_pr(plan, digest, current["merge"], gh)
        if observed is None:
            raise admission.Unobserved(message)
        return dict(current, head=observed["synchronized_head"])
    return current


async def advance(root: Path, project: str, *, gh=None, client=None, binding=None, temporal=None, words=None,
                  replan: bool = False) -> str:
    from temporalio.client import Client
    from productforge.work import _Work, _experience_trigger
    from productforge.pane_names import wait_pane_name

    async def connect():
        resolved = binding or config.load_runtime_binding()
        return client or await Client.connect(resolved.address, namespace=resolved.namespace), resolved

    gh = admission._gh if gh is None else gh
    with project_lock(root, project):
        digest, plan = load(root, project)
        if not authorization(root, digest, plan):
            return "소유자 발주를 기다립니다."
        require_pin(root, plan, gh)
        current = position(root, digest, plan)
        if replan and (not words or not current.get("replan")):
            raise ValueError("결과의 구현 Work가 하나도 완료되지 않은 중단 지점에서 소유자의 말로만 다시 계획할 수 있습니다.")
        if words is not None and (current["action"] != "work" or not current["attempts"]):
            raise ValueError("교체할 중단 Work가 없습니다.")
        if current["action"] == "pr":
            message, observed = observe_pr(plan, digest, current, gh)
            if observed is None:
                return message
            path = merge_path(root, project, digest, current["result"])
            work_records.publish_json(path, canonical(observed))
            current = position(root, digest, plan)
        if current["action"] == "done":
            return "계획한 결과 PR이 모두 병합되었습니다. 보류 기준과 실제 확인은 그대로 남습니다."
        previous = current["attempts"][-1] if current["attempts"] else None
        session, resolved = None, None
        if previous:
            proof = current["proof"]
            if words is None and proof:
                return f"{previous} 중단 ({proof['outcome']}): {proof['summary']} (기록 HEAD {current['head']})"
            session, resolved = await connect()
            run = _Work(previous, 1, root=root)
            observed, _ = await run.describe(session)
            state = observed["status"]
            if words is None:
                if state in {"RUNNING", "COMPLETED"}:
                    return json.dumps(dict(observed, pane=wait_pane_name(run.workflow_id),
                                           message="실행 종료를 기다립니다." if state == "RUNNING" else "검증된 work collect를 기다립니다."), ensure_ascii=False)
                if state == "NOT_FOUND":
                    return f"{previous}는 접수했지만 시작하지 않았습니다. productforge.work start {previous}로 시작해 주세요."
                return f"{previous} 중단: 실행 상태 {state}. 기존 기록을 확인해 주세요."
            if state not in {"COMPLETED", "CANCELED", "FAILED"}:
                raise ValueError("종료나 효과가 불확실한 Work는 교체할 수 없습니다.")
            require_replaceable(root, current)
        if replan:
            current = current["replan"]
        try:
            current = at_boundary(plan, digest, current, gh)
        except admission.Unobserved as error:
            return str(error)
        if current["row"] is not None and current["detail_moves"]:
            path = move_notice(root, plan, current)
            if not path.is_file():
                work_records.publish_json(path, canonical({"detail": current["detail"]}))
                moves = "\n".join(move_text(m, current["result"]) for m in current["detail_moves"])
                return f"소유자에게 기준 이동과 달라진 결과 범위를 알려 주세요. 새 발주는 필요 없습니다.\n{moves}"
        executable = temporal or shutil.which("temporal")
        if not executable:
            raise ValueError("temporal CLI를 찾지 못했습니다.")
        if session is None:
            session, resolved = await connect()
        result = admission.admit(draft(plan, current), project, root=root, target=plan["target"], gh=gh,
                                 replacement=(previous, words) if words is not None else None)
        run = _Work(result["work_id"], result["revision"], root=root)
        await _experience_trigger(run)
        await run.start(session, resolved, os.path.abspath(executable), project)
        label = current["row"]["id"] if current["row"] else f"결과 {current['result']} 상세 계획"
        return f"{result['work_id']} 시작: {label}"


def impact(root: Path, plan: dict, new_pin: str) -> dict:
    """Compare direct AC/Verify and the rules reachable from each governing REQ."""
    from productforge import spec_admission, spec_graph, spec_graph_inputs, spec_references

    specs, project = root / "Vaults/Specs", plan["project"]
    old, new = (acceptance.load_spec_files(specs, pin[6:], project) for pin in (plan["pin"], new_pin))
    before, after = map(acceptance.parse_acceptance, (old, new))
    shared = before.keys() & after.keys()
    result = dict(added=sorted(after.keys() - before.keys()), removed=sorted(before.keys() - after.keys()),
                  changed=sorted(cid for cid in shared if before[cid] != after[cid]), linked_rules_changed=[])
    def rules(pin, files, rows):
        commit = pin[6:]
        story_files = spec_graph_inputs.committed_stories(specs, project, commit)
        pointers = spec_graph.external_pointers(dict(files))
        excerpts = {}
        if pointers:
            cycle = spec_admission.project_cycles(spec_admission._ProjectTree(specs, project, commit))[-1]
            excerpts = spec_references.cited_excerpts(root, project, cycle["inputs"]["contract_commit"], pointers)
        reqs = {row["req"] for row in rows.values()}
        material = acceptance.requirement_material(files, sorted(reqs), story_files=story_files, contracts=excerpts)
        def basis(req):
            texts = material["texts"]
            statement = "\n".join(line for line in texts[req].splitlines() if not (
                acceptance._AC.fullmatch(line) or acceptance._VERIFY.fullmatch(line)))
            return core.core_digest({req: statement, **{
                key: texts[key] for key in material["links"][req]
            }})
        return {req: basis(req) for req in reqs}
    try:
        earlier, later = rules(plan["pin"], old, before), rules(new_pin, new, after)
        result["linked_rules_changed"] = sorted(cid for cid in shared if earlier[before[cid]["req"]] != later[after[cid]["req"]])
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as error:
        result["rules_unverified"] = str(error)
    return result


def progress(root: Path, digest: str, plan: dict, *, gh=None) -> dict:
    from productforge.work_activities import _latest_run

    state = position(root, digest, plan)
    data = dict(digest=digest, pin=plan["pin"], results_merged=state["merged"], results_total=len(plan["results"]),
                works_done=len(state["done"]), works_total=state["works_total"], allocation=state["allocation"],
                result=state.get("result"), works=state["works"], moves=state["moves"],
                criteria_met=sorted(state["met"]), criteria_merged=sorted(state["merged_criteria"]), held=plan["held"],
                live=plan.get("live", []),
                criteria_total=sum(map(len, state["allocation"])) + len(plan["held"]))
    finished = set(state["met"]) | {key.split("-", 1)[1] for key in state["done"] if key.startswith(f"r{state.get('result')}-")}
    data["notes"] = [note for note in [*plan["notes"], *state.get("criterion_notes", []), *state.get("notes", [])]
                     if note["subject"] not in finished]
    status, message = "await_authorization", "아직 발주하지 않았습니다. 소유자 확인을 기다립니다."
    step = state["action"]
    if authorization(root, digest, plan):
        if step == "done":
            status, message = "done", "계획한 결과 PR이 모두 병합되었습니다."
        elif step == "pr":
            status, message = "result_pr", f"결과 {state['result']}의 PR 공개·소유자 병합·동기화 확인을 기다립니다."
        elif not state["attempts"]:
            row = state["row"]
            status, message = "advance", (f"다음 Work: {row['id']} — {row['goal']}" if row else
                                          f"다음 Work: 결과 {state['result']} 상세 계획")
        else:
            wid = state["attempts"][-1]
            proof = state["proof"]
            run = _latest_run(wid, root, revision=1)
            if proof or (run and run["state"] in {"failed", "blocked", "cancelled"}):
                status, message = "stopped", f"{wid} 중단: {proof['summary'] if proof else run['state']}"
            else:
                status, message = "wait_work", f"{wid} 실행 확인 또는 검증된 수집을 기다립니다."
    if status == "done":
        return dict(data, next_action=status, reason=message)
    try:
        actual = current_pin(root / "Vaults/Specs", plan["project"], admission._gh if gh is None else gh)
        if actual != plan["pin"]:
            status, message = "stale", STALE
            data["new_pin"] = actual
            try:
                data["impact"] = impact(root, plan, actual)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                message += f" 기준 차이를 읽지 못했습니다: {error}"
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        status, message = "stopped", f"진행 확인 중단: {error}"
    return dict(data, next_action=status, reason=message)


def show(root: Path, project: str, digest: str | None = None, *, gh=None) -> str:
    digest, plan = load(root, project, digest)
    data = progress(root, digest, plan, gh=gh)
    target = plan["target"]
    lines = [f"BUILD 계획 {digest}", f"명세 {plan['pin']}",
             f"대상 {plan['github_repo']} · {target['integration_branch']} @ {plan['base']}"]
    for n, (row, criteria) in enumerate(zip(plan["results"], data["allocation"]), 1):
        original = "발주 당시: " if criteria != row["criteria"] else ""
        lines.append(f"{n}. {row['title']} (기준 {len(criteria)}개) — {original}{row['deliverable']}")
    if authorization(root, digest, plan):
        if data["result"] is not None:
            lines.append(f"결과 {data['result']}의 Work:")
            lines.extend(f"- {row['id']}: {row['goal']} (기준 {len(row['verify'])}개)" for row in data["works"])
            if not data["works"]:
                lines.append("- 아직 상세 계획을 확정하지 않았습니다.")
        lines.extend(move_text(m, m["source"]) for m in data["moves"])
        lines.append(f"확정된 구현 Work {data['works_done']}/{data['works_total']} 완료")
    else:
        lines.append("상세 계획과 구현은 아직 시작하지 않았습니다.")
    held, live = plan["held"], data["live"]
    lines.append(f"결과 PR {data['results_merged']}/{data['results_total']} 병합")
    lines.append(f"기준 {len(data['criteria_met'])}/{data['criteria_total']} 시험 환경에서 충족 · {len(data['criteria_merged'])} 병합 · "
                 f"{len(held)} 보류 · {len(live)} 실제 확인 남음")
    lines.extend(f"- 보류 {row['criterion']}: {row['reason']}" for row in held)
    lines.extend(f"- 실제 확인 {row['criterion']}: {re.sub(r'\[([^]]*)\]\([^)]*\)', r'\1', row['check'])}" for row in live)
    lines.extend(f"열린 검토 메모 — {note_text(note)}" for note in data["notes"])
    lines.append("배포하거나 실제 운영 환경을 변경하지 않습니다. 보류 기준과 실제 확인은 이 BUILD에서 확인하지 않습니다.")
    lines.append(data["reason"])
    if changes := data.get("impact"):
        for key, label in (("changed", "기준 문구·Verify 변경"), ("linked_rules_changed", "연결 규칙 변경"),
                           ("added", "추가"), ("removed", "삭제")):
            if changes[key]:
                lines.append(f"{label}: " + ", ".join(changes[key]))
        if "rules_unverified" in changes:
            lines.append("연결 규칙을 모두 비교하지 못했습니다: " + changes["rules_unverified"])
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    summary = commands.add_parser("show")
    approve = commands.add_parser("authorize")
    propose = commands.add_parser("propose")
    step = commands.add_parser("advance")
    for command in (summary, approve, propose, step):
        command.add_argument("project")
    summary.add_argument("--digest")
    approve.add_argument("digest")
    approve.add_argument("--words-file", type=Path, required=True)
    propose.add_argument("--goal", required=True)
    propose.add_argument("--spec-sha", required=True)
    propose.add_argument("--target-file", type=Path, required=True)
    step.add_argument("--replace-with-words-file", type=Path)
    step.add_argument("--replan-result", action="store_true")
    args = parser.parse_args(argv)
    root = config.repo_root()
    try:
        if args.command == "show":
            print(show(root, args.project, args.digest))
        elif args.command == "authorize":
            record = authorize(root, args.project, args.digest, args.words_file.read_bytes().decode("utf-8"))
            print(json.dumps(record, ensure_ascii=False))
        elif args.command == "advance":
            words = args.replace_with_words_file.read_bytes().decode("utf-8") if args.replace_with_words_file else None
            print(asyncio.run(advance(root, args.project, words=words, replan=args.replan_result)))
        else:
            target = admission._read(args.target_file)
            require_pin(root, {"project": config.validate_project_id(args.project), "pin": f"Specs@{args.spec_sha}"}, admission._gh)
            content = request(args.goal, {"kind": "specs", "ref": f"Specs@{args.spec_sha}"},
                              {"kind": "target", "repo": target["repo"], "commit": exact_head(target)})
            print(json.dumps(admission.admit(content, args.project, target=target, root=root, gh=admission._gh)))
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"BUILD 계획 중단: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
