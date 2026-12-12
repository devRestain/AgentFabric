"""One bounded, in-memory pi RPC process per Owner role invocation."""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from .config import ConfigError, OwnerConfig
from .evidence import Unavailable
from .mcp_shim import LOST, MAX_RESULT
from .roles import RoleBinding, RoleOutcomeUnknown, RoleSession, RoleUnavailable, ToolDenied, tool_manifest
from .runtime_clock import Cancelled, awake_clock

log = logging.getLogger(__name__)
PI_VERSION = "1.10.0"
PROVIDER = "openai-codex"
DIRECTOR_TIMEOUT_SECONDS = 600
# pi includes its absolute cwd in the prompt. Don't use checkout, HOME or ambient TMPDIR.
INVOCATION_TMP = Path("/tmp")
SETTINGS = {"retry": {"enabled": False, "provider": {"maxRetries": 0}}, "compaction": {"enabled": False},
            "cacheWarming": "off", "defaultProjectTrust": "never", "transport": "sse"}
MAX_LINE = 2 * 1024 * 1024
MAX_STREAM = 32 * 1024 * 1024
MAX_EVENTS = 100_000
MAX_TOOLS = 64
SHIM = Path(__file__).resolve().with_name("mcp_shim.py")
TICK = 0.05
USAGE_FIELDS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")


class Interrupted(Exception):
    """The local window, generation or transport no longer proves a live invocation."""


def matches(schema: dict[str, Any], value: Any) -> bool:
    """Validate the restricted schema vocabulary used by the Owner manifest."""
    match schema["type"]:
        case "string":
            return isinstance(value, str) and len(value) <= schema.get("maxLength", 4096)
        case "integer":
            return type(value) is int and schema["minimum"] <= value <= schema["maximum"]
        case "array":
            return (isinstance(value, list) and schema["minItems"] <= len(value) <= schema["maxItems"]
                    and all(matches(schema["items"], item) for item in value))
        case "object":
            if not isinstance(value, dict):
                return False
            if "properties" not in schema:  # capability validators own submission payloads
                return True
            props = schema["properties"]
            return (set(schema["required"]) <= value.keys() <= props.keys()
                    and all(matches(props[name], item) for name, item in value.items()))
    return False


