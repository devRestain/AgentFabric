"""Immutable ordinary BUILD plans and their deterministic Work drafts."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

from operationkit import core, work
from operationkit.canonical import canonical
from productforge import acceptance, admission, config, work_records

CRITERION = {"criterion_id": "build-partition", "description": "All approved criteria are assigned to verifiable, ordered results or explicitly held."}
POLICY = {"max_segments": 2, "max_repeated_gap_assessments": 1, "max_profile_invocations": 4}
EVIDENCE = {"repository": "local automated check", "isolated": "isolated browser/container check",
            "review": "independent judgment", "live": "live environment", "owner": "owner-only confirmation"}


def request(goal: str, spec: dict, target: dict) -> dict:
    return dict(target_kind="team", target_name="build_plan", objective=goal, acceptance_criteria=[CRITERION],
                continuation_policy=POLICY, input_references=[spec, target])


def directory(root: Path, project: str) -> Path:
    path = config.state_root(root) / "build-plans" / config.validate_project_id(project)
    if path.resolve() != path:
        raise ValueError("Build plan State must not traverse symlinks")
    return path


def plan_path(root: Path, project: str, digest: str) -> Path:
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError("Expected a build plan digest (sha256:<64 hex>)")
    return directory(root, project) / (digest[7:] + ".json")


def draft(plan: dict, key: str, head: str, predecessors: dict[str, str]) -> dict:
    group, = (row for result in plan["results"] for row in result["works"] if row["id"] == key)
    return dict(target_kind="team", target_name="build", objective=group["goal"], constraints='{"change_level":"new"}',
                acceptance_criteria=[{"criterion_id": row["criterion"].lower()} for row in group["verify"]],
                input_references=[{"kind": "specs", "ref": plan["pin"]},
                                  {"kind": "target", "repo": plan["target"]["repo"], "commit": head},
                                  work_records.artifact_reference("build-plan", key, canonical(plan))],
                **({"after_work_ids": [predecessors[k] for k in group["after"]]} if group["after"] else {}))


def partition(plan: dict, criteria: dict, root: Path) -> None:
    """Use the actual BUILD record limits, including references to earlier Works."""
    target, base, project = plan["target"], plan["base"], plan["project"]
    repo, checkout = Path(target["repo"]), Path(target["integration_worktree"])
    roots = (target["integration_branch"], *admission._page_roots(target, base)) if target["kind"] == "agentfabric" else ()
    def path(raw: str, *, existing: bool = False) -> None:
        p = PurePosixPath(raw)
        if (raw != p.as_posix() or raw == "." or p.is_absolute() or any(part in {"..", ".git"} for part in p.parts)
                or any(ord(ch) < 32 or ch == "\\" for ch in raw) or (checkout / raw).resolve() != checkout / raw
                or (roots and not any(raw.startswith(prefix + "/") for prefix in roots))):
            raise ValueError(f"Path outside ordinary target files: {raw!r}")
        entries = admission._tree_entries(repo, base, raw, *(str(p) for p in p.parents if p != PurePosixPath(".")))
        if (any(mode not in {"040000", "100644", "100755"} for mode, _ in entries.values()) or
                entries.get(raw, (None,))[0] == "040000" or (existing and raw not in entries)):
            raise ValueError(f"Not an ordinary target file at the pin: {raw}")

    seen, ancestors, ids = set(), {}, {}
    def criterion(row: dict) -> dict:
        cid = row["criterion"]
        if cid not in criteria or cid in seen:
            raise ValueError(f"Duplicate or unknown criterion: {cid}")
        seen.add(cid)
        return {"criterion_id": cid.lower(), "description": acceptance.description(criteria[cid])}

    for row in plan["held"]:
        if not {"live", "owner"}.intersection(row["kinds"]):
            raise ValueError("Held criteria must require live or owner evidence")
        criterion(row)
    contract = work_records.load_core(root)
    reg = admission.registry.load_registry(op_root=root / "Operations/ProductForge")
    evaluator = admission.registry.executor_id(reg.executors.roles[reg.teams["build"]["evaluator_role"]].executors[0].ref)
    for result in plan["results"]:
        for group in result["works"]:
            key, parents = group["id"], set(group["after"])
            if key in ids or not parents <= ids.keys():
                raise ValueError(f"{key}: duplicate Work or dependency not earlier")
            ancestors[key] = parents.union(*(ancestors[parent] for parent in parents))
            for file in group["paths"]:
                path(file)
            rows = []
            for row in group["verify"]:
                rows.append(criterion(row))
                provider = row["provider"]
                if "file" in provider:
                    path(provider["file"], existing=True)
                elif provider["work"] != key and provider["work"] not in ancestors[key]:
                    raise ValueError(f"{key}: Verify provider must be this Work or an earlier dependency")
            content = draft(plan, key, base, ids)
            content["acceptance_criteria"] = rows
            content["input_references"][:2] = [admission._artifact_reference(ref, project, rev) for ref, rev in
                                               zip(content["input_references"], [plan["pin"][6:], base])]
            prefix = f"pf.{project}.b"
            sample = prefix + str(len(ids) + 1).rjust(96 - len(prefix), "9")
            if errors := work.validate_draft(content, work_id=sample):
                raise ValueError(f"{key}: " + "; ".join(errors))
            admission._make_workspec(content, sample, contract, evaluator=evaluator)
            ids[key] = sample
    if missing := criteria.keys() - seen:
        raise ValueError("Missing criteria: " + ", ".join(sorted(missing)))


def exact_head(target: dict, expected: str | None = None) -> str:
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


def load(root: Path, project: str, digest: str | None = None) -> tuple[str, dict]:
    if digest is None:
        candidates = [admission._read(p) for p in directory(root, project).glob("*.json")
                      if re.fullmatch(r"[a-f0-9]{64}\.json", p.name)]
        if not candidates:
            raise ValueError("아직 수집한 BUILD 계획이 없습니다.")
        digest = core.core_digest(max(candidates, key=lambda plan: int(plan["plan_work"].split(".b")[-1])))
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
    fields = dict(plan_digest=digest, pin=plan["pin"], repo=target["repo"], branch=target["integration_branch"], base=plan["base"])
    if record != dict(fields, owner_words=record["owner_words"], authorized_at=record["authorized_at"]) or not record["owner_words"].strip():
        raise ValueError("계획과 발주 기록이 일치하지 않습니다.")
    datetime.fromisoformat(record["authorized_at"])
    return record


def authorize(root: Path, project: str, digest: str, words: str) -> dict:
    digest, plan = load(root, project, digest)
    if not words.strip():
        raise ValueError("소유자의 발주 원문이 필요합니다.")
    exact_head(plan["target"], plan["base"])
    target = plan["target"]
    record = dict(plan_digest=digest, pin=plan["pin"], repo=target["repo"], branch=target["integration_branch"], base=plan["base"],
                  owner_words=words, authorized_at=datetime.now(UTC).isoformat())
    work_records.publish_json(plan_path(root, project, digest).with_suffix(".authorization.json"), canonical(record))
    return record


def attempts(root: Path, project: str, digest: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    paths = config.work_root(root).glob(f"pf.{project}.b*/r1/receipt.json")
    for path in sorted(paths, key=lambda p: int(p.parents[1].name.split(".b")[-1])):
        marker = admission._read(path)["resolution"].get("planned", {})
        if marker.get("digest") == digest:
            work_id = path.parents[1].name
            if admission.show(work_id, root=root)["verification_errors"]:
                raise ValueError(f"{work_id}: invalid planned Work admission")
            found.setdefault(marker["id"], []).append(work_id)
    return found


def next_work(root: Path, digest: str, plan: dict) -> tuple[dict | None, str, dict]:
    """Read verified predecessors in order; callers separately confirm publication boundaries."""
    prior, head = {}, plan["base"]
    saved = attempts(root, plan["project"], digest)
    for result in plan["results"]:
        for row in result["works"]:
            ids = saved.get(row["id"], [])
            if not ids:
                return row, head, prior
            proof = collected(root, ids[-1])
            if not proof or proof["outcome"] != "complete":
                raise ValueError(f"{ids[-1]} 선행 Work가 검증된 완료 상태가 아닙니다.")
            prior[row["id"]], head = ids[-1], proof["integration_head"]
    return None, head, prior


def check_draft(root: Path, project: str, submitted: dict, target: dict, ref: dict) -> dict:
    digest, plan = load(root, project, ref["content_digest"])
    if not authorization(root, digest, plan):
        raise ValueError("계획 발주 전에는 Work를 접수할 수 없습니다.")
    key = ref["source_revision"]
    if key in attempts(root, project, digest):
        raise ValueError(f"계획 Work {key}는 이미 접수했습니다.")
    next_row, head, prior = next_work(root, digest, plan)
    if not next_row or next_row["id"] != key:
        raise ValueError("선행 계획 Work가 완료되어야 합니다.")
    if target != plan["target"] or canonical(submitted) != canonical(draft(plan, key, head, prior)):
        raise ValueError("제출한 Work 초안이 발주한 계획에서 다시 만든 초안과 다릅니다.")
    exact_head(target, head)
    return {"digest": digest, "id": key, "paths": next_row["paths"]}


def show(root: Path, project: str, digest: str | None = None) -> str:
    digest, plan = load(root, project, digest)
    lines = [f"BUILD 계획 {digest}"]
    lines.extend(f"{n}. {row['title']} — Work {len(row['works'])}건" for n, row in enumerate(plan["results"], 1))
    held = plan["held"]
    lines.append(f"전체 Work {sum(len(row['works']) for row in plan['results'])}건 · 보류 기준 {len(held)}건")
    lines.extend(f"- {row['criterion']}: {row['reason']}" for row in held)
    lines.append("배포하거나 실제 운영 환경을 변경하지 않습니다. 보류 기준은 확인하지 않습니다.")
    lines.append("발주 확인됨." if authorization(root, digest, plan) else "아직 제품을 만들지 않았습니다. 발주를 기다립니다.")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    summary = commands.add_parser("show")
    summary.add_argument("--digest")
    approve = commands.add_parser("authorize")
    approve.add_argument("digest")
    approve.add_argument("--words-file", type=Path, required=True)
    propose = commands.add_parser("propose")
    propose.add_argument("--goal", required=True)
    propose.add_argument("--spec-sha", required=True)
    propose.add_argument("--target-file", type=Path, required=True)
    for command in (summary, approve, propose):
        command.add_argument("project")
    args = parser.parse_args(argv)
    root = config.repo_root()
    try:
        if args.command == "show":
            print(show(root, args.project, args.digest))
        elif args.command == "authorize":
            record = authorize(root, args.project, args.digest, args.words_file.read_bytes().decode("utf-8"))
            print(json.dumps(record, ensure_ascii=False))
        else:
            target = admission._read(args.target_file)
            content = request(args.goal, {"kind": "specs", "ref": f"Specs@{args.spec_sha}"},
                              {"kind": "target", "repo": target["repo"], "commit": exact_head(target)})
            print(json.dumps(admission.admit(content, args.project, target=target, root=root)))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"BUILD 계획 중단: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
