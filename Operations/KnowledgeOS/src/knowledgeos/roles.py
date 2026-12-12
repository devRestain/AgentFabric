"""Model role invocation: bindings, sessions and runners (Blueprint §4.4).

A ``RoleSession`` is bound to one Work and one step. The binding, not model input,
decides which tools exist; only tools granted to the role in ``config/roles.json`` are
callable. A submission is validated by the Owner; a failing submission gets one
corrective turn with diagnostics and a second failure ends the step as failed. A
submission that claims authority the role does not have (``AuthorityViolation``) is
rejected at once, without a corrective turn.

``ScriptedRunner`` drives sessions from per-role Python callables in tests.
The pi runner exposes the same bound tools over per-invocation MCP.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from . import bindings
from .catalog import Catalog

MAX_SUBMISSIONS = 2


class ToolDenied(PermissionError):
    """The tool is not granted to this role in this Work binding."""


class RoleUnavailable(RuntimeError):
    """The role's profile, model route or credential is unavailable. Never rerouted."""


class RoleOutcomeUnknown(RuntimeError):
    """The invocation's outcome cannot be observed (e.g. a timeout). Never re-run."""


class AuthorityViolation(Exception):
    """Raised by a validator: the submission addresses authority the role does not have."""


@dataclass(frozen=True)
class RoleBinding:
    work_id: str
    step_id: str
    role: str
    profile: str
    model_route: str | None
    tools: tuple[str, ...]
    submission_tool: str | None
    reasoning_effort: str | None = None
    executor: str | None = None


def binding(
    catalog: Catalog, role: str, work_id: str, step_id: str, submission: str | None = None,
    *, executor: str | None = None, declaration: dict | None = None,
) -> RoleBinding:
    """Use an Admission pin for Work; non-Work calls may take a fresh snapshot."""
    declared = declaration if declaration is not None else catalog.role(role)
    if declared is None:
        raise RoleUnavailable(f"role {role} is not declared in config/roles.json")
    submissions = list(declared.get("submissions", ()))
    if submission is None and len(submissions) == 1:
        submission = submissions[0]
    if submission not in submissions:
        raise RoleUnavailable(f"role {role} has no submission tool {submission}")
    if executor is None:
        executor = bindings.pin(bindings.load(catalog), role)["selected"]
    route, effort = bindings.EXECUTORS[executor]
    return RoleBinding(
        work_id=work_id,
        step_id=step_id,
        role=role,
        profile=declared["profile"],
        model_route=route,
        tools=tuple(declared.get("tools", ())),
        submission_tool=submission,
        reasoning_effort=effort,
        executor=executor,
    )


Validator = Callable[[Any], list[str]]


@dataclass
class RoleSession:
    """One role invocation. ``tools`` maps tool names to Owner callables for this Work.

    Only tools granted by the binding are exposed. The binding's submission tool maps to
    ``submit``; ``validate(payload)`` returns diagnostics (empty when valid).
    """

    binding: RoleBinding
    tools: dict[str, Callable[..., Any]]
    validate: Validator
    context: dict[str, Any] = field(default_factory=dict)
    submission: Any = None
    attempts: int = 0
    diagnostics: list[str] = field(default_factory=list)
    corrective: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    violation: str | None = None

    @property
    def role(self) -> str:
        return self.binding.role

    @property
    def accepted(self) -> bool:
        return self.submission is not None

    @property
    def failed(self) -> bool:
        return not self.accepted and self.attempts >= MAX_SUBMISSIONS

    def tool_names(self) -> list[str]:
        names = [name for name in self.binding.tools if name in self.tools]
        if self.binding.submission_tool and self.binding.submission_tool not in names:
            names.append(self.binding.submission_tool)
        return names

    def call(self, name: str, **args: Any) -> Any:
        """Invoke a granted tool by name (how runners reach the Owner)."""
        self.calls.append({"tool": name})
        if name == self.binding.submission_tool:
            return self.submit(args.get("payload", args))
        if name not in self.binding.tools or name not in self.tools:
            raise ToolDenied(f"{self.role} has no tool {name}")
        return self.tools[name](**args)

    def submit(self, payload: Any) -> dict[str, Any]:
        if self.accepted or self.failed:
            return {"ok": False, "diagnostics": ["the submission for this step is closed"], "final": True}
        self.attempts += 1
        try:
            problems = list(self.validate(payload))
        except AuthorityViolation as violation:  # rejected outright: no corrective turn
            self.violation = str(violation)
            self.attempts = MAX_SUBMISSIONS
            self.diagnostics = [f"authority violation: {violation}"]
            return {"ok": False, "diagnostics": self.diagnostics, "final": True}
        except Exception as error:  # noqa: BLE001 - validator extension boundary; retain failure diagnostics
            problems = [f"invalid submission: {error}"]
        if not problems:
            self.submission = payload
            return {"ok": True}
        self.diagnostics = problems
        return {"ok": False, "diagnostics": problems, "final": self.attempts >= MAX_SUBMISSIONS}