class Invocation:
    """The HTTP thread can queue a call; only the invocation's Activity thread executes it."""

    def __init__(self, session: RoleSession, deadline: float):
        self.session = session
        self.deadline = deadline
        self.manifest = {tool["name"]: tool for tool in tool_manifest(session)}
        self.listed = threading.Event()
        self.lock = threading.Lock()
        self.open = True
        self.turn_open = False
        self.queued: tuple[str, dict[str, Any], Future] | None = None
        self.pending: Future | None = None
        self.calls = 0
        self.submitted = False
        self.next_window_check = 0.0

    def expired(self) -> bool:
        return awake_clock() >= self.deadline

    def check(self, *, full: bool = False) -> None:
        if not self.open:
            raise Interrupted("pi invocation window closed")
        guard = self.session.context.get("role_fence" if full else "role_window")
        if guard is not None:
            try:
                guard()
            except Cancelled:
                raise
            except Exception:  # noqa: BLE001 - treat failure of any Owner fence as closed
                raise Interrupted("Owner fence closed") from None
        if self.expired() or not self.open:
            raise Interrupted("pi invocation window closed")

    def watch(self) -> None:
        # A burst of token deltas should not reread the Work for every event.
        now = awake_clock()
        if now >= self.next_window_check or now >= self.deadline:
            self.check()
            self.next_window_check = now + TICK

    def response(self, body: dict[str, Any], *, listing: bool) -> Any:
        with self.lock:
            if not self.open or self.expired():
                return 403, {"error": "invalid or expired role binding"}
            if listing:
                if set(body) != {"token"}:
                    return 400, {"error": "expected token only"}
                self.listed.set()
                return {"tools": list(self.manifest.values())}
            name, args = body.get("tool"), body.get("args")
            if set(body) != {"token", "tool", "args"} or not isinstance(name, str):
                return 400, {"error": "expected token, tool and args object"}
            tool = self.manifest.get(name)
            if tool is None:
                return 403, {"error": "tool not granted to this step"}
            if not matches(tool["inputSchema"], args):
                return 400, {"error": "invalid tool arguments"}
            if not self.turn_open or self.pending is not None or self.calls >= MAX_TOOLS:
                return 403, {"error": "role not admitting this tool call"}
            future: Future = Future()
            self.pending = future
            self.queued = (name, args, future)
            self.calls += 1
        try:
            result = future.result(timeout=max(0, self.deadline - awake_clock()))
        except TimeoutError:
            return 403, {"error": "role binding expired"}
        with self.lock:
            if not self.open or not self.turn_open or self.expired():
                return 403, {"error": "role binding expired"}
            return result

    def service(self) -> None:
        with self.lock:
            queued, self.queued = self.queued, None
        if queued is None:
            return
        name, args, future = queued
        assert name in self.manifest, "Owner must not execute an ungranted role tool"
        self.check(full=True)
        try:
            if name == self.session.binding.submission_tool:
                if self.submitted:
                    result = {"ok": False, "diagnostics": ["only one submission per turn"], "final": True}
                else:
                    self.submitted = True
                    result = self.session.call(name, **args)
            else:
                result = self.session.call(name, **args)
            if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_RESULT:
                result = (400, {"error": "tool result exceeds the role transport budget"})
        except (ToolDenied, Unavailable):
            result = (403, {"error": "tool or evidence not granted to this step"})
        except Cancelled:
            raise
        except Exception as error:  # noqa: BLE001 - do not log raw errors or tool data
            log.warning("Unexpected Owner role tool error (%s)", type(error).__name__)
            # An Owner service may already have been invoked. Do not invite a repeat.
            raise Interrupted("Owner tool outcome could not be observed") from None
        self.check(full=True)  # still on the Activity thread, with the original deadline
        with self.lock:
            if not future.done() and self.open and self.turn_open and not self.expired():
                self.pending = None
                future.set_result(result)

    def begin_turn(self) -> None:
        with self.lock:
            self.submitted = False
            self.turn_open = True

    def end_turn(self) -> None:
        with self.lock:
            self.turn_open = False
            if self.pending is not None:
                raise Interrupted("pi settled with an unresolved tool call")

    def revoke(self) -> None:
        with self.lock:
            self.open = self.turn_open = False
            if self.pending is not None and not self.pending.done():
                self.pending.set_result((403, {"error": "role binding revoked"}))


