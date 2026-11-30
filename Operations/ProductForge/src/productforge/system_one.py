"""TypeSafe System One binding and owner credential maintenance.

System One may supply judgments to graph nodes; it has no gate authority.
The maintenance check only lists models and never sends question requests.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import stat
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any

from typesafe_sdk import AsyncTypeSafeClient, TypeSafeAPIError

from productforge.config import ExecutorSpec, load_executors, repo_root


class SystemOneError(RuntimeError):
    """A credential or API maintenance failure with a key-free message."""


def _error_summary(error: BaseException) -> str:
    """Expose error identity and HTTP status, never SDK messages or metadata."""
    name = type(error).__name__
    if isinstance(error, SystemOneError):
        return f"{name}: {error}"
    if isinstance(error, TypeSafeAPIError) and type(error.status) is int:
        return f"{name} (HTTP {error.status})"
    return name


def _executor() -> ExecutorSpec:
    try:
        spec = load_executors()["system1"]
        if (
            spec.provider != "typesafe" or spec.mode != "api"
            or not spec.model or not spec.credential
        ):
            raise ValueError
        return spec
    except Exception as error:
        raise SystemOneError(
            f"System 1 requires a TypeSafe API executor binding ({_error_summary(error)})"
        ) from None


def _credential_path() -> Path:
    return repo_root() / _executor().credential


def _validate_key(value: Any) -> str:
    if not isinstance(value, str) or not value or any(
        not 33 <= ord(character) <= 126 for character in value
    ):
        raise SystemOneError("API key must be non-empty printable ASCII without whitespace")
    return value


def load_api_key(path: Path | None = None) -> str:
    """Load a private JSON credential, never including its contents in errors."""
    credential = _credential_path() if path is None else Path(path)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(credential, flags), encoding="utf-8") as source:
            metadata = os.fstat(source.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                raise SystemOneError("Credential must be a private regular file (mode 0600)")
            raw = json.load(source)
        if not isinstance(raw, dict) or set(raw) != {"api_key"}:
            raise SystemOneError("Credential must be a JSON object containing only api_key")
        return _validate_key(raw["api_key"])
    except SystemOneError:
        raise
    except Exception as error:
        raise SystemOneError(
            f"Cannot read a valid private TypeSafe credential ({_error_summary(error)})"
        ) from None


def client(**kw: Any) -> AsyncTypeSafeClient:
    """Construct a client with the stored key and pinned registry model explicitly.

    Transport, retry and timeout options may be supplied for API callers. The
    default API root is explicit so TYPESAFE_BASE_URL cannot redirect the key.
    """
    if "api_key" in kw or "model" in kw:
        raise SystemOneError("API key and model are controlled by the executor binding")
    spec = _executor()
    api_key = load_api_key()
    if kw.get("base_url") is None:
        kw["base_url"] = "https://api.typesafe.ai"
    try:
        return AsyncTypeSafeClient(api_key=api_key, model=spec.model, **kw)
    except SystemOneError:
        raise
    except Exception as error:
        raise SystemOneError(
            f"Cannot construct the TypeSafe API client ({_error_summary(error)})"
        ) from None


def _write_key(key: str) -> Path:
    key = _validate_key(key)
    credential = _credential_path()
    temporary: Path | None = None
    try:
        # mkdir(parents=True, mode=...) would leave intermediate dirs at 0755.
        missing = []
        directory = credential.parent
        while not directory.exists():
            missing.append(directory)
            directory = directory.parent
        for directory in reversed(missing):
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
        credential.parent.chmod(0o700)
        descriptor, name = tempfile.mkstemp(prefix=".typesafe-", dir=credential.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            os.fchmod(target.fileno(), 0o600)
            json.dump({"api_key": key}, target)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, credential)
        temporary = None
        return credential
    except Exception as error:
        raise SystemOneError(
            f"Cannot store the private TypeSafe credential ({_error_summary(error)})"
        ) from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _set_key() -> None:
    if sys.stdin.isatty():
        # Refuse getpass's echoing fallback when no usable terminal is present.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("TypeSafe API key: ")
    else:
        key = sys.stdin.read().removesuffix("\n").removesuffix("\r")
    credential = _write_key(key)
    suffix = key[-4:] if len(key) > 4 else ""
    print(f"{credential} ts_…{suffix}")


async def _check() -> None:
    model = _executor().model
    try:
        async with client() as api:
            names = [entry.name for entry in (await api.models.list()).models]
    except SystemOneError:
        raise
    except Exception as error:
        # SDK/HTTP exception text may contain request or response content.
        raise SystemOneError(f"TypeSafe models check failed ({_error_summary(error)})") from None
    # Prevent even an unexpected server echo from printing the stored secret.
    key = load_api_key()
    for name in names:
        print(name.replace(key, "[redacted]"))
    if model in names:
        print(f"Registry model {model}: listed")
    elif re.fullmatch(r"jev-\d+\.\d+\.\d+", model):
        print(f"Registry model {model}: unlisted versioned ID; accepted per TypeSafe docs")
        print("Question requests were not sent; model execution was not checked.")
    else:
        raise SystemOneError("Registry model is not listed or a documented versioned ID")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("set-key", "check"))
    args = parser.parse_args(argv)
    try:
        if args.action == "set-key":
            _set_key()
        else:
            asyncio.run(_check())
        return 0
    except (Exception, KeyboardInterrupt) as error:
        # Do not emit raw exceptions, tracebacks, input, HTTP bodies or headers.
        print(f"System 1 {args.action} failed: {_error_summary(error)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
