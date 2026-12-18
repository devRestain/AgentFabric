"""Private process boundary for Git mailboxes. No checkout or ambient Git/SSH config."""
from __future__ import annotations

import math
import os
import re
import selectors
import signal
import subprocess
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from .canonical import sha256

GITLEAKS_VERSION = "8.24.3"
GITLEAKS_CONFIG = b"[extend]\nuseDefault = true\n"
GITLEAKS_CONFIG_DIGEST = "27630a96d6c55755cc37620f3933d5cab94b1eb78a726a32e11212972525d76e"
BARE_CONFIG = b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n"
_SSH_URL = re.compile(r"ssh://[a-zA-Z0-9_][a-zA-Z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*(?::[0-9]{1,5})?(/[a-zA-Z0-9_.-]+)+")
_OUTPUT_LIMIT = 4 * 1024 * 1024


class ToolError(RuntimeError):
    """Timed out, failed, or exceeded local tool bounds. No tool output is exposed."""


_deadline: ContextVar[float] = ContextVar("mailbox deadline", default=math.inf)
_lock: ContextVar[int | None] = ContextVar("mailbox store lock", default=None)


@contextmanager
def bounded(deadline: float):
    token = _deadline.set(min(deadline, _deadline.get()))
    try:
        yield
    finally:
        _deadline.reset(token)


@contextmanager
def inherited_lock(fd: int):
    token = _lock.set(fd)
    try:
        yield
    finally:
        _lock.reset(token)


def check_time() -> None:
    if time.monotonic() >= _deadline.get():
        raise ToolError("mailbox deadline spent")


def _absolute(path: Path) -> str:
    if not path.is_absolute() or any(c in str(path) for c in "\0\r\n"):
        raise ValueError("mailbox tools and files require absolute paths")
    return str(path)


def _timeout(value: float) -> None:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("mailbox timeout must be positive and finite")


