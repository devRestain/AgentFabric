"""Standalone OS sandbox launcher (stdlib only; run as `/usr/bin/python3 sandbox_launch.py SPEC`).

It enters new user, mount, PID, IPC and UTS namespaces (the network namespace is kept),
builds an allowlist root on a fresh tmpfs, pivots into it and runs one command as the
invoking uid. Everything not named in the spec is absent: the repository, Git directories,
the host runtime directory (hc socket), real harness session homes and other workspaces.

This file must stay importable and runnable without the ProductForge virtualenv or any
third-party package: the sandbox wrapper starts it with the system interpreter. Any setup
error exits with status 125 and starts nothing (fail closed).

Spec (JSON object):
  root        directory used to build the new root (empty, created by the caller)
  binds       [{src, dst?, rw?, optional?}]  bind mounts; dst defaults to src
  tmpfs       [{dst, size?}]                  private tmpfs mounts (for example /tmp)
  symlinks    [{dst, target}]                 symlinks created in the new root
  dirs        [str]                           directories created in the new root
  dev         [str]                           host device nodes to bind into /dev
  tty         bool                            bind this process's tty into /dev and /dev/pts
  devpts      bool                            mount a private devpts instance (programs that open ptys)
  env         {name: value}                   fixed environment values of the command
  env_passthrough [name]                      names copied from this process's own environment
                                              when set; nothing else is inherited
  cwd         str                             working directory inside the sandbox
  argv        [str]                           the command (resolved with env PATH)
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import json
import os
import signal
import sys

EXIT_SETUP_FAILED = 125

CLONE_NEWNS = 0x00020000
CLONE_NEWUSER = 0x10000000
CLONE_NEWPID = 0x20000000
CLONE_NEWIPC = 0x08000000
CLONE_NEWUTS = 0x04000000

MS_RDONLY = 1
MS_NOSUID = 2
MS_NODEV = 4
MS_NOEXEC = 8
MS_REMOUNT = 32
MS_NOATIME = 1024
MS_NODIRATIME = 2048
MS_BIND = 4096
MS_REC = 16384
MS_PRIVATE = 1 << 18
MS_RELATIME = 1 << 21
MNT_DETACH = 2

PR_SET_PDEATHSIG = 1
PR_CAPBSET_DROP = 24
PR_SET_NO_NEW_PRIVS = 38

_PRESERVED = MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_NOATIME | MS_NODIRATIME | MS_RELATIME

_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
_libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
_libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
_libc.syscall.restype = ctypes.c_long


class SetupError(RuntimeError):
    """Raised for any step that cannot be completed; the launcher then exits 125."""


def _enc(text: str) -> bytes:
    return os.fsencode(text)


def _check(rc: int, what: str) -> None:
    if rc != 0:
        err = ctypes.get_errno()
        raise SetupError(f"{what}: {os.strerror(err)} (errno {err})")


def mount(source: str | None, target: str, fstype: str | None, flags: int, data: str | None = None) -> None:
    rc = _libc.mount(
        _enc(source) if source is not None else None,
        _enc(target),
        _enc(fstype) if fstype is not None else None,
        flags,
        _enc(data) if data is not None else None,
    )
    _check(rc, f"mount {source or fstype} -> {target}")


def umount_detach(target: str) -> None:
    _check(_libc.umount2(_enc(target), MNT_DETACH), f"umount {target}")


def pivot_root(new_root: str, put_old: str) -> None:
    numbers = {"x86_64": 155, "amd64": 155, "aarch64": 41, "arm64": 41}
    number = numbers.get(os.uname().machine)
    if number is None:
        raise SetupError(f"unsupported architecture for pivot_root: {os.uname().machine}")
    rc = _libc.syscall(number, _enc(new_root), _enc(put_old))
    _check(0 if rc == 0 else 1, f"pivot_root {new_root}")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="ascii") as fh:
        fh.write(text)


def _source_flags(src: str) -> int:
    """Mount flags of the filesystem holding `src` that a remount must keep (locked in a user namespace)."""
    st = os.statvfs(src)
    flags = 0
    if st.f_flag & 2:
        flags |= MS_NOSUID
    if st.f_flag & 4:
        flags |= MS_NODEV
    if st.f_flag & 8:
        flags |= MS_NOEXEC
    if st.f_flag & 1024:
        flags |= MS_NOATIME
    if st.f_flag & 2048:
        flags |= MS_NODIRATIME
    return flags


def _under(root: str, path: str) -> str:
    return os.path.join(root, path.lstrip("/"))


def _make_target(root: str, dst: str, is_dir: bool) -> str:
    target = _under(root, dst)
    if is_dir:
        os.makedirs(target, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if not os.path.lexists(target):
            with open(target, "wb"):
                pass
    return target


def bind(root: str, src: str, dst: str, *, rw: bool) -> None:
    real = os.path.realpath(src)
    is_dir = os.path.isdir(real)
    target = _make_target(root, dst, is_dir)
    mount(real, target, None, MS_BIND | (MS_REC if is_dir else 0))
    flags = _source_flags(real) | MS_BIND | MS_REMOUNT
    if not rw:
        flags |= MS_RDONLY
    mount(None, target, None, flags)


def build_root(spec: dict, tty: str | None) -> str:
    root = spec["root"]
    # Detach propagation so nothing leaks to the host mount namespace.
    mount(None, "/", None, MS_REC | MS_PRIVATE)
    mount("pfsbx-root", root, "tmpfs", MS_NOSUID | MS_NODEV, "mode=0755,size=64m")
    os.makedirs(_under(root, "proc"), exist_ok=True)
    mount("proc", _under(root, "proc"), "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC)

    for item in spec.get("dirs", []):
        os.makedirs(_under(root, item), exist_ok=True)
    for item in spec.get("tmpfs", []):
        target = _make_target(root, item["dst"], True)
        mount("pfsbx-tmp", target, "tmpfs", MS_NOSUID | MS_NODEV, f"mode=1777,size={item.get('size', '1g')}")

    for item in spec.get("symlinks", []):
        link = _under(root, item["dst"])
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if not os.path.lexists(link):
            os.symlink(item["target"], link)

    for item in spec.get("binds", []):
        src = item["src"]
        if not os.path.lexists(src):
            if item.get("optional"):
                continue
            raise SetupError(f"bind source missing: {src}")
        bind(root, src, item.get("dst") or src, rw=bool(item.get("rw")))

    dev = _under(root, "dev")
    os.makedirs(dev, exist_ok=True)
    mount("pfsbx-dev", dev, "tmpfs", MS_NOSUID | MS_NOEXEC, "mode=0755,size=1m")
    for name in spec.get("dev", []):
        node = "/dev/" + name
        if not os.path.exists(node):
            raise SetupError(f"device missing: {node}")
        target = _under(root, node)
        with open(target, "wb"):
            pass
        mount(node, target, None, MS_BIND)
    if spec.get("tty") and tty:
        # The pane's pty slave, at its own path, so ttyname(3) and /dev/tty work.
        target = _under(root, tty)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb"):
            pass
        mount(tty, target, None, MS_BIND)
    if spec.get("devpts"):
        pts = _under(root, "dev/pts")
        os.makedirs(pts, exist_ok=True)
        mount("devpts", pts, "devpts", MS_NOSUID | MS_NOEXEC, "newinstance,ptmxmode=0666,mode=0620")
        os.symlink("pts/ptmx", _under(root, "dev/ptmx"))
    for name, target in (("fd", "/proc/self/fd"), ("stdin", "/proc/self/fd/0"), ("stdout", "/proc/self/fd/1"), ("stderr", "/proc/self/fd/2")):
        link = _under(root, "dev/" + name)
        if not os.path.lexists(link):
            os.symlink(target, link)
    shm = _under(root, "dev/shm")
    os.makedirs(shm, exist_ok=True)
    mount("pfsbx-shm", shm, "tmpfs", MS_NOSUID | MS_NODEV | MS_NOEXEC, "mode=1777,size=64m")
    return root


def enter_root(root: str) -> None:
    old = os.path.join(root, ".pfsbx-old")
    os.makedirs(old, exist_ok=True)
    pivot_root(root, old)
    os.chdir("/")
    umount_detach("/.pfsbx-old")
    os.rmdir("/.pfsbx-old")
    # Seal the root: nothing under it may be changed or re-mounted with more access.
    mount(None, "/", None, MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV)


def harden() -> None:
    _check(_libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "no_new_privs")
    for cap in range(0, 64):
        if _libc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0 and ctypes.get_errno() != errno.EINVAL:
            raise SetupError(f"drop capability {cap}: {os.strerror(ctypes.get_errno())}")


def map_ids(uid: int, gid: int) -> None:
    _write("/proc/self/setgroups", "deny")
    _write("/proc/self/uid_map", f"{uid} {uid} 1")
    _write("/proc/self/gid_map", f"{gid} {gid} 1")


def _run_command(spec: dict) -> "None":
    """Last step inside the sandbox: exec the command with the scrubbed environment."""
    env = {name: os.environ[name] for name in spec.get("env_passthrough", []) if name in os.environ}
    env.update({str(k): str(v) for k, v in spec.get("env", {}).items()})
    argv = [str(a) for a in spec["argv"]]
    os.chdir(spec["cwd"])
    path = env.get("PATH", "")
    exe = argv[0]
    if "/" not in exe:
        for directory in path.split(":"):
            candidate = os.path.join(directory, exe)
            if directory and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                exe = candidate
                break
        else:
            raise SetupError(f"command not found in sandbox PATH: {argv[0]}")
    os.execve(exe, argv, env)


def _init(spec: dict, tty: str | None) -> int:
    """PID 1 of the new PID namespace: build the root, run the command as pid 2, reap, relay."""
    root = build_root(spec, tty)
    enter_root(root)
    harden()
    child = os.fork()
    if child == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            signal.signal(signal.SIGHUP, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            _run_command(spec)
        except BaseException as error:  # noqa: BLE001 - report then fail closed
            sys.stderr.write(f"sandbox: cannot start the command: {error}\n")
            os._exit(EXIT_SETUP_FAILED)

    def relay(signum, _frame):  # noqa: ANN001
        try:
            os.kill(child, signum)
        except ProcessLookupError:
            pass

    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
        signal.signal(sig, relay)
    status = 0
    while True:
        try:
            pid, st = os.wait()
        except ChildProcessError:
            return status
        except InterruptedError:
            continue
        if pid == child:
            status = os.waitstatus_to_exitcode(st)
            status = status if status >= 0 else 128 - status
            # The command ended: take down anything it left behind.
            break
    try:
        os.kill(-1, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return status


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("usage: sandbox_launch.py SPEC.json\n")
        return EXIT_SETUP_FAILED
    try:
        with open(argv[1], encoding="utf-8") as fh:
            spec = json.load(fh)
        for key in ("root", "cwd", "argv", "env"):
            if key not in spec:
                raise SetupError(f"spec lacks {key!r}")
        if not spec["argv"]:
            raise SetupError("spec argv is empty")
        uid, gid = os.getuid(), os.getgid()
        if uid == 0:
            raise SetupError("refusing to run the sandbox as root")
        tty: str | None = None
        for fd in (0, 1, 2):
            try:
                tty = os.ttyname(fd)
                break
            except OSError:
                continue
        # Resolve every host path before the namespaces change what the kernel shows.
        os.unshare(CLONE_NEWUSER | CLONE_NEWNS | CLONE_NEWPID | CLONE_NEWIPC | CLONE_NEWUTS)
        map_ids(uid, gid)
        child = os.fork()
        if child == 0:
            # Child of unshare(CLONE_NEWPID) is PID 1 of the new namespace.
            try:
                _libc.prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
                code = _init(spec, tty)
            except BaseException as error:  # noqa: BLE001
                sys.stderr.write(f"sandbox: setup failed, nothing was started: {error}\n")
                code = EXIT_SETUP_FAILED
            os._exit(code)

        def forward(signum, _frame):  # noqa: ANN001
            try:
                os.kill(child, signum)
            except ProcessLookupError:
                pass

        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGQUIT):
            signal.signal(sig, forward)
        while True:
            try:
                _, st = os.waitpid(child, 0)
            except InterruptedError:
                continue
            code = os.waitstatus_to_exitcode(st)
            return code if code >= 0 else 128 - code
    except BaseException as error:  # noqa: BLE001
        sys.stderr.write(f"sandbox: setup failed, nothing was started: {error}\n")
        return EXIT_SETUP_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv))
