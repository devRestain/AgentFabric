"""Start, inspect and collect an admitted ProductForge BUILD Work."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

from operationkit import core
from operationkit.canonical import canonical
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from productforge import admission, config, work_records
from productforge.models import OPERATION_ID, WorkRunInput

_WORKFLOW_TYPE = "WorkRunWorkflow"
_STATES = {"complete": "completed", "return_to_director": "blocked", "failed": "failed"}
_SHA = re.compile(r"[0-9a-f]{40}")


def _object(path: Path) -> dict:
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"missing or unsafe Work file: {path}")
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"expected an object in {path}")
    return data


class _Work:
    def __init__(self, work_id: str, revision: int):
        self.root = config.repo_root()
        self.work_id = work_id
        self.revision = revision
        self.directory = config.work_revision_dir(work_id, revision, self.root)
        self.records = self.directory.parent / "records"
        self.started = self.directory / "temporal-start.json"
        self.result_file = self.directory / "results/temporal.json"
        self.workflow_id = f"pf-{work_id}-r{revision}"
        self.input = WorkRunInput(work_id, revision)
        self.admitted = admission.show(work_id, revision=revision, root=self.root)
        if self.admitted["verification_errors"]:
            raise ValueError("invalid WorkSpec admission; inspect with productforge.admission show")

    async def start(self, client: Client, binding: config.RuntimeBinding, temporal: str) -> None:
        try:
            handle = await client.start_workflow(
                _WORKFLOW_TYPE, self.input, id=self.workflow_id, task_queue=binding.task_queue,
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
        pane = "w-" + sha256(self.workflow_id.encode()).hexdigest()[:24]
        print(json.dumps({"workflow_id": self.workflow_id, "run_id": run_id, "pane": pane}))
        print(shlex.join(["hc", "run", "--bg", "--outlive-parent", "--name", pane, "--cwd", str(self.root), "--",
                          temporal, "workflow", "result", "--address", binding.address, "--namespace", binding.namespace,
                          "--workflow-id", self.workflow_id, "--run-id", run_id, "--output", "json"]))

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

    async def collect(self, client: Client) -> None:
        observed, run_id = await self.describe(client)
        if observed["status"] != WorkflowExecutionStatus.COMPLETED.name:
            raise ValueError(f"{self.workflow_id} is {observed['status']}; no result collected")
        result = await client.get_workflow_handle(self.workflow_id, run_id=run_id).result(follow_runs=False)
        self.retain_result(result, run_id)

    def retain_result(self, result: dict, run_id: str | None) -> None:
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

        contract = work_records.load_core(self.root)
        spec = self.admitted["workspec"]
        work_run_id = core.core_id(f"{self.work_id}.r{self.revision}", "pf-run")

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

        runs = []
        for path in (self.records / "WorkRun").glob("*.json"):
            row = _object(path)
            if row.get("work_run_id") == work_run_id:
                validate("WorkRun", row)
                if path != record_path("WorkRun", f"{work_run_id}.{row['revision']}"):
                    raise ValueError("WorkRun revision does not match its filename")
                runs.append(row)
        if not runs:
            raise ValueError("no WorkRun record for the admitted revision")
        final = max(runs, key=lambda row: row["revision"])
        binding = artifact(final["binding_reference"])
        if (binding.get("workflow_id") != self.workflow_id or not binding.get("temporal_run_id")
                or (run_id is not None and binding["temporal_run_id"] != run_id)
                or binding.get("receipt_digest") != core.core_digest(self.admitted["receipt"])):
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
        if outcome == "complete" and (assessment is None or assessment["completion_state"] != "complete"
                or assessment["graph_run_ids"] != final["graph_run_ids"]
                or sorted(r["criterion_id"] for r in assessment["criterion_outcomes"] if r["outcome"] == "satisfied")
                != sorted(r["criterion_id"] for r in spec["acceptance_criteria"])
                or questions or final["unresolved_effect_ids"] or not head
                or artifact(final["result_reference"]) != {"integration_head": head}):
            raise ValueError("completed WorkRun has inconsistent acceptance, effects or integration evidence")

        work_records.publish_json(self.result_file, canonical(result))
        print(json.dumps({"work_id": self.work_id, "revision": self.revision, "workflow_id": self.workflow_id,
                          "run_id": binding["temporal_run_id"], "outcome": outcome, "segments": segments,
                          "integration_head": head, "assessment_ref": assessment_ref,
                          "unresolved_effect_ids": final["unresolved_effect_ids"], "summary": result["summary"],
                          "questions": questions, "result_file": str(self.result_file)}, ensure_ascii=False))


async def _run(args: argparse.Namespace) -> None:
    target = _Work(args.work_id, args.revision)
    if args.command == "collect" and os.path.lexists(target.result_file):
        target.retain_result(_object(target.result_file), target.retained_run_id())
        return
    if args.command == "start":
        if os.path.lexists(target.started) or os.path.lexists(target.result_file):
            raise ValueError(f"{target.workflow_id} already started; use status to reconcile")
        temporal = shutil.which("temporal")
        if temporal is None:
            raise ValueError("temporal CLI not found on PATH")
    binding = config.load_runtime_binding()
    client = await Client.connect(binding.address, namespace=binding.namespace)
    if args.command == "start":
        await target.start(client, binding, os.path.abspath(temporal))
    elif args.command == "status":
        observed, _ = await target.describe(client)
        print(json.dumps(observed))
    else:
        await target.collect(client)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("start", "status", "collect"):
        cmd = commands.add_parser(command)
        cmd.add_argument("work_id")
        cmd.add_argument("--revision", type=int, default=1)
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
