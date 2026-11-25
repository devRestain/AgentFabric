#!/usr/bin/env python3
"""Verify (default) or freeze (--write) Core/release/manifest.json.

Usage: python3 Core/tools/release.py [--write]

The payload, digest inputs and same-version rule follow
Core/contracts/catalog.json:digest_policy.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


def build_manifest():
    catalog = json.loads((CORE / "contracts/catalog.json").read_text("utf-8"))
    policy = catalog["digest_policy"]
    paths = set()
    for name in policy["release_payload_paths"]:
        path = CORE / name
        if path.is_dir():
            paths.update(p.relative_to(CORE).as_posix() for p in path.rglob("*")
                         if p.is_file() and "__pycache__" not in p.parts)
        elif path.is_file():
            paths.add(name)
        else:
            sys.exit(f"missing release payload path: {name}")
    paths.discard(policy["manifest_path"])
    body = {
        "core_release_version": catalog["core_release_version"],
        "files": [{"path": p, "sha256": hashlib.sha256((CORE / p).read_bytes()).hexdigest()}
                  for p in sorted(paths)],
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode("utf-8")
    manifest = dict(body, manifest_version=1,
                    release_digest="sha256:" + hashlib.sha256(canonical).hexdigest())
    return CORE / policy["manifest_path"], manifest


def encode(manifest):
    return (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def mismatch(actual, manifest):
    """Describe how the frozen manifest bytes differ from the current payload."""
    frozen = json.loads(actual) if actual is not None else {}
    old = {f["path"]: f["sha256"] for f in frozen.get("files", [])}
    new = {f["path"]: f["sha256"] for f in manifest["files"]}
    changed = sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))
    return (f"manifest mismatch for {manifest['core_release_version']}: "
            f"{', '.join(changed) or 'manifest metadata or formatting'}")


def verified():
    """Return the frozen manifest and its bytes; exit when the payload differs."""
    path, manifest = build_manifest()
    expected = encode(manifest)
    actual = path.read_bytes() if path.is_file() else None
    if actual != expected:
        sys.exit(mismatch(actual, manifest))
    return manifest, expected


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true",
                        help="freeze the manifest for the catalog's core_release_version")
    args = parser.parse_args()
    path, manifest = build_manifest()
    version = manifest["core_release_version"]
    expected = encode(manifest)
    actual = path.read_bytes() if path.is_file() else None
    if actual != expected:
        if not args.write:
            sys.exit(mismatch(actual, manifest))
        if actual is not None and json.loads(actual).get("core_release_version") == version:
            sys.exit(f"{version} is already frozen with different bytes; bump core_release_version")
        path.write_bytes(expected)
    print(f"core_release_version {version}")
    print(f"files {len(manifest['files'])}")
    print(f"release_digest {manifest['release_digest']}")
    print(f"manifest_sha256 sha256:{hashlib.sha256(expected).hexdigest()}")


if __name__ == "__main__":
    main()