def _env() -> dict[str, str]:
    return {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C", "TZ": "UTC", "HOME": os.devnull,
            "XDG_CONFIG_HOME": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_ATTR_NOSYSTEM": "1"}


def _run(argv: list[str], *, cwd: Path, timeout: float, env: dict[str, str] | None = None,
         data: bytes = b"", max_output: int = _OUTPUT_LIMIT) -> tuple[int, bytes]:
    # Disk-backed input avoids pipe deadlock. Drain bounded stdout, discard diagnostics
    # (which may include sensitive material) and terminate children as well on failure.
    _timeout(timeout)
    check_time()
    deadline = min(time.monotonic() + timeout, _deadline.get())
    with TemporaryFile(dir=cwd) as stream:
        stream.write(data)
        stream.seek(0)
        if time.monotonic() >= deadline:
            raise ToolError("mailbox deadline spent")
        fd = _lock.get()
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=env if env is not None else _env(),
                                    stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    start_new_session=True, shell=False, pass_fds=() if fd is None else (fd,))
        except OSError:
            raise ToolError("could not start mailbox tool") from None
        assert proc.stdout is not None
        try:
            with proc.stdout, selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                output = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not ready.select(remaining):
                        raise ToolError("mailbox tool timed out")
                    chunk = os.read(proc.stdout.fileno(), min(65536, max_output + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > max_output:
                        raise ToolError("mailbox tool output exceeded its bound")
            return proc.wait(timeout=max(0, deadline - time.monotonic())), bytes(output)
        except BaseException as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            # Do not let repeated interrupts drop the writer lock before reaping.
            while True:
                try:
                    proc.wait()
                    break
                except KeyboardInterrupt:
                    continue
            if isinstance(exc, subprocess.TimeoutExpired):
                raise ToolError("mailbox tool timed out") from None
            raise


@dataclass(frozen=True, slots=True)
class GitTools:
    git: Path
    ssh_keygen: Path
    fail_program: Path
    timeout: float

    def __post_init__(self) -> None:
        for path in (self.git, self.ssh_keygen, self.fail_program):
            _absolute(path)
        _timeout(self.timeout)


@dataclass(frozen=True, slots=True)
class SSHRemote:
    url: str
    ssh: Path
    launcher: Path
    known_hosts: Path
    identity: Path

    def __post_init__(self) -> None:
        if not _SSH_URL.fullmatch(self.url) or any(part in {".", ".."} for part in self.url.split("/")):
            raise ValueError("expected an explicit ssh://user@host[:port]/repo URL")
        for path in (self.ssh, self.launcher, self.known_hosts, self.identity):
            _absolute(path)
        if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(self.known_hosts)) or any(c in str(self.identity) for c in "%$"):
            raise ValueError("SSH trust and identity paths must not use SSH expansion")

    def environment(self) -> dict[str, str]:
        return {"GIT_SSH": str(self.launcher), "GIT_SSH_VARIANT": "ssh", "AF_MAILBOX_SSH": str(self.ssh),
                "AF_MAILBOX_HOSTS": str(self.known_hosts), "AF_MAILBOX_IDENTITY": str(self.identity)}


def _ssh_main() -> None:
    """Git's GIT_SSH executable, installed as operationkit-mailbox-ssh."""
    import sys

    ssh, hosts, identity = (os.environ.get(f"AF_MAILBOX_{key}", "") for key in ("SSH", "HOSTS", "IDENTITY"))
    if not all(Path(path).is_absolute() for path in (ssh, hosts, identity)):
        raise SystemExit(1)
    # Known-hosts filenames in OpenSSH -o options support token/variable expansion.
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", hosts):
        raise SystemExit(1)
    options = ["-F", os.devnull, "-i", identity, "-o", f"UserKnownHostsFile={hosts}",
               "-o", f"GlobalKnownHostsFile={os.devnull}", "-o", "StrictHostKeyChecking=yes",
               "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "CertificateFile=none",
               "-o", "PreferredAuthentications=publickey", "-o", "BatchMode=yes",
               "-o", "UpdateHostKeys=no", "-o", "ClearAllForwardings=yes"]
    os.execve(ssh, [ssh, *options, *sys.argv[1:]], _env())


def init_store(directory: Path, *, tools: GitTools) -> None:
    """Initialize a fresh, private bare SHA-1 object store. Never adopt a checkout's config."""
    _absolute(directory)
    directory.mkdir(mode=0o700)
    code, _ = _run([str(tools.git), "init", "--bare", "--object-format=sha1", "--template=",
                    "--initial-branch=main"], cwd=directory, timeout=tools.timeout)
    if code:
        raise ToolError("mailbox object store initialization failed")
    (directory / "config").write_bytes(BARE_CONFIG)


class Git:
    def __init__(self, directory: Path, tools: GitTools, allowed_signers: Path):
        self.directory = directory
        self.tools = tools
        self.allowed_signers = _absolute(allowed_signers)
        _absolute(directory)

    def call(self, *args: str, data: bytes = b"", max_output: int = _OUTPUT_LIMIT,
             remote: SSHRemote | Path | None = None, extra_env: dict[str, str] | None = None,
             extra_config: tuple[str, ...] = ()) -> tuple[int, bytes]:
        check_time()
        validate_store(self.directory)
        protocol = "file" if isinstance(remote, Path) else "ssh"
        argv = [str(self.tools.git), "--no-replace-objects", f"--git-dir={self.directory}"]
        settings = (f"core.hooksPath={os.devnull}", f"core.attributesFile={os.devnull}",
                    "credential.helper=", "maintenance.auto=false", "gc.auto=0", "fetch.fsckObjects=true",
                    "transfer.fsckObjects=true", "push.gpgSign=false", "protocol.allow=never",
                    f"protocol.{protocol}.allow=always", "gpg.format=ssh",
                    f"gpg.ssh.program={self.tools.ssh_keygen}", f"gpg.ssh.allowedSignersFile={self.allowed_signers}",
                    f"gpg.openpgp.program={self.tools.fail_program}", f"gpg.x509.program={self.tools.fail_program}",
                    *extra_config)
        for setting in settings:
            argv.extend(("-c", setting))
        env = _env()
        if isinstance(remote, SSHRemote):
            env.update(remote.environment())
        if extra_env:
            env.update(extra_env)
        return _run([*argv, *args], cwd=self.directory, env=env, timeout=self.tools.timeout,
                    data=data, max_output=max_output)

    def require(self, *args: str, **kwargs) -> bytes:
        code, output = self.call(*args, **kwargs)
        if code:
            raise ToolError(f"mailbox git {args[0]} failed")
        return output

    def ancestor(self, ancestor: str, descendant: str) -> bool:
        code, _ = self.call("merge-base", "--is-ancestor", ancestor, descendant)
        if code not in (0, 1):
            raise ToolError("mailbox ancestry unavailable")
        return code == 0


def validate_store(directory: Path) -> None:
    config = directory / "config"
    if (config.is_symlink() or not config.is_file() or config.stat().st_size != len(BARE_CONFIG)
            or config.read_bytes() != BARE_CONFIG):
        raise ToolError("mailbox requires an isolated bare object store")
    for name in ("config.worktree", "commondir", "gitdir", "shallow", "info/grafts", "objects/info/alternates",
                 "objects/info/http-alternates", "info/attributes"):
        if os.path.lexists(directory / name):
            raise ToolError("mailbox object store has unsupported local metadata")
    for name in ("HEAD", "packed-refs", "refs", "info", "objects", "objects/info", "objects/pack"):
        if (directory / name).is_symlink():
            raise ToolError("mailbox object store has redirected local metadata")
    if not all((directory / name).is_dir() for name in ("refs", "objects")) or not (directory / "HEAD").is_file():
        raise ToolError("mailbox object store is incomplete")


def recover_staging(git: Git) -> None:
    """Discard only Kit staging refs/locks, with the caller's exclusive writer lock."""
    if _lock.get() is None:
        raise ToolError("mailbox recovery requires the exclusive store lock")
    directory = git.directory
    validate_store(directory)
    for name in ("refs", "refs/mailbox", "refs/mailbox/incoming", "refs/mailbox/retained"):
        if (directory / name).is_symlink():
            raise ToolError("mailbox staging is redirected")
    root = directory / "refs/mailbox"
    locks = [root / "seen.lock", directory / "packed-refs.lock"]
    for subdir, pattern in (("incoming", r"[0-9a-f]{32}\.lock"), ("retained", r"[0-9a-f]{40}\.lock")):
        locks.extend(path for path in (root / subdir).glob("*.lock") if re.fullmatch(pattern, path.name))
    for path in locks:
        check_time()
        if path.exists(follow_symlinks=False):
            if path.is_symlink() or not path.is_file() or path.stat().st_uid != os.geteuid():
                raise ToolError("unrecognized mailbox lock")
            path.unlink()
    refs = git.require("for-each-ref", "--format=%(refname)", "refs/mailbox/incoming/")
    for raw in refs.splitlines():
        if not re.fullmatch(rb"refs/mailbox/incoming/[0-9a-f]{32}", raw):
            raise ToolError("unrecognized mailbox staging ref")
        git.require("update-ref", "--no-deref", "-d", raw.decode("ascii"))


def remote_arg(remote: SSHRemote | Path) -> str:
    # Absolute filesystem remotes are reserved for trusted local fixtures.
    return _absolute(remote) if isinstance(remote, Path) else remote.url


@dataclass(frozen=True, slots=True)
class Gitleaks:
    binary: Path
    scratch: Path
    timeout: float

    def __post_init__(self) -> None:
        _absolute(self.binary)
        _absolute(self.scratch)
        _timeout(self.timeout)

    def available(self) -> bool:
        try:
            status, version = _run([str(self.binary), "version"], cwd=self.scratch,
                                   timeout=self.timeout, max_output=256)
            return status == 0 and version.strip() == GITLEAKS_VERSION.encode("ascii")
        except ToolError:
            return False

    def __call__(self, files: tuple[bytes, ...]) -> bool:
        """Return True for clean, False for findings; raise ToolError on failure."""
        if not self.available() or sha256(GITLEAKS_CONFIG) != GITLEAKS_CONFIG_DIGEST:
            raise ToolError("pinned gitleaks version or configuration unavailable")
        with TemporaryDirectory(prefix="mailbox-scan-", dir=self.scratch) as tmp:
            root = Path(tmp)
            config, ignored, inputs = root / "config.toml", root / "empty", root / "inputs"
            config.write_bytes(GITLEAKS_CONFIG)
            ignored.mkdir()
            inputs.mkdir()
            for index, data in enumerate(files):
                check_time()
                (inputs / f"input-{index}.txt").write_bytes(data)
            # Do not expose the scratch path to gitleaks' default path allowlists.
            status, _ = _run([str(self.binary), "dir", "--config", str(config), "--gitleaks-ignore-path",
                              str(ignored), "--ignore-gitleaks-allow", "--redact=100", "--exit-code=3",
                              "--no-banner", "inputs"], cwd=root, timeout=self.timeout)
            if status not in (0, 3):
                raise ToolError("gitleaks scan failed")
            return status == 0
