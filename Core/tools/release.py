#!/usr/bin/env python3
"""Verify, generate, freeze or re-version the Core release.

Usage:
  python3 Core/tools/release.py                  verify the manifest and generated files
  python3 Core/tools/release.py generate         regenerate schemas, ontology and ownership
  python3 Core/tools/release.py --write          freeze the manifest
  python3 Core/tools/release.py bump <version>   rewrite the release version pins

The payload, digest inputs and same-version rule follow
Core/contracts/catalog.json:digest_policy.
"""
import argparse
import hashlib
import json
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

from schema import generate

CORE = Path(__file__).resolve().parents[1]
VERSION_RE = re.compile(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}")
# Catalog version fields that always carry the Core release version.
RELEASE_PINS = ("catalog_version", "core_release_version",
                "schema_bundle_version", "python_binding_version")
COMBINATION_PINS = ("core_release", "schema_bundle", "python_binding")


def payload_files(directory, excluded):
    """Files under directory, skipping paths with an excluded part below Core."""
    return [p for p in directory.rglob("*") if p.is_file()
            and not any(fnmatchcase(part, pattern)
                        for part in p.relative_to(CORE).parts for pattern in excluded)]


def load_catalog():
    return json.loads((CORE / "contracts/catalog.json").read_text("utf-8"))


def build_manifest(catalog=None):
    if catalog is None:
        catalog = load_catalog()
    policy = catalog["digest_policy"]
    paths = set()
    for name in policy["release_payload_paths"]:
        path = CORE / name
        if path.is_dir():
            paths.update(p.relative_to(CORE).as_posix()
                         for p in payload_files(path, policy["excluded_path_parts"]))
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


def parse(actual):
    """Parse frozen manifest bytes; exit when they are not a manifest."""
    try:
        frozen = json.loads(actual)
        frozen["core_release_version"], [(f["path"], f["sha256"]) for f in frozen["files"]]
    except (ValueError, KeyError, TypeError):
        sys.exit("Core/release/manifest.json is not a release manifest; restore it from git")
    return frozen


def mismatch(actual, manifest):
    """Describe how the frozen manifest bytes differ from the current payload."""
    old = {} if actual is None else {f["path"]: f["sha256"] for f in parse(actual)["files"]}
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


def bump(version):
    """Rewrite every release version pin in the payload to a newer version."""
    catalog_path = CORE / "contracts/catalog.json"
    text = catalog_path.read_text("utf-8")
    catalog = json.loads(text)
    current = catalog["core_release_version"]
    if not VERSION_RE.fullmatch(version):
        sys.exit(f"version {version!r} must be MAJOR.MINOR.PATCH")
    if tuple(map(int, version.split("."))) <= tuple(map(int, current.split("."))):
        sys.exit(f"version {version} must be newer than {current}")

    keys = "|".join(RELEASE_PINS + COMBINATION_PINS)
    writes = {catalog_path: re.sub(rf'("(?:{keys})": "){re.escape(current)}"',
                                   rf'\g<1>{version}"', text).encode("utf-8")}
    for path in sorted((CORE / "schemas").glob("*.schema.json")):
        schema = json.loads(path.read_text("utf-8"))
        schema["$id"] = schema["$id"].removesuffix(current) + version
        for key in ("catalog_version", "release_version"):
            schema["x-agentfabric-contract"][key] = version
        for field in catalog["types"][schema["title"]]["fields"]:
            if field.get("pin_source") in RELEASE_PINS:
                schema["properties"][field["name"]]["const"] = version
        writes[path] = encode(schema)
    # Guides quote the current version in backticks.
    for path in payload_files(CORE, catalog["digest_policy"]["excluded_path_parts"]):
        if path.suffix == ".md":
            content = path.read_bytes()
            updated = content.replace(f"`{current}`".encode(), f"`{version}`".encode())
            if updated != content:
                writes[path] = updated

    for path, content in writes.items():
        path.write_bytes(content)
    print(f"core_release_version {current} -> {version} in {len(writes)} files")
    print("next: python3 Core/tools/release.py --write")


def changed_outputs(outputs):
    for name, content in outputs.items():
        path = CORE / name
        if not path.resolve().is_relative_to(CORE):
            raise ValueError(f"generated path is outside Core: {name}")
        if not path.is_file() or path.read_bytes() != content:
            yield name, content


def regenerate():
    changes = dict(changed_outputs(generate(load_catalog())))
    for name, content in changes.items():
        path = CORE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    print(f"rewrote {len(changes)} generated files")


def generated_mismatch(catalog):
    outputs = generate(catalog)
    changed = {name for name, _ in changed_outputs(outputs)}
    installed = {p.relative_to(CORE).as_posix() for p in (CORE / "schemas").glob("*.schema.json")
                 if p.is_file() or p.is_symlink()}
    changed.update(installed - outputs.keys())
    return f"generated files differ: {', '.join(sorted(changed))}" if changed else None


def freeze(write):
    catalog = load_catalog()
    generated_error = None if write else generated_mismatch(catalog)
    try:
        path, manifest = build_manifest(catalog)
        version = manifest["core_release_version"]
        expected = encode(manifest)
        actual = path.read_bytes() if path.is_file() else None
        if actual != expected:
            if not write:
                sys.exit(mismatch(actual, manifest))
            if actual is not None and parse(actual)["core_release_version"] == version:
                sys.exit(f"{version} is already frozen with different bytes; "
                         "run: python3 Core/tools/release.py bump <version>")
            path.write_bytes(expected)
    except SystemExit as error:
        if generated_error:
            sys.exit(f"{error}\n{generated_error}")
        raise
    if generated_error:
        sys.exit(generated_error)
    print(f"core_release_version {version}")
    print(f"files {len(manifest['files'])}")
    print(f"release_digest {manifest['release_digest']}")
    print(f"manifest_sha256 sha256:{hashlib.sha256(expected).hexdigest()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true",
                        help="freeze the manifest for the catalog's core_release_version")
    commands = parser.add_subparsers(dest="command")
    bump_parser = commands.add_parser("bump", help="rewrite the release version pins")
    bump_parser.add_argument("version")
    commands.add_parser("generate", help="regenerate schemas, ontology and ownership")
    args = parser.parse_args()
    if args.command and args.write:
        parser.error(f"run --write as its own command after {args.command}")
    try:
        if args.command == "bump":
            bump(args.version)
        elif args.command == "generate":
            regenerate()
        else:
            freeze(args.write)
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"release: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
