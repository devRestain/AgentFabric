"""Role RPC and MCP acceptance without credentials, a live Owner, or a real provider."""
from __future__ import annotations

import base64
import inspect
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from knowledgeos.catalog import Catalog
from knowledgeos.cli import Client
from knowledgeos.config import ROOT, OwnerConfig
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


def fake_pi_main():
    import json
    import os
    import sys
    import urllib.error
    import urllib.request
    from pathlib import Path

    base = Path(__file__).parent
    mode = (base / "mode").read_text()
    if "--version" in sys.argv:
        print("9.0.0" if mode == "version" else "1.8.0")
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
                "model": {"provider": "openai-codex", "id": "wrong" if mode == "model" else "gpt-6.1-terra"},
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
        if mode == "reject":
            emit("response", id=request_id, command=kind, success=False, error="secret fixture")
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
        if mode not in ("missing", "limit", "provider_down", "ambiguous", "missing_settle"):
            payload = {"valid": n == 2 or mode in ("tools", "accepted_loss")}
            status, result = post("/api/role-tools", tool="submit_handoff", args={"payload": payload})
            log("tool", status=status, result=result)
            if mode == "correct" and n == 1:
                status, result = post("/api/role-tools", tool="submit_handoff", args={"payload": {"valid": True}})
                log("tool", status=status, result=result)
            if mode == "accepted_loss":
                os._exit(0)
        errors = {"limit": "HTTP 429 quota secret fixture", "provider_down": "HTTP 503 secret fixture",
                  "ambiguous": "socket disappeared secret fixture"}
        emit("message_start", message={"role": "assistant"})
        emit("message_end", message={"role": "assistant", "stopReason": "error" if mode in errors else "stop",
                                     "errorMessage": errors.get(mode), "usage": {
                                         "input": 4, "output": 2, "cacheRead": 1, "cacheWrite": 0, "totalTokens": 7}})
        emit("agent_end", messages=[], willRetry=False)
        if mode != "missing_settle":
            emit("agent_settled", aborted=False)


@pytest.fixture
def runner_factory(tmp_path):
    def create(mode=None, *, cls=PiRunner, node=None, cli=None, timeout=5):
        if mode is not None:
            (tmp_path / "mode").write_text(mode)
            cli = tmp_path / "fake_pi.py"
            cli.write_text(inspect.getsource(fake_pi_main) + "\nfake_pi_main()\n")
            node = Path(sys.executable)
        agent_dir = tmp_path / "agent"
        agent_dir.mkdir(mode=0o700)
        auth = tmp_path / "mock-login.json"
        auth.write_text("{}")
        auth.chmod(0o600)
        (agent_dir / "auth.json").symlink_to(auth)
        return cls(node=node, cli=cli, agent_dir=agent_dir, auth_source=auth, root=ROOT, timeout=timeout)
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


def role(**tools):
    return RoleSession(binding(Catalog(ROOT), "classifier", "opaque-work", "opaque-step"), tools,
                       lambda payload: [] if payload == {"valid": True} else ["choose a valid handoff"])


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
                                  "oversized", "missing_settle", "retry", "ambiguous", "lost_tool_receipt"])
def test_RUN_11_pi_loss_or_bad_event_remains_unknown_without_resending(mode, runner_factory, role_server, tmp_path):
    runner = runner_factory(mode, timeout=1.5)
    role_server(runner)
    session = role()
    with pytest.raises(RoleOutcomeUnknown, match="not repeated") as error:
        run_session(runner, session)
    assert "secret fixture" not in str(error.value)
    assert len(calls(tmp_path, "prompt")) == 1
    assert not session.context["invocation"]["usage"]["complete"]
    assert not list(runner.agent_dir.glob("invocation-*"))


