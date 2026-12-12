"""Role RPC and MCP acceptance without credentials, a live Owner, or a real provider."""
from __future__ import annotations

import base64
import inspect
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import conforming_note
from test_c11_surfaces import IDEA, wait_until

from knowledgeos import pi_roles
from knowledgeos.catalog import Catalog
from knowledgeos.cli import Client
from knowledgeos.config import ROOT, ConfigError, OwnerConfig
from knowledgeos.exops import create_server
from knowledgeos.pi_roles import PiRunner
from knowledgeos.roles import (
    AuthorityViolation,
    RoleOutcomeUnknown,
    RoleSession,
    RoleUnavailable,
    binding,
    run_session,
)
from knowledgeos.runtime_clock import awake_clock

# The pinned RPC output, not assumed HTTP status prefixes. OAuth failure retains its
# status in a separate wrapper; logged-out pi rejects the prompt before agent_start.
REFUSALS = {
    "auth": (401, "token_expired", "Your access token has expired. Please try signing in again.", "credential unavailable"),
    "permission": (403, "insufficient_permissions", "You do not have access to this model.", "permission denied"),
    "model_missing": (404, "model_not_found", "The model `gpt-6.1-terra` does not exist or you do not have access to it.", "model unavailable"),
    "model_unsupported": (400, None, "The 'gpt-6.1-terra' model is not supported when using Codex with a ChatGPT account.", "model unavailable"),
    "context": (400, "context_length_exceeded", "Your input exceeds the context window of this model. Please adjust your input and try again.", "context limit reached"),
    "provider_down": (503, "service_unavailable", "Service Unavailable", "provider unavailable"),
    "server_error": (500, "internal_error", "Internal Server Error", None),
}
REFRESH_BODY = json.dumps({"error": {"code": "refresh_token_expired", "message": "Your refresh token has expired."}})
REFRESH_ERROR = "OAuth refresh failed for openai-codex: OpenAI Codex token refresh failed (401): " + REFRESH_BODY
LOGGED_OUT_ERROR = ("No API key found for openai-codex.\n\n"
                    "Use /login to log into a provider via OAuth or API key. See:\n")
LIMIT_ERROR = "You have hit your ChatGPT usage limit. Try again in ~2 min."
TRANSPORT_ERROR = "fetch failed: other side closed (UND_ERR_SOCKET)"


