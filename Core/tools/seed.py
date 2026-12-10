#!/usr/bin/env python3
"""Seed and verify Operations from Core's common Operation structure.

Usage:
  python3 Core/tools/seed.py new <OperationName> [--id <operation_id>]
  python3 Core/tools/seed.py check [<OperationName>]
  python3 Core/tools/seed.py pin <OperationName>
  python3 Core/tools/seed.py validate <Type> <file> [<file> ...]

The structure is Core/contracts/catalog.json:seed_profile.operation_structure.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

import project_state  # noqa: E402  (sibling tool)
import release  # noqa: E402  (sibling tool)

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE = REPO_ROOT / "Core"
OPERATIONS = REPO_ROOT / "Operations"
SITES = REPO_ROOT / "Sites"
PLACEHOLDER_RE = re.compile(r"@[A-Z][A-Z0-9_]*@")
SKIPPED_DIRECTORIES = {"node_modules", "__pycache__"}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def core_release() -> tuple[dict, dict[str, str]]:
    """Return the Operation structure and the adoption pins of the verified release."""
    manifest, manifest_bytes = release.verified()
    catalog = read_json(CORE / "contracts/catalog.json")
    structure = catalog["seed_profile"]["operation_structure"]
    semantic = catalog["semantic_bundle"]
    canonical = json.dumps({k: v for k, v in semantic.items() if k != "digest"}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    values = {
        "core_release_version": catalog["core_release_version"],
        "core_digest": manifest["release_digest"],
        "core_manifest_sha256": "sha256:" + hashlib.sha256(manifest_bytes).hexdigest(),
        "schema_version": catalog["schema_bundle_version"],
        "semantic_package_id": semantic["package_id"],
        "semantic_version": semantic["version"],
        "semantic_digest": "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }
    return structure, {name: values[name] for name in structure["adoption"]["pins"]}


def substitute(value, values: dict[str, str]):
    """Replace @NAME@ placeholders in a string or in a nested object's strings."""
    if isinstance(value, dict):
        return {key: substitute(item, values) for key, item in value.items()}
    for name, replacement in values.items():
        value = value.replace(f"@{name.upper()}@", replacement)
    return value


def render(template: str, values: dict[str, str]) -> bytes:
    text = substitute((CORE / "templates" / template).read_text(encoding="utf-8"), values)
    left = sorted(set(PLACEHOLDER_RE.findall(text)))
    if left:
        sys.exit(f"seed: template {template} has unknown placeholders {', '.join(left)}")
    return text.encode("utf-8")


def operation_names() -> list[str]:
    if not OPERATIONS.is_dir():
        sys.exit("seed: Operations/ is missing from the repository")
    return sorted(p.name for p in OPERATIONS.iterdir() if p.is_dir() and not p.name.startswith("."))


def project_id(operation: Path) -> str | None:
    """Return the ledger's declared id even when other ledger rules fail."""
    try:
        for number, line in enumerate((operation / "PROJECT_STATE.md").read_text("utf-8").splitlines(), 1):
            if line.startswith("/project "):
                return project_state.parse_line(line, number).fields.get("id")
    except (OSError, UnicodeError, project_state.StateError):
        pass
    return None


def registered_ids(structure: dict) -> tuple[Path, dict, list[str]]:
    registration = structure["registration"]
    path = REPO_ROOT / registration["path"]
    try:
        data = read_json(path)
    except (OSError, ValueError) as error:
        sys.exit(f"seed: {registration['path']}: {error}")
    registered = data.get(registration["list"]) if isinstance(data, dict) else None
    if not isinstance(registered, list) or not all(isinstance(each, str) for each in registered):
        sys.exit(f"seed: {registration['path']} must be an object "
                 f"whose {registration['list']!r} is a list of ids")
    return path, data, registered