class Rpc:
    """Strict LF JSONL, bounded pipes, no retained raw messages or stderr."""

    def __init__(self, process: subprocess.Popen, invocation: Invocation):
        self.process = process
        self.invocation = invocation
        self.buffer = bytearray()
        self.total_bytes = self.events = self.sequence = 0
        self.prompt_sent = False
        self.input = process.stdin.fileno()
        self.output = process.stdout.fileno()
        os.set_blocking(self.input, False)
        os.set_blocking(self.output, False)

    def send(self, kind: str, **data: Any) -> str:
        self.sequence += 1
        call_id = str(self.sequence)
        command = memoryview(json.dumps({"id": call_id, "type": kind, **data}).encode() + b"\n")
        try:
            while command:
                self.invocation.check()
                if not select.select([], [self.input], [], TICK)[1]:
                    continue
                before_prompt = kind == "prompt" and not self.prompt_sent
                if before_prompt:
                    self.invocation.check(full=True)
                sent = os.write(self.input, command)
                if before_prompt and sent > 0:
                    self.prompt_sent = True
                    record = self.invocation.session.context.get("role_prompt")
                    if record is not None:
                        record()
                command = command[sent:]
        except OSError:
            raise Interrupted("pi command pipe lost") from None
        return call_id

    def poll(self) -> dict[str, Any] | None:
        self.invocation.watch()
        self.invocation.service()
        split = self.buffer.find(b"\n")
        if split < 0:
            try:
                if not select.select([self.output], [], [], TICK)[0]:
                    return None
                chunk = os.read(self.output, 65536)
            except OSError:
                raise Interrupted("pi event pipe lost") from None
            if not chunk:
                raise Interrupted("pi event pipe closed before settlement")
            self.buffer.extend(chunk)
            self.total_bytes += len(chunk)
            split = self.buffer.find(b"\n")
        if self.total_bytes > MAX_STREAM or (len(self.buffer) if split < 0 else split) > MAX_LINE:
            raise Interrupted("pi event stream exceeded its byte budget")
        if split < 0:
            return None
        line = self.buffer[:split]
        del self.buffer[:split + 1]
        self.events += 1
        if self.events > MAX_EVENTS:
            raise Interrupted("pi event stream exceeded its event budget")
        try:
            record = json.loads(line.decode("utf-8"), parse_constant=_non_json)
        except (ValueError, RecursionError):
            raise Interrupted("malformed pi event") from None
        if not isinstance(record, dict) or not isinstance(record.get("type"), str):
            raise Interrupted("malformed pi event")
        return record

    def receive(self) -> dict[str, Any]:
        while (record := self.poll()) is None:
            pass
        return record

    def response(self, kind: str, call_id: str) -> dict[str, Any]:
        event = self.receive()
        if (event["type"] != "response" or event.get("id") != call_id or event.get("command") != kind
                or type(event.get("success")) is not bool):
            raise Interrupted("unexpected pi command response")
        return event

    def close(self, *, abort: bool) -> None:
        if abort:
            with contextlib.suppress(OSError):
                os.write(self.input, b'{"id":"shutdown","type":"abort"}\n')
        self.process.stdin.close()
        try:
            self.process.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait()
        finally:
            # Kill any same-group descendant that held the pipe after pi exited. Native pi owns
            # cleanup of its separately grouped MCP child; its stdin also closes with pi.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
            self.process.stdout.close()


def _non_json(value: str) -> Any:
    raise ValueError("non-JSON number")


def provider_failure(message: dict[str, Any]) -> str | None:
    """Classify a definite provider refusal without retaining provider text or headers."""
    text = message.get("errorMessage")
    if not isinstance(text, str):
        return None
    # pi 1.10.0 Codex SSE normally returns only error.message (or a friendly usage-limit
    # string), losing the HTTP status and code. Match definite refusals, not arbitrary errors.
    text = text[:4096].strip().lower()
    if re.match(r"(?:you have hit your chatgpt usage limit|rate limit (?:reached|exceeded)|"
                r"insufficient quota|(?:http\s+)?429\b)", text):
        return "pi provider limit reached"
    if re.match(r"(?:oauth refresh failed for openai-codex:|(?:your )?access token has expired|"
                r"no api key found|failed to extract accountid from token|invalid api key|(?:http\s+)?401\b)", text):
        return "pi provider credential unavailable"
    if re.match(r"(?:you do not have access\b|insufficient permissions\b|(?:http\s+)?403\b)", text):
        return "pi provider permission denied"
    if re.match(r"(?:the (?:requested )?model .{1,250} does not exist\b|"
                r"the ['`][^'`\r\n]+['`] model is not supported\b|model not found\b|(?:http\s+)?404\b)", text):
        return "pi provider model unavailable"
    if re.match(r"(?:your input exceeds the context window\b|this model's maximum context length\b|"
                r"context length exceeded\b)", text):
        return "pi provider context limit reached"
    if re.match(r"(?:(?:provider|service) unavailable\b|server overloaded\b|(?:http\s+)?503\b)", text):
        return "pi provider unavailable"
    return None


def _tool_name(name: str) -> str:
    return f"mcp__kos__{name}"


def _json_file(path: Path, value: Any) -> None:
    data = json.dumps(value, sort_keys=True).encode() + b"\n"
    if path.is_symlink():
        raise RoleUnavailable("pi generated settings and MCP config may not be links")
    if path.is_file() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        try:
            stream.write(data)
            stream.close()
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)