@pytest.mark.parametrize(("mode", "message", "prompts"), [
    ("version", "requires pi 1.8.0", 0), ("model", "expected idle", 0), ("thinking", "expected idle", 0),
    ("reject", "before acceptance", 1), ("limit", "limit reached", 1), ("provider_down", "unavailable", 1),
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
    runner = runner_factory(mode, timeout=1.5)
    role_server(runner)
    with pytest.raises(RoleOutcomeUnknown, match="window closed"):
        run_session(runner, role())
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
    assert all(entry["readiness"] == "configured" and entry["pi_version"] == "1.8.0" for entry in entries)
    assert "auth.json" not in str(entries) and "ledger" not in str(entries)


@pytest.mark.real_pi
def test_RUN_12_pinned_pi_declares_exact_owner_tools_and_does_not_retry_provider_limit(runner_factory, role_server,
                                                                                        tmp_path):
    cli = os.environ.get("KOS_TEST_PI_CLI")
    node = os.environ.get("KOS_TEST_PI_NODE")
    if not cli or not node:
        pytest.skip("set KOS_TEST_PI_CLI and KOS_TEST_PI_NODE to run the offline pi 1.8.0 integration")
    received = []
    agent_model = "knowledgeos-synthetic-test-only"  # no route in any real provider catalog
    sentinel = "synthetic-provider-body-not-for-logs"

    class SyntheticProvider(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "zstd":
                decompress = ("const z=require('node:zlib'),f=require('node:fs');"
                              "process.stdout.write(z.zstdDecompressSync(f.readFileSync(0)))")
                raw = subprocess.run([node, "-e", decompress],
                                     input=raw, capture_output=True, timeout=5, check=True).stdout
            body = json.loads(raw)
            received.append((self.path, body))
            if len(received) <= 2:
                data = json.dumps({"error": {"type": "usage_limit_reached", "message": sentinel,
                                            "resets_at": int(time.time()) + 120}}).encode()
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
            else:
                item = ({"type": "function_call", "id": "fc_probe", "call_id": "call_probe",
                         "name": "mcp__kos__submit_handoff", "arguments": '{"payload":{"valid":true}}'}
                        if len(received) == 3 else {"type": "message", "id": "msg_probe", "role": "assistant",
                                                    "content": [{"type": "output_text", "text": "settled"}]})
                events = [{"type": "response.output_item.done", "output_index": 0, "item": item},
                          {"type": "response.completed", "response": {"model": agent_model, "status": "completed",
                           "output": [item], "usage": {"input_tokens": 4, "output_tokens": 2, "total_tokens": 6}}}]
                data = "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), SyntheticProvider) as provider:
        url = f"http://127.0.0.1:{provider.server_port}"
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()

        class OfflinePi(PiRunner):
            wrong_allowlist = False

            def _prepare(self):
                override = self.agent_dir / "models.json"
                override.unlink(missing_ok=True)
                super()._prepare()
                payload = base64.b64encode(json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": "probe"}}).encode()).decode()
                override.write_text(json.dumps({"providers": {"openai-codex": {"baseUrl": url,
                    "api": "openai-codex-responses", "apiKey": f"dummy.{payload}.signature",
                    "models": [{"id": agent_model, "reasoning": True}]}}}))
                # Disabled resources must not appear in the provider payload, even if present.
                for directory in ("skills", "prompts", "extensions"):
                    (self.agent_dir / directory).mkdir(exist_ok=True)
                (self.agent_dir / "skills" / "forbidden").mkdir(exist_ok=True)
                (self.agent_dir / "skills" / "forbidden" / "SKILL.md").write_text(
                    "---\nname: forbidden\ndescription: SKILL_MUST_NOT_LOAD\n---\nUnused test fixture.\n")
                (self.agent_dir / "prompts" / "forbidden.md").write_text("PRESET_MUST_NOT_LOAD")
                (self.agent_dir / "extensions" / "forbidden.js").write_text("throw new Error('EXTENSION_MUST_NOT_LOAD')")
                (self.agent_dir / "AGENTS.md").write_text("AGENTS_MUST_NOT_LOAD")

            def _tools(self, invocation):
                return "mcp__kos__not_granted" if self.wrong_allowlist else super()._tools(invocation)

        runner = runner_factory(cls=OfflinePi, node=Path(node), cli=Path(cli), timeout=12)
        role_server(runner)
        try:
            for wrong in (False, True):
                runner.wrong_allowlist = wrong
                session = role(read=lambda handle: handle, system_one=lambda **kw: {})
                session.binding = replace(session.binding, model_route="openai-codex/" + agent_model)
                with pytest.raises(RoleUnavailable, match="provider limit reached") as error:
                    run_session(runner, session)
                assert sentinel not in str(error.value)
                assert session.context["invocation"]["approximate_reset_minutes"] in (1, 2)
                assert len(received) == 1 + wrong  # no agent or provider retry, overflow, cache warming or reroute
                path, body = received[-1]
                assert path.endswith("/codex/responses") and body["model"] == agent_model
                tool_names = {tool["name"] for tool in (body.get("tools") or [])}
                assert tool_names == (set() if wrong else {"mcp__kos__read", "mcp__kos__system_one", "mcp__kos__submit_handoff"})
                assert "_MUST_NOT_LOAD" not in json.dumps(body)
                if not wrong:
                    read_tool = next(tool for tool in body["tools"] if tool["name"] == "mcp__kos__read")
                    assert set(read_tool["parameters"]["properties"]) == {"handle"}
            runner.wrong_allowlist = False
            session = role(read=lambda handle: handle)
            session.binding = replace(session.binding, model_route="openai-codex/" + agent_model)
            assert run_session(runner, session).accepted and session.attempts == 1
            assert session.context["invocation"]["usage"]["complete"]
            assert len(received) == 4
            continuation = received[-1][1]["input"]
            [tool_result] = [item for item in continuation if item.get("type") == "function_call_output"]
            assert tool_result["call_id"] == "call_probe" and json.loads(tool_result["output"]) == {"ok": True}
        finally:
            provider.shutdown()
            thread.join()
