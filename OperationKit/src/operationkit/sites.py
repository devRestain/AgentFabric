"""Serve frontends from an explicit static root, without directory listings."""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import stat
from pathlib import Path
from urllib.parse import unquote


_OWNER = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)*")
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


class PublishedSite:
    """Remove once KnowledgeOS no longer imports this manifest reader."""

    def __init__(self, root: Path, manifest: Path | None = None):
        self.root = Path(root).absolute()
        manifest = Path(manifest) if manifest is not None else self.root / "export-manifest.json"
        if manifest.is_symlink():
            raise ValueError("export manifest must not be a symlink")
        document = json.loads(manifest.read_bytes())
        self.files: dict[str, str] = {}
        self._admit_files(document)
        operations = document.get("operations", [])
        if not isinstance(operations, list) or any(
                not isinstance(owner, str) or not _OWNER.fullmatch(owner) or owner == "agentfabric"
                for owner in operations) or len(set(operations)) != len(operations):
            raise ValueError("invalid registered site owners")
        for owner in operations:
            child = json.loads(_read(self.root, (owner, "export-manifest.json")))
            self._admit_files(child, owner=owner)

    def _admit_files(self, document: object, *, owner: str | None = None) -> None:
        if not isinstance(document, dict) or document.get("version") != 1 or not isinstance(document.get("files"), dict):
            raise ValueError("invalid export manifest")
        for name, record in document["files"].items():
            parts = _parts(name)
            if not isinstance(record, dict):
                raise ValueError("invalid export record")
            publisher = record.get("owner")
            if not isinstance(publisher, str) or not _OWNER.fullmatch(publisher):
                raise ValueError("invalid export owner")
            if owner is not None and publisher != owner:
                raise ValueError("Operation manifest cannot publish another owner's assets")
            if publisher != "agentfabric" and (len(parts) < 2 or parts[0] != publisher):
                raise ValueError("export path is outside its owner's site")
            if publisher == "agentfabric" and len(parts) > 1 and parts[0] not in ("assets", "source"):
                raise ValueError("hub assets must not claim another owner's namespace")
            if name in self.files:
                raise ValueError("duplicate public asset path")
            self.files[name] = publisher

    def read(self, request_path: str, *, owner: str | None = None) -> tuple[bytes, str] | None:
        try:
            name = unquote(request_path.removeprefix("/"), errors="strict")
            if not name or name.endswith("/"):
                name += "index.html"
            parts = _parts(name)
            publisher = self.files.get(name)
            if publisher is None or owner is not None and publisher != owner:
                return None
            return _read(self.root, parts), _content_type(name)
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
