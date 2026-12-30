"""Interactive herdr-core (hc) client and reconcile-before-launch node runner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from operationkit.canonical import canonical
from operationkit.limits import Decision
from temporalio import activity

from productforge import executors as pf_executors, work_records
from productforge import provider_slots as pf_slots
from productforge.pane_names import make_pane_name
from productforge.schemas import load_and_validate_result
from productforge.terms import Terms

logger = logging.getLogger("productforge.hc_client")

HC_WAIT_TIMEOUT_SECS = 20
MAX_WAIT_ITERATIONS = 30  # up to ~10 minutes per turn (30 * 20s)
TRUST_SETTLE_DELAY_SECS = 0.5
SEND_SETTLE_SECS = 180  # how long a starting pane may refuse input before the launch fails
SEND_RETRY_SECS = 3.0
USAGE_POLL_TICKS = 12  # slot polls between usage checks while earlier turns finish
CONNECTION_PAUSES = (30, 60, 120, 240, 300, 300, 300, 300)  # seconds before each new try; about 30 minutes in all
CONNECTION_BEAT_SECS = 10  # heartbeat interval of a pause, well inside the Activity heartbeat timeout
CONNECTION_NEW_OUTAGE_SECS = 600  # a turn that ran this long had its connection back


class ProviderLimitError(RuntimeError):
    """The provider explicitly reported that this turn hit a usage limit."""

    def __init__(self, detail: str, reset: timedelta | None = None):
        self.reset = reset  # time until the provider says it is available again
        super().__init__(detail)


class PaneFinishedWithoutResult(RuntimeError):
    """The pane is known to have finished and did not publish a result file."""


class ProviderConnectionLost(PaneFinishedWithoutResult):
    """The provider could not be reached for the whole wait; the pane is closed."""


class PaneOutputError(RuntimeError):
    def __init__(self, node: str, pane: str, validation_error: str):
        self.validation_error = validation_error
        super().__init__(f"Node {node} (pane={pane}) failed schema validation after corrective prompt: {validation_error}")


_LIMIT_KINDS = {"rate_limit", "rate_limit_error", "usage_limit", "quota_exceeded"}
_LIMIT_PREFIX = re.compile(r"^(?:✗\s*|(?:api )?error:\s*)+", re.IGNORECASE)
_CLAUDE_LIMIT = re.compile(r"you've hit your (?:(?:session|usage|monthly spend|5-hour) )?limit\b", re.IGNORECASE)
_LIMIT_MESSAGE = re.compile(r"(?:you have hit your chatgpt usage limit|(?:usage|rate) limit reached"
                            r"|individual quota reached)\b", re.IGNORECASE)
_LIMIT_RESET = re.compile(r"\bresets in (?=\d)(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)
_CODEX_LIMIT = re.compile(r"^(?:✗\s*)?error:\s*codex error:.*(?<![a-z0-9])(?:(?:usage|rate)[ _-]+limit|quota)"
                          r"(?![a-z0-9])", re.IGNORECASE)
_TOOL_RESULT_TAG = re.compile(r"<(/?)tool[-_](?:results?|output)\b[^>]*>", re.IGNORECASE)


def _limit_message(text: str) -> bool:
    tool_depth = 0
    tool_indent = None
    fence = ""
    for raw in text.expandtabs().splitlines():
        line = raw.strip()
        if not line:
            continue
        indent = len(raw) - len(raw.lstrip())
        if line.startswith("⎿") or (tool_indent is not None and indent > tool_indent):
            if line.startswith("⎿"):
                tool_indent = indent
                line = line[1:].lstrip()
            # Known Claude diagnostics can appear under the gutter; generic
            # errors and other providers' diagnostics cannot be trusted here.
            if not tool_depth and not fence and _CLAUDE_LIMIT.match(_LIMIT_PREFIX.sub("", line)):
                return True
            continue
        tool_indent = None
        if not tool_depth and line.startswith(("```", "~~~")):
            if not fence:
                fence = line[:3]
            elif line.startswith(fence):
                fence = ""
            continue
        if fence:
            continue
        tags = list(_TOOL_RESULT_TAG.finditer(line))
        if tags:
            for tag in tags:
                if not tag[0].endswith("/>"):
                    tool_depth = max(0, tool_depth + (-1 if tag[1] else 1))
            continue
        if not tool_depth:
            diagnostic = _LIMIT_PREFIX.sub("", line)
            if _CLAUDE_LIMIT.match(diagnostic) or _LIMIT_MESSAGE.match(diagnostic) or _CODEX_LIMIT.match(line):
                return True
    return False


def _limit_status(info: dict, screen: str = "") -> bool:
    status = normalize_status(info)
    return (status.kind.lower().replace("-", "_") in _LIMIT_KINDS
            or _limit_message(status.msg) or _limit_message(screen))


def _limit_reset(text: str) -> timedelta | None:
    if match := _LIMIT_RESET.search(text):
        days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
        return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds) or None
    return None


# hc reports a failed turn as `error` with the harness's own words and no error kind, so the words decide.
_CONNECTION_ERROR = re.compile(
    r"fetch failed|getaddrinfo|\b(?:EAI_AGAIN|ENOTFOUND|ECONNRESET|ECONNREFUSED|ECONNABORTED|ETIMEDOUT|EPIPE|ENETUNREACH|EHOSTUNREACH|ENETDOWN|ERR_PROXY_TUNNEL|ConnectionRefused)\b"
    r"|^\s*terminated\W*$|websocket (?:closed|error)|upstream connect|reset before headers|ended without|unable to connect|no internet"
    r"|dial tcp|no such host|network (?:is unreachable|error)|socket hang up|other side closed|stream disconnected"
    r"|connection (?:error|refused|reset|closed|lost|timed out)|check your internet|\btime(?:d[ -]?|-)?out\b"
    r"|overloaded|high traffic|(?:service|temporarily) unavailable|bad gateway|internal server error"
    r"|(?:^|error:? |status(?: code)? |http )5\d\d\b", re.IGNORECASE)
_NOT_CONNECTION = re.compile(r"certificate|\bssl\b|\blog ?in\b|\bsign(?:ed)? ?in\b|unauthori[sz]ed|(?:^|error:? )4\d\d\b", re.IGNORECASE)


def _connection_lost(info: dict) -> bool:
    """True when a live pane's turn ended because the provider could not be reached or was overloaded."""
    status = normalize_status(info)
    return (info.get("state") == "live" and status.state == "error" and not _limit_status(info)
            and bool(_CONNECTION_ERROR.search(status.msg)) and not _NOT_CONNECTION.search(status.msg))


