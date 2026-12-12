"""Core pins and records written at KnowledgeOS Admission and settlement (Blueprint §7).

New Work exports retained records. Older Work and HumanActionResponse bytes are not upgraded.

Identifier and digest conventions (all recomputable from the Work record):
- Core identifiers are lowercase dotted (``^[a-z][a-z0-9_-]*(\\.[a-z0-9][a-z0-9_-]*)*``).
  A KnowledgeOS name that does not fit becomes ``<kind>.sha256-<hex of the UTF-8 name>``.
- Digests are ``sha256:<hex>`` of ``operationkit.canonical.canonical`` JSON (record without its own digest
  field) or of exact bytes. ``work_run_id`` is ``<work_id>.run`` (one run per Work);
  ``graph_run_id`` is ``<work_id>.s<segment, 1-based>``.
- ``capability_digest`` covers the admitted capability declaration copied into the Work
  (capability, version, target, criteria, budget, evaluation, admitted pool);
  ``role_digest`` covers that digest, the role's admitted declaration and the Work's
  implementation ``source_revision``.
- Artifacts are not exported by the Owner, so every ArtifactReference is
  ``availability: unavailable``; ``classification`` follows the strictest ``ai_policy``.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from operationkit.canonical import canonical, sha256

from . import OPERATION_ID
from .config import ROOT
from .policy import DEFAULT_POLICY, strictest
from .vault import CLASSIFICATION, PROPOSALS_DIR, REPORTS_DIR

ID_RE = re.compile(r"^[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SEMVER_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MAX_ID = 96
MAX_SUMMARY = 512
MAX_REFERENCES = 32
CORE_TYPES = (
    "WorkSpec", "WorkRun", "GraphSpec", "GraphNode", "GraphEdge", "GraphAssignment", "GraphSegment",
    "GraphCheckpoint", "RunEvaluation", "CompletionAssessment", "RemainingWork", "ArtifactReference",
    "ExecutionIntent", "ExecutionReceipt", "HumanActionResponse",
)

# ------------------------------------------------------------------ adoption pins

_RANGE_RE = re.compile(r"\^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
_pins_lock = threading.Lock()
_pins_cache: dict[Path, tuple[tuple, AdoptedCore]] = {}


class AdoptionError(ValueError):
    """The local Core or the Operation's adoption is malformed or incompatible."""


def _frozen_json(root: Path, relative: str, hashes: dict[str, str]) -> dict:
    path = root / relative
    if path.is_symlink():
        raise AdoptionError(f"{path} must not be a symlink")
    data = path.read_bytes()
    if sha256(data) != hashes.get(relative):
        raise AdoptionError(f"{path} differs from the live Core manifest")
    return json.loads(data)


@dataclass(frozen=True)
class AdoptedCore:
    root: Path
    catalog: dict
    hashes: dict[str, str]
    versions: dict[str, str]
    common_pins: dict[str, str]

    def pins(self, profile: str) -> dict[str, str]:
        if profile not in self.versions:
            raise AdoptionError(f"Core profile {profile!r} is not adopted")
        return {**self.common_pins, "schema_version": self.versions[profile]}

    def supports_major(self, profile: str, version: Any) -> bool:
        current = self.pins(profile)["schema_version"].split(".")[0]
        previous = map(str, self.catalog["profiles"][profile]["previous_majors"])
        if not isinstance(version, str) or not SEMVER_RE.fullmatch(version):
            return False
        major = version.split(".")[0]
        return major == current or major in previous

    def schema(self, record_type: str) -> dict:
        try:
            return _frozen_json(self.root, f"schemas/{record_type}.schema.json", self.hashes)
        except (OSError, ValueError) as error:
            raise AdoptionError(f"Core schema {record_type}: {error}") from error