def fake_pi_main(errors):
    import json
    import os
    import sys
    import urllib.error
    import urllib.request
    from pathlib import Path

    base = Path(__file__).parent
    mode = (base / "mode").read_text()
    if "--version" in sys.argv:
        print("9.0.0" if mode == "version" else "1.10.0")
        return

    def log(event, **props):
        with (base / "calls").open("a") as stream:
            stream.write(json.dumps({"event": event, **props}) + "\n")

    def post(path, **fields):
        req = urllib.request.Request(os.environ["KOS_OWNER_URL"] + path,
                                     json.dumps({"token": os.environ["KOS_BINDING"], **fields}).encode(),
                                     {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=4) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def emit(kind, **props):
        print(json.dumps({"type": kind, **props}), flush=True)

    log("open", env=sorted(os.environ), argv=sys.argv[1:], cwd=str(Path.cwd()), pid=os.getpid())
    assert not list(Path.cwd().iterdir())
    assert post("/api/role-tools/list")[0] == 200
    log("bound", token=os.environ["KOS_BINDING"])
    n = 0
    for line in sys.stdin:
        cmd = json.loads(line)
        kind, request_id = cmd["type"], cmd["id"]
        if kind == "abort":
            log("abort")
            return
        if kind == "get_state":
            emit("response", id=request_id, command=kind, success=True, data={
                "model": {"provider": "openai-codex", "id": "wrong" if mode == "model" else sys.argv[sys.argv.index("--model") + 1]},
                "thinkingLevel": "medium" if mode == "thinking" else "high", "sessionId": "ephemeral",
                "isStreaming": False, "isCompacting": False, "autoCompactionEnabled": False,
                "messageCount": 0, "pendingMessageCount": 0,
            })
            continue
        assert kind == "prompt"
        n += 1
        log("prompt", message=cmd["message"])
        if mode == "loss_before_ack":
            os._exit(0)
        if mode in ("reject", "logged_out"):
            error = errors.get(mode, "secret fixture")
            emit("response", id=request_id, command=kind, success=False, error=error)
            continue
        if mode == "misordered":
            emit("agent_start")
        emit("response", id=request_id, command=kind, success=True, data={"disposition": "started"})
        if mode == "loss_after_ack":
            os._exit(0)
        if mode == "malformed":
            print("not JSON secret fixture", flush=True)
            continue
        if mode == "oversized":
            print("x" * (2 * 1024 * 1024 + 1), flush=True)
            continue
        emit("agent_start")
        if mode == "retry":
            emit("auto_retry_start", attempt=1)
            continue
        if mode == "lost_tool_receipt":
            emit("tool_execution_start", toolName="mcp__kos__submit_handoff", toolCallId="call-1", args={})
            emit("tool_execution_end", toolName="mcp__kos__submit_handoff", toolCallId="call-1",
                 isError=True, durationMs=3, result={"content": [{"type": "text", "text": "Connection closed"}]})
            continue
        if mode in ("hang", "terminate"):
            if mode == "terminate":
                import signal
                import time
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                while True:
                    time.sleep(10)
            continue
        if mode == "director":
            import time
            deadline = time.monotonic() + 12
            while not (base / "settle-director").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            code, view = post("/api/role-tools", tool="catalog_view", args={})
            assert code == 200
            [target] = view["targets"]
            code, result = post("/api/role-tools", tool="submit_workspec", args={"payload": {
                "command": "standardize.preview", "params": {"paths": [target["ref"]]},
            }})
            assert code == 200 and result == {"ok": True}, result
        if mode == "tools":
            for name, args in [
                ("bash", {"command": "not permitted"}),
                ("submit_report", {"payload": {}}),
                ("read", {"handle": "e1", "work_id": "other"}),
                ("system_one", {"handle": "e1", "choices": ["one"]}),
                ("system_one", {"handle": "e1", "question": "Which?", "choices": ["one", "two"]}),
            ]:
                status, result = post("/api/role-tools", tool=name, args=args)
                log("tool", name=name, status=status, result=result)
        if mode == "late":
            status, result = post("/api/role-tools", tool="read", args={"handle": "e1"})
            log("tool", status=status, result=result)
            continue
        if mode not in errors and mode not in ("director", "missing", "missing_settle"):
            payload = {"valid": n == 2 or mode in ("tools", "accepted_loss")}
            status, result = post("/api/role-tools", tool="submit_handoff", args={"payload": payload})
            log("tool", status=status, result=result)
            if mode == "correct" and n == 1:
                status, result = post("/api/role-tools", tool="submit_handoff", args={"payload": {"valid": True}})
                log("tool", status=status, result=result)
            if mode == "accepted_loss":
                os._exit(0)
        emit("message_start", message={"role": "assistant"})
        emit("message_end", message={"role": "assistant", "stopReason": "error" if mode in errors else "stop",
                                     "errorMessage": errors.get(mode), "usage": {
                                         "input": 4, "output": 2, "cacheRead": 1, "cacheWrite": 0, "totalTokens": 7}})
        emit("agent_end", messages=[], willRetry=False)
        if mode != "missing_settle":
            emit("agent_settled", aborted=False)


@pytest.fixture
def runner_factory(tmp_path):
    def create(mode=None, *, cls=PiRunner, node=None, cli=None, director_timeout_seconds=10):
        if mode is not None:
            (tmp_path / "mode").write_text(mode)
            cli = tmp_path / "fake_pi.py"
            errors = {mode: spec[2] for mode, spec in REFUSALS.items()}
            errors.update(limit=LIMIT_ERROR, refresh=REFRESH_ERROR, ambiguous=TRANSPORT_ERROR,
                          logged_out=LOGGED_OUT_ERROR + "  /pinned/pi/docs/providers.md\n  /pinned/pi/docs/models.md")
            cli.write_text(inspect.getsource(fake_pi_main) + f"\nfake_pi_main({errors!r})\n")
            node = Path(sys.executable)
        agent_dir = tmp_path / "agent"
        agent_dir.mkdir(mode=0o700)
        auth = tmp_path / "mock-login.json"
        auth.write_text("{}")
        auth.chmod(0o600)
        (agent_dir / "auth.json").symlink_to(auth)
        return cls(node=node, cli=cli, agent_dir=agent_dir, auth_source=auth, root=ROOT,
                   director_timeout_seconds=director_timeout_seconds)
    return create


@pytest.fixture
def role_server(tmp_path):
    def make(runner):
        config = OwnerConfig(tmp_path / "vault", tmp_path / "state", tmp_path / "runtime", port=0)
        catalog = Catalog(ROOT)
        owner = SimpleNamespace(runner=runner, config=config, catalog=catalog,
                                roles_view=lambda: [{"role": name, **entry} for name, entry in catalog.roles().items()],
                                registry=SimpleNamespace(routes=[], views={}))
        server = create_server(owner).start()
        runner.owner_url = server.url
        servers.append(server)
        return Client(server.url)
    servers = []
    yield make
    for server in servers:
        server.stop()


def role(*, seconds=5, **tools):
    return RoleSession(binding(Catalog(ROOT), "classifier", "opaque-work", "opaque-step"), tools,
                       lambda payload: [] if payload == {"valid": True} else ["choose a valid handoff"],
                       context={"role_deadline": awake_clock() + seconds})


def calls(tmp_path, kind):
    path = tmp_path / "calls"
    return [row for line in path.read_text().splitlines() if (row := json.loads(line))["event"] == kind] if path.exists() else []


def test_RUN_10_pi_corrects_once_in_the_same_process_and_counts_only_final_usage(runner_factory, role_server,
                                                                                 tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "ambient key must not reach child")
    monkeypatch.setenv("PI_CODING_AGENT_DIR", "ambient config must not reach child")
    runner = runner_factory("correct")
    client = role_server(runner)
    session = run_session(runner, role(read=lambda handle: handle))
    assert session.accepted and session.attempts == 2
    assert session.context["invocation"]["usage"] == {"complete": True, "observed": {
        "input": 8, "output": 4, "cacheRead": 2, "cacheWrite": 0, "totalTokens": 14}}
    [opened] = calls(tmp_path, "open")
    assert set(opened["env"]) - {"LC_CTYPE"} == {
        "PATH", "HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "KOS_BINDING", "KOS_OWNER_URL"}
    args = opened["argv"]
    assert args[args.index("--tools") + 1].split(",") == ["mcp__kos__read", "mcp__kos__submit_handoff"]
    assert not Path(opened["cwd"]).exists()
    assert not Path(opened["cwd"]).is_relative_to(ROOT.parents[1])
    assert {"--no-builtin-tools", "--no-skills", "--no-prompt-templates", "--no-extensions",
            "--no-context-files", "--offline", "--system-prompt"} <= set(args)
    assert calls(tmp_path, "tool")[1]["result"]["diagnostics"] == ["only one submission per turn"]
    assert "choose a valid handoff" in calls(tmp_path, "prompt")[1]["message"]
    assert len(calls(tmp_path, "prompt")) == 2
    [bound] = calls(tmp_path, "bound")
    assert client.call("POST", "/api/role-tools/list", {"token": bound["token"]})[0] == 403


def test_RUN_10_pi_does_not_treat_prose_as_submission_or_correct_authority_violation(runner_factory, role_server,
                                                                                     tmp_path):
    runner = runner_factory("missing")
    role_server(runner)
    session = run_session(runner, role())
    assert session.failed and not session.accepted and len(calls(tmp_path, "prompt")) == 2
    (tmp_path / "mode").write_text("correct")
    session = role()
    def refuse(_):
        raise AuthorityViolation("not permitted to select the evaluator")
    session.validate = refuse
    run_session(runner, session)
    assert session.violation and not session.corrective
    assert len(calls(tmp_path, "prompt")) == 3


@pytest.mark.parametrize("mode", ["loss_before_ack", "loss_after_ack", "accepted_loss", "malformed", "misordered",
                                  "oversized", "missing_settle", "retry", "ambiguous", "server_error", "lost_tool_receipt"])
def test_RUN_11_pi_loss_or_bad_event_remains_unknown_without_resending(mode, runner_factory, role_server, tmp_path):
    runner = runner_factory(mode)
    role_server(runner)
    session = role(seconds=1.5)
    with pytest.raises(RoleOutcomeUnknown, match="not repeated") as error:
        run_session(runner, session)
    assert "secret fixture" not in str(error.value)
    assert len(calls(tmp_path, "prompt")) == 1
    assert not session.context["invocation"]["usage"]["complete"]
    assert all(not Path(entry["cwd"]).exists() for entry in calls(tmp_path, "open"))


@pytest.mark.parametrize(("mode", "message", "prompts"), [
    ("version", "requires pi 1.10.0", 0), ("model", "expected idle", 0), ("thinking", "expected idle", 0),
    ("reject", "before acceptance", 1), ("logged_out", "before acceptance", 1), ("limit", "limit reached", 1),
    ("refresh", "credential unavailable", 1),
    *((mode, spec[3], 1) for mode, spec in REFUSALS.items() if spec[3]),
])
def test_RUN_11_pi_preacceptance_refusal_and_definite_provider_limit_fail_visibly(mode, message, prompts,
                                                                                 runner_factory, role_server, tmp_path):
    runner = runner_factory(mode)
    role_server(runner)
    with pytest.raises(RoleUnavailable, match=message) as error:
        run_session(runner, role())
    assert "secret fixture" not in str(error.value)
    assert len(calls(tmp_path, "prompt")) == prompts
    if mode == "version":
        assert calls(tmp_path, "open") == []


@pytest.mark.parametrize("mode", ["hang", "terminate"])
def test_RUN_11_pi_timeout_aborts_and_reaps_owned_process(mode, runner_factory, role_server, tmp_path):
    runner = runner_factory(mode, director_timeout_seconds=60)
    role_server(runner)
    with pytest.raises(RoleOutcomeUnknown, match="window closed"):
        run_session(runner, role(seconds=1.5))
    if mode == "hang":
        assert len(calls(tmp_path, "abort")) == 1
    [opened] = calls(tmp_path, "open")
    with pytest.raises(ProcessLookupError):
        os.kill(opened["pid"], 0)
    assert len(calls(tmp_path, "prompt")) == 1


def test_RUN_12_owner_denies_ungranted_tools_and_validates_choices(runner_factory, role_server, tmp_path):
    runner = runner_factory("tools")
    client = role_server(runner)
    received = []
    active_thread = threading.get_ident()
    def one(**args):
        assert threading.get_ident() == active_thread
        received.append(args)
        return {"ok": True}
    session = run_session(runner, role(read=lambda handle: {"handle": handle}, system_one=one))
    assert session.accepted
    assert received == [{"handle": "e1", "question": "Which?", "choices": ["one", "two"]}]
    assert [entry["status"] for entry in calls(tmp_path, "tool")] == [403, 403, 400, 400, 200, 200]
    assert client.call("POST", "/api/role-tools", {"token": "other", "tool": "read", "args": {"handle": "e1"}})[0] == 403


def test_RUN_12_pi_revokes_token_before_releasing_a_fenced_tool_result(runner_factory, role_server, tmp_path):
    runner = runner_factory("late")
    role_server(runner)
    fenced = threading.Event()
    def read(handle):
        fenced.set()  # cancel/revoke while the already-admitted tool is in flight
        return {"data": "private bytes must not reach pi"}
    def guard():
        if fenced.is_set():
            raise RuntimeError("fence closed")
    session = role(read=read)
    session.context.update(role_window=guard, role_fence=guard)
    with pytest.raises(RoleOutcomeUnknown, match="fence closed"):
        run_session(runner, session)
    [refused] = calls(tmp_path, "tool")
    assert refused["status"] == 403 and "private bytes" not in str(refused)
    assert len(calls(tmp_path, "abort")) == 1


def test_RUN_12_unexpected_owner_tool_error_logs_only_type(runner_factory, role_server, caplog):
    runner = runner_factory("late")
    role_server(runner)

    def read(handle):
        raise LookupError("private note and tool arguments")

    with pytest.raises(RoleOutcomeUnknown, match="tool outcome could not be observed"):
        run_session(runner, role(read=read))
    [record] = [record for record in caplog.records if record.name == "knowledgeos.pi_roles"]
    assert record.getMessage() == "Unexpected Owner role tool error (LookupError)"
    assert record.exc_info is None


@pytest.mark.parametrize("before_prompt", [True, False])
def test_SUR_4_console_cancel_reaps_pi_and_settles_work_as_cancelled(before_prompt, runner_factory, make_kos,
                                                                   vault, tmp_path):
    opened, release = threading.Event(), threading.Event()

    class ObserveWindow(PiRunner):
        def _open(self, session):
            live = super()._open(session)
            self.seconds_left = live[1].deadline - awake_clock()
            if before_prompt:
                opened.set()
                release.wait(10)
            return live

    runner = runner_factory("hang", cls=ObserveWindow, director_timeout_seconds=4)
    kos = make_kos(runner=runner, settings={"runtime": {"activity_timeout_seconds": 300}})
    runner.owner_url = kos.endpoint
    vault.write(IDEA, conforming_note("idea", "seed"))
    before = vault.snapshot()
    status, request = kos.submit("enhance", {"mode": "develop", "path": IDEA, "digest": vault.sha(IDEA)})
    assert status == 202
    try:
        if before_prompt:
            assert opened.wait(10)
        else:
            wait_until(lambda: calls(tmp_path, "prompt"))
        assert 285 < runner.seconds_left < 299  # from the Activity window, not the Director setting or 120s
        work_id = kos.get(f"/api/requests/{request['request_id']}")[1]["work_id"]
        status, cancel = kos.submit("work.cancel", {"work_id": work_id})
        assert status == 202 and cancel["status"] == "received"
        wait_until(lambda: kos.owner.get_work(work_id)["runtime"]["cancel_requested"])
    finally:
        release.set()
    result = kos.wait(cancel["request_id"])
    assert result["status"] == "completed" and result["outcome"]["state"] == "applied", result
    assert result["outcome"]["status"] == "cancelled"
    assert kos.wait(request["request_id"])["status"] == "cancelled"
    assert kos.owner.get_work(work_id)["status"] == "cancelled"
    assert kos.get("/api/unknowns") == (200, []) and vault.snapshot() == before
    assert len(calls(tmp_path, "prompt")) == (0 if before_prompt else 1)
    assert len(calls(tmp_path, "abort")) == 1
    [child] = calls(tmp_path, "open")
    with pytest.raises(ProcessLookupError):
        os.kill(child["pid"], 0)
    [grant] = calls(tmp_path, "bound")
    assert kos.post("/api/role-tools/list", {"token": grant["token"]})[0] == 403


@pytest.mark.parametrize("mode", ["director", "hang"])
def test_SUR_6_owner_close_drains_pi_director_until_settled_or_deadline(mode, runner_factory, make_kos,
                                                                        vault, tmp_path):
    runner = runner_factory(mode, director_timeout_seconds=8 if mode == "director" else 1.5)
    kos = make_kos(runner=runner)
    runner.owner_url = kos.endpoint
    vault.write(IDEA, conforming_note("idea", "seed"))
    status, request = kos.submit("free_text", {"text": "Standardize Tools shape thinking"})
    assert status == 202
    wait_until(lambda: calls(tmp_path, "prompt"))
    stop = threading.Thread(target=kos.close)
    stop.start()
    try:
        wait_until(lambda: kos.owner._closing)
        if mode == "director":
            assert stop.is_alive()
            assert kos.submit("free_text", {"text": "Late ingress"})[0] == 400
    finally:
        (tmp_path / "settle-director").touch()
        stop.join(timeout=10 if mode == "director" else 5)
    assert not stop.is_alive()
    receipt = kos.owner.get_request(request["request_id"])
    assert len(calls(tmp_path, "prompt")) == 1
    if mode == "director":
        assert receipt["status"] == "completed" and receipt["outcome"]["command"] == "standardize.preview", receipt
        assert receipt["work_id"] and not calls(tmp_path, "abort")
    else:
        assert receipt["status"] == "unknown" and "window closed" in receipt["notice"], receipt
        assert receipt["work_id"] is None and len(calls(tmp_path, "abort")) == 1


def test_RUN_11_director_window_is_configurable_and_must_be_positive(tmp_path):
    def config(**setting):
        return OwnerConfig(tmp_path / "vault", tmp_path / "state", tmp_path / "runtime", settings={
            "pi": {"node": "/node", "cli": "/cli.js", **setting},
        })

    assert pi_roles.from_config(config(director_timeout_seconds=18.5)).director_timeout_seconds == 18.5
    for invalid in (0, -1, "5", True, float("inf"), float("nan")):
        with pytest.raises(ConfigError, match="director_timeout_seconds"):
            pi_roles.from_config(config(director_timeout_seconds=invalid))


def test_SUR_4_role_tools_keep_exops_loopback_json_checks(runner_factory, role_server):
    import urllib.error
    import urllib.request

    client = role_server(runner_factory("missing"))
    for headers, expected in [({"Host": "not-loopback"}, 403),
                              ({"Content-Type": "application/json", "Origin": "https://foreign.test"}, 403),
                              ({"Content-Type": "text/plain"}, 415)]:
        request = urllib.request.Request(client.endpoint + "/api/role-tools/list", b"{}", headers)
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == expected
    code, entries = client.call("GET", "/api/roles")
    assert code == 200 and len(entries) == 9
    assert all(entry["readiness"] == "configured" and entry["pi_version"] == "1.10.0" for entry in entries)
    assert "auth.json" not in str(entries) and "ledger" not in str(entries)


SYNTHETIC_MODEL = "knowledgeos-synthetic-test-only"
SENTINEL = "synthetic-provider-body-not-for-logs"


@pytest.fixture
def real_pi_provider(runner_factory, role_server, tmp_path):
    cli = os.environ.get("KOS_TEST_PI_CLI")
    node = os.environ.get("KOS_TEST_PI_NODE")
    if not cli or not node:
        pytest.skip("use make test-real-pi for the offline pi 1.10.0 integration")
    received = []
    replies = []

    class SyntheticProvider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, data, content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/oauth/token":
                assert b"refresh_token=expired-dummy" in raw
                received.append((self.path, None))
                self.respond(401, REFRESH_BODY.encode())
                return
            if self.headers.get("Content-Encoding") == "zstd":
                decompress = ("const z=require('node:zlib'),f=require('node:fs');"
                              "process.stdout.write(z.zstdDecompressSync(f.readFileSync(0)))")
                raw = subprocess.run([node, "-e", decompress], input=raw, capture_output=True,
                                     timeout=5, check=True).stdout
            body = json.loads(raw)
            received.append((self.path, body))
            reply = replies.pop(0) if replies else "unexpected"
            if reply == "limit":
                self.respond(429, json.dumps({"error": {"type": "usage_limit_reached", "message": SENTINEL,
                                                       "resets_at": int(time.time()) + 120}}).encode())
            elif reply == "ambiguous":
                self.close_connection = True  # drop after reading the request, before reporting an outcome
            elif isinstance(reply, str):
                status, code, message, _ = REFUSALS.get(reply, (400, None, "Unexpected request", None))
                error = {"message": message, **({"code": code} if code else {})}
                self.respond(status, json.dumps({"error": error}).encode())
            else:
                events = [{"type": "response.output_item.done", "output_index": 0, "item": reply},
                          {"type": "response.completed", "response": {"model": body["model"], "status": "completed",
                           "output": [reply], "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}}}]
                self.respond(200, "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode(),
                             "text/event-stream")

    with ThreadingHTTPServer(("127.0.0.1", 0), SyntheticProvider) as provider:
        url = f"http://127.0.0.1:{provider.server_port}"
        # Test-only transport guard. pi installs its own fetch implementation, so wrap
        # assignments, too. The OAuth endpoint is hard-coded; redirect only its exact URL.
        preload = tmp_path / "loopback.mjs"
        preload.write_text(f"""
const loopback = {json.dumps(url)};
let fetchImpl = globalThis.fetch;
const guardedFetch = (input, opts) => {{
  let target = new URL(input instanceof Request ? input.url : input);
  if (target.href === 'https://auth.openai.com/oauth/token') target = new URL('/oauth/token', loopback);
  if (target.origin !== loopback) throw new Error('test blocked non-loopback fetch');
  return fetchImpl(input instanceof Request ? new Request(target, input) : target, {{...opts, redirect: 'error'}});
}};
Object.defineProperty(globalThis, 'fetch', {{get: () => guardedFetch, set: value => {{fetchImpl = value;}}}});
""")
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()

        class OfflinePi(PiRunner):
            login = "ready"
            wrong_allowlist = False

            def _prepare(self):
                override = self.agent_dir / "models.json"
                override.unlink(missing_ok=True)
                super()._prepare()
                assert json.loads((self.agent_dir / "settings.json").read_text())["cacheWarming"] == "off"
                payload = base64.b64encode(json.dumps({"https://api.openai.com/auth":
                                                       {"chatgpt_account_id": "probe"}}).encode()).decode()
                key = f"dummy.{payload}.signature"
                options = {"baseUrl": url, "api": "openai-codex-responses",
                           "models": [{"id": SYNTHETIC_MODEL, "reasoning": True}]}
                auth = {}
                if self.login == "ready":
                    options["apiKey"] = key
                elif self.login == "expired":
                    auth["openai-codex"] = {"type": "oauth", "access": key, "refresh": "expired-dummy",
                                            "expires": 1, "accountId": "probe"}
                self.auth_source.write_text(json.dumps(auth))  # disposable fixture, never personal auth
                override.write_text(json.dumps({"providers": {"openai-codex": options}}))
                # Populate disabled resources so 'absence' witnesses the actual launch flags.
                (self.agent_dir / "skills/forbidden").mkdir(parents=True, exist_ok=True)
                (self.agent_dir / "prompts").mkdir(exist_ok=True)
                (self.agent_dir / "extensions").mkdir(exist_ok=True)
                (self.agent_dir / "skills/forbidden/SKILL.md").write_text(
                    "---\nname: forbidden\ndescription: SKILL_MUST_NOT_LOAD\n---\nUnused test fixture.\n")
                (self.agent_dir / "prompts/forbidden.md").write_text("PRESET_MUST_NOT_LOAD")
                (self.agent_dir / "extensions/forbidden.js").write_text("throw new Error('EXTENSION_MUST_NOT_LOAD')")
                (self.agent_dir / "AGENTS.md").write_text("AGENTS_MUST_NOT_LOAD")

            def _open(self, session):
                token, inv, rpc, scratch = super()._open(session)
                try:
                    reply = rpc.response("get_commands", rpc.send("get_commands"))
                    assert reply["success"]
                    assert not any(cmd["source"] in ("skill", "prompt") for cmd in reply["data"]["commands"])
                except BaseException:
                    self._close(token, inv, rpc, scratch, abort=False)
                    raise
                return token, inv, rpc, scratch

            def _tools(self, invocation):
                return "mcp__kos__not_granted" if self.wrong_allowlist else super()._tools(invocation)

        wrapped_node = tmp_path / "node-loopback"
        wrapped_node.write_text(f'#!/bin/sh\nexec {shlex.quote(node)} --import {shlex.quote(str(preload))} "$@"\n')
        wrapped_node.chmod(0o700)
        runner = runner_factory(cls=OfflinePi, node=wrapped_node, cli=Path(cli))
        role_server(runner)
        try:
            yield runner, received, replies
        finally:
            provider.shutdown()
            thread.join()


@pytest.mark.real_pi
@pytest.mark.parametrize("mode", [*REFUSALS, "refresh", "logged_out", "ambiguous"])
def test_RUN_11_pinned_pi_refusals_and_ambiguous_errors(real_pi_provider, mode, monkeypatch):
    runner, received, replies = real_pi_provider
    seen = []
    classify = pi_roles.provider_failure

    def observe(message):
        seen.append(message["errorMessage"])
        return classify(message)

    monkeypatch.setattr(pi_roles, "provider_failure", observe)
    session = role(seconds=12)
    if mode in ("refresh", "logged_out"):
        runner.login = "expired" if mode == "refresh" else "absent"
    else:
        replies.append(mode)
    if mode == "logged_out":
        response = pi_roles.Rpc.response

        def observe_response(rpc, kind, call_id):
            event = response(rpc, kind, call_id)
            if kind == "prompt":
                assert event["success"] is False and event["error"].startswith(LOGGED_OUT_ERROR)
            return event

        monkeypatch.setattr(pi_roles.Rpc, "response", observe_response)
        with pytest.raises(RoleUnavailable, match="before acceptance") as error:
            run_session(runner, session)
        assert LOGGED_OUT_ERROR not in str(error.value) and received == [] and seen == []
    elif mode in ("ambiguous", "server_error"):
        with pytest.raises(RoleOutcomeUnknown, match="not repeated"):
            run_session(runner, session)
        assert len(received) == 1
        assert seen == ([REFUSALS[mode][2]] if mode == "server_error" else [TRANSPORT_ERROR])
    else:
        expected, reason = (REFRESH_ERROR, "credential unavailable") if mode == "refresh" else REFUSALS[mode][2:]
        with pytest.raises(RoleUnavailable, match=reason) as error:
            run_session(runner, session)
        assert expected not in str(error.value) and seen == [expected]
        assert len(received) == 1
        assert received[0][0] == ("/oauth/token" if mode == "refresh" else "/codex/responses")
    assert session.context["invocation"]["turns"] == 1


@pytest.mark.real_pi
@pytest.mark.parametrize("model", [SYNTHETIC_MODEL, "gpt-6.1-terra"])
def test_RUN_12_pinned_pi_declares_exact_owner_tools_and_does_not_retry_provider_limit(real_pi_provider, model):
    runner, received, replies = real_pi_provider
    for wrong in (False, True):
        runner.wrong_allowlist = wrong
        session = role(seconds=12, read=lambda handle: handle, system_one=lambda **kw: {})
        session.binding = replace(session.binding, model_route="openai-codex/" + model)
        replies.append("limit")
        with pytest.raises(RoleUnavailable, match="provider limit reached") as error:
            run_session(runner, session)
        assert SENTINEL not in str(error.value)
        assert session.context["invocation"]["approximate_reset_minutes"] in (1, 2)
        assert len(received) == 1 + wrong  # no retry, overflow, cache warming or reroute
        path, body = received[-1]
        assert path == "/codex/responses" and body["model"] == model
        additional = [item for item in body["input"] if item.get("type") == "additional_tools"]
        tools = (body.get("tools") or []) + [tool for item in additional for tool in item["tools"]]
        assert {tool["name"] for tool in tools} == (
            set() if wrong else {"mcp__kos__read", "mcp__kos__system_one", "mcp__kos__submit_handoff"})
        assert len(tools) == (0 if wrong else 3)
        if not wrong:
            read_tool = next(tool for tool in tools if tool["name"] == "mcp__kos__read")
            assert set(read_tool["parameters"]["properties"]) == {"handle"}
        assert "_MUST_NOT_LOAD" not in json.dumps(body) and str(ROOT.parents[1]) not in json.dumps(body)
        prompt_fields = [body.get("instructions")] + [item for item in body["input"] if item.get("role") == "developer"]
        prompt = json.dumps(prompt_fields)
        brief = "\n\n".join((ROOT / filename).read_text() for filename in (
            "roles/COMMON.md", "roles/kos-classifier/SOUL.md"))
        assert json.dumps(brief)[1:-1] in prompt
        assert "<codemode>" not in prompt
        assert "<model>" in prompt and "</model>" in prompt
        model_section = prompt.split("<model>", 1)[1].split("</model>", 1)[0]
        assert model in model_section and "provider: openai-codex" in model_section
        if model == "gpt-6.1-terra":
            assert bool(additional) is not wrong
            assert any(item.get("role") == "developer" and item.get("content") for item in body["input"])


def tool_item(name, call_id):
    return {"type": "function_call", "id": "fc_" + call_id, "call_id": call_id,
            "name": name, "arguments": '{"payload":{"valid":true}}'}


@pytest.mark.real_pi
def test_RUN_12_pinned_pi_recovers_from_an_unknown_tool_and_accepts_the_bound_submission(real_pi_provider):
    runner, received, replies = real_pi_provider
    replies.extend((tool_item("submit_handoff", "refused"), tool_item("mcp__kos__submit_handoff", "accepted"),
                    {"type": "message", "id": "msg_probe", "role": "assistant",
                     "content": [{"type": "output_text", "text": "settled"}]}))
    session = role(seconds=12, read=lambda handle: handle)
    assert run_session(runner, session).accepted and session.attempts == 1 and len(received) == 3
    assert session.calls == [{"tool": "submit_handoff"}]
    assert session.context["invocation"]["turns"] == 1 and session.context["invocation"]["usage"]["complete"]
    outputs = {item["call_id"]: item["output"] for item in received[-1][1]["input"]
               if item.get("type") == "function_call_output"}
    assert "Tool submit_handoff not found" in outputs["refused"]
    assert json.loads(outputs["accepted"]) == {"ok": True}