class PiRunner:
    """RPC supervision plus a per-invocation grant for the existing stdio MCP shim."""

    def __init__(self, *, node: Path, cli: Path, agent_dir: Path, auth_source: Path,
                 root: Path, owner_url: str = "", director_timeout_seconds: float = DIRECTOR_TIMEOUT_SECONDS):
        self.argv = [str(node.resolve()), str(cli.resolve())]
        self.agent_dir = agent_dir
        self.auth_source = auth_source
        self.root = root
        self.owner_url = owner_url
        self.director_timeout_seconds = director_timeout_seconds
        self._lock = threading.Lock()
        self._tokens: dict[str, Invocation] = {}
        self._live: dict[int, tuple[str, Invocation, Rpc, tempfile.TemporaryDirectory]] = {}

    def _brief(self, role: str) -> str:
        doc = json.loads((self.root / "config/roles.json").read_text())
        soul = doc["roles"][role]["soul"]
        return "\n\n".join((self.root / name).read_text(encoding="utf-8") for name in (doc["common"], soul))

    def runtime_pin(self) -> dict:
        return {"transport": "pi-rpc-mcp", "pi_version": PI_VERSION, "settings": SETTINGS,
                "files": {name: {"path": str(path), "digest": _digest(path.read_bytes()) if path.is_file() else None}
                          for name, path in zip(("node", "cli", "shim"), (*map(Path, self.argv), SHIM), strict=True)}}

    def brief_pin(self, role: str) -> str:
        return _digest(self._brief(role).encode())

    def identity(self, binding: RoleBinding) -> dict[str, Any]:
        try:
            brief_digest = self.brief_pin(binding.role)
            shim = SHIM.read_bytes()
        except (KeyError, ValueError, OSError):
            raise RoleUnavailable("pi role brief or MCP shim is unreadable") from None
        return {"profile": binding.profile, "model_route": binding.model_route, "thinking": binding.reasoning_effort,
                "executor": binding.executor,
                "transport": "pi-rpc-mcp", "pi_version": PI_VERSION,
                "soul_digest": brief_digest, "bridge_digest": _digest(shim)}

    def readiness(self) -> str:
        if not all(Path(path).is_file() for path in self.argv):
            return "pi_paths_missing"
        try:
            auth = self.agent_dir / "auth.json"
            if not auth.is_symlink() or auth.readlink() != self.auth_source or not auth.is_file():
                return "pi_login_link_missing"
            if self.agent_dir.is_symlink() or self.agent_dir.stat().st_mode & 0o077:
                return "pi_agent_dir_not_private"
        except OSError:
            return "pi_login_link_missing"
        return "configured"  # checks neither provider availability nor credentials

    def _prepare(self) -> None:
        status = self.readiness()
        if status != "configured":
            raise RoleUnavailable(status)
        if any((self.agent_dir / name).exists() or (self.agent_dir / name).is_symlink()
               for name in ("models.json", "SYSTEM.md", "APPEND_SYSTEM.md")):
            raise RoleUnavailable("unexpected model or prompt overrides in the pi agent directory")
        _json_file(self.agent_dir / "settings.json", SETTINGS)
        _json_file(self.agent_dir / "mcp.json", {"autoEnableCodemode": False, "mcpServers": {"kos": {
            "command": os.path.abspath(sys.executable), "args": ["-I", str(SHIM)], "exposure": "direct",
            "env": {"KOS_BINDING": "${KOS_BINDING}", "KOS_OWNER_URL": "${KOS_OWNER_URL}"},
        }}})

    def _tools(self, invocation: Invocation) -> str:
        return ",".join(_tool_name(name) for name in invocation.manifest)

    def _open(self, session: RoleSession) -> tuple[str, Invocation, Rpc, tempfile.TemporaryDirectory]:
        provider, slash, model = (session.binding.model_route or "").partition("/")
        effort = session.binding.reasoning_effort
        if not self.owner_url or not slash or provider != PROVIDER or not model or not effort:
            raise RoleUnavailable("pi Owner endpoint or exact role route/thinking is not configured")
        deadline = (awake_clock() + self.director_timeout_seconds if session.role == "director"
                    else session.context.get("role_deadline"))
        if deadline is None:
            raise RoleUnavailable("Work role requires an Activity deadline")
        inv = Invocation(session, deadline)
        if not inv.manifest or any(not re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in inv.manifest):
            raise RoleUnavailable("pi Owner tool allowlist is empty or invalid")
        token = secrets.token_urlsafe(32)
        scratch = None
        rpc = None
        try:
            inv.check(full=True)
            self._prepare()
            if INVOCATION_TMP.resolve().is_relative_to(self.root.resolve().parents[1]):
                raise RoleUnavailable("pi invocation cwd must be outside the checkout")
            scratch = tempfile.TemporaryDirectory(prefix="kos-role-", dir=INVOCATION_TMP)
            base = Path(scratch.name)
            cwd = base / "cwd"
            cwd.mkdir(mode=0o700)
            env = {"PATH": os.defpath, "HOME": str(base), "TMPDIR": str(base),
                   "XDG_CONFIG_HOME": str(base), "XDG_DATA_HOME": str(base), "XDG_CACHE_HOME": str(base)}
            # Check the same absolute Node/CLI pair before any RPC launch. No inherited PI_* or tokens.
            version = subprocess.run([*self.argv, "--offline", "--version"], cwd=cwd, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
                                     timeout=max(0.001, min(5, inv.deadline - awake_clock())))
            if version.returncode or version.stdout.strip() != PI_VERSION.encode():
                raise RoleUnavailable(f"KnowledgeOS requires pi {PI_VERSION}")
            inv.check(full=True)
            brief = self._brief(session.role).encode()
            identity = session.context.get("invocation")
            if identity is None:
                identity = session.context["invocation"] = self.identity(session.binding)
            if identity.get("soul_digest") != _digest(brief):
                raise RoleUnavailable("pi role brief changed before launch")
            brief_path = base / "role.md"
            mapping = "\n\nIn the instructions, the Owner tools use the `mcp__kos__` prefix in pi. "
            brief_path.write_bytes(brief + mapping.encode())
            with self._lock:
                self._tokens[token] = inv
            args = [*self.argv, "--mode", "rpc", "--no-session", "--agent-dir", str(self.agent_dir),
                    "--no-builtin-tools", "--tools", self._tools(inv), "--no-extensions", "--extension", "builtin:mcp",
                    "--no-skills", "--no-prompt-templates", "--no-context-files", "--no-themes", "--no-approve",
                    "--offline", "--system-prompt", str(brief_path), "--provider", provider, "--model", model,
                    "--thinking", effort]
            proc = subprocess.Popen(args, cwd=cwd, env={**env, "KOS_BINDING": token, "KOS_OWNER_URL": self.owner_url},
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            rpc = Rpc(proc, inv)
            info = rpc.response("get_state", rpc.send("get_state"))
            state = info.get("data") if info["success"] else None
            if (not isinstance(state, dict) or not isinstance(state.get("model"), dict)
                    or state["model"].get("provider") != provider or state["model"].get("id") != model
                    or state.get("thinkingLevel") != effort or state.get("sessionFile") is not None
                    or not isinstance(state.get("sessionId"), str) or not state["sessionId"]
                    or state.get("isStreaming") is not False or state.get("isCompacting") is not False
                    or state.get("autoCompactionEnabled") is not False or state.get("messageCount") != 0
                    or state.get("pendingMessageCount") != 0):
                raise RoleUnavailable("pi did not bind the expected idle in-memory model and thinking level")
            # This proves a list was requested through the scoped shim, not that tools are active inside pi.
            while not inv.listed.is_set():
                if rpc.poll() is not None:
                    raise Interrupted("unexpected pi event before the role prompt")
            return token, inv, rpc, scratch
        except Cancelled:
            self._close(token, inv, rpc, scratch, abort=True)
            raise
        except (OSError, ValueError, KeyError, subprocess.SubprocessError, Interrupted):
            self._close(token, inv, rpc, scratch, abort=False)
            raise RoleUnavailable("pi could not prepare the bound session") from None
        except BaseException:
            self._close(token, inv, rpc, scratch, abort=False)
            raise

    def _close(self, token: str, inv: Invocation, rpc: Rpc | None,
               scratch: tempfile.TemporaryDirectory | None, *, abort: bool) -> None:
        inv.revoke()
        with self._lock:
            self._tokens.pop(token, None)
        try:
            if rpc is not None:
                rpc.close(abort=abort)
        finally:
            if scratch is not None:
                scratch.cleanup()

    def role_tools(self, body: dict[str, Any], *, listing: bool) -> Any:
        token = body.get("token")
        with self._lock:
            inv = self._tokens.get(token) if isinstance(token, str) else None
        if inv is None:
            return 403, {"error": "invalid or expired role binding"}
        return inv.response(body, listing=listing)

    def invoke(self, session: RoleSession) -> None:
        with self._lock:
            live = self._live.pop(id(session), None)
        token, inv, rpc, scratch = live or self._open(session)
        keep, clean, cancelled = False, False, False
        rpc.prompt_sent = False
        try:
            inv.check(full=True)
            inv.begin_turn()
            if live:
                reason = "\n".join(session.corrective)[:500]
                prompt = "Correct the invalid or missing submission in the same bound step:\n" + reason
            else:
                prompt = (f"Perform your bound {session.role} step. Read the context/view tool and feedback first. "
                          f"Submit with {_tool_name(session.binding.submission_tool)}. Prose is not a submission.")
            self._turn(inv, rpc, prompt)
            clean = True
            keep = not live and not session.accepted and not session.failed
        except Cancelled:
            cancelled = True
            raise
        except Interrupted as error:
            if rpc.prompt_sent:
                raise RoleOutcomeUnknown(f"{error}; prompt not repeated") from None
            raise RoleUnavailable(f"{error}; prompt not sent") from None
        finally:
            if keep:
                with self._lock:
                    self._live[id(session)] = token, inv, rpc, scratch
            else:
                self._close(token, inv, rpc, scratch, abort=cancelled or (rpc.prompt_sent and not clean))

    @staticmethod
    def _turn(inv: Invocation, rpc: Rpc, prompt: str) -> None:
        session = inv.session
        outcome = session.context["invocation"]
        usage = outcome.setdefault("usage", {"observed": dict.fromkeys(USAGE_FIELDS, 0), "complete": False})
        accounted = usage["complete"] or "turns" not in outcome
        usage["complete"] = False
        outcome["turns"] = outcome.get("turns", 0) + 1
        calls_before = inv.calls
        ack = rpc.response("prompt", rpc.send("prompt", message=prompt))
        if not ack["success"]:
            if inv.calls == calls_before:
                raise RoleUnavailable("pi rejected the prompt before acceptance")
            raise Interrupted("pi prompt rejection contradicted tool dispatch")
        if ack.get("data") != {"disposition": "started"}:
            raise Interrupted("pi did not acknowledge a started turn")
        if rpc.receive()["type"] != "agent_start":
            raise Interrupted("expected pi agent_start")
        last: dict[str, Any] | None = None
        assistant_open, ended = False, False
        tools: dict[str, str] = {}
        allowed = {_tool_name(name) for name in inv.manifest}
        while True:
            event = rpc.receive()
            kind = event["type"]
            if kind == "agent_settled":
                if not ended or event.get("aborted") is not False or last is None or tools:
                    raise Interrupted("pi turn was not cleanly settled")
                inv.end_turn()
                inv.check(full=True)
                stop = last.get("stopReason")
                if stop == "error":
                    if failure := provider_failure(last):
                        outcome["failure"] = failure
                        if hint := re.fullmatch(r"You have hit your ChatGPT usage limit(?: \([^\r\n)]{1,48}\))?\. "
                                               r"Try again in ~([0-9]{1,5}) min\.", last["errorMessage"]):
                            outcome["approximate_reset_minutes"] = int(hint[1])
                        raise RoleUnavailable(failure)
                    raise Interrupted("pi provider outcome could not be determined")
                if stop == "length":
                    raise RoleUnavailable("pi output limit reached")
                if stop != "stop":
                    raise Interrupted("pi did not report a completed assistant stop")
                usage["complete"] = accounted
                return
            if ended:
                raise Interrupted("unexpected pi event after agent_end")
            if kind == "agent_end":
                if event.get("willRetry") is not False or last is None or assistant_open or tools:
                    raise Interrupted("pi agent_end did not close the turn without retry")
                ended = True
            elif kind in ("message_start", "message_end"):
                msg = event.get("message")
                if not isinstance(msg, dict) or msg.get("role") not in ("system", "user", "assistant", "toolResult"):
                    raise Interrupted("malformed pi message event")
                if msg["role"] != "assistant":
                    continue
                if kind == "message_start":
                    if assistant_open:
                        raise Interrupted("overlapping pi assistant messages")
                    assistant_open = True
                    continue
                if not assistant_open:
                    raise Interrupted("pi assistant message ended before start")
                assistant_open = False
                last = {"stopReason": msg.get("stopReason"), "errorMessage": msg.get("errorMessage")}
                counters = msg.get("usage")
                if (last["stopReason"] in ("stop", "toolUse") and isinstance(counters, dict)
                        and all(type(counters.get(k)) is int and 0 <= counters[k] <= 10**9 for k in USAGE_FIELDS)):
                    for key in USAGE_FIELDS:
                        usage["observed"][key] += counters[key]
                else:
                    accounted = False
            elif kind in ("tool_execution_start", "tool_execution_update", "tool_execution_end"):
                call, name = event.get("toolCallId"), event.get("toolName")
                if not isinstance(call, str) or not isinstance(name, str):
                    raise Interrupted("malformed pi tool event")
                if kind == "tool_execution_start" and call not in tools:
                    tools[call] = name
                elif kind == "tool_execution_update" and tools.get(call) == name:
                    pass
                elif kind == "tool_execution_end" and tools.get(call) == name:
                    tools.pop(call)
                    # pi reports start/end even for unknown tools. Actual Owner execution
                    # is bounded by Invocation's checked manifest, not by these events.
                    result = event.get("result")
                    if event.get("isError") is True and name in allowed:
                        content = result.get("content") if isinstance(result, dict) else None
                        details = result.get("details") if isinstance(result, dict) else None
                        if (isinstance(content, list) and any(isinstance(item, dict) and item.get("text") == LOST
                                                             for item in content)) or (
                            "durationMs" in event and (not isinstance(details, dict) or details.get("server") != "kos")
                        ):
                            # The tool ran but pi did not receive a definite Owner response. A
                            # pre-dispatch validation error has no duration and is correctable.
                            raise Interrupted("Owner tool transport lost")
                else:
                    raise Interrupted("out-of-order pi tool event")
            elif kind == "message_update":
                if not assistant_open or not isinstance(event.get("assistantMessageEvent"), dict):
                    raise Interrupted("out-of-order pi streaming message")
            elif kind not in ("turn_start", "turn_end"):
                # Retry, compaction, unexpected prompts/commands and extension UI are not allowed.
                raise Interrupted("unexpected pi event in role turn")


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def from_config(config: OwnerConfig) -> PiRunner | None:
    settings = config.settings.get("pi")
    if settings is None:
        return None
    if (not isinstance(settings, dict) or settings.keys() - {"node", "cli", "director_timeout_seconds"}
            or any(not isinstance(path := settings.get(key), str) or not Path(path).is_absolute()
                   for key in ("node", "cli"))):
        raise ConfigError("settings.pi requires absolute node and cli paths")
    timeout = settings.get("director_timeout_seconds", DIRECTOR_TIMEOUT_SECONDS)
    if type(timeout) not in (int, float) or not 0 < timeout < math.inf:
        raise ConfigError("settings.pi.director_timeout_seconds must be positive and finite")
    directory = config.root.parents[1] / "Runtimes/knowledgeos/harness/pi"
    if any(directory.resolve().is_relative_to(path) or INVOCATION_TMP.resolve().is_relative_to(path)
           for path in (config.vault, config.state)):
        raise ConfigError("pi agent and invocation directories must be outside Vault and State")
    return PiRunner(node=Path(settings["node"]), cli=Path(settings["cli"]), agent_dir=directory,
                    auth_source=Path.home() / ".pi/agent/auth.json", root=config.root, owner_url=config.endpoint,
                    director_timeout_seconds=timeout)
