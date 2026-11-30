"""Offline credential, explicit SDK binding and model-list maintenance checks."""

from __future__ import annotations

import io
import json
import stat
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx2 import Headers
from typesafe_sdk import (
    TypeSafeAPIConnectionError,
    TypeSafeAPIError,
    TypeSafeAPITimeoutError,
    TypeSafeAuthenticationError,
    TypeSafePermissionDeniedError,
    TypeSafeRateLimitError,
)

from productforge import system_one

# Synthetic test values, never a service credential.
TEST_KEY = "synthetic-key-for-offline-tests-1234"


@pytest.fixture(autouse=True)
def private_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(system_one, "repo_root", lambda: tmp_path)

    def forbid_sdk(**kw):
        raise AssertionError("Tests must replace the SDK with an offline fake")

    monkeypatch.setattr(system_one, "AsyncTypeSafeClient", forbid_sdk)
    return tmp_path


def credential_file(root: Path, content: str | None = None, mode: int = 0o600) -> Path:
    path = root / "States/Operations/productforge/typesafe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"api_key": TEST_KEY}) if content is None else content)
    path.chmod(mode)
    return path


def test_set_key_atomic_private_rotation(private_root, monkeypatch, capsys) -> None:
    credential = credential_file(private_root)
    old_content = credential.read_bytes()
    new_key = "synthetic-rotated-offline-key-5678"
    replace = system_one.os.replace
    replacements = []

    def observe_replace(source, target):
        assert source.parent == target.parent
        assert stat.S_IMODE(source.stat().st_mode) == 0o600
        assert target.read_bytes() == old_content
        replacements.append((source, target))
        replace(source, target)

    monkeypatch.setattr(system_one.os, "replace", observe_replace)
    monkeypatch.setattr(system_one.sys, "stdin", io.StringIO(new_key + "\n"))
    assert system_one.main(["set-key"]) == 0
    assert len(replacements) == 1
    assert json.loads(credential.read_text()) == {"api_key": new_key}
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600
    assert stat.S_IMODE(credential.parent.stat().st_mode) == 0o700
    assert list(credential.parent.iterdir()) == [credential]
    output = capsys.readouterr()
    assert output.out == f"{credential} ts_…5678\n"
    assert TEST_KEY not in output.out + output.err
    assert new_key not in output.out + output.err


def test_set_key_creates_private_parent_hierarchy(private_root, monkeypatch, capsys) -> None:
    monkeypatch.setattr(system_one.sys, "stdin", io.StringIO(TEST_KEY + "\r\n"))
    assert system_one.main(["set-key"]) == 0
    for relative in ("States", "States/Operations", "States/Operations/productforge"):
        assert stat.S_IMODE((private_root / relative).stat().st_mode) == 0o700
    assert system_one.load_api_key() == TEST_KEY
    output = capsys.readouterr()
    assert TEST_KEY not in output.out + output.err


def test_set_key_uses_getpass_in_tty(monkeypatch, capsys) -> None:
    class Terminal(io.StringIO):
        def isatty(self):
            return True

        def read(self, *args):
            pytest.fail("TTY key must be read without echo through getpass")

    prompts = []

    def getpass(prompt):
        prompts.append(prompt)
        return TEST_KEY

    monkeypatch.setattr(system_one.sys, "stdin", Terminal())
    monkeypatch.setattr(system_one.getpass, "getpass", getpass)
    assert system_one.main(["set-key"]) == 0
    assert prompts == ["TypeSafe API key: "]
    assert TEST_KEY not in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["", " ", "tab\tkey", "a b", "é", "a\x00b", "a\x7fb", TEST_KEY + "\n\n"])
def test_set_key_rejects_invalid_input(private_root, monkeypatch, capsys, bad) -> None:
    monkeypatch.setattr(system_one.sys, "stdin", io.StringIO(bad))
    assert system_one.main(["set-key"]) == 1
    assert not (private_root / "States").exists()
    output = capsys.readouterr()
    assert output.out == ""
    assert TEST_KEY not in output.err


