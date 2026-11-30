"""LaunchAgent serve startup uses fake host commands and real disposable TCP sockets."""
from __future__ import annotations

import inspect
import json
import socket
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from knowledgeos import cli, host_temporal, owner


def host_command_main():
    import json
    import os
    import socket
    import sys
    from pathlib import Path

    name = Path(sys.argv[0]).name
    with Path(os.environ["HOST_TEST_CALLS"]).open("a") as stream:
        stream.write(json.dumps([name, *sys.argv[1:]]) + "\n")
    code = int(os.environ.get("HOST_TEST_" + name.upper().replace(".", "_"), "0"))
    if code:
        print("fake host command refused", file=sys.stderr)
        return code
    if name == "service.py" and not os.environ.get("HOST_TEST_SKIP_LISTEN"):
        with socket.create_connection(("127.0.0.1", int(os.environ["HOST_TEST_CONTROL_PORT"])), timeout=2) as connection:
            connection.sendall(b"start")
            assert connection.recv(1) == b"1"
    return 0


@pytest.fixture
def host_start(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    operation = root / "Operations" / "KnowledgeOS"
    operation.mkdir(parents=True)
    service = root / "Runtimes" / "Temporal-runtime" / "service.py"
    service.parent.mkdir(parents=True)
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    script = f"#!{sys.executable}\n" + inspect.getsource(host_command_main) + "\nraise SystemExit(host_command_main())\n"
    for path in (binary_dir / "docker", binary_dir / "colima", service):
        path.write_text(script)
        path.chmod(0o755)
    calls_file = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", str(binary_dir))
    monkeypatch.setenv("HOST_TEST_CALLS", str(calls_file))
    monkeypatch.setenv("HOST_TEST_DOCKER", "0")
    monkeypatch.setenv("HOST_TEST_COLIMA", "0")
    monkeypatch.setenv("HOST_TEST_SERVICE_PY", "0")
    target = socket.socket()
    target.bind(("127.0.0.1", 0))
    port = target.getsockname()[1]
    controller = socket.socket()
    controller.bind(("127.0.0.1", 0))
    controller.listen()
    controller.settimeout(2)
    monkeypatch.setenv("HOST_TEST_CONTROL_PORT", str(controller.getsockname()[1]))
    threads = []

    def activate_on_start():
        def activate():
            with controller.accept()[0] as connection:
                assert connection.recv(5) == b"start"
                target.listen()
                connection.sendall(b"1")

        thread = threading.Thread(target=activate, daemon=True)
        threads.append(thread)
        thread.start()

    class OwnerReached(Exception):
        pass

    owners = []

    def reached(*args, **kwargs):
        owners.append(kwargs)
        with calls_file.open("a") as stream:
            stream.write(json.dumps(["Owner"]) + "\n")
        raise OwnerReached

    monkeypatch.setattr(owner, "Owner", reached)

    def run(*, flag=True, address=None):
        config_file = tmp_path / "owner.json"
        config_file.write_text(json.dumps({
            "root": str(operation), "vault": str(tmp_path / "vault"),
            "state": str(tmp_path / "state"), "runtime": str(tmp_path / "runtime"),
            "settings": {"runtime": {"address": address or f"127.0.0.1:{port}"}},
        }))
        args = ["serve", "--config", str(config_file)]
        if flag:
            args.append("--start-host-temporal")
        with pytest.raises(OwnerReached):
            cli.main(args)
        return [json.loads(line) for line in calls_file.read_text().splitlines()]

    def calls():
        return [json.loads(line) for line in calls_file.read_text().splitlines()] if calls_file.exists() else []

    yield SimpleNamespace(run=run, target=target, service=service, binary_dir=binary_dir,
                          port=port, activate=activate_on_start, owners=owners, calls=calls)
    for thread in threads:
        thread.join(timeout=3)
    controller.close()
    target.close()


def test_SUR_6_open_temporal_port_skips_all_host_commands(host_start):
    host_start.target.listen()
    assert host_start.run() == [["Owner"]]


def test_SUR_11_vm_clock_aligns_before_the_first_work_after_each_suspend(host_start, monkeypatch, capsys):
    monkeypatch.setenv("HOST_TEST_SKIP_LISTEN", "1")
    readings = iter([100.0, 100.4, 160.0, 220.0, 220.0, 220.0])
    align = host_temporal.HostClockSync(host_start.service, suspended=lambda: next(readings))
    syncs = lambda: [call for call in host_start.calls() if call == ["service.py", "sync-clock"]]  # noqa: E731
    align()  # first Work after Owner start
    align()  # no suspend since: nothing to do
    assert len(syncs()) == 1
    align()  # suspended for a minute
    assert len(syncs()) == 2
    monkeypatch.setenv("HOST_TEST_SERVICE_PY", "2")
    align()  # alignment fails: logged, the Work still starts
    assert "sync-clock" in capsys.readouterr().err
    monkeypatch.setenv("HOST_TEST_SERVICE_PY", "0")
    align()  # not aligned yet: retried before the next Work
    align()
    assert len(syncs()) == 4


def test_SUR_11_serve_aligns_the_clock_only_for_an_installed_loopback_host_temporal(host_start):
    host_start.target.listen()
    host_start.run()
    assert isinstance(host_start.owners[-1]["before_work"], host_temporal.HostClockSync)
    host_start.run(flag=False)
    assert host_start.owners[-1]["before_work"] is None
    host_start.run(address="temporal.example:7233")
    assert host_start.owners[-1]["before_work"] is None
    host_start.service.unlink()
    host_start.run()
    assert host_start.owners[-1]["before_work"] is None
    assert not [call for call in host_start.calls() if call[:2] == ["service.py", "sync-clock"]]


def test_SUR_6_closed_port_starts_colima_then_temporal_before_owner(host_start, monkeypatch):
    monkeypatch.setenv("HOST_TEST_DOCKER", "1")
    host_start.activate()
    assert host_start.run() == [
        ["docker", "info"], ["colima", "start"],
        ["service.py", "start", "--port", str(host_start.port)], ["Owner"],
    ]


def test_SUR_6_running_docker_starts_only_temporal(host_start):
    host_start.activate()
    assert host_start.run() == [
        ["docker", "info"], ["service.py", "start", "--port", str(host_start.port)], ["Owner"],
    ]


def test_SUR_6_missing_host_service_logs_and_continues_to_owner(host_start, capsys):
    host_start.service.unlink()
    assert host_start.run() == [["Owner"]]
    assert "is not installed; continuing" in capsys.readouterr().err


def test_SUR_6_manual_serve_does_not_start_host_temporal(host_start):
    assert host_start.run(flag=False) == [["Owner"]]


@pytest.mark.parametrize("address", ["temporal.example:7233", "192.0.2.1:7233"])
def test_SUR_6_remote_temporal_never_invokes_host_commands(host_start, address):
    assert host_start.run(address=address) == [["Owner"]]


def test_SUR_6_localhost_uses_the_configured_port(host_start):
    host_start.activate()
    assert host_start.run(address=f"localhost:{host_start.port}")[-2:] == [
        ["service.py", "start", "--port", str(host_start.port)], ["Owner"],
    ]


def test_SUR_6_ipv6_loopback_open_port_skips_host_commands(host_start):
    try:
        listener = socket.socket(socket.AF_INET6)
        listener.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")
    with listener:
        listener.listen()
        assert host_start.run(address=f"[::1]:{listener.getsockname()[1]}") == [["Owner"]]


@pytest.mark.parametrize("command,expected", [
    ("colima", [["docker", "info"], ["colima", "start"], ["Owner"]]),
    ("service.py", [["docker", "info"], ["service.py", "start", "--port", "PORT"], ["Owner"]]),
])
def test_SUR_6_host_command_failure_is_logged_and_owner_still_constructed(host_start, monkeypatch, capsys, command, expected):
    monkeypatch.setenv("HOST_TEST_" + command.upper().replace(".", "_"), "2")
    if command == "colima":
        monkeypatch.setenv("HOST_TEST_DOCKER", "1")
    expected = [[str(host_start.port) if arg == "PORT" else arg for arg in call] for call in expected]
    assert host_start.run() == expected
    error = capsys.readouterr().err
    assert command in error and "fake host command refused" in error


def test_SUR_6_docker_down_without_colima_reports_manual_engine_start(host_start, monkeypatch, capsys):
    monkeypatch.setenv("HOST_TEST_DOCKER", "1")
    (host_start.binary_dir / "colima").unlink()
    assert host_start.run() == [["docker", "info"], ["Owner"]]
    assert "start your Docker engine manually" in capsys.readouterr().err


def test_SUR_6_host_command_timeout_is_bounded_logged_and_continues(host_start, monkeypatch, capsys):
    calls = []

    def timeout(argv, **kwargs):
        calls.append((argv, kwargs["timeout"]))
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(host_temporal.subprocess, "run", timeout)
    (host_start.binary_dir / "colima").unlink()
    assert host_start.run() == [["Owner"]]
    assert calls == [(["docker", "info"], 10)]
    assert "docker info" in capsys.readouterr().err


def test_SUR_6_port_still_closed_is_logged_without_delaying_owner_indefinitely(host_start, monkeypatch, capsys):
    monkeypatch.setenv("HOST_TEST_SKIP_LISTEN", "1")
    moments = iter((0, 6))
    monkeypatch.setattr(host_temporal, "time", SimpleNamespace(monotonic=lambda: next(moments)))
    assert host_start.run() == [
        ["docker", "info"], ["service.py", "start", "--port", str(host_start.port)], ["Owner"],
    ]
    assert "is still not listening after Host Temporal start" in capsys.readouterr().err