@dataclass(frozen=True)
class PaneStatus:
    """Normalized representation of `hc get --json` status object."""

    app: str = ""
    state: str | None = None
    kind: str = ""
    msg: str = ""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _heartbeat(payload: dict[str, Any]) -> None:
    """Emit a Temporal Activity heartbeat when running inside an Activity."""
    if activity.in_activity():
        activity.heartbeat(payload)


def _activity_attempt() -> int:
    if activity.in_activity():
        return activity.info().attempt
    return 1


def normalize_status(info: dict[str, Any] | None) -> PaneStatus:
    """Normalize `hc get --json` status into a structured PaneStatus.

    In herdr-core, `status` is either `None` or an object
    `{"app": ..., "state": ..., "kind": ..., "msg": ...}`.
    """
    if not info:
        return PaneStatus()
    st = info.get("status")
    if isinstance(st, dict):
        raw_state = st.get("state")
        return PaneStatus(
            app=str(st.get("app") or ""),
            state=str(raw_state) if raw_state is not None else None,
            kind=str(st.get("kind") or ""),
            msg=str(st.get("msg") or ""),
        )
    if isinstance(st, str):
        return PaneStatus(
            app="",
            state=st,
            kind=str(info.get("blocked_kind") or info.get("kind") or ""),
            msg=str(info.get("msg") or ""),
        )
    return PaneStatus()