def test_failed_replace_preserves_original_and_cleans_temp(private_root, monkeypatch, capsys) -> None:
    credential = credential_file(private_root)
    original = credential.read_bytes()

    def fail_replace(source, target):
        raise OSError(TEST_KEY)

    monkeypatch.setattr(system_one.os, "replace", fail_replace)
    monkeypatch.setattr(system_one.sys, "stdin", io.StringIO("synthetic-new-key"))
    assert system_one.main(["set-key"]) == 1
    assert credential.read_bytes() == original
    assert list(credential.parent.iterdir()) == [credential]
    output = capsys.readouterr()
    assert TEST_KEY not in output.out + output.err


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o604, 0o660, 0o606])
def test_load_refuses_public_modes_without_leaking(private_root, mode) -> None:
    credential = credential_file(private_root, mode=mode)
    with pytest.raises(system_one.SystemOneError, match="private regular file") as error:
        system_one.load_api_key(credential)
    assert TEST_KEY not in str(error.value)


@pytest.mark.parametrize("content", [
    '{"api_key": "' + TEST_KEY + '",',
    json.dumps([TEST_KEY]),
    json.dumps({"wrong": TEST_KEY}),
    json.dumps({"api_key": TEST_KEY, "extra": True}),
    json.dumps({"api_key": None}),
    json.dumps({"api_key": TEST_KEY + " "}),
])
def test_load_refuses_malformed_without_leaking(private_root, content) -> None:
    credential = credential_file(private_root, content)
    with pytest.raises(system_one.SystemOneError) as error:
        system_one.load_api_key(credential)
    assert TEST_KEY not in "".join(traceback.format_exception(error.value))


def test_load_refuses_symlinks_and_missing_files(private_root) -> None:
    credential = credential_file(private_root)
    link = private_root / "key-link"
    link.symlink_to(credential)
    for path in (link, private_root / "missing", credential.parent):
        with pytest.raises(system_one.SystemOneError):
            system_one.load_api_key(path)


@pytest.mark.parametrize("options", [{}, {"base_url": None}])
def test_client_uses_explicit_binding_and_preserves_environment(private_root, monkeypatch, options) -> None:
    credential_file(private_root)
    for name in ("TYPESAFE_API_KEY", "TYPESAFE_DEFAULT_MODEL", "TYPESAFE_BASE_URL"):
        monkeypatch.setenv(name, "synthetic-env-value-must-not-be-used")
    environment = dict(system_one.os.environ)
    captured = {}
    instance = object()

    def fake_sdk(**kw):
        captured.update(kw)
        return instance

    monkeypatch.setattr(system_one, "AsyncTypeSafeClient", fake_sdk)
    assert system_one.client(timeout=5, **options) is instance
    assert captured == {
        "api_key": TEST_KEY, "model": "jev-1.14.0",
        "base_url": "https://api.typesafe.ai", "timeout": 5,
    }
    assert dict(system_one.os.environ) == environment


@pytest.mark.parametrize("kw", [{"api_key": "override"}, {"model": "jev-latest"}])
def test_client_refuses_identity_override(kw) -> None:
    with pytest.raises(system_one.SystemOneError, match="controlled"):
        system_one.client(**kw)


def test_client_sanitizes_sdk_constructor_failure(private_root, monkeypatch) -> None:
    credential_file(private_root)

    def fail_sdk(**kw):
        raise ValueError(TEST_KEY)

    monkeypatch.setattr(system_one, "AsyncTypeSafeClient", fail_sdk)
    with pytest.raises(system_one.SystemOneError) as error:
        system_one.client()
    assert TEST_KEY not in "".join(traceback.format_exception(error.value))