class RoleRunner(Protocol):
    """Runs one role turn: the role calls ``session.call`` until it submits or stops."""

    def invoke(self, session: RoleSession) -> None: ...

    def identity(self, binding: RoleBinding) -> dict[str, Any]:
        """Safe role and runner pins, taken once at session start."""
        ...


def run_session(runner: RoleRunner, session: RoleSession) -> RoleSession:
    """One turn plus at most one corrective turn with diagnostics (Blueprint §4.3)."""
    runner.invoke(session)
    if not session.accepted and not session.failed:
        session.corrective = session.diagnostics or ["no submission was made"]
        runner.invoke(session)
        if not session.accepted and session.attempts < MAX_SUBMISSIONS:
            session.attempts = MAX_SUBMISSIONS  # stopped again without a valid submission
    return session


Script = Callable[[RoleSession], None]


class ScriptedRunner:
    """Test runner: ``scripts[role](session)`` plays the role by calling session tools.

    A script may be a list of callables, consumed one per invocation (the corrective turn
    is the next invocation). ``invocations`` records what ran, without content.
    """

    def __init__(self, scripts: dict[str, Script | list[Script]] | None = None):
        self.scripts: dict[str, Script | list[Script]] = dict(scripts or {})
        self.invocations: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def script(self, role: str, fn: Script | list[Script]) -> None:
        with self._lock:
            self.scripts[role] = fn

    def identity(self, binding: RoleBinding) -> dict[str, Any]:
        return {"profile": binding.profile, "model_route": binding.model_route,
                "thinking": binding.reasoning_effort, "executor": binding.executor, "skill_digest": "scripted"}

    def invoke(self, session: RoleSession) -> None:
        with self._lock:
            script = self.scripts.get(session.role)
            if isinstance(script, list):
                script = script.pop(0) if script else None
            self.invocations.append(
                {
                    "role": session.role,
                    "work_id": session.binding.work_id,
                    "step_id": session.binding.step_id,
                    "submission": session.binding.submission_tool,
                    "corrective": bool(session.corrective),
                }
            )
        if script is None:
            raise RoleUnavailable(f"no scripted response for role {session.role}")
        script(session)

    def invoked(self, role: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [entry for entry in self.invocations if role is None or entry["role"] == role]


DESCRIPTIONS = {
    "system_one": "Ask a fast model one closed question about a note read in this Work (handle). With choices "
                  "it picks one of them; without choices it gives a yes/no probability. The classifier may omit "
                  "question for a target's type/status suggestion. Advisory only; at most 10 requests per step.",
}


def tool_manifest(session: RoleSession) -> list[dict[str, Any]]:
    """Stable schemas: the binding chooses the tool names; the Owner chooses the Work."""
    result = []
    for name in session.tool_names():
        properties: dict[str, Any] = {}
        required = []
        if name.startswith("submit_"):
            properties = {"payload": {"type": "object"}}
            required = ["payload"]
        elif name in ("read", "related", "system_one"):
            properties = {"handle": {"type": "string"}}
            required = ["handle"]
        elif name == "search":
            properties = {"query": {"type": "string"}}
            required = ["query"]
        if name in ("search", "related"):
            properties["limit"] = {"type": "integer", "minimum": 1, "maximum": 20}
        if name == "system_one":
            properties["question"] = {"type": "string", "maxLength": 300}
            properties["choices"] = {"type": "array", "items": {"type": "string", "maxLength": 100},
                                     "minItems": 2, "maxItems": 10}
        result.append({
            "name": name,
            "description": DESCRIPTIONS.get(name, f"{name.replace('_', ' ')} for this bound {session.role} step."),
            "inputSchema": {"type": "object", "properties": properties, "required": required,
                            "additionalProperties": False},
        })
    return result
