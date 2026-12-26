"""Serve frontends from an explicit static root, without directory listings."""

from __future__ import annotations

import argparse
import mimetypes
import os
import stat
from pathlib import Path
from urllib.parse import unquote


STATIC_TYPES = {".html", ".js", ".css", ".svg", ".png", ".ico", ".json", ".woff2"}
SITES_TYPES = STATIC_TYPES | {".mjs", ".webmanifest"}


def _parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if (not name or "\\" in name or "%" in name or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or any(not part or part.startswith(".") for part in parts)):
        raise ValueError("invalid public asset path")
    return parts


def _read(root: Path, parts: tuple[str, ...]) -> bytes:
    """Walk with directory descriptors so replacement links cannot escape the export root."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for index, part in enumerate(parts):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if index != len(parts) - 1:
                flags |= os.O_DIRECTORY
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("public asset must be a regular file")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return handle.read()
    finally:
        os.close(fd)


def _content_type(name: str) -> str:
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return kind + "; charset=utf-8" if kind.startswith("text/") or kind == "application/javascript" else kind


def static_file(root: Path, request_path: str, *, sites: bool = False) -> tuple[bytes, str] | None:
    """Read an allowed file; Sites mode adds directory indexes and hides private paths."""
    try:
        name = unquote(request_path.removeprefix("/"), errors="strict") or "index.html"
        if sites and name.endswith("/"):
            name += "index.html"
        parts = _parts(name)
        if sites and any(part.startswith("_") for part in parts):
            return None
        if Path(name).suffix not in (SITES_TYPES if sites else STATIC_TYPES):
            return None
        return _read(root, parts), _content_type(name)
    except (OSError, ValueError, UnicodeError):
        return None


def main() -> None:
    from .exops import ExOpsServer, ExposurePolicy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--allowed-host", action="append", default=[])
    args = parser.parse_args()
    policy = ExposurePolicy(bind_host=args.host, bind_port=args.port, allowed_hosts=tuple(args.allowed_host))
    server = ExOpsServer(policy=policy, static_root=args.root, sites=True)
    print(f"Sites listening on {server.url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