@pytest.mark.parametrize("names, expected, result", [
    (["jev-latest", "jev-preview"], "unlisted versioned ID; accepted per TypeSafe docs", 0),
    (["jev-1.14.0"], "Registry model jev-1.14.0: listed", 0),
    (None, "TypeSafe models check failed (RuntimeError)", 1),
])
def test_check_only_lists_models(private_root, monkeypatch, capsys, names, expected, result) -> None:
    credential_file(private_root)
    calls = []

    class FakeClient:
        def __init__(self, **kw):
            assert kw["api_key"] == TEST_KEY
            assert kw["model"] == "jev-1.14.0"
            self.models = SimpleNamespace(list=self.list_models)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            calls.append("closed")

        async def list_models(self):
            calls.append("models.list")
            if names is None:
                raise RuntimeError(TEST_KEY)
            return SimpleNamespace(models=[SimpleNamespace(name=name) for name in names])

        async def system_one(self, *args, **kw):
            pytest.fail("Maintenance check must not spend question tokens")

    monkeypatch.setattr(system_one, "AsyncTypeSafeClient", FakeClient)
    assert system_one.main(["check"]) == result
    assert calls == ["models.list", "closed"]
    output = capsys.readouterr()
    assert expected in output.out + output.err
    assert TEST_KEY not in output.out + output.err
    if names:
        for name in names:
            assert name in output.out


@pytest.mark.parametrize("error_type, status", [
    (TypeSafeAuthenticationError, 401),
    (TypeSafePermissionDeniedError, 403),
    (TypeSafeRateLimitError, 429),
    (TypeSafeAPIError, 503),
    (TypeSafeAPIConnectionError, None),
    (TypeSafeAPITimeoutError, None),
])
def test_check_reports_error_class_and_http_status_only(
    private_root, monkeypatch, capsys, error_type, status,
) -> None:
    credential_file(private_root)
    if status is not None:
        error = error_type(
            status,
            {"body": TEST_KEY, "message": "private-body-marker"},
            Headers({"authorization": TEST_KEY, "x-typesafe-request-id": "private-header-marker"}),
            message=TEST_KEY,
            endpoint="private-endpoint-marker",
        )
    elif error_type is TypeSafeAPITimeoutError:
        error = error_type(5.0)
    else:
        error = error_type(TEST_KEY)

    class FailingClient:
        def __init__(self, **kw):
            self.models = SimpleNamespace(list=self.list_models)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def list_models(self):
            raise error

    monkeypatch.setattr(system_one, "AsyncTypeSafeClient", FailingClient)
    assert system_one.main(["check"]) == 1
    output = capsys.readouterr()
    identity = error_type.__name__ + (f" (HTTP {status})" if status is not None else "")
    assert output.out == ""
    assert output.err == f"System 1 check failed: SystemOneError: TypeSafe models check failed ({identity})\n"
    for secret in (TEST_KEY, "private-body-marker", "private-header-marker", "private-endpoint-marker"):
        assert secret not in output.out + output.err
    assert "Traceback" not in output.err


@pytest.mark.parametrize("kind, expected", [
    ("missing", "FileNotFoundError"),
    ("mode", "Credential must be a private regular file (mode 0600)"),
    ("json", "JSONDecodeError"),
    ("shape", "Credential must be a JSON object containing only api_key"),
])
def test_check_keeps_credential_diagnostics_key_free(private_root, capsys, kind, expected) -> None:
    if kind == "mode":
        credential_file(private_root, mode=0o644)
    elif kind == "json":
        credential_file(private_root, '{"api_key": "' + TEST_KEY + '",')
    elif kind == "shape":
        credential_file(private_root, json.dumps({"wrong": TEST_KEY}))
    assert system_one.main(["check"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "SystemOneError:" in output.err
    assert expected in output.err
    assert TEST_KEY not in output.err
    assert "Traceback" not in output.err


def test_main_unknown_error_prints_only_class(monkeypatch, capsys) -> None:
    def fail():
        raise ValueError(TEST_KEY)

    monkeypatch.setattr(system_one, "_set_key", fail)
    assert system_one.main(["set-key"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "System 1 set-key failed: ValueError\n"
    assert TEST_KEY not in output.err
