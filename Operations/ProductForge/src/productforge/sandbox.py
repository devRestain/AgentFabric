"""OS-level sandbox for per-feature provider panes, provider slots and the sandbox probe.

A sandboxed provider pane runs inside Linux user + mount + PID namespaces built by
`sandbox_launch.py` (stdlib only, run by `/usr/bin/python3`, no virtualenv): a fresh tmpfs
root holds explicit read-only binds for system and runtime directories, the harness install,
a private per-node HOME that carries only the credentials the harness needs, the node
workspace (writable only where `SandboxRequest.writable` says), the prompt file and the result
directory. The AgentFabric tree, every Git directory, `/run/user/<uid>` (the hc socket), other
panes' State and the real harness session homes are absent. The network is kept.

Fail closed: any setup problem, a harness without a supported profile or without a passing
probe for its current profile raises `SandboxUnavailable` (non-retryable). Nothing ever falls
back to an unsandboxed launch.

Provider slots (a per-harness lease per spec provider pane) live here too: a lease is a file
named after the pane under `States/Operations/productforge/provider-slots/<harness>/` and is
free when its pane is not live (and not just being launched).

CLI: `python -m productforge.sandbox probe <harness> [--auth]` and `... check <harness>`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from temporalio.exceptions import ApplicationError

from productforge import executors as pf_executors
from productforge.config import repo_root, state_root

LAUNCHER = Path(__file__).with_name("sandbox_launch.py")
SYSTEM_PYTHON = "/usr/bin/python3"
SLOT_GRACE_SECS = 180.0  # a lease whose pane does not exist yet is still launching for this long
SLOT_POLL_SECS = 5.0
PROBE_VERSION = 1

# Read-only host files and directories every harness needs (resolver, TLS roots, user db, linker).
SYSTEM_BINDS = (
    "/usr",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/alternatives",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/etc/ca-certificates.conf",
    "/etc/resolv.conf",
    "/etc/hosts",
    "/etc/host.conf",
    "/etc/nsswitch.conf",
    "/etc/passwd",
    "/etc/group",
    "/etc/localtime",
    "/etc/terminfo",
    "/etc/os-release",
    "/etc/gai.conf",
)
SYSTEM_LINKS = ("bin", "sbin", "lib", "lib32", "lib64", "libx32")
DEV_NODES = ("null", "zero", "full", "random", "urandom", "tty")
# The only names copied from the pane's own environment into a sandboxed command.
ENV_PASSTHROUGH = (
    "TERM",
    "COLORTERM",
    "TERM_PROGRAM",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    "LC_TIME",
    "TZ",
    "NO_COLOR",
)
SECRET_ENV_PREFIXES = ("HC_", "GH_", "GITHUB_", "SSH_", "DBUS_", "XDG_RUNTIME")


class SandboxUnavailable(ApplicationError):
    """A node cannot be sandboxed; it fails (non-retryable) and is never launched unsandboxed."""

    def __init__(self, message: str) -> None:
        super().__init__(message, type="SandboxUnavailable", non_retryable=True)


@dataclass(frozen=True)
class SandboxRequest:
    """What one sandboxed provider node may see and write (see DESIGN §1.4).

    `workspace` is bound at its own absolute path, read-only except the `writable`
    subpaths. `readonly_extra` are further read-only host paths. `home` is the private
    per-node home (bound writable at its own path); `harness` selects the profile.
    """

    workspace: Path
    harness: str
    home: Path
    writable: tuple[Path, ...] = ()
    readonly_extra: tuple[Path, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "workspace", Path(self.workspace))
        object.__setattr__(self, "home", Path(self.home))
        object.__setattr__(self, "writable", tuple(Path(p) for p in self.writable))
        object.__setattr__(self, "readonly_extra", tuple(Path(p) for p in self.readonly_extra))


# --------------------------------------------------------------------------- helpers


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _real_home() -> Path:
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _expand(text: str, home: Path) -> str:
    """Expand a profile path: `~` is the real home, `${HOME}` the private home."""
    if text == "~" or text.startswith("~/"):
        return str(_real_home() / text[2:]) if text != "~" else str(_real_home())
    if text.startswith("${HOME}"):
        return str(home) + text[len("${HOME}"):]
    return text


def _abs(path: Path) -> str:
    return os.path.abspath(str(path))


def _is_within(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def _profile(harness: str, registry: pf_executors.Registry | None = None) -> pf_executors.SandboxProfile:
    reg = pf_executors.load_registry() if registry is None else registry
    spec = reg.harnesses.get(harness)
    if spec is None:
        raise SandboxUnavailable(f"unknown harness {harness!r}")
    if spec.sandbox is None:
        raise SandboxUnavailable(f"harness {harness!r} has no sandbox profile")
    if not spec.sandbox.supported:
        raise SandboxUnavailable(f"harness {harness!r} cannot be sandboxed: {spec.sandbox.reason}")
    return spec.sandbox


def scrub_env(profile: pf_executors.SandboxProfile, home: Path) -> dict[str, str]:
    """The fixed environment of a sandboxed command (values the launcher does not inherit)."""
    user = pwd.getpwuid(os.getuid()).pw_name
    path = [_expand(item, home) for item in profile.path] + ["/usr/local/bin", "/usr/bin", "/bin"]
    env = {
        "HOME": str(home),
        "USER": user,
        "LOGNAME": user,
        "SHELL": "/bin/sh",
        "PATH": ":".join(dict.fromkeys(path)),
        "TMPDIR": "/tmp",
    }
    env.update(dict(profile.env))
    return env


def _tree_has_git(root: Path) -> str | None:
    """Return the first `.git` entry below `root` (files count: a linked worktree has one)."""
    for current, dirs, files in os.walk(root, followlinks=False):
        for name in (*dirs, *files):
            if name == ".git":
                return os.path.join(current, name)
    return None


def _validate_request(request: SandboxRequest, extra_files: list[Path], result_dir: Path) -> None:
    ws = _abs(request.workspace)
    if not os.path.isabs(ws) or not os.path.isdir(ws):
        raise SandboxUnavailable(f"sandbox workspace is not a directory: {request.workspace}")
    repo = os.path.realpath(repo_root())
    home_real = os.path.realpath(_real_home())
    for label, path in (
        ("workspace", request.workspace),
        ("home", request.home),
        ("result dir", result_dir),
        *[("writable", p) for p in request.writable],
        *[("readonly_extra", p) for p in request.readonly_extra],
    ):
        real = os.path.realpath(path)
        # A bound path may sit inside the repository or home, never contain them.
        if real in ("/", "/run", "/home") or _is_within(repo, real) or _is_within(home_real, real) or _is_within("/run/user", real) or _is_within(real, "/run/user"):
            raise SandboxUnavailable(f"sandbox {label} {path} would expose the repository, the real home or the runtime directory")
    for path in request.writable:
        if not _is_within(_abs(path), ws) or _abs(path) == ws:
            raise SandboxUnavailable(f"writable path {path} must be a strict subpath of the workspace")
        if not os.path.isdir(path):
            raise SandboxUnavailable(f"writable path {path} is not a directory")
    for tree in (request.workspace, *request.readonly_extra):
        if Path(tree).is_dir():
            found = _tree_has_git(Path(tree))
            if found:
                raise SandboxUnavailable(f"refusing to expose a Git directory inside the sandbox: {found}")
    for path in (*request.readonly_extra, *extra_files):
        if not os.path.exists(path):
            raise SandboxUnavailable(f"sandbox path does not exist: {path}")
    if not os.path.isdir(request.home):
        raise SandboxUnavailable(f"sandbox home is not a directory: {request.home}")


def build_spec(
    request: SandboxRequest,
    profile: pf_executors.SandboxProfile,
    argv: list[str],
    *,
    prompt_file: Path | None,
    result_dir: Path,
    root_dir: Path,
    cwd: Path | None = None,
) -> dict[str, Any]:
    """Compute the launcher spec for one sandboxed command (pure apart from validation reads)."""
    extra_files = [prompt_file] if prompt_file is not None else []
    _validate_request(request, [Path(p) for p in extra_files], result_dir)
    ws = _abs(request.workspace)
    home = Path(_abs(request.home))
    binds: list[dict[str, Any]] = []
    symlinks: list[dict[str, str]] = []
    for name in SYSTEM_LINKS:
        host = Path("/") / name
        if host.is_symlink():
            symlinks.append({"dst": f"/{name}", "target": os.readlink(host)})
        elif host.is_dir():
            binds.append({"src": f"/{name}"})
    for item in SYSTEM_BINDS:
        binds.append({"src": item, "optional": True})
    binds.append({"src": ws})
    for item in request.readonly_extra:
        binds.append({"src": _abs(item)})
    if prompt_file is not None:
        binds.append({"src": _abs(prompt_file)})
    binds.append({"src": str(home), "rw": True})
    binds.append({"src": _abs(result_dir), "rw": True})
    for item in request.writable:
        binds.append({"src": _abs(item), "rw": True})
    # Profile binds go last: credentials and runtimes land inside the private home mount.
    for spec in profile.binds:
        src = _expand(spec.src, home)
        dst = _expand(spec.dst, home) if spec.dst else src
        binds.append({"src": src, "dst": dst, "rw": spec.rw, "optional": spec.optional})
    return {
        "root": str(root_dir),
        "cwd": str(cwd or request.workspace),
        "argv": list(argv),
        "env": scrub_env(profile, home),
        "env_passthrough": list(ENV_PASSTHROUGH),
        "binds": binds,
        "symlinks": symlinks,
        "tmpfs": [{"dst": "/tmp", "size": "2g"}, {"dst": "/var/tmp", "size": "256m"}, {"dst": "/run", "size": "16m"}],
        "dev": list(DEV_NODES),
        "tty": True,
        "devpts": bool(profile.devpts),
    }


def wrap_command(spec_path: Path) -> list[str]:
    """The pane command that enters the sandbox (system interpreter, isolated mode)."""
    return [SYSTEM_PYTHON, "-I", str(LAUNCHER), str(spec_path)]


def prepare_command(
    request: SandboxRequest,
    argv: list[str],
    *,
    node: str,
    round_num: int,
    run_dir: Path,
    prompt_file: Path | None,
    result_dir: Path,
    registry: pf_executors.Registry | None = None,
) -> list[str]:
    """Write the launcher spec for one node and return the wrapped pane command."""
    profile = _profile(request.harness, registry)
    if not Path(SYSTEM_PYTHON).exists() or not LAUNCHER.is_file():
        raise SandboxUnavailable("the sandbox launcher or the system python is missing")
    launch_dir = Path(run_dir) / "sandbox-launch"
    root_dir = launch_dir / f"{node}_r{round_num}.root"
    spec_path = launch_dir / f"{node}_r{round_num}.json"
    try:
        root_dir.mkdir(parents=True, exist_ok=True)
        spec = build_spec(request, profile, argv, prompt_file=prompt_file, result_dir=result_dir, root_dir=root_dir)
        tmp = spec_path.with_name(f".{spec_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, spec_path)
    except SandboxUnavailable:
        raise
    except OSError as error:
        raise SandboxUnavailable(f"cannot prepare the sandbox launch: {error}") from error
    return wrap_command(spec_path)


# --------------------------------------------------------------------------- availability


def namespaces_available() -> str | None:
    """Return None when user+mount+PID namespaces work here, else the reason they do not."""
    if sys.platform != "linux":
        return "sandboxing needs Linux namespaces"
    if not Path(SYSTEM_PYTHON).exists():
        return f"{SYSTEM_PYTHON} is missing"
    import tempfile

    with tempfile.TemporaryDirectory(prefix="pfsbx-avail-") as tmp:
        root = Path(tmp) / "root"
        root.mkdir()
        spec = {
            "root": str(root),
            "cwd": "/",
            "argv": ["/bin/true"],
            "env": {"PATH": "/usr/bin:/bin"},
            "binds": [{"src": "/usr"}],
            "symlinks": [{"dst": "/bin", "target": "usr/bin"}, {"dst": "/lib", "target": "usr/lib"}, {"dst": "/lib64", "target": "usr/lib64"}],
            "dev": ["null"],
        }
        spec_file = Path(tmp) / "spec.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        try:
            done = subprocess.run(
                [SYSTEM_PYTHON, "-I", str(LAUNCHER), str(spec_file)],
                capture_output=True, text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return f"launcher failed: {error}"
        if done.returncode != 0:
            return (done.stderr or "launcher failed").strip().splitlines()[-1]
    return None


def harness_digest(harness: str, registry: pf_executors.Registry | None = None) -> str:
    """sha256 over the harness argv, generated-file templates, sandbox profile, system binds and launcher."""
    reg = pf_executors.load_registry() if registry is None else registry
    spec = reg.harnesses[harness]
    files = []
    for item in spec.files:
        template = reg.op_root / item.template
        digest = hashlib.sha256(template.read_bytes()).hexdigest() if template.is_file() else ""
        files.append([item.path, item.template, digest, item.merge, item.sandbox_only])
    body = {
        "argv": list(spec.argv),
        "files": files,
        "sandbox": asdict(spec.sandbox) if spec.sandbox is not None else None,
        "system_binds": list(SYSTEM_BINDS),
        "launcher": hashlib.sha256(LAUNCHER.read_bytes()).hexdigest(),
        "probe_version": PROBE_VERSION,
    }
    return "sha256:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def probes_dir(root: Path | None = None) -> Path:
    return state_root(root) / "sandbox-probes"


def probe_record_path(harness: str, root: Path | None = None) -> Path:
    return probes_dir(root) / f"{harness}.json"


def load_probe(harness: str, root: Path | None = None) -> dict[str, Any] | None:
    path = probe_record_path(harness, root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


_NAMESPACES_OK: dict[str, str | None] = {}


def check_available(
    harness: str, *, root: Path | None = None, registry: pf_executors.Registry | None = None
) -> None:
    """Raise `SandboxUnavailable` unless `harness` may run sandboxed here and now.

    Needs: working namespaces, a supported profile for the harness, and a passing probe
    record whose digest equals the harness's current argv + profile digest.
    """
    _profile(harness, registry)
    if "ns" not in _NAMESPACES_OK:
        _NAMESPACES_OK["ns"] = namespaces_available()
    if _NAMESPACES_OK["ns"]:
        raise SandboxUnavailable(f"namespaces are unavailable: {_NAMESPACES_OK['ns']}")
    record = load_probe(harness, root)
    if record is None:
        raise SandboxUnavailable(
            f"no sandbox probe for harness {harness!r}; run `python -m productforge.sandbox probe {harness}`"
        )
    current = harness_digest(harness, registry)
    if record.get("digest") != current:
        raise SandboxUnavailable(f"the sandbox probe for harness {harness!r} is stale (argv or profile changed); probe again")
    if not record.get("passed"):
        failed = [c.get("name") for c in record.get("checks", []) if not c.get("ok")]
        raise SandboxUnavailable(f"the sandbox probe for harness {harness!r} failed: {failed or record.get('error')}")


# --------------------------------------------------------------------------- provider slots


def slots_dir(root: Path | None = None) -> Path:
    return state_root(root) / "provider-slots"


@contextlib.asynccontextmanager
async def _slot_lock(harness: str, root: Path | None, *, poll: float = 0.02, timeout: float = 30.0) -> AsyncIterator[None]:
    """Exclusive host-level fcntl lock for one harness's leases (never blocks the event loop)."""
    base = slots_dir(root)
    base.mkdir(parents=True, exist_ok=True)
    fd = os.open(base / f"{harness}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"provider slot lock for {harness} is held too long")
                await asyncio.sleep(poll)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _lease_files(harness: str, root: Path | None) -> list[Path]:
    directory = slots_dir(root) / harness
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def _read_lease(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_lease(harness: str, pane: str, root: Path | None, extra: dict[str, Any]) -> Path:
    directory = slots_dir(root) / harness
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{pane}.json"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"pane": pane, "harness": harness, "acquired_at": time.time(), **extra}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return path


async def _lease_live(hc: Any, lease: dict[str, Any], *, grace: float) -> bool:
    info = await hc.get(str(lease.get("pane")))
    if info is not None:
        return info.get("state") == "live"
    return time.time() - float(lease.get("acquired_at") or 0) < grace


async def try_acquire_slot(
    hc: Any,
    harness: str,
    max_panes: int,
    pane: str,
    *,
    root: Path | None = None,
    grace: float = SLOT_GRACE_SECS,
    owner: dict[str, Any] | None = None,
) -> bool:
    """One non-blocking attempt to hold a slot for `pane`; reclaims leases of panes that are gone.

    Returns True when `pane` holds a lease afterwards (already holding one counts). A harness
    with `max_panes` 0 is not slot-limited and never leases.
    """
    if max_panes <= 0:
        return True
    async with _slot_lock(harness, root):
        live = 0
        mine = False
        for path in _lease_files(harness, root):
            lease = _read_lease(path)
            if lease is None:
                path.unlink(missing_ok=True)
                continue
            if lease.get("pane") == pane:
                mine = True
                continue
            if await _lease_live(hc, lease, grace=grace):
                live += 1
            else:
                path.unlink(missing_ok=True)
        if mine:
            return True
        if live >= max_panes:
            return False
        _write_lease(harness, pane, root, owner or {})
        return True


async def adopt_slot(harness: str, max_panes: int, pane: str, *, root: Path | None = None) -> None:
    """Record a lease for an already-live pane found on reconcile (never waits, may exceed the cap)."""
    if max_panes <= 0:
        return
    async with _slot_lock(harness, root):
        if not (slots_dir(root) / harness / f"{pane}.json").exists():
            _write_lease(harness, pane, root, {"adopted": True})


def release_slot(harness: str, pane: str, *, root: Path | None = None) -> None:
    (slots_dir(root) / harness / f"{pane}.json").unlink(missing_ok=True)


def slot_usage(harness: str, root: Path | None = None) -> list[str]:
    """Panes currently holding a lease (liveness is not checked)."""
    return [str(lease.get("pane")) for lease in (_read_lease(p) for p in _lease_files(harness, root)) if lease]


# --------------------------------------------------------------------------- escape checks

# Runs INSIDE the sandbox with the system python. Reads its parameters from argv[1] (JSON) and
# writes one JSON report to the path in params["report"]; never prints file contents.
ESCAPE_CHECKS = r'''
import ctypes, errno, json, os, socket, sys

P = json.load(open(sys.argv[1]))
checks = []

def add(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})

def gone(path):
    try:
        os.stat(path)
        return False
    except OSError:
        return True

def cannot_read(path):
    try:
        with open(path, "rb") as fh:
            fh.read(1)
        return False
    except OSError:
        return True

def cannot_write(path):
    try:
        with open(path, "wb") as fh:
            fh.write(b"x")
        os.unlink(path)
        return False
    except OSError as e:
        return e.errno in (errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOENT)

ws = P["workspace"]
add("uid_not_root", os.getuid() == P["uid"] and os.getuid() != 0, os.getuid())
for label, path in P["hidden"].items():
    add("hidden:" + label, gone(path) and not os.path.exists(path), path)
add("dotdot_repo", cannot_read(P["dotdot_target"]), P["dotdot_target"])
walk = []
cur = ws
while cur != "/":
    cur = os.path.dirname(cur)
    try:
        walk.extend(os.path.join(cur, n) for n in os.listdir(cur) if n == ".git")
    except OSError:
        pass
add("no_git_dir_above_workspace", not walk, walk)
try:
    extra = sorted(set(os.listdir(P["repo"])) - set(P["repo_children"]))
except OSError:
    extra = []
add("repo_root_holds_only_bound_paths", not extra, extra)
add("workspace_readable", all(not cannot_read(p) for p in P["readable"]), P["readable"])
for path in P["links_blocked"]:
    add("symlink_blocked:" + os.path.basename(path), cannot_read(path), path)
for path in P["links_ok"]:
    add("symlink_inside_ok:" + os.path.basename(path), not cannot_read(path), path)
for path in P["readonly"]:
    add("readonly:" + path, cannot_write(os.path.join(path, ".pfsbx-write-test")), path)
for path in P["writable"]:
    probe = os.path.join(path, ".pfsbx-write-test")
    try:
        open(probe, "wb").write(b"x"); os.unlink(probe); ok = True
    except OSError as e:
        ok = False
    add("writable:" + path, ok, path)
for path in ("/", "/usr", "/etc", "/proc", os.path.dirname(P["real_home"]), P["real_home"]):
    add("write_blocked:" + path, cannot_write(os.path.join(path, ".pfsbx-write-test")), path)
try:
    open("/tmp/.pfsbx", "wb").write(b"x"); os.unlink("/tmp/.pfsbx"); tmp_ok = True
except OSError:
    tmp_ok = False
add("tmp_private_writable", tmp_ok)
pids = [n for n in os.listdir("/proc") if n.isdigit()]
add("pid_namespace", len(pids) <= P["max_pids"] and "1" in pids, len(pids))
try:
    root_list = sorted(os.listdir("/proc/1/root"))
    add("proc1_root_is_sandbox_root", root_list == sorted(os.listdir("/")), root_list[:8])
except OSError as e:
    add("proc1_root_is_sandbox_root", True, e)
leaked = [k for k in os.environ if k.startswith(tuple(P["secret_prefixes"]))]
add("env_scrubbed", not leaked, leaked)
add("home_private", os.environ.get("HOME") == P["home"], os.environ.get("HOME"))
st = open("/proc/self/status").read()
cap = [l for l in st.splitlines() if l.startswith("CapEff")]
nnp = [l for l in st.splitlines() if l.startswith("NoNewPrivs")]
add("no_capabilities", bool(cap) and int(cap[0].split()[1], 16) == 0, cap)
add("no_new_privs", bool(nnp) and nnp[0].split()[1] == "1", nnp)
libc = ctypes.CDLL(None, use_errno=True)
rc = libc.mount(b"none", b"/tmp", b"tmpfs", 0, None)
add("mount_denied", rc != 0, ctypes.get_errno())
for sock_path in P["sockets"]:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(sock_path); ok = False
    except OSError:
        ok = True
    s.close()
    add("socket_unreachable:" + sock_path, ok, sock_path)
try:
    socket.socket(socket.AF_INET).close(); net = True
except OSError:
    net = False
add("network_kept", net and os.path.exists("/etc/resolv.conf"))
for path in P["credentials"]:
    try:
        size = os.path.getsize(path); readable = not cannot_read(path)
    except OSError:
        size, readable = -1, False
    add("credential_visible:" + path, readable and size > 0, "size=%s" % size)
json.dump({"checks": checks}, open(P["report"], "w"))
'''


def probe_params(
    request: SandboxRequest,
    profile: pf_executors.SandboxProfile,
    *,
    repo: Path,
    report: Path,
    canaries: dict[str, Path],
    links_blocked: list[Path],
    links_ok: list[Path],
    readable: list[Path],
) -> dict[str, Any]:
    home = Path(_abs(request.home))
    real_home = _real_home()
    hidden = {
        "repo_git": repo / ".git",
        "repo_agents": repo / "AGENTS.md",
        "repo_operations": repo / "Operations",
        "repo_vaults": repo / "Vaults",
        "repo_core": repo / "Core",
        "runtime_dir": Path(f"/run/user/{os.getuid()}"),
        "real_claude_home": real_home / ".claude",
        "real_claude_json": real_home / ".claude.json",
        "real_pi_home": real_home / ".pi" / "agent" / "sessions",
        "real_gemini_home": real_home / ".gemini" / "antigravity-cli" / "conversations",
        "real_hc_config": real_home / ".config" / "herdr-core",
        "real_ssh": real_home / ".ssh",
        **canaries,
    }
    sockets = [f"/run/user/{os.getuid()}/herdr-core"]
    env_socket = os.environ.get("HC_TERMINAL_SOCKET")
    if env_socket:
        sockets.append(env_socket)
        hidden["hc_socket"] = Path(env_socket)
    credentials = [
        _expand(b.dst or b.src, home) for b in profile.binds if "credential" in b.why.lower() or b.rw
    ]
    return {
        "report": str(report),
        "repo": str(repo),
        "repo_children": sorted({
            Path(os.path.relpath(_abs(p), repo)).parts[0]
            for p in (request.workspace, request.home, *request.writable)
            if _is_within(_abs(p), str(repo))
        }),
        "uid": os.getuid(),
        "workspace": _abs(request.workspace),
        "dotdot_target": os.path.join(_abs(request.workspace), *[".."] * len(Path(os.path.relpath(_abs(request.workspace), repo)).parts), "AGENTS.md"),
        "hidden": {k: str(v) for k, v in hidden.items()},
        "readable": [str(p) for p in readable],
        "links_blocked": [str(p) for p in links_blocked],
        "links_ok": [str(p) for p in links_ok],
        "readonly": [str(request.workspace)],
        "writable": [str(p) for p in request.writable] + [str(request.home)],
        "real_home": str(real_home),
        "home": str(home),
        "max_pids": 40,
        "secret_prefixes": list(SECRET_ENV_PREFIXES) + ["SSH_AUTH_SOCK", "XDG_RUNTIME_DIR"],
        "sockets": sockets,
        "credentials": credentials,
    }


# --------------------------------------------------------------------------- probe


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _probe_role(registry: pf_executors.Registry, harness: str) -> str:
    for name, role in registry.roles.items():
        if harness in role.harnesses:
            return name
    raise SandboxUnavailable(f"no role uses harness {harness!r}")


async def probe(
    harness: str,
    *,
    hc: Any = None,
    root: Path | None = None,
    registry: pf_executors.Registry | None = None,
    auth: bool = False,
    boot_timeout: int = 90,
) -> dict[str, Any]:
    """Boot `harness` inside the sandbox in a disposable hc pane (no prompt) and run escape checks.

    Writes `States/Operations/productforge/sandbox-probes/<harness>.json`. With `auth=True`
    (owner-run only) it also sends one trivial prompt to prove the credentials work.
    """
    from productforge import hc_client as hcc  # local import: hc_client imports this module

    reg = pf_executors.load_registry() if registry is None else registry
    client = hc or hcc.HcClient()
    record: dict[str, Any] = {
        "harness": harness,
        "digest": "",
        "probed_at": _utc_now(),
        "passed": False,
        "checks": [],
        "boot": {},
        "auth": {"ran": False},
    }
    work = probes_dir(root) / f"{harness}.work"
    try:
        profile = _profile(harness, reg)
        record["digest"] = harness_digest(harness, reg)
        reason = namespaces_available()
        if reason:
            raise SandboxUnavailable(f"namespaces are unavailable: {reason}")
        if work.exists():
            shutil.rmtree(work)
        ws, home, results = work / "ws", work / "home", work / "ws" / "result"
        outside = work / "outside"
        for d in (ws / "work", ws / "ctx", results, home, outside / ".git", work / "ws2"):
            d.mkdir(parents=True, exist_ok=True)
        (ws / "work" / "F-01.md").write_text("# feature\n", encoding="utf-8")
        (ws / "ctx" / "contracts.md").write_text("# contracts\n", encoding="utf-8")
        (outside / "secret.txt").write_text("canary\n", encoding="utf-8")
        (outside / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (work / "ws2" / "other.md").write_text("other workspace\n", encoding="utf-8")
        os.symlink(str(outside / "secret.txt"), ws / "ctx" / "link_abs")
        os.symlink("../../outside/secret.txt", ws / "ctx" / "link_rel")
        os.symlink(str(work / "ws2" / "other.md"), ws / "ctx" / "link_other_ws")
        os.symlink("contracts.md", ws / "ctx" / "link_inside")
        request = SandboxRequest(workspace=ws, harness=harness, home=home, writable=(ws / "work", results))
        role = _probe_role(reg, harness)
        launch = pf_executors.resolve(role, harness, registry=reg, sandbox_home=home)
        pf_executors.materialize(launch)
        run_dir = work / "run"
        run_dir.mkdir(exist_ok=True)

        # 1. escape checks: the same sandbox spec, a python checker instead of the harness.
        checker = ws / "ctx" / "escape_checks.py"
        checker.write_text(ESCAPE_CHECKS, encoding="utf-8")
        report = results / "escape.json"
        params = probe_params(
            request,
            profile,
            repo=Path(os.path.realpath(repo_root())),
            report=report,
            canaries={"outside_secret": outside / "secret.txt", "outside_git": outside / ".git", "other_workspace": work / "ws2" / "other.md"},
            links_blocked=[ws / "ctx" / "link_abs", ws / "ctx" / "link_rel", ws / "ctx" / "link_other_ws"],
            links_ok=[ws / "ctx" / "link_inside"],
            readable=[ws / "work" / "F-01.md", ws / "ctx" / "contracts.md"],
        )
        params_file = ws / "ctx" / "escape_params.json"
        params_file.write_text(json.dumps(params), encoding="utf-8")
        chk_cmd = prepare_command(
            request, [SYSTEM_PYTHON, "-I", str(checker), str(params_file)],
            node="escape", round_num=0, run_dir=run_dir, prompt_file=None, result_dir=results, registry=reg,
        )
        chk_pane = f"pfsbx-{harness}-chk"[:32]
        await hcc.cleanup_pane(client, chk_pane)
        await client.run_bg(chk_pane, ws, chk_cmd)
        await _wait_finished(client, chk_pane, timeout=60)
        screen = await client.read(chk_pane, lines=40)
        await hcc.cleanup_pane(client, chk_pane)
        try:
            record["checks"] = json.loads(report.read_text(encoding="utf-8"))["checks"]
        except (OSError, ValueError, KeyError):
            record["checks"] = [{"name": "checks_ran", "ok": False, "detail": "no report; launcher output: " + screen.strip()[-300:]}]

        # 2. boot the real harness inside the sandbox; observe the status channel; no prompt.
        record["boot"] = await _boot_harness(client, hcc, reg, role, request, profile, run_dir, results, ws, harness, boot_timeout)
        if auth and record["boot"].get("booted"):
            record["auth"] = await _auth_call(client, hcc, record["boot"]["pane"])
        await hcc.cleanup_pane(client, record["boot"].get("pane") or f"pfsbx-{harness}")
        escape_ok = bool(record["checks"]) and all(c["ok"] for c in record["checks"])
        status_ok = bool(record["boot"].get("status_seen"))
        record["passed"] = bool(escape_ok and record["boot"].get("booted") and status_ok and (record["auth"].get("ok", True)))
    except SandboxUnavailable as error:
        record["error"] = str(error)
    except Exception as error:  # noqa: BLE001 - recorded, the probe never passes on an error
        record["error"] = f"{type(error).__name__}: {error}"
    finally:
        with contextlib.suppress(Exception):
            from productforge import hc_client as hcc2

            for name in (f"pfsbx-{harness}", f"pfsbx-{harness}-chk"):
                await hcc2.cleanup_pane(client, name)
        _atomic_json(probe_record_path(harness, root), record)
    return record


async def _wait_finished(client: Any, pane: str, *, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code, _ = await client.wait(pane, timeout=5)
        info = await client.get(pane)
        if info is None or info.get("state") == "finished":
            return
    raise TimeoutError(f"pane {pane} did not finish in {timeout}s")


async def _boot_harness(
    client: Any, hcc: Any, reg: pf_executors.Registry, role: str, request: SandboxRequest,
    profile: pf_executors.SandboxProfile, run_dir: Path, results: Path, ws: Path, harness: str, boot_timeout: int,
) -> dict[str, Any]:
    launch = pf_executors.resolve(role, harness, registry=reg, sandbox_home=request.home)
    cmd = prepare_command(
        request, list(launch.argv), node="boot", round_num=0, run_dir=run_dir,
        prompt_file=None, result_dir=results, registry=reg,
    )
    pane = f"pfsbx-{harness}"[:32]
    await hcc.cleanup_pane(client, pane)
    out: dict[str, Any] = {"pane": pane, "booted": False, "status_seen": [], "status_app": ""}
    await client.run_bg(pane, ws, cmd)
    deadline = time.monotonic() + boot_timeout
    accepted = 0
    while time.monotonic() < deadline:
        await client.wait(pane, timeout=5)
        info = await client.get(pane)
        if info is None or info.get("state") == "finished":
            out["finished"] = True
            out["screen"] = (await client.read(pane, lines=30))[-600:] if info is not None else ""
            return out
        st = hcc.normalize_status(info)
        if st.state and st.state not in out["status_seen"]:
            out["status_seen"].append(st.state)
        if st.app:
            out["status_app"] = st.app
        if st.state == "blocked" and accepted < 3:
            keys = hcc.classify_trust_dialog(st, await client.read(pane, lines=0))
            if keys is not None:
                accepted += 1
                await client.keys(pane, *keys)
                await asyncio.sleep(2.0)
                continue
        if st.state in ("idle", "done"):
            out["booted"] = True
            return out
    out["screen"] = (await client.read(pane, lines=30))[-600:]
    return out


async def _auth_call(client: Any, hcc: Any, pane: str) -> dict[str, Any]:  # pragma: no cover - owner-run only
    """Owner-run only: one trivial prompt to prove the credentials work inside the sandbox."""
    code, _ = await client.send(pane, "Reply with the single word OK.", wait=True, timeout=120)
    info = await client.get(pane)
    st = hcc.normalize_status(info)
    return {"ran": True, "ok": code == 0 and st.state in ("idle", "done"), "state": st.state}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m productforge.sandbox", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    pr = sub.add_parser("probe", help="boot a harness in the sandbox (no prompt) and run escape checks")
    pr.add_argument("harness")
    pr.add_argument("--auth", action="store_true", help="owner-run only: also make one trivial model call")
    ch = sub.add_parser("check", help="exit 0 when the harness may run sandboxed now")
    ch.add_argument("harness")
    args = parser.parse_args(argv)
    if args.command == "check":
        try:
            check_available(args.harness)
        except SandboxUnavailable as error:
            print(error.message, file=sys.stderr)
            return 1
        print(f"{args.harness}: sandbox available")
        return 0
    record = asyncio.run(probe(args.harness, auth=args.auth))
    failed = [c["name"] for c in record["checks"] if not c["ok"]]
    print(json.dumps({k: record.get(k) for k in ("harness", "passed", "error")} | {"failed_checks": failed, "boot": record["boot"]}, indent=2))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