def append_launch_log(
    log_path: Path,
    *,
    pane: str,
    attempt: int,
    workflow_id: str,
    node: str,
    round_num: int,
    role: str,
    command: list[str],
    cwd: Path,
    terms: str,
    address: str | None = None,
    executor: str | None = None,
) -> None:
    """Append one JSONL record whenever a provider pane is launched."""
    entry = {
        "ts": _utc_now(),
        "pane": pane,
        "attempt": attempt,
        "workflow_id": workflow_id,
        "node": node,
        "round": round_num,
        "role": role,
        "executor": executor,
        "command": command,
        "cwd": str(cwd),
        "address": address,
        "terms": terms,
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


class HcClient:
    """Thin async wrapper around the `hc` CLI."""

    async def exec_hc(self, *args: str) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "hc",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        return (
            proc.returncode or 0,
            stdout_b.decode("utf-8", errors="replace"),
            stderr_b.decode("utf-8", errors="replace"),
        )

    @staticmethod
    def _parse_json_maybe(text: str) -> dict[str, Any]:
        stripped = text.strip()
        if not stripped:
            return {}
        try:
            data = json.loads(stripped)
            return data if isinstance(data, dict) else {"value": data}
        except json.JSONDecodeError:
            return {"raw": stripped}

    async def get(self, pane: str) -> dict[str, Any] | None:
        code, out, err = await self.exec_hc("get", "--json", pane)
        if code == 3:  # not_found
            return None
        if code != 0:
            parsed_err = self._parse_json_maybe(err)
            if parsed_err.get("error", {}).get("kind") == "not_found":
                return None
            raise RuntimeError(f"hc get {pane} failed (exit={code}): {err or out}")
        return self._parse_json_maybe(out)

    async def prepare_launch(self, launch: pf_executors.Launch, cwd: Path) -> None:
        """Write the role brief and harness files a launch needs and trust its folder (idempotent)."""
        pf_executors.materialize(launch)
        pf_executors.trust_workspace(launch, cwd)
        if idle := pf_executors.unused_terms(launch):
            commands = await self._live_commands()
            for folder in idle:
                if not any(folder.name in command for command in commands):
                    pf_executors.remove_terms(folder)

    async def _live_commands(self) -> list[str]:
        """The command lines of every live terminal; they name the brief or agent file a pane uses."""
        code, out, err = await self.exec_hc("ls", "--json")
        if code != 0:
            raise RuntimeError(f"hc ls failed (exit={code}): {err.strip()}")
        rows = [await self.get(row["address"]) for row in json.loads(out)["terminals"] if row.get("state") == "live"]
        return [" ".join(row["argv"]) for row in rows if row]

    async def run_bg(
        self, name: str, cwd: Path, command: list[str]
    ) -> dict[str, Any]:
        """Launch an interactive pane with `--` strictly before the provider command."""
        if not command:
            raise ValueError("Provider command must be non-empty")
        code, out, err = await self.exec_hc(
            "run",
            "--json",
            "--bg",
            "--no-notify",
            "--outlive-parent",
            "--name",
            name,
            "--cwd",
            str(cwd),
            "--",
            *command,
        )
        if code != 0:
            raise RuntimeError(f"hc run {name} failed (exit={code}): {err or out}")
        return self._parse_json_maybe(out)

    async def wait(
        self, pane: str, timeout: int = HC_WAIT_TIMEOUT_SECS
    ) -> tuple[int, dict[str, Any]]:
        code, out, err = await self.exec_hc(
            "wait", "--json", pane, "--timeout", str(timeout)
        )
        payload = self._parse_json_maybe(out if out.strip() else err)
        return code, payload

    async def send(
        self,
        pane: str,
        text: str,
        *,
        wait: bool = False,
        timeout: int = HC_WAIT_TIMEOUT_SECS,
    ) -> tuple[int, dict[str, Any]]:
        args = ["send", "--json"]
        if wait:
            args.extend(["--wait", "--timeout", str(timeout)])
        args.extend([pane, text])
        code, out, err = await self.exec_hc(*args)
        payload = self._parse_json_maybe(out if out.strip() else err)
        return code, payload

    async def read(self, pane: str, lines: int = 0) -> str:
        code, out, err = await self.exec_hc("read", "--lines", str(lines), pane)
        if code != 0:
            return f"[hc read failed exit={code}: {err.strip()}]"
        return out

    async def keys(self, pane: str, *key_names: str) -> None:
        code, out, err = await self.exec_hc("keys", pane, *key_names)
        if code != 0:
            raise RuntimeError(
                f"hc keys {pane} {key_names} failed (exit={code}): {err or out}"
            )

    async def kill(self, pane: str) -> None:
        code, out, err = await self.exec_hc("kill", pane)
        if code not in (0, 3, 11):  # ok, not_found, already finished
            logger.warning("hc kill %s returned exit=%s: %s", pane, code, err or out)

    async def rm(self, pane: str) -> None:
        code, out, err = await self.exec_hc("rm", pane)
        if code not in (0, 3):  # ok, not_found
            logger.warning("hc rm %s returned exit=%s: %s", pane, code, err or out)


def classify_trust_dialog(status: PaneStatus, screen: str) -> list[str] | None:
    """Inspect a blocked pane's normalized status and visible screen for a trust dialog.

    Returns the key sequence to accept it, or None when blocked on an unknown/non-trust prompt.
    """
    low = screen.lower()
    msg_low = status.msg.lower()
    kind_low = status.kind.lower()

    # Claude bypass-permissions confirmation puts "No, exit" first and "Yes, I accept" second.
    if "bypass permissions" in low and "yes, i accept" in low and "no, exit" in low:
        return ["down", "enter"]

    # Claude's trust check also lists "No, exit" before "Yes, I trust this folder" (or "repository");
    # Enter alone would choose No and end the session.
    if "no, exit" in low and "yes, i trust this" in low and (
        low.index("no, exit") < low.index("yes, i trust this")
    ):
        return ["down", "enter"]

    trust_markers = (
        "trust",
        "workspace",
        "folder",
        "directory",
        "yes, proceed",
        "yes, i trust",
        "allow",
    )
    if any(marker in low for marker in trust_markers) or any(
        marker in msg_low for marker in ("trust", "folder", "workspace")
    ):
        return ["enter"]

    if kind_low == "permission" and (
        "enter" in low or "continue" in low or "yes" in low
    ):
        return ["enter"]
    return None


def _extract_reason(res: dict[str, Any] | None) -> str | None:
    """Extract wait/send reason from hc JSON output (flat or nested)."""
    if not isinstance(res, dict):
        return None
    if res.get("reason"):
        return str(res["reason"])
    wait_obj = res.get("wait")
    if isinstance(wait_obj, dict) and wait_obj.get("reason"):
        return str(wait_obj["reason"])
    err_obj = res.get("error")
    if isinstance(err_obj, dict) and err_obj.get("kind"):
        return str(err_obj["kind"])
    return None


async def cleanup_pane(hc: HcClient, pane: str) -> None:
    """Kill (if live) and remove a pane so no orphans remain."""
    info = await hc.get(pane)
    if info is None:
        return
    if info.get("state") == "live":
        await hc.kill(pane)
    await hc.rm(pane)


async def _connection_pause(pane: str, seconds: float) -> None:
    while seconds > 0:
        _heartbeat({"pane": pane, "stage": "connection_wait", "left": seconds})
        await asyncio.sleep(min(seconds, CONNECTION_BEAT_SECS))
        seconds -= CONNECTION_BEAT_SECS


async def _with_heartbeat(check: Awaitable[Any], pane: str) -> Any:
    task = asyncio.ensure_future(check)
    try:
        while not (await asyncio.wait({task}, timeout=5))[0]:
            _heartbeat({"pane": pane, "stage": "usage_check"})
        return task.result()
    finally:
        task.cancel()


async def acquire_provider_slot(
    hc: HcClient,
    harness: str,
    max_panes: int,
    pane: str,
    *,
    root: Path | None = None,
    poll: float = pf_slots.SLOT_POLL_SECS,
    owner: dict[str, Any] | None = None,
) -> None:
    """Wait (heartbeating) until `pane` holds a per-harness provider slot.

    Waiting is technical: it is never an error, never retried and never counted against a
    review budget. Cancellation of the Activity ends the wait.
    """
    started = asyncio.get_running_loop().time()
    while True:
        _heartbeat({"pane": pane, "stage": "slot_wait", "harness": harness})
        if await pf_slots.try_acquire_slot(hc, harness, max_panes, pane, root=root, owner=owner):
            logger.info("Provider slot acquired harness=%s pane=%s", harness, pane)
            return
        logger.info(
            "Provider slots for %s are full (max_panes=%d); pane=%s waits (%.0fs so far)",
            harness,
            max_panes,
            pane,
            asyncio.get_running_loop().time() - started,
        )
        await asyncio.sleep(poll)


async def _wait_for_pane_ready(
    hc: HcClient,
    pane: str,
    *,
    stage: str,
    allow_trust_accept: bool = True,
    detect_limit: bool = False,
    wait_timeout: int = HC_WAIT_TIMEOUT_SECS,
    max_iterations: int = MAX_WAIT_ITERATIONS,
    trust_settle_delay: float = TRUST_SETTLE_DELAY_SECS,
) -> dict[str, Any]:
    """Wait using `hc wait <pane> --timeout 20` with heartbeats until pane settles.

    Relies strictly on hc status/state (never guesses status from screen text).
    Reads the visible screen only when hc reports status.state == 'blocked'.
    """
    trust_accepts = 0
    last_blocked_ms: int | None = None
    blocked_wait_tries = 0

    for iteration in range(1, max_iterations * 2 + 1):
        _heartbeat({"pane": pane, "stage": stage, "iteration": iteration})
        code, wait_res = await hc.wait(pane, timeout=wait_timeout)
        info = await hc.get(pane)
        status = normalize_status(info)
        _heartbeat(
            {
                "pane": pane,
                "stage": stage,
                "iteration": iteration,
                "wait_code": code,
                "state": info.get("state") if info else "missing",
                "status_state": status.state,
                "turn": info.get("turn") if info else None,
            }
        )
        if info is None:
            raise RuntimeError(f"Pane {pane} disappeared while waiting ({stage})")

        pane_state = info.get("state")
        status_ms = info.get("status_ms")
        reason = _extract_reason(wait_res)
        logger.info(
            "wait pane=%s stage=%s iter=%d code=%d reason=%s state=%s status=%s turn=%s",
            pane,
            stage,
            iteration,
            code,
            reason,
            pane_state,
            status,
            info.get("turn"),
        )

        if pane_state == "finished":
            return info

        if status.state == "blocked":
            if (
                last_blocked_ms is not None
                and status_ms == last_blocked_ms
                and blocked_wait_tries < 10
            ):
                blocked_wait_tries += 1
                if trust_settle_delay > 0:
                    await asyncio.sleep(trust_settle_delay)
                continue
            blocked_wait_tries = 0
            screen = await hc.read(pane, lines=0)
            if detect_limit and _limit_status(info, screen):
                return {**info, "provider_limit": True}
            logger.info(
                "pane=%s blocked (status=%s status_ms=%s); screen snippet=%r",
                pane,
                status,
                status_ms,
                screen[:400],
            )
            if allow_trust_accept and trust_accepts < 3:
                keys = classify_trust_dialog(status, screen)
                if keys is not None:
                    trust_accepts += 1
                    last_blocked_ms = status_ms
                    logger.info("Accepting trust dialog on %s with keys=%s", pane, keys)
                    await hc.keys(pane, *keys)
                    continue
            raise RuntimeError(
                f"Pane {pane} is blocked on non-trust prompt ({stage}); screen:\n{screen[:600]}"
            )

        last_blocked_ms = None
        blocked_wait_tries = 0

        if status.state == "working":
            continue

        if status.state in ("idle", "done", "error"):
            return info

        if reason in ("timeout", "message"):
            continue

        if status.state is None and pane_state == "live":
            continue

    raise TimeoutError(
        f"Pane {pane} did not settle within {max_iterations * wait_timeout}s ({stage})"
    )


async def _send_when_settled(hc: HcClient, pane: str, text: str, *, stage: str, timeout: int) -> tuple[int, dict[str, Any]]:
    """Send once the pane accepts input.

    hc refuses while a starting program still draws, such as an animated welcome screen, and confirms that it
    typed nothing. Only that refusal is safe to repeat.
    """
    deadline = asyncio.get_running_loop().time() + SEND_SETTLE_SECS
    while True:
        code, result = await hc.send(pane, text, wait=True, timeout=timeout)
        error = result.get("error")
        refused = isinstance(error, dict) and error.get("kind") == "unavailable" and "nothing was typed" in str(error.get("hint"))
        if code == 0 or not refused or asyncio.get_running_loop().time() >= deadline:
            return code, result
        _heartbeat({"pane": pane, "stage": f"{stage}:starting"})
        logger.info("pane=%s is still starting; sending again (%s)", pane, stage)
        await asyncio.sleep(SEND_RETRY_SECS)


async def _send_prompt_and_wait(
    hc: HcClient,
    pane: str,
    prompt_line: str,
    *,
    stage: str,
    detect_limit: bool = False,
    wait_timeout: int = HC_WAIT_TIMEOUT_SECS,
    trust_settle_delay: float = TRUST_SETTLE_DELAY_SECS,
) -> dict[str, Any]:
    """Send a one-line trigger via `hc send --wait --timeout 20` and loop `hc wait`."""
    _heartbeat({"pane": pane, "stage": f"{stage}:send"})
    logger.info("sending pane=%s stage=%s timeout=%d", pane, stage, wait_timeout)
    code, send_res = await _send_when_settled(hc, pane, prompt_line, stage=stage, timeout=wait_timeout)
    info = await hc.get(pane)
    reason = _extract_reason(send_res)
    if info is None:
        raise RuntimeError(f"Pane {pane} disappeared after hc send ({stage})")

    status = normalize_status(info)
    logger.info(
        "send pane=%s stage=%s code=%d reason=%s state=%s status=%s turn=%s",
        pane,
        stage,
        code,
        reason,
        info.get("state"),
        status,
        info.get("turn"),
    )

    if code == 9 or status.state == "blocked":
        screen = await hc.read(pane, lines=0)
        if detect_limit and _limit_status(info, screen):
            return {**info, "provider_limit": True}
        keys = classify_trust_dialog(status, screen)
        if keys is not None:
            logger.info("Pane %s blocked on send; accepting trust dialog with %s", pane, keys)
            await hc.keys(pane, *keys)
            await _wait_for_pane_ready(
                hc,
                pane,
                stage=f"{stage}:post_trust",
                detect_limit=detect_limit,
                wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )
            _heartbeat({"pane": pane, "stage": f"{stage}:resend"})
            code, send_res = await _send_when_settled(hc, pane, prompt_line, stage=stage, timeout=wait_timeout)
            info = await hc.get(pane)
            reason = _extract_reason(send_res)
            if info is None:
                raise RuntimeError(f"Pane {pane} disappeared after trust retry ({stage})")
            status = normalize_status(info)
        else:
            raise RuntimeError(
                f"Pane {pane} blocked on non-trust prompt during send ({stage}); screen:\n{screen[:600]}"
            )

    if detect_limit and (_limit_status(info) or info.get("state") == "finished" or status.state == "error"):
        return info

    if (
        code != 0
        and reason not in ("timeout", "not_started", "message")
        and not (code == 124 and status.state == "working")
    ):
        if detect_limit and _limit_status(info, await hc.read(pane, lines=0)):
            return {**info, "provider_limit": True}
        raise RuntimeError(
            f"hc send failed on {pane} (exit={code}): {json.dumps(send_res)}"
        )

    if info.get("state") == "finished":
        return info

    if status.state in ("working", "blocked", None) or reason in ("timeout", "message"):
        return await _wait_for_pane_ready(
            hc,
            pane,
            stage=f"{stage}:wait",
            detect_limit=detect_limit,
            wait_timeout=wait_timeout,
            trust_settle_delay=trust_settle_delay,
        )

    if reason == "not_started":
        logger.warning("hc send --wait reported not_started on %s (info=%s)", pane, info)
        if status.state == "working":
            return await _wait_for_pane_ready(
                hc,
                pane,
                stage=f"{stage}:not_started_wait",
                detect_limit=detect_limit,
                wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )

    return info


async def run_interactive_node(
    role: str,
    node: str,
    prompt: str,
    result_path: str | Path,
    *,
    workflow_id: str,
    round_num: int,
    cwd: str | Path,
    run_dir: str | Path,
    terms: Terms,
    project: str | None = None,
    expected_digest: str | None = None,
    hc: HcClient | None = None,
    command: list[str] | None = None,
    harness: str | None = None,
    executor_ref: str | None = None,
    role_bindings: pf_executors.RoleBindings | None = None,
    wait_timeout: int = HC_WAIT_TIMEOUT_SECS,
    trust_settle_delay: float = TRUST_SETTLE_DELAY_SECS,
    check_files: bool | None = None,
    correct_draft: bool = False,
    allow_correction: bool = True,
    relaunch_limited: bool = False,
    turn_usage: Callable[[int], Awaitable[Decision]] | None = None,
    slot: bool = False,
    slot_root: Path | None = None,
    slot_poll: float = pf_slots.SLOT_POLL_SECS,
) -> dict[str, Any]:
    """Run one interactive provider node via hc with reconcile-before-launch semantics.

    Protocol:
    1. Deterministic 32-char pane name from (workflow_id, node, round_num).
    2. Write full prompt to <run_dir>/prompts/<node>_r<round>.md.
    3. Reconcile before launch:
       - valid result file already present -> cleanup pane if any, adopt without launching;
       - pane already live -> reattach and wait (send trigger only if turn==0 and no result);
       - otherwise -> remove stale finished pane if any, launch via `hc run --bg --no-notify --outlive-parent -- <cmd>`.
    4. Drive with one-line trigger and `hc wait --timeout 20` heartbeat loop. After a lost connection, wait and
       ask the same session to go on; this uses up no corrective prompt.
    5. Validate result JSON against node schema; send at most ONE corrective prompt on invalid output.
    6. `hc kill` + `hc rm` the pane after a valid result.

    `terms` go into the system instructions, never into the prompt. A finished result or live pane
    launched with another version of the terms is dropped, not adopted.

    Optional capacity and scope (callers without them behave exactly as before):

    - `check_files`: validate a whole-spec writer's files against `cwd` while the pane can still
      take a correction. Default: on for nodes named `outline*` / `detail*`; per-feature nodes
      pass False because the trusted commit Activity decides their scope violations.
    - `correct_draft`: allow a corrective turn to fix writer draft files as well as the result.
    - `relaunch_limited`: after a usage limit, let the next Activity attempt launch the node again
      instead of repeating the refusal; the caller schedules that attempt after the reset.
    - `turn_usage`: decide just before a launch, given the number of turns ahead, whether usage leaves room.
      Without room the node waits for the turns ahead, or raises `ProviderLimitError` with the reset.
    - `slot`: hold one per-harness provider slot (`max_panes` from the registry) from before
      launch until the pane is cleaned up; a live pane holding a lease counts as occupied and
      is re-adopted on reconcile. Waiting for a slot heartbeats and is not a failure.
    """
    launch = None
    if command is None:
        if executor_ref is not None:
            launch = pf_executors.resolve_admitted(role, executor_ref, role_bindings=role_bindings or {},
                                                   harness=harness, root=slot_root, terms=terms)
        else:
            launch = pf_executors.resolve(role, harness, terms=terms)
    resolved_cmd = list(command) if command is not None else list(launch.argv)
    hc_client = hc or HcClient()
    attempt = _activity_attempt()

    cwd_p = Path(cwd)
    run_dir_p = Path(run_dir)
    result_p = Path(result_path)
    prompt_dir = run_dir_p / "prompts"
    launch_log = run_dir_p / "launches.jsonl"

    run_dir_p.mkdir(parents=True, exist_ok=True)
    result_p.parent.mkdir(parents=True, exist_ok=True)
    prompt_dir.mkdir(parents=True, exist_ok=True)

    prompt_file = prompt_dir / f"{node}_r{round_num}.md"
    prompt_file.write_text(prompt, encoding="utf-8")

    pane = make_pane_name(workflow_id, node, round_num)
    _heartbeat({"pane": pane, "stage": "reconcile", "attempt": attempt})

    slot_harness: str | None = None
    slot_max = 0
    if slot:
        slot_harness = harness or (launch.harness if launch is not None else None)
        if not slot_harness:
            raise ValueError("slot=True needs a harness (via harness or a resolved role)")
        slot_max = (
            launch.max_panes
            if launch is not None and launch.harness == slot_harness
            else pf_executors.load_definitions().harnesses[slot_harness].max_panes
        )

    def _release() -> None:
        if slot_harness is not None:
            pf_slots.release_slot(slot_harness, pane, root=slot_root)

    async def _finish_pane() -> None:
        await cleanup_pane(hc_client, pane)
        _release()

    # Whole-spec writers are checked while the pane can still take a correction. Names may
    # carry a suffix (`outline-fix`, `detail-b2`). Single-file feature writers are not: their
    # scope violations are a feature outcome decided by the commit Activity.
    checks_files = node.split("-", 1)[0] in ("outline", "detail") if check_files is None else check_files
    validate_kwargs: dict[str, Any] = {
        "expected_digest": expected_digest,
        "worktree": cwd_p if checks_files else None,
        "project": project if checks_files else None,
    }

    # BUILD's Activity retry must also adopt a known rejection if its response
    # was lost after pane cleanup. A later usage decision has a new Activity ID.
    rejection = None
    if executor_ref is not None and activity.in_activity():
        invocation = hashlib.sha256(activity.info().activity_id.encode()).hexdigest()[:16]
        rejection = prompt_file.with_suffix(f".{invocation}.rejected.json")

    async def reject(kind: str, detail: str, reset: timedelta | None = None) -> None:
        if kind == "usage" and relaunch_limited:
            # This turn is known to have ended, so the caller's next attempt may start it again.
            with launch_log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"ts": _utc_now(), "pane": pane, "attempt": attempt, "ended": "usage_limit"}) + "\n")
        elif rejection is not None:
            work_records.publish_json(rejection, canonical({"kind": kind, "detail": detail}))
        await _finish_pane()
        if kind == "usage":
            raise ProviderLimitError(detail, reset)
        if kind == "finished_without_result":
            raise PaneFinishedWithoutResult(detail)
        if kind == "connection_lost":
            raise ProviderConnectionLost(detail)
        raise PaneOutputError(node, pane, detail)

    if rejection is not None and rejection.exists():
        await reject(**json.loads(rejection.read_bytes()))

    launches = ([row for row in map(json.loads, launch_log.read_text(encoding="utf-8").splitlines())
                 if row.get("pane") == pane] if launch_log.is_file() else [])
    found = None
    used = next((row["terms"] for row in reversed(launches) if "terms" in row), "")
    if not used and (found := await hc_client.get(pane)) and any(terms.key in part for part in found.get("argv", ())):
        used = terms.digest  # A crash can lose the log line; the pane's own command still names its brief.
    if used != terms.digest and (used or result_p.exists() or found):
        logger.info("Dropping pane=%s and its result: launched with other terms (%s)", pane, used or "unknown")
        await _finish_pane()
        result_p.unlink(missing_ok=True)

    # Reconcile step 1: adopt existing valid result without launching.
    existing_data, _ = load_and_validate_result(node, result_p, **validate_kwargs)
    if existing_data is not None:
        logger.info(
            "Reconcile adopt: valid result already exists at %s for pane=%s (attempt=%d)",
            result_p,
            pane,
            attempt,
        )
        await _finish_pane()
        return existing_data

    detect_limit = executor_ref is not None  # BUILD uses pinned executor references.

    async def reject_limit(info: dict, *, check_result: bool = False) -> None:
        if not detect_limit:
            return
        limited, screen = info.get("provider_limit") or _limit_status(info), ""
        if not limited and (check_result or normalize_status(info).state == "error" or info.get("state") == "finished"):
            screen = await hc_client.read(pane, lines=0)
            limited = _limit_message(screen)
        if not limited and check_result:
            # Some providers report a structured error instead of the requested result.
            try:
                raw = json.loads(result_p.read_bytes())
            except (OSError, ValueError):
                raw = None
            error = raw.get("error") if isinstance(raw, dict) else None
            if isinstance(error, dict):
                limited = _limit_status({"status": {"kind": error.get("type"), "msg": error.get("message")}})
        if limited:
            await reject("usage", f"Provider reported a usage limit for {pane}",
                         _limit_reset(normalize_status(info).msg) or _limit_reset(screen))

    async def outlast_outage(info: dict, asked: str) -> dict:
        """After a lost connection, keep the pane, wait and ask its session to go on with what it was `asked`."""
        clock, pauses = asyncio.get_running_loop().time, iter(CONNECTION_PAUSES)
        while _connection_lost(info) and load_and_validate_result(node, result_p, **validate_kwargs)[0] is None:
            message = normalize_status(info).msg
            if (seconds := next(pauses, None)) is None:
                await reject("connection_lost", f"The provider connection of pane {pane} did not come back: {message}")
            logger.warning("pane=%s lost its provider connection (%s); trying again in %ds", pane, message, seconds)
            await _connection_pause(pane, seconds)
            started = clock()
            now = await hc_client.get(pane)
            if now is not None and normalize_status(now).state == "working":  # it went on by itself
                info = await _wait_for_pane_ready(hc_client, pane, stage="connection_resume", detect_limit=detect_limit,
                                                  wait_timeout=wait_timeout, trust_settle_delay=trust_settle_delay)
                continue
            info = await _send_prompt_and_wait(
                hc_client, pane, f"The connection to the model provider was lost. Go on where you stopped. {asked}",
                stage="connection_resume", detect_limit=detect_limit, wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )
            if clock() - started >= CONNECTION_NEW_OUTAGE_SECS:
                pauses = iter(CONNECTION_PAUSES)
        return info

    # Reconcile step 2: inspect deterministic pane.
    info = await hc_client.get(pane)
    launched_now = False
    if info is not None and info.get("state") != "live":
        await reject_limit(info)
    if executor_ref is not None and attempt > 1 and (info is None or info.get("state") == "finished") and launches:
        # A timed-out Activity may have started a turn. If it cannot be adopted,
        # absence of a result is not permission to repeat the external effect.
        if "ended" not in launches[-1]:
            raise RuntimeError(f"Previously launched pane {pane} has no adoptable result or live session")
    if info is not None and info.get("state") == "finished":
        logger.info("Removing stale finished pane=%s before relaunch", pane)
        await hc_client.rm(pane)
        info = None

    if info is not None and info.get("state") == "live":
        logger.info(
            "Reconcile reattach: pane=%s is already live (status=%s turn=%s attempt=%d)",
            pane,
            info.get("status"),
            info.get("turn"),
            attempt,
        )
        if slot_harness is not None:
            await pf_slots.adopt_slot(slot_harness, slot_max, pane, root=slot_root)
    else:
        if slot_harness is not None:
            while True:
                await acquire_provider_slot(
                    hc_client,
                    slot_harness,
                    slot_max,
                    pane,
                    root=slot_root,
                    poll=slot_poll,
                    owner={"workflow_id": workflow_id, "node": node, "round": round_num},
                )
                if turn_usage is None:
                    break
                try:
                    ahead = await _with_heartbeat(pf_slots.slots_ahead(hc_client, slot_harness, pane, root=slot_root), pane)
                    usage = await _with_heartbeat(turn_usage(ahead), pane)
                except BaseException:
                    _release()
                    raise
                if usage.kind != "wait":
                    break
                _release()
                logger.info("Usage leaves no room for pane=%s (ahead=%d, until=%s)", pane, ahead, usage.wait_until)
                if not ahead:
                    raise ProviderLimitError(f"Too little usage is left to start {pane}", max(
                        usage.wait_until - usage.decided_at, timedelta(0)) if usage.wait_until else None)
                for _ in range(USAGE_POLL_TICKS):
                    _heartbeat({"pane": pane, "stage": "usage_wait", "harness": slot_harness})
                    await asyncio.sleep(slot_poll)
        logger.info(
            "Launching pane=%s role=%s cwd=%s attempt=%d",
            pane,
            role,
            cwd_p,
            attempt,
        )
        # Clear any stale invalid result file from an earlier failed attempt before fresh launch.
        result_p.unlink(missing_ok=True)
        prompt_file.with_suffix(".corrected").unlink(missing_ok=True)
        try:
            if launch is not None:
                await hc_client.prepare_launch(launch, cwd_p)
            launch_res = await hc_client.run_bg(pane, cwd_p, resolved_cmd)
        except BaseException:
            _release()
            raise
        append_launch_log(
            launch_log,
            pane=pane,
            attempt=attempt,
            workflow_id=workflow_id,
            node=node,
            round_num=round_num,
            role=role,
            command=resolved_cmd,
            cwd=cwd_p,
            terms=terms.digest,
            address=launch_res.get("address"),
            executor=launch.executor if launch is not None else None,
        )
        launched_now = True
        info = await _wait_for_pane_ready(
            hc_client,
            pane,
            stage="boot",
            detect_limit=detect_limit,
            wait_timeout=wait_timeout,
            trust_settle_delay=trust_settle_delay,
        )

    trigger_line = (
        f"Read and follow all instructions in {prompt_file}. "
        f"Write ONE valid JSON object matching the exact schema in that file to {result_p} and then stop."
    )

    if launched_now:
        await reject_limit(info)
        if info.get("state") == "finished":
            if not result_p.exists():
                await reject("finished_without_result", f"Pane {pane} exited during boot without a result")
            raise RuntimeError(f"Pane {pane} exited immediately during boot: {info}")
        info = await _send_prompt_and_wait(
            hc_client,
            pane,
            trigger_line,
            stage="primary",
            detect_limit=detect_limit,
            wait_timeout=wait_timeout,
            trust_settle_delay=trust_settle_delay,
        )
    else:
        status = normalize_status(info)
        turn = info.get("turn") or 0
        if status.state in ("working", "blocked", None):
            info = await _wait_for_pane_ready(
                hc_client,
                pane,
                stage="reconcile_wait",
                detect_limit=detect_limit,
                wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )
            await reject_limit(info)
            if (
                info.get("state") == "live"
                and (info.get("turn") or 0) == 0
                and not result_p.exists()
            ):
                info = await _send_prompt_and_wait(
                    hc_client,
                    pane,
                    trigger_line,
                    stage="reconcile_send",
                    detect_limit=detect_limit,
                    wait_timeout=wait_timeout,
                    trust_settle_delay=trust_settle_delay,
                )
        elif status.state in ("idle", "done") and turn == 0 and not result_p.exists():
            info = await _send_prompt_and_wait(
                hc_client,
                pane,
                trigger_line,
                stage="reconcile_send",
                detect_limit=detect_limit,
                wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )

    info = await outlast_outage(info, trigger_line)

    # Validate result JSON; send at most ONE corrective prompt on invalid output.
    data, err = load_and_validate_result(node, result_p, **validate_kwargs)
    if data is None:
        await reject_limit(info, check_result=True)
        logger.warning("Validation failed after primary turn on pane=%s: %s", pane, err)
        live_info = await hc_client.get(pane)
        live_status = normalize_status(live_info)
        correction = prompt_file.with_suffix(".corrected")
        if (
            allow_correction
            and live_info is not None
            and live_info.get("state") == "live"
            and not (live_status.state == "error" and (live_info.get("turn") or 0) == 0)
            and not correction.exists()
        ):
            correction.touch()
            fix = ("Correct the reported draft errors using the writer procedure, then write" if correct_draft
                   else "Fix it now by writing")
            corrective = (
                f"Your previous output at {result_p} failed validation: {err}. "
                f"{fix} ONLY ONE valid JSON object matching the exact schema in {prompt_file} to {result_p}, then stop."
            )
            info = await _send_prompt_and_wait(
                hc_client,
                pane,
                corrective,
                stage="corrective",
                detect_limit=detect_limit,
                wait_timeout=wait_timeout,
                trust_settle_delay=trust_settle_delay,
            )
            info = await outlast_outage(info, corrective)
            data, err = load_and_validate_result(node, result_p, **validate_kwargs)
            if data is None:
                logger.warning("Validation failed after corrective turn on pane=%s: %s", pane, err)

    if data is None:
        await reject_limit(info, check_result=True)
        if executor_ref is not None and not result_p.exists():
            if info.get("state") == "finished":
                await reject("finished_without_result", f"Pane {pane} stopped with no observable result")
            if normalize_status(info).state == "error":
                await _finish_pane()
                raise RuntimeError(f"Pane {pane} stopped with no observable result")
        await reject("output", err)

    await _finish_pane()
    logger.info("Node %s (pane=%s) completed with valid result at %s", node, pane, result_p)
    return data
