"""Start, inspect and collect an admitted ProductForge Work."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from time import monotonic

from operationkit import core
from operationkit.canonical import canonical
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from productforge import admission, config, records, work_progress, work_records
from productforge.models import OPERATION_ID, WorkRunInput
from productforge.pane_names import order_pane_name, wait_pane_name

_WORKFLOW_TYPE = "WorkRunWorkflow"
_STATES = {"complete": "completed", "return_to_director": "blocked", "failed": "failed"}
_SHA = re.compile(r"[0-9a-f]{40}")
_ORDER_WAIT = 30 * 60  # seconds; a usage limit can hold the Manager longer, and then the owner can ask again


def _object(path: Path) -> dict:
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"missing or unsafe Work file: {path}")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"expected an object in {path}")
    return data


def _git(checkout: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(checkout), *args],
                            input=data, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or f"git {args[0]} refused")
    return result.stdout


def _remove_task(target: dict, integration_head: str, branch: str, task_head: str) -> None:
    """Remove only the recorded checkout and the exact, still-merged task ref."""
    checkout = Path(target["integration_worktree"])
    integration_ref = f"refs/heads/{target['integration_branch']}"
    worktree = Path(target["worktree_root"]) / branch
    ref = f"refs/heads/{branch}"
    if (checkout.resolve() != checkout or worktree.resolve() != worktree
            or os.fsdecode(_git(checkout, "rev-parse", "--show-toplevel").rstrip(b"\n")) != str(checkout)
            or _git(checkout, "symbolic-ref", "HEAD").decode().strip() != integration_ref
            or _git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir")
            != _git(Path(target["repo"]), "rev-parse", "--path-format=absolute", "--git-common-dir")):
        raise ValueError("target or task checkout no longer matches the admission")

    entries = [entry.split("\0") for entry in os.fsdecode(
        _git(checkout, "worktree", "list", "--porcelain", "-z")).split("\0\0") if entry]
    path_line, branch_line = f"worktree {worktree}", f"branch {ref}"
    matching = [entry for entry in entries if path_line in entry or branch_line in entry]
    if (matching and (len(matching) != 1 or path_line not in matching[0] or branch_line not in matching[0])
            or (not matching and os.path.lexists(worktree))):
        raise ValueError("task checkout is no longer at its recorded path and branch")

    observed = _git(checkout, "for-each-ref", "--format=%(refname) %(objectname)", ref).decode().splitlines()
    if not observed and not matching:
        return  # already cleaned
    if observed != [f"{ref} {task_head}"]:
        raise ValueError("task branch no longer points to its recorded head")
    live_head = _git(checkout, "rev-parse", "--verify", integration_ref).decode().strip()
    try:
        _git(checkout, "merge-base", "--is-ancestor", task_head, integration_head)
        _git(checkout, "merge-base", "--is-ancestor", integration_head, live_head)
    except ValueError:
        raise ValueError("task head is not proven merged into the current integration branch") from None
    if matching:
        _git(checkout, "worktree", "remove", "--", str(worktree))  # Git refuses dirty or locked worktrees.
    # Guard both tips: never drop commits if either branch moved during cleanup.
    _git(checkout, "update-ref", "--no-deref", "--stdin",
         data=f"verify {integration_ref} {live_head}\ndelete {ref} {task_head}\n".encode())


class _Work:
    def __init__(self, work_id: str, revision: int, *, root: Path | None = None):
        self.root = config.repo_root() if root is None else root
        self.work_id = work_id
        self.revision = revision
        self.directory = config.work_revision_dir(work_id, revision, self.root)
        self.records = self.directory.parent / "records"
        self.started = self.directory / "temporal-start.json"
        self.result_file = self.directory / "results/temporal.json"
        self.workflow_id = f"pf-{work_id}-r{revision}"
        self.input = WorkRunInput(work_id, revision)

    def load_admission(self) -> dict:
        admitted = admission.show(self.work_id, revision=self.revision, root=self.root)
        if admitted["verification_errors"]:
            raise ValueError("invalid WorkSpec admission; inspect with productforge.admission show")
        return admitted

    def first_cycle(self) -> int | None:
        """The Cycle number this Work starts from; only a Spec Cycle has one."""
        receipt = self.load_admission()["receipt"]
        return receipt["resolution"]["method_inputs"].get("cycle")

    def progress(self, *, wait: bool) -> str:
        cycle = self.first_cycle()
        if cycle is None:
            raise ValueError("only a Spec Cycle Work has a feature order")
        args = (f"{self.work_id}.r{self.revision}", self.directory.parent / "artifacts", cycle, self.root)
        text = work_progress.wait(*args, limit=_ORDER_WAIT) if wait else work_progress.render(*args)
        return text or f"C-{cycle}의 작업 순서는 아직 정해지지 않았습니다."

    async def start(self, client: Client, binding: config.RuntimeBinding, temporal: str, project: str) -> None:
        cycle = self.first_cycle()
        try:
            handle = await client.start_workflow(
                _WORKFLOW_TYPE, self.input, id=self.workflow_id, task_queue=config.project_task_queue(binding, project),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
            )
        except WorkflowAlreadyStartedError:
            raise ValueError(f"{self.workflow_id} already started; use status to reconcile") from None
        except RPCError as error:
            raise ValueError(f"start not confirmed ({error.status.name}); use status before retrying") from None
        run_id = handle.result_run_id
        if not run_id:
            raise ValueError("start returned no run ID; use status to reconcile")
        try:
            work_records.publish_json(self.started, canonical({"workflow_id": self.workflow_id, "run_id": run_id}))
        except (OSError, ValueError):
            raise ValueError(f"started {self.workflow_id} run {run_id} but could not retain its identity; use status") from None
        pane = wait_pane_name(self.workflow_id)
        print(json.dumps({"workflow_id": self.workflow_id, "run_id": run_id, "pane": pane}))
        print(shlex.join(["hc", "run", "--bg", "--outlive-parent", "--name", pane, "--cwd", str(self.root), "--",
                          temporal, "workflow", "result", "--address", binding.address, "--namespace", binding.namespace,
                          "--workflow-id", self.workflow_id, "--run-id", run_id, "--output", "json"]))
        if cycle is not None:
            print(shlex.join(["hc", "run", "--bg", "--name", order_pane_name(self.workflow_id), "--cwd", str(self.root), "--",
                              sys.executable, "-m", "productforge.work", "progress", self.work_id,
                              "--revision", str(self.revision), "--wait"]))

    def retained_run_id(self) -> str | None:
        if not os.path.lexists(self.started):
            return None
        identity = _object(self.started)
        if (identity.get("workflow_id") != self.workflow_id or not isinstance(identity.get("run_id"), str)
                or not identity["run_id"]):
            raise ValueError("invalid retained Temporal start identity")
        return identity["run_id"]

    async def describe(self, client: Client) -> tuple[dict, str | None]:
        retained = self.retained_run_id()
        handle = client.get_workflow_handle(self.workflow_id, run_id=retained)
        try:
            observed = await handle.describe()
        except RPCError as error:
            if error.status == RPCStatusCode.NOT_FOUND and retained is None and not os.path.lexists(self.result_file):
                return {"workflow_id": self.workflow_id, "status": "NOT_FOUND"}, None
            raise
        if observed.workflow_type != _WORKFLOW_TYPE or (retained and observed.run_id != retained):
            raise ValueError("observed Temporal execution does not match the WorkRun")
        exact = client.get_workflow_handle(self.workflow_id, run_id=observed.run_id)
        async for event in exact.fetch_history_events(page_size=1):
            if event.HasField("workflow_execution_started_event_attributes"):
                inputs = await client.data_converter.decode(event.workflow_execution_started_event_attributes.input.payloads)
                if (len(inputs) == 1 and isinstance(inputs[0], dict)
                        and type(inputs[0].get("work_spec_revision")) is int and inputs[0] == asdict(self.input)):
                    return {"workflow_id": self.workflow_id, "run_id": observed.run_id,
                            "status": observed.status.name if observed.status else "UNKNOWN"}, observed.run_id
            break
        raise ValueError("Temporal start input does not match the admitted Work revision")

    async def collect(self, client: Client) -> bytes:
        observed, run_id = await self.describe(client)
        if observed["status"] != WorkflowExecutionStatus.COMPLETED.name:
            raise ValueError(f"{self.workflow_id} is {observed['status']}; no result collected")
        result = await client.get_workflow_handle(self.workflow_id, run_id=run_id).result(follow_runs=False)
        return self.retain_result(result, run_id)

    def verify_result(self, result: dict, run_id: str | None) -> tuple:
        """Validate terminal evidence without collecting, cleaning up or printing."""
        if not isinstance(result, dict) or result.get("work_id") != self.work_id:
            raise ValueError("Temporal result does not match the Work ID")
        outcome, segments, head, questions = (result.get(key) for key in ("outcome", "segments", "integration_head", "questions"))
        if (not isinstance(outcome, str) or outcome not in _STATES or type(segments) is not int or segments < 0
                or not isinstance(head, str) or (head and not _SHA.fullmatch(head))
                or not isinstance(result.get("summary"), str) or not isinstance(questions, list)):
            raise ValueError("invalid Temporal Work result")
        for question in questions:
            if (not isinstance(question, dict) or question.keys() != {"requirement", "text", "blocking", "raised_by"}
                    or type(question["blocking"]) is not bool
                    or any(not isinstance(question[key], str) or not question[key].strip()
                           for key in ("requirement", "text", "raised_by"))):
                raise ValueError("invalid returned Work question")

        work_run_id = core.core_id(f"{self.work_id}.r{self.revision}", "pf-run")
        runs = [(path, row) for path in (self.records / "WorkRun").glob("*.json")
                if (row := _object(path)).get("work_run_id") == work_run_id]
        if not runs:
            # A verified Temporal execution can return a failure before it binds a WorkRun.
            if (outcome != "failed" or segments or head or questions or result.get("assessment_ref") is not None
                    or not result["summary"].strip() or run_id is None):
                raise ValueError("no WorkRun record for the admitted revision")
            return run_id, None, None, None

        admitted = self.load_admission()
        contract = work_records.load_core(self.root)
        spec = admitted["workspec"]

        def validate(kind: str, record: dict) -> None:
            try:
                work_records.validate_record(kind, record, contract)
            except ValueError:
                raise ValueError(f"invalid {kind} record") from None
            if (record["work_id"], record["work_run_id"], record["work_spec_revision"], record["work_spec_digest"],
                    record["owner_operation_id"]) != (self.work_id, work_run_id, self.revision, spec["spec_digest"], OPERATION_ID):
                raise ValueError(f"{kind} does not match the admitted WorkRun")

        def artifact(ref: dict) -> dict:
            path = work_records.artifact_path(self.work_id, ref, self.root)
            data = _object(path)
            if work_records.artifact_reference(ref["artifact_id"], ref["source_revision"], canonical(data)) != ref:
                raise ValueError("Work artifact does not match its reference")
            return data

        def record_path(kind: str, ident: str) -> Path:
            return self.records / kind / f"{core.core_id(ident, 'pf-record')}.json"

        for path, row in runs:
            validate("WorkRun", row)
            if path != record_path("WorkRun", f"{work_run_id}.{row['revision']}"):
                raise ValueError("WorkRun revision does not match its filename")
        _, final = max(runs, key=lambda item: item[1]["revision"])
        binding = artifact(final["binding_reference"])
        if (binding.get("workflow_id") != self.workflow_id or not binding.get("temporal_run_id")
                or (run_id is not None and binding["temporal_run_id"] != run_id)
                or binding.get("receipt_digest") != core.core_digest(admitted["receipt"])):
            raise ValueError("WorkRun binding does not match Temporal and the admission receipt")
        if (final["state"] != _STATES[outcome] or final["segments_started"] != segments
                or len(final["graph_run_ids"]) != segments or "active_graph_run_id" in final):
            raise ValueError("final WorkRun does not match the Temporal outcome or segment count")
        for index, graph_run_id in enumerate(final["graph_run_ids"], 1):
            segment = _object(record_path("GraphSegment", graph_run_id))
            validate("GraphSegment", segment)
            if (segment["graph_run_id"], segment["segment_index"]) != (graph_run_id, index):
                raise ValueError("GraphSegment does not match the WorkRun history")
        assessment_ref = result.get("assessment_ref")
        assessment = None
        if "latest_assessment_id" in final:
            path = record_path("CompletionAssessment", final["latest_assessment_id"])
            if assessment_ref != path.relative_to(self.directory.parent).as_posix():
                raise ValueError("Temporal assessment reference does not match the final WorkRun")
            assessment = _object(path)
            validate("CompletionAssessment", assessment)
            if (assessment["assessment_id"] != final["latest_assessment_id"]
                    or core.core_digest(assessment) != final.get("latest_assessment_digest")):
                raise ValueError("CompletionAssessment does not match the final WorkRun")
        elif assessment_ref is not None:
            raise ValueError("Temporal returned an assessment not pinned by the WorkRun")
        expected = {"integration_head": head}
        if spec["target_name"] == "build_plan" and (outcome == "complete" or "build_plan_digest" in result):
            expected["build_plan_digest"] = result.get("build_plan_digest")
            if not isinstance(expected["build_plan_digest"], str):
                raise ValueError("planning WorkRun has no plan digest")
        if outcome == "complete" or "build_plan_digest" in expected or "result_reference" in final:
            if "result_reference" not in final or artifact(final["result_reference"]) != expected:
                raise ValueError("WorkRun result reference does not match its integration or planning evidence")
        if outcome == "complete" and (assessment is None or assessment["completion_state"] != "complete"
                or assessment["graph_run_ids"] != final["graph_run_ids"]
                or sorted(r["criterion_id"] for r in assessment["criterion_outcomes"] if r["outcome"] == "satisfied")
                != sorted(r["criterion_id"] for r in spec["acceptance_criteria"])
                or questions or final["unresolved_effect_ids"] or not head):
            raise ValueError("completed WorkRun has inconsistent acceptance, effects or integration evidence")

        return binding["temporal_run_id"], final, contract, admitted["receipt"]["resolution"]

    def retain_result(self, result: dict, run_id: str | None) -> bytes:
        run_id, final, contract, resolution = self.verify_result(result, run_id)
        if final is None:
            retained = self.publish_result(result, run_id)
            self.print_result(result, run_id, work_run_record=False, unresolved_effect_ids=None)
            return retained
        questions = result["questions"]
        report = {"work_run_record": True, "unresolved_effect_ids": final["unresolved_effect_ids"]}
        if questions:
            try:
                report["question_map"] = self.question_map(resolution, questions)
            except (OSError, ValueError) as error:
                report["question_map_error"] = str(error)
        # Retain the verified result before any cleanup. Collect can resume an interrupted cleanup.
        retained = self.publish_result(result, run_id)
        if result["outcome"] == "complete" and resolution["definition"]["target_name"] == "build":
            try:
                report["task_cleanup"] = self.cleanup_tasks(final, contract, resolution["target"], result["integration_head"])
            except (OSError, ValueError) as error:
                report["task_cleanup_error"] = str(error)
        self.print_result(result, run_id, **report)
        return retained

    def publish_result(self, result: dict, run_id: str) -> bytes:
        work_records.publish_json(self.started, canonical({"workflow_id": self.workflow_id, "run_id": run_id}))
        data = canonical(result)
        work_records.publish_json(self.result_file, data)
        return data

    def print_result(self, result: dict, run_id: str, **report) -> None:
        keys = ("outcome", "segments", "integration_head", "assessment_ref", "summary", "questions")
        outline = {key: result[key] for key in ("status", "commit", "failures", "question_ids", "proposals", "build_plan_digest")
                   if key in result}
        print(json.dumps({"work_id": self.work_id, "revision": self.revision, "workflow_id": self.workflow_id,
                          "run_id": run_id, **{key: result.get(key) for key in keys}, **outline, **report,
                          "result_file": str(self.result_file)}, ensure_ascii=False))

    def question_map(self, resolution: dict, questions: list[dict]) -> list[dict]:
        project = config.validate_project_id(resolution["project"])
        checkout = self.root / "Tmp/worktrees/Vaults/Specs" / project
        if (checkout.resolve() != checkout or not (checkout / ".git").is_file()
                or _git(checkout, "symbolic-ref", "HEAD").decode().strip() != f"refs/heads/{project}"
                or _git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir")
                != _git(Path(resolution["specs_repo"]), "rev-parse", "--path-format=absolute", "--git-common-dir")):
            raise ValueError("prepare the project's Specs checkout before reconciling returned questions")
        data = records.Records.from_dir(checkout / project)
        return [{"question_index": index, "story_ids": records.match_questions(data, question)}
                for index, question in enumerate(questions, 1)]

    def cleanup_tasks(self, final: dict, contract: core.AdoptedCore, target: dict, head: str) -> list[dict]:
        tasks, receipts = [], {}
        for path in sorted((self.records / "ExecutionReceipt").glob("*.json")):
            receipt = _object(path)
            if (receipt.get("work_run_id") != final["work_run_id"] or receipt.get("fencing_token") != final["fencing_token"]
                    or receipt.get("graph_run_id") not in final["graph_run_ids"] or "result_digest" not in receipt):
                continue
            work_records.validate_record("ExecutionReceipt", receipt, contract)
            receipts[receipt["effect_id"]] = receipt
        for effect_id, receipt in receipts.items():
            artifact_id = core.core_id(f"{effect_id}.result", "pf-artifact")
            result = _object(work_records.artifact_path(self.work_id, {"artifact_id": artifact_id, "source_revision": "r1"}, self.root))
            if core.core_digest(result) != receipt["result_digest"]:
                raise ValueError("task cleanup evidence does not match its execution receipt")
            task_id = result.get("task_id")
            if not isinstance(task_id, str):
                continue
            if task_id != effect_id:
                # A limit relaunch journals a new receipt for the same inputs;
                # the original implement effect still names the task checkout.
                original = receipts.get(task_id)
                if original is None or original["outcome"] != "failed" or any(
                    original[key] != receipt[key] for key in ("content_digest", "graph_run_id", "generation")
                ):
                    continue
            branch = target["task_branch_prefix"] + task_id
            task_head = result.get("branch_head", "")
            if (result.get("branch") != branch or result.get("worktree") != str(Path(target["worktree_root"]) / branch)
                    or not _SHA.fullmatch(task_head)):
                raise ValueError("task cleanup evidence does not match the admitted target and task")
            tasks.append((branch, task_head))
        cleaned = []
        for branch, task_head in sorted(set(tasks)):
            try:
                _remove_task(target, head, branch, task_head)
            except (OSError, ValueError) as error:
                cleaned.append({"branch": branch, "status": "retained", "reason": str(error)})
            else:
                cleaned.append({"branch": branch, "status": "cleaned"})
        return cleaned


async def _experience_trigger(target: _Work, *, collect: bool = False, retained: bytes | None = None) -> None:
    def run() -> None:
        from operationkit.experience import MAX_TRIGGER_SECONDS
        from productforge.experience import WorkCollected, sender

        # Start already checked admission. Collect can also reach this hook
        # before it has verified a WorkRun (e.g. a pre-graph result or no result).
        admitted = target.load_admission() if collect else None
        delivery = sender(target.root)
        if retained is not None:
            delivery.record(WorkCollected(target.work_id, target.revision, "sha256:" + sha256(retained).hexdigest(),
                                          datetime.fromisoformat(admitted["receipt"]["admitted_at"])))
        else:
            delivery.flush(deadline=monotonic() + MAX_TRIGGER_SECONDS)

    try:
        if retained is not None:
            sys.stdout.flush()
        await asyncio.to_thread(run)
    except Exception:
        with suppress(OSError, ValueError):
            print("Experience trigger unavailable", file=sys.stderr)


async def _run(args: argparse.Namespace) -> None:
    target = _Work(args.work_id, args.revision)
    if args.command == "progress":
        print(target.progress(wait=args.wait))
        return
    if args.command == "collect":
        try:
            if os.path.lexists(target.result_file):
                retained = target.retain_result(_object(target.result_file), target.retained_run_id())
            else:
                binding = config.load_runtime_binding()
                client = await Client.connect(binding.address, namespace=binding.namespace)
                retained = await target.collect(client)
        except Exception:
            await _experience_trigger(target, collect=True)
            raise
        await _experience_trigger(target, collect=True, retained=retained)
        return
    if args.command == "start":
        if os.path.lexists(target.started) or os.path.lexists(target.result_file):
            raise ValueError(f"{target.workflow_id} already started; use status to reconcile")
        project = target.load_admission()["receipt"]["resolution"]["project"]
        temporal = shutil.which("temporal")
        if temporal is None:
            raise ValueError("temporal CLI not found on PATH")
    binding = config.load_runtime_binding()
    if args.command == "start":
        await _experience_trigger(target)
    client = await Client.connect(binding.address, namespace=binding.namespace)
    if args.command == "start":
        await target.start(client, binding, os.path.abspath(temporal), project)
    else:
        observed, _ = await target.describe(client)
        print(json.dumps({**observed, "pane": wait_pane_name(target.workflow_id)}))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("start", "status", "collect"):
        cmd = commands.add_parser(command)
        cmd.add_argument("work_id")
        cmd.add_argument("--revision", type=int, default=1)
    cmd = commands.add_parser("progress", help="show a Spec Cycle's feature order and state to the owner")
    cmd.add_argument("work_id")
    cmd.add_argument("--revision", type=int, default=1)
    cmd.add_argument("--wait", action="store_true", help="wait until the Manager has set the order")
    try:
        asyncio.run(_run(parser.parse_args(argv)))
    except RPCError as error:
        print(f"Work error: Temporal observation not confirmed ({error.status.name})", file=sys.stderr)
        return 1
    except (RuntimeError, WorkflowFailureError):
        print("Work error: Temporal connection or result not confirmed; reconcile with status", file=sys.stderr)
        return 1
    except (KeyError, OSError, ValueError) as error:
        print(f"Work error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