def _check_range(name: str, wanted: Any, profile: dict) -> str:
    match = _RANGE_RE.fullmatch(wanted) if isinstance(wanted, str) else None
    if not match:
        raise AdoptionError(f"{name} range {wanted!r} must be ^MAJOR.MINOR")
    wanted_major, wanted_minor = match.groups()
    version = profile["version"]
    if not SEMVER_RE.fullmatch(version):
        raise AdoptionError(f"{name} has an invalid Core profile version")
    major, minor, _ = version.split(".")
    previous = profile["previous_majors"]
    if not isinstance(previous, list) or any(type(item) is not int or item < 0 for item in previous):
        raise AdoptionError(f"{name} has invalid previous_majors")
    if wanted_major == major:
        if (len(wanted_minor), wanted_minor) <= (len(minor), minor):
            return version
    elif wanted_major in map(str, previous):
        return version
    raise AdoptionError(f"{name} range {wanted!r} is not satisfied by {version}")


def _load_adoption(root: Path, path: Path, manifest_path: Path) -> AdoptedCore:
    adoption = json.loads(path.read_bytes())
    if (set(adoption) != {"format", "kernel", "profiles"} or type(adoption["format"]) is not int
            or adoption["format"] != 2 or not isinstance(adoption["profiles"], dict)):
        raise AdoptionError("expected a format-2 Core adoption")
    if manifest_path.is_symlink():
        raise AdoptionError("Core manifest must not be a symlink")
    manifest = json.loads(manifest_path.read_bytes())
    if type(manifest["manifest_version"]) is not int or manifest["manifest_version"] != 2:
        raise AdoptionError("expected a version-2 Core manifest")
    frozen_versions = {name: profile["version"] for name, profile in manifest["profiles"].items()}
    body = {"core_release_version": manifest["core_release_version"], "profiles": frozen_versions,
            "files": manifest["files"]}
    release_digest = manifest["release_digest"]
    if release_digest != core_digest(body):
        raise AdoptionError("invalid live Core release digest")
    hashes = {file["path"]: file["sha256"] for file in manifest["files"]}
    catalog = _frozen_json(root, "contracts/catalog.json", hashes)
    profiles = catalog["profiles"]
    if (manifest["core_release_version"] != catalog["core_release_version"]
            or frozen_versions != {name: profile["version"] for name, profile in profiles.items()}):
        raise AdoptionError("live Core manifest and catalog versions differ")
    versions = {"kernel": _check_range("kernel", adoption["kernel"], profiles["kernel"])}
    for name, entry in adoption["profiles"].items():
        if name not in profiles or profiles[name]["status"] != "optional":
            raise AdoptionError(f"{name!r} is not an optional Core profile")
        if not isinstance(entry, dict) or "range" not in entry or entry.keys() - {"range", "roles"}:
            raise AdoptionError(f"{name!r} must declare a range and optionally roles")
        profile = profiles[name]
        versions[name] = _check_range(name, entry["range"], profile)
        roles = entry.get("roles", [])
        if (not isinstance(roles, list) or any(not isinstance(role, str) or role not in profile["roles"]
                                              for role in roles) or len(set(roles)) != len(roles)):
            raise AdoptionError(f"{name!r} has invalid adoption roles")
    semantic = {key: value for key, value in catalog["semantic_bundle"].items() if key != "digest"}
    if not all(SEMVER_RE.fullmatch(value) for value in (catalog["core_release_version"], semantic["version"])):
        raise AdoptionError("invalid Core release or semantic bundle version")
    common_pins = {"core_version": catalog["core_release_version"], "core_digest": release_digest,
                   "semantic_version": semantic["version"], "semantic_digest": core_digest(semantic)}
    return AdoptedCore(root, catalog, hashes, versions, common_pins)