def replace_file(path: Path, content: bytes) -> None:
    """Replace a file atomically through a unique sibling, keeping its mode."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    handle, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def new(name: str, operation_id: str | None) -> int:
    structure, pins = core_release()
    if operation_id is None:
        operation_id = name.lower()
    if not re.fullmatch(structure["name_pattern"], name):
        sys.exit(f"seed: OperationName {name!r} must match {structure['name_pattern']}")
    if not re.fullmatch(structure["id_pattern"], operation_id):
        sys.exit(f"seed: operation id {operation_id!r} must match {structure['id_pattern']}")

    registry_path, registry, registered = registered_ids(structure)
    operation = OPERATIONS / name
    site = SITES / operation_id
    for existing in operation_names():
        if existing.lower() == name.lower():
            sys.exit(f"seed: Operations/{existing} already exists")
        if project_id(OPERATIONS / existing) == operation_id:
            sys.exit(f"seed: id {operation_id} already belongs to Operations/{existing}")
    for path in (operation, site):
        if os.path.lexists(path):
            sys.exit(f"seed: {path.relative_to(REPO_ROOT)} already exists")
    if operation_id in registered:
        sys.exit(f"seed: id {operation_id} is already registered")

    values = dict(pins, operation_id=operation_id, operation_name=name,
                  created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    planned = {
        base / item["path"]: render(item["template"], values)
        for base, items in ((operation, structure["operation_files"]), (site, structure["site_files"]))
        for item in items
    }
    registered.append(operation_id)
    registry_bytes = (json.dumps(registry, indent=2, ensure_ascii=False) + "\n").encode("utf-8")

    created: list[Path] = []
    try:
        for path, content in planned.items():
            missing = [p for p in path.parents if not p.exists()]
            for directory in reversed(missing):
                directory.mkdir()
                created.append(directory)
            with path.open("xb") as handle:
                created.append(path)
                handle.write(content)
        replace_file(registry_path, registry_bytes)
    except BaseException:
        for path in reversed(created):
            path.rmdir() if path.is_dir() else path.unlink()
        raise

    for path in planned:
        print(f"created {path.relative_to(REPO_ROOT)}")
    print(f"registered {operation_id} in {structure['registration']['path']}")
    print("next:")
    print(f"  author Operations/{name}/ and Sites/{operation_id}/_source/")
    print("  make -C Sites build    (full build: registration changes the hub)")
    print(f"  python3 Core/tools/seed.py check {name} && make check")
    return 0


def forbidden_files(base: Path, names: list[str]) -> list[Path]:
    found = []
    for directory, subdirectories, files in os.walk(base):
        # Tool caches and installed dependencies carry their own ignore files.
        subdirectories[:] = [d for d in subdirectories
                             if not d.startswith(".") and d not in SKIPPED_DIRECTORIES]
        found.extend(Path(directory) / f for f in files if f in names)
    return sorted(found)


def check_adoption(operation: Path, structure: dict, pins: dict[str, str]) -> list[str]:
    relative = structure["adoption"]["path"]
    try:
        adoption = read_json(operation / relative)
    except (OSError, ValueError) as error:
        return [f"{relative}: {error}"]
    if not isinstance(adoption, dict) or set(adoption) != set(pins):
        return [f"{relative}: keys must be exactly {', '.join(pins)}"]
    stale = [name for name, value in pins.items() if adoption[name] != value]
    if stale:
        return [f"{relative}: {', '.join(stale)} differ from the current Core release "
                f"(after owner review: python3 Core/tools/seed.py pin {operation.name})"]
    return []


def check_site(name: str, operation_id: str, structure: dict, registered: list[str]) -> list[str]:
    failures = []
    registry = structure["registration"]["path"]
    count = registered.count(operation_id)
    if count == 0:
        failures.append(f"id {operation_id} is not registered in {registry}")
    elif count > 1:
        failures.append(f"id {operation_id} is registered {count} times in {registry}")
    site = SITES / operation_id
    for item in structure["site_files"]:
        if not (site / item["path"]).is_file():
            failures.append(f"missing Sites/{operation_id}/{item['path']}")
    linkage = structure["site_linkage"]
    descriptor = linkage["descriptor"]
    expected = substitute(linkage["required_values"],
                          {"operation_id": operation_id, "operation_name": name})
    try:
        entry = read_json(site / descriptor)
        failures.extend(f"Sites/{operation_id}/{descriptor}: {key} must be {value!r}"
                        for key, value in expected.items() if entry.get(key) != value)
    except FileNotFoundError:
        pass  # already reported as missing
    except (OSError, ValueError, AttributeError) as error:
        failures.append(f"Sites/{operation_id}/{descriptor}: {error}")
    return failures


def check_operation(name: str, structure: dict, pins: dict[str, str],
                    registered: list[str], ids: dict[str, str | None]) -> list[str]:
    operation = OPERATIONS / name
    seeded = [item["path"] for item in structure["operation_files"]]
    missing = [path for path in seeded if not (operation / path).is_file()]
    if len(missing) == len(seeded):
        return [f"not a seeded Operation: has none of {', '.join(seeded)}"]
    failures = []
    if not re.fullmatch(structure["name_pattern"], name):
        failures.append(f"directory name must match {structure['name_pattern']}")
    failures.extend(f"missing {path}" for path in missing)
    if (operation / "PROJECT_STATE.md").is_file():
        try:
            project_state.load(operation / "PROJECT_STATE.md")
        except (OSError, UnicodeError, project_state.StateError) as error:
            failures.extend(f"PROJECT_STATE.md: {line}" for line in str(error).splitlines())
    if (operation / structure["adoption"]["path"]).is_file():
        failures.extend(check_adoption(operation, structure, pins))

    operation_id = ids[name]
    bases = [operation]
    if operation_id is None or not re.fullmatch(structure["id_pattern"], operation_id):
        failures.append(f"PROJECT_STATE.md /project id must match {structure['id_pattern']}")
    else:
        others = [other for other, value in ids.items() if value == operation_id and other != name]
        if others:
            failures.append(f"id {operation_id} is also declared by {', '.join(others)}")
        failures.extend(check_site(name, operation_id, structure, registered))
        bases.append(SITES / operation_id)
    for base in bases:
        failures.extend(f"forbidden component file {path.relative_to(REPO_ROOT)}"
                        for path in forbidden_files(base, structure["forbidden_component_files"]))
    return failures


def check(name: str | None) -> int:
    structure, pins = core_release()
    names = operation_names()
    if name is not None and name not in names:
        sys.exit(f"seed: Operations/{name} does not exist")
    _, _, registered = registered_ids(structure)
    ids = {each: project_id(OPERATIONS / each) for each in names}
    selected = names if name is None else [name]
    failures = [f"{each}: {failure}" for each in selected
                for failure in check_operation(each, structure, pins, registered, ids)]
    if name is None:
        # Operation checks cover owned ids; every other registration has no source.
        failures.extend(f"Sites {operation_id}: registered without its source; "
                        "no Operation declares this id"
                        for operation_id in dict.fromkeys(registered)
                        if operation_id not in ids.values())
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print(f"OK: Core {pins['core_release_version']} conformance of {', '.join(selected) or 'no Operations'}")
    return 0


def pin(name: str) -> int:
    structure, pins = core_release()
    if not re.fullmatch(structure["name_pattern"], name):
        sys.exit(f"seed: OperationName {name!r} must match {structure['name_pattern']}")
    if name not in operation_names():
        sys.exit(f"seed: Operations/{name} does not exist")
    adoption = structure["adoption"]
    # The adoption file itself may be absent: pin restores it.
    missing = [item["path"] for item in structure["operation_files"]
               if item["path"] != adoption["path"]
               and not (OPERATIONS / name / item["path"]).is_file()]
    if missing:
        sys.exit(f"seed: Operations/{name} is not a seeded Operation: missing {', '.join(missing)}")
    template = next(item["template"] for item in structure["operation_files"]
                    if item["path"] == adoption["path"])
    path = OPERATIONS / name / adoption["path"]
    path.parent.mkdir(exist_ok=True)
    replace_file(path, render(template, pins))
    print(f"pinned Operations/{name} to Core {pins['core_release_version']} {pins['core_digest']}")
    return 0


def read_record_json(path: Path):
    from decimal import Decimal, InvalidOperation
    from math import isfinite

    def object_from_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate object key {key!r}")
            result[key] = value
        return result

    def reject_number(token):
        raise ValueError(f"non-finite JSON number {token!r}")

    def parse_decimal(token):
        if not isfinite(float(token)):
            reject_number(token)
        # Preserve the decimal value for integer checks, bounds and JSON equality.
        try:
            return Decimal(token)
        except InvalidOperation as error:
            raise ValueError(f"JSON number out of range {token!r}") from error

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=object_from_pairs,
                      parse_constant=reject_number, parse_float=parse_decimal)


def validate_records(type_name: str, files: list[str]) -> int:
    from validator import validate

    path = CORE / "schemas" / f"{type_name}.schema.json"
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", type_name) or not path.is_file():
        print(f"seed: unknown Type {type_name!r}", file=sys.stderr)
        return 2
    schema = read_record_json(path)
    failed = False
    for name in files:
        try:
            errors = validate(schema, read_record_json(Path(name)))
        except (OSError, ValueError, RecursionError) as error:
            errors = [str(error)]
        if errors:
            failed = True
            for error in errors:
                print(f"{name}: {error}", file=sys.stderr)
        else:
            print(f"OK {name}")
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new_parser = commands.add_parser("new", help="create an Operation and its Sites namespace")
    new_parser.add_argument("name", metavar="OperationName")
    new_parser.add_argument("--id", help="operation id (default: the lowercased name)")
    check_parser = commands.add_parser("check", help="verify every Operation or one (read-only)")
    check_parser.add_argument("name", metavar="OperationName", nargs="?")
    pin_parser = commands.add_parser("pin", help="re-adopt the current Core release")
    pin_parser.add_argument("name", metavar="OperationName")
    validate_parser = commands.add_parser("validate", help="validate JSON files against a Core schema")
    validate_parser.add_argument("type", metavar="Type")
    validate_parser.add_argument("files", metavar="file", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            return new(args.name, args.id)
        if args.command == "check":
            return check(args.name)
        if args.command == "validate":
            return validate_records(args.type, args.files)
        return pin(args.name)
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"seed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    raise SystemExit(main())