def adopted_core(root: Path | None = None) -> AdoptedCore:
    """Validate every declared range against the live Core, cached by file identity."""
    operation = Path(root or ROOT)
    path = operation / "config/core-adoption.json"
    try:
        core = operation.parents[1] / "Core"
        manifest = core / "release/manifest.json"
        with _pins_lock:
            stats = (file.lstat() for file in (path, manifest, core / "contracts/catalog.json"))
            identity = tuple((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in stats)
            cached = _pins_cache.get(path)
            if cached is not None and cached[0] == identity:
                return cached[1]
            selected = _load_adoption(core, path, manifest)
            _pins_cache[path] = (identity, selected)
            return selected
    except AdoptionError:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
        raise AdoptionError(f"{path}: {error}") from error


def pins(root: Path | None = None, *, profile: str = "work") -> dict[str, str]:
    """Return the pins for a record's owning profile (``work`` for Work projections)."""
    return adopted_core(root).pins(profile)


# ------------------------------------------------------------------ small helpers


def core_digest(value: Any) -> str:
    """``sha256:`` digest of the canonical JSON of ``value``."""
    return "sha256:" + sha256(canonical(value))


def prefixed(hex_digest: str) -> str:
    """A stored bare SHA-256 hex digest in Core form."""
    return hex_digest if hex_digest.startswith("sha256:") else "sha256:" + hex_digest


def core_id(value: str, kind: str) -> str:
    """``value`` if it already is a Core identifier, else ``<kind>.sha256-<hex>``."""
    if len(value) <= MAX_ID and ID_RE.fullmatch(value):
        return value
    return f"{kind}.sha256-{sha256(value.encode('utf-8'))}"


def idempotency_key(value: str) -> str:
    """A request ID as a Core idempotency key (longer IDs become their digest)."""
    return value if KEY_RE.fullmatch(value) else "sha256-" + sha256(value.encode("utf-8"))


def core_name(name: str) -> str:
    """A Team, Officer or role name as a Core identifier: ``ThinkingTeam`` -> ``thinking_team``."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    snake = re.sub(r"[^a-z0-9_-]+", "_", snake).strip("_-")
    return core_id(snake, "role") if snake else core_id(name, "role")


def actor_id(actor: str | None) -> str:
    """``user/local`` -> ``user.local``; ``schedule/<job>`` -> ``schedule.<job>``."""
    if not actor:
        return "unknown"
    return core_id(actor.replace("/", ".", 1), "actor")


def semver(version: Any) -> str:
    parts = str(version).split(".")
    if not 1 <= len(parts) <= 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"capability version {version!r} is not numeric")
    return ".".join([*parts, "0", "0"][:3])


def classification(policy: str) -> str:
    return CLASSIFICATION.get(policy, "restricted")


def validate(core: AdoptedCore, kind: str, record: dict) -> None:
    Draft202012Validator(core.schema(kind)).validate(record)


def work_pins(work: dict) -> dict:
    spec = work["admission"]["spec"]
    return {key: spec[key] for key in ("core_version", "core_digest", "schema_version", "semantic_version", "semantic_digest")}


def run_binding(work: dict) -> dict:
    spec = work["admission"]["spec"]
    return {"work_run_id": f"{spec['work_id']}.run", "work_spec_revision": spec["work_spec_revision"],
            "work_spec_digest": spec["spec_digest"]}


def graph_run_id(work: dict, index: int) -> str:
    return f"{work['admission']['spec']['work_id']}.s{index + 1}"


def artifact(work: dict, artifact_id: str, data: bytes, *, policy: str | None = None) -> dict:
    if policy is None:
        policy = strictest([work["workspec"]["policy"], *(row.get("policy", DEFAULT_POLICY)
                                                        for row in work.get("evidence", {}).values())])
    return {"artifact_id": artifact_id, "availability": "unavailable", "classification": classification(policy),
            "content_digest": prefixed(sha256(data)), "media_type": "application/json", "owner_operation_id": OPERATION_ID,
            "size_bytes": len(data), "source_revision": work["implementation"]["source_revision"]}


def graph_checkpoint(work: dict, index: int, progress: dict) -> dict:
    segment = work["segments"][index]
    graph = segment["records"]["GraphSpec"][0]
    policy = work["admission"]["receipt"]["resolution"]["policy_revision"]
    snapshot, disposition = progress["progress"], progress["stop"]
    unknown = disposition == "unknown"
    state = ("unknown" if unknown else "cancelled" if disposition == "cancelled"
             else "failed" if disposition or snapshot["unrepaired_failed_node_ids"] else "completed")
    row = {**work_pins(work), "owner_operation_id": OPERATION_ID, "graph_id": graph["graph_id"],
           "graph_revision": graph["graph_revision"], "graph_digest": graph["graph_digest"],
           "run_id": segment["segment"]["graph_run_id"], "state": state, "checkpoint_revision": 1,
           "node_state_digest": core_digest(progress),
           "edge_state_digest": core_digest(snapshot["traversals"]), "attempt_state_digest": core_digest(snapshot["attempts"]),
           "assignment_generation": max(snapshot["assignment_generations"].values(), default=1),
           "lock_digest": prefixed(work["runtime"]["binding_digest"]), "policy_revision": policy,
           "completed_node_ids": snapshot["completed_node_ids"], "active_node_ids": snapshot["active_node_ids"],
           "effect_state": "unknown" if unknown else "reconciled" if progress["effects"] else "not_applicable"}
    return {**row, "checkpoint_digest": core_digest(row)}


def effect_id(work: dict, phase_id: str) -> str:
    return core_id(f"{run_binding(work)['work_run_id']}.{phase_id}", "effect")


def execution_intent(work: dict, payload: dict, issued_at: str, expires_at: str) -> dict:
    run = run_binding(work)["work_run_id"]
    generation = work["runtime"]["generation"]
    row = {"effect_id": effect_id(work, payload["phase_id"]), "work_run_id": run,
           "content_digest": core_digest(payload), "generation": generation, "issued_at": issued_at,
           "expires_at": expires_at, "owner_operation_id": OPERATION_ID,
           "fencing_token": f"{run}.g{generation}"}
    if payload["operation"] == "produce":
        row["graph_run_id"] = graph_run_id(work, payload["segment"])
    return row


def execution_receipt(intent: dict, observed_at: str, outcome: str, result: dict | None = None) -> dict:
    row = {key: value for key, value in intent.items() if key not in ("issued_at", "expires_at")}
    row.update(observed_at=observed_at, outcome=outcome)
    if result is not None:
        row["result_digest"] = core_digest(result)
    return row


def update_run(owner, work: dict) -> None:
    """Maintain the Core aggregate on the same write as its domain state."""
    if not work.get("admission"):
        return
    spec, runtime = work["admission"]["spec"], work["runtime"]
    generation = runtime["generation"]
    previous = work.get("run_record", {})
    segments = work["segments"]
    active = segments[-1]["segment"]["graph_run_id"] if segments and not segments[-1]["checkpoint"] else None
    status = work["status"]
    state = {"awaiting_confirmation": "awaiting_human", "unknown": "blocked", "unmet": "blocked"}.get(status, status)
    state = state if state in ("admitted", "running", "awaiting_human", "blocked", "completed", "cancelled") else "failed"
    if runtime["cancel_requested"] and state == "running":
        state = "cancelling"
    pending = ([aid for aid in work["actions"] if (owner.store.get("actions", aid) or {}).get("state") == "received"]
               if state in ("running", "awaiting_human", "cancelling") else [])
    phases = list(runtime["phases"].values())
    unresolved = {p["intent"]["effect_id"] for p in phases if p.get("intent") and not p.get("advisory") and (
        (p.get("receipt") or {}).get("outcome") == "outcome_unknown" or
        (status == "unknown" and p["state"] == "intent" and not p.get("receipt")))}
    for segment in segments:
        unresolved.update(segment.get("graph_progress", {}).get("unresolved_effect_ids", ()))
    assessments = [row for segment in segments for row in segment["records"].get("CompletionAssessment", [])]
    remaining = [row for segment in segments for row in segment["records"].get("RemainingWork", [])]
    run = run_binding(work)
    control = previous.get("control_revision", 0) + int(
        not previous or (previous.get("active_graph_run_id"), previous["generation"], previous["state"],
                         previous["pending_action_ids"]) != (active, generation, state, pending))
    row = {**work_pins(work), **run, "owner_operation_id": OPERATION_ID, "work_id": spec["work_id"],
           "revision": previous.get("revision", 0) + 1, "control_revision": control, "state": state,
           "generation": generation, "fencing_token": f"{run['work_run_id']}.g{generation}",
           "binding_reference": artifact(work, f"{run['work_run_id']}.binding", canonical(runtime["binding"]), policy="approve"),
           "graph_run_ids": [s["segment"]["graph_run_id"] for s in segments], "segments_started": len(segments),
           "profile_invocations": sum(p["operation"] == "produce" and p.get("result", {}).get("dispatched", True)
                                      for p in phases),
           "pending_action_ids": pending, "unresolved_effect_ids": sorted(unresolved),
           "repeated_gap_count": 0}
    if active:
        row["active_graph_run_id"] = active
    if remaining:
        signature = remaining[-1]["gap_signature"]
        row.update(last_gap_signature=signature,
                   repeated_gap_count=max(0, sum(item["gap_signature"] == signature for item in remaining) - 1))
    if assessments:
        latest = assessments[-1]
        row.update(latest_assessment_id=latest["assessment_id"], latest_assessment_digest=core_digest(latest))
    if state == "completed":
        if not assessments or assessments[-1]["completion_state"] != "complete" or pending or active or unresolved:
            raise ValueError("completion requires accepted assessment and settled effects")
        row["result_reference"] = work["result_reference"]
    work["run_record"] = row


# ------------------------------------------------------------------ Work records


class _Unavailable(Exception):
    """A Core record KnowledgeOS cannot honestly compile from the recorded Work."""


class _SettlementRecords:
    def __init__(self, owner: Any, work: dict[str, Any]):
        self.owner = owner
        self.work = work
        self.spec = work["workspec"]
        self.pins = work_pins(work)
        self.work_id = work["admission"]["spec"]["work_id"]
        self.source_revision = work["implementation"]["source_revision"]
        self.eval_id = work["admission"]["receipt"]["resolution"]["definition"]["evaluator_role"]

    def criteria_ids(self) -> list[str]:
        return [core_id(criterion["id"], "criterion") for criterion in self.spec["criteria"]]

    def policy(self) -> str:
        policies = [self.spec.get("policy") or DEFAULT_POLICY]
        policies += [entry.get("policy", DEFAULT_POLICY) for entry in (self.work.get("evidence") or {}).values()]
        return strictest(policies)

    def core_pins(self) -> dict[str, str]:
        return dict(self.pins)

    def run_binding(self) -> dict[str, Any]:
        return run_binding(self.work)

    # artifacts -----------------------------------------------------------------

    def artifact(
        self, artifact_id: str, hex_digest: str, size: int, media_type: str, *, policy: str | None = None,
    ) -> dict[str, Any]:
        return {
            "artifact_id": artifact_id,
            "availability": "unavailable",
            "classification": classification(self.policy() if policy is None else policy),
            "content_digest": prefixed(hex_digest),
            "media_type": media_type,
            "owner_operation_id": OPERATION_ID,
            "size_bytes": size,
            "source_revision": self.source_revision,
        }

    def step_reference(self, index: int, step: dict[str, Any]) -> dict[str, Any] | None:
        artifact = step.get("artifact")
        if step.get("status") != "completed" or not artifact:
            return None
        data = self.owner.store.get_blob(artifact["blob"])
        if data is None:
            return None
        artifact_id = f"{self.work_id}.s{index + 1}.{core_name(step['role'])}"
        return self.artifact(artifact_id, sha256(data), len(data), "application/json")

    def segment_references(self, index: int) -> list[dict[str, Any]]:
        segment = self.work["segments"][index]
        refs = [ref for step in segment["steps"] if (ref := self.step_reference(index, step))]
        prepared = (segment.get("evaluation_input") or {}).get("artifact_blob")
        data = self.owner.store.get_blob(prepared) if prepared else None
        if data is not None and data != b"null":
            refs.append(artifact(self.work, f"{self.graph_run_id(index)}.evaluated", data))
        return refs[-MAX_REFERENCES:]

    def output_references(self) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        """Reports and proposals this Work wrote, plus its TeamReview."""
        refs: list[dict[str, Any]] = []
        missing: list[dict[str, str]] = []
        created = {
            entry.get("path"): entry.get("result")
            for entry in self.owner.store.read_stream("effects")
            if entry.get("work_id") == self.work["work_id"] and entry.get("kind") == "outcome"
            and entry.get("op") == "create" and entry.get("state") == "applied"
        }
        counts = {"report": 0, "proposal": 0}
        for effect in self.work.get("effects") or []:
            path = effect.get("path") or ""
            if effect.get("state") != "applied" or effect.get("op") not in ("create", "replace"):
                continue
            kind = ("report" if path.startswith(REPORTS_DIR + "/")
                    else "proposal" if path.startswith(PROPOSALS_DIR + "/") else None)
            if kind is None:
                continue
            counts[kind] += 1
            artifact_id = f"{self.work_id}.{kind}.{counts[kind]}"
            hex_digest = effect.get("result") if effect["op"] == "replace" else created.get(path)
            size = self._size(hex_digest, path)
            if hex_digest is None or size is None:
                missing.append({"record": "ArtifactReference", "id": artifact_id,
                                "reason": f"{kind} bytes are no longer observable; size not recorded"})
                continue
            refs.append(self.artifact(artifact_id, hex_digest, size, "text/markdown"))
        review = self.work.get("team_review")
        if review and review.get("status") == "recorded":
            body = canonical({
                "status": review["status"],
                "ratings": review.get("ratings") or {},
                "proposals": [{"text": item.get("text")} for item in review.get("proposals") or []],
                "recorded_at": review.get("recorded_at"),
            })
            refs.append(self.artifact(f"{self.work_id}.team_review", sha256(body), len(body), "application/json"))
        return refs, missing

    def _size(self, hex_digest: str | None, path: str) -> int | None:
        if not hex_digest:
            return None
        data = self.owner.store.get_blob(hex_digest)
        if data is None:
            try:
                data = self.owner.vault.abs(path).read_bytes()
            except (OSError, ValueError):
                return None
            if sha256(data) != hex_digest:
                return None
        return len(data)

    def graph_run_id(self, index: int) -> str:
        return f"{self.work_id}.s{index + 1}"

    # evaluation ----------------------------------------------------------------

    def outcomes(self, index: int) -> dict[str, tuple[str, list[str]]]:
        """criterion id -> (satisfied|unmet|not_run, reasons) for one segment."""
        judgments = ((self.work["segments"][index].get("evaluation") or {}).get("judgments")) or []
        result = {}
        for criterion in self.spec["criteria"]:
            verdicts = [j for j in judgments if j.get("criterion") == criterion["id"]]
            if not verdicts:
                result[criterion["id"]] = ("not_run", [])
            elif all(j.get("verdict") == "satisfied" for j in verdicts):
                result[criterion["id"]] = ("satisfied", [])
            else:
                failing = [j for j in verdicts if j.get("verdict") != "satisfied"]
                reasons = [str(j["reason"]) for j in failing if j.get("reason")]
                targets = sorted({j["target"] for j in failing if j.get("target")})
                if targets:
                    reasons.append("targets: " + ", ".join(targets))
                result[criterion["id"]] = ("unmet", reasons)
        return result

    def run_evaluation(self, index: int) -> dict[str, Any] | None:
        segment = self.work["segments"][index]
        checkpoint = segment.get("checkpoint")
        if not checkpoint or not checkpoint.get("checkpoint_digest") or segment.get("evaluation") is None:
            return None
        outcomes = self.outcomes(index)

        def ids(state: str) -> list[str]:
            return [core_id(c, "criterion") for c, (outcome, _) in outcomes.items() if outcome == state]

        run_id = self.graph_run_id(index)
        return {
            "checkpoint_digest": prefixed(checkpoint["checkpoint_digest"]),
            "criteria_revision": 1,
            "criterion_ids": self.criteria_ids(),
            "evaluation_id": f"{run_id}.evaluation",
            "evaluator_id": self.eval_id,
            "evidence_references": self.segment_references(index),
            "failed_criterion_ids": ids("unmet"),
            "not_run_criterion_ids": ids("not_run"),
            "owner_operation_id": OPERATION_ID,
            "passed_criterion_ids": ids("satisfied"),
            "run_id": run_id,
            **self.run_binding(),
        }

    def completion(self, index: int, evaluation: dict[str, Any], assessed_at: str) -> dict[str, Any] | None:
        segment = self.work["segments"][index]
        if segment.get("assessment") is None:
            return None
        outcomes = self.outcomes(index)
        refs = evaluation["evidence_references"]
        criterion_outcomes = []
        for criterion, (outcome, _) in outcomes.items():
            if outcome == "satisfied" and not refs:
                raise _Unavailable(f"CompletionAssessment s{index + 1}: no stored evidence for satisfied {criterion}")
            criterion_outcomes.append({
                "criterion_id": core_id(criterion, "criterion"),
                "evaluation_ids": [] if outcome == "not_run" else [evaluation["evaluation_id"]],
                "evidence_references": refs if outcome != "not_run" else [],
                "outcome": outcome,
            })
        complete = all(outcome == "satisfied" for outcome, _ in outcomes.values())
        return {
            "assessed_at": assessed_at,
            "assessment_id": f"{self.graph_run_id(index)}.assessment",
            "assessor_id": "owner",
            "completion_state": "complete" if complete else "incomplete",
            **self.core_pins(),
            "criteria_revision": 1,
            "criterion_outcomes": criterion_outcomes,
            "graph_run_ids": [self.graph_run_id(i) for i in range(index + 1)],
            "owner_operation_id": OPERATION_ID,
            "work_id": self.work_id,
            **self.run_binding(),
        }

    def remaining(self, index: int, assessment: dict[str, Any]) -> dict[str, Any] | None:
        if assessment["completion_state"] == "complete":
            return None
        outcomes = self.outcomes(index)
        open_items = [(c, outcome, reasons) for c, (outcome, reasons) in outcomes.items() if outcome != "satisfied"]
        gaps = [
            {"criterion_id": core_id(c, "criterion"),
             "summary": ("; ".join(reasons) or ("not evaluated" if outcome == "not_run" else "unmet"))[:MAX_SUMMARY]}
            for c, outcome, reasons in open_items
        ]
        signature = {"criteria_revision": 1, "criterion_ids": sorted(c for c, _, _ in open_items)}
        return {
            "assessment_digest": core_digest(assessment),
            "assessment_id": assessment["assessment_id"],
            **self.core_pins(),
            "criteria_revision": 1,
            "gap_signature": core_digest(signature),
            "gaps": gaps,
            "not_run_criterion_ids": [core_id(c, "criterion") for c, outcome, _ in open_items if outcome == "not_run"],
            "owner_operation_id": OPERATION_ID,
            "remaining_work_id": f"{self.graph_run_id(index)}.remaining",
            "unmet_criterion_ids": [core_id(c, "criterion") for c, outcome, _ in open_items if outcome == "unmet"],
            "work_id": self.work_id,
            **self.run_binding(),
        }


def stopped_assessment(work: dict, index: int, assessed_at: str) -> dict:
    """No evaluator ran; record the Owner's unjudged partition, not a RunEvaluation."""
    spec = work["admission"]["spec"]
    return {**work_pins(work), **run_binding(work), "owner_operation_id": OPERATION_ID,
            "work_id": spec["work_id"], "assessment_id": f"{graph_run_id(work, index)}.assessment",
            "assessor_id": "owner", "assessed_at": assessed_at, "completion_state": "incomplete",
            "criteria_revision": 1, "graph_run_ids": [graph_run_id(work, i) for i in range(index + 1)],
            "criterion_outcomes": [{"criterion_id": c["criterion_id"], "outcome": "not_run",
                                    "evaluation_ids": [], "evidence_references": []} for c in spec["acceptance_criteria"]]}


def evaluation_records(owner: Any, work: dict, index: int, assessed_at: str) -> dict:
    writer = _SettlementRecords(owner, work)
    evaluation = writer.run_evaluation(index)
    assessment = writer.completion(index, evaluation, assessed_at)
    remaining = writer.remaining(index, assessment)
    inventory = {"RunEvaluation": [evaluation], "CompletionAssessment": [assessment],
                 "RemainingWork": [remaining] if remaining else []}
    core = adopted_core(owner.config.root)
    for kind, rows in inventory.items():
        for row in rows:
            validate(core, kind, row)
    return inventory


def output_references(owner: Any, work: dict) -> tuple[list[dict], list[dict]]:
    return _SettlementRecords(owner, work).output_references()


def compile_work(owner: Any, work: dict[str, Any]) -> dict[str, Any]:
    """Core records for one Work: ``{work_id, pins, <Core type>: [records], unsupported}``."""
    result = {"work_id": work["work_id"], "pins": {}, **{name: [] for name in CORE_TYPES}, "unsupported": []}
    for action_id in work.get("actions", []):
        action = owner.store.get("actions", action_id)
        if action and action.get("response"):
            result["HumanActionResponse"].append(action["response"])
    if not work.get("admission"):
        result["unsupported"].append({"record": "work", "reason": "legacy Work: no retained Work 3 execution records"})
        return result
    result["pins"] = work_pins(work)
    result["WorkSpec"].append(work["admission"]["spec"])
    result["WorkRun"].append(work["run_record"])
    for segment in work["segments"]:
        result["GraphSegment"].append(segment["segment"])
        if segment["checkpoint"]:
            result["GraphCheckpoint"].append(segment["checkpoint"])
        for kind, rows in segment["records"].items():
            result[kind].extend(rows)
    for phase in work["runtime"]["phases"].values():
        if phase.get("intent"):
            result["ExecutionIntent"].append(phase["intent"])
        if phase.get("receipt"):
            result["ExecutionReceipt"].append(phase["receipt"])
    result["ArtifactReference"] = work.get("output_references", [])
    result["unsupported"].extend(work.get("unsupported_records", []))
    return result


def work_spec(owner: Any, work: dict[str, Any]) -> dict[str, Any] | None:
    """Read the exact admitted WorkSpec, never reconstruct one for legacy Work."""
    return (work.get("admission") or {}).get("spec")


# ------------------------------------------------------------------ human actions

CHOSEN_ACTION = {
    "confirm": "approve", "apply": "approve",
    "reject": "reject", "undo": "reject",
    "cancel": "cancel", "pause": "pause", "resume": "resume",
}


def chosen_action(action: str) -> str:
    """Core ``chosen_action`` for a KnowledgeOS action command (unmapped: ``inspect``)."""
    return CHOSEN_ACTION.get(action.rsplit(".", 1)[-1], "inspect")


def human_action_response(
    owner: Any, *, action_id: str, action: str, request_id: str | None, work: dict[str, Any] | None,
    received_at: str,
) -> dict[str, Any]:
    """Core HumanActionResponse for a submitted human action (submission only; the Owner's
    applied/not_applied/unknown outcome stays in the KnowledgeOS action record)."""
    selected = pins(owner.config.root, profile="exops")
    request = owner.store.get("requests", request_id) if request_id else None
    chosen = chosen_action(action)
    spec = work_spec(owner, work) if work else None
    if work is not None:
        target_id = core_id(work["work_id"], "work")
        target_revision = spec["spec_digest"] if spec else core_digest(work["workspec"])
    else:
        target_id = core_id(request_id or action_id, "request")
        target_revision = prefixed(request["digest"]) if request and request.get("digest") else core_digest(action)
    target = {
        "owner_operation_id": OPERATION_ID,
        "target_id": target_id,
        "target_revision": target_revision,
        "action": chosen,
        "scope": action,
        "policy_revision": owner.identity,
        **{key: selected[key] for key in
           ("core_version", "core_digest", "schema_version", "semantic_version", "semantic_digest")},
    }
    response: dict[str, Any] = {
        "actor_id": actor_id((request or {}).get("actor")),
        "chosen_action": chosen,
        "idempotency_key": idempotency_key(request_id or action_id),
        "owner_operation_id": OPERATION_ID,
        "received_at": received_at,
        "request_id": f"{target_id}.human_action",
        "request_revision": 1,
        "response_id": core_id(action_id, "action"),
        "submission_state": "submitted",
        "target_digest": core_digest(target),
    }
    if spec is not None:
        run = work["run_record"]
        target.update(work_run_id=run["work_run_id"], control_revision=run["control_revision"],
                      fencing_token=run["fencing_token"])
        response.update(**run_binding(work), target_control_revision=run["control_revision"],
                        target_digest=core_digest(target))
    return response
