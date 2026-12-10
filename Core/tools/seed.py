#!/usr/bin/env python3
"""Initialize an environment from a standalone Core, then seed and verify Operations.

Usage:
  python3 Core/tools/seed.py init [<root>]
  python3 Core/tools/seed.py new <OperationName> [--id <operation_id>]
  python3 Core/tools/seed.py check [<OperationName>] [--records <dir>]
  python3 Core/tools/seed.py adopt <OperationName> <profile> [<range>] [--role <role> ...] [--remove]
  python3 Core/tools/seed.py validate <Type> <file> [<file> ...]

The catalog defines the seed layout and profile adoption policy.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.dont_write_bytecode = True

import project_state  # noqa: E402  (sibling tool)
import release  # noqa: E402  (sibling tool)
from schema import version_parts  # noqa: E402  (sibling tool)

CORE = Path(__file__).resolve().parents[1]
REPO_ROOT = CORE.parent
OPERATIONS = REPO_ROOT / "Operations"
SITES = REPO_ROOT / "Sites"
PLACEHOLDER_RE = re.compile(r"@[A-Z][A-Z0-9_]*@")
RANGE_RE = re.compile(r"\^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SKIPPED_DIRECTORIES = {"node_modules", "__pycache__"}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def verified_catalog() -> dict:
    release.verified()
    return release.load_catalog()


def default_range(profile: dict) -> str:
    major, minor, _ = version_parts(profile["version"])
    return f"^{major}.{minor}"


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


def init(root: Path) -> int:
    if (root / "Core").resolve() != CORE.resolve():
        print(f"seed: {root / 'Core'} must resolve to this Core directory ({CORE})", file=sys.stderr)
        return 2
    catalog = release.load_catalog()
    layout = catalog["host_layout"]
    structure = catalog["seed_profile"]["operation_structure"]

    def create_file(relative: Path, template: str | None = None) -> None:
        path = root / relative
        try:
            if os.path.lexists(path):
                raise FileExistsError
            content = render(template, {}) if template is not None else b""
            with path.open("xb") as stream:
                stream.write(content)
        except FileExistsError:
            print(f"kept {relative}")
        else:
            print(f"created {relative}")

    for name in layout["init_directories"]:
        directory = root / name
        try:
            directory.mkdir()
        except FileExistsError:
            if not directory.is_dir():
                print(f"seed: {directory} exists but is not a directory", file=sys.stderr)
                return 2
            print(f"kept {name}")
        else:
            print(f"created {name}")
        if name in layout["machine_owned_directories"] and not directory.is_symlink():
            create_file(Path(name) / ".gitkeep")
    for item in structure["environment_files"]:
        create_file(Path(item["path"]), item["template"])
    print(f"next (in {root}):")
    if not os.path.lexists(root / ".git"):
        print("  git init")
    print("  python3 Core/tools/seed.py new <OperationName>")
    print("  make check")
    return 0


def operation_names() -> list[str]:
    if not OPERATIONS.is_dir():
        sys.exit("seed: Operations/ is missing; run: python3 Core/tools/seed.py init")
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


def registered_ids(structure: dict) -> list[str] | None:
    registration = structure["registration"]
    path = REPO_ROOT / registration["path"]
    if not os.path.lexists(path):
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError) as error:
        sys.exit(f"seed: {registration['path']}: {error}")
    registered = data.get(registration["list"]) if isinstance(data, dict) else None
    if not isinstance(registered, list) or not all(isinstance(each, str) for each in registered):
        sys.exit(f"seed: {registration['path']} must be an object "
                 f"whose {registration['list']!r} is a list of ids")
    return registered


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
    catalog = verified_catalog()
    structure = catalog["seed_profile"]["operation_structure"]
    if operation_id is None:
        operation_id = name.lower()
    if not re.fullmatch(structure["name_pattern"], name):
        sys.exit(f"seed: OperationName {name!r} must match {structure['name_pattern']}")
    if not re.fullmatch(structure["id_pattern"], operation_id):
        sys.exit(f"seed: operation id {operation_id!r} must match {structure['id_pattern']}")

    operation = OPERATIONS / name
    for existing in operation_names():
        if existing.lower() == name.lower():
            sys.exit(f"seed: Operations/{existing} already exists")
        if project_id(OPERATIONS / existing) == operation_id:
            sys.exit(f"seed: id {operation_id} already belongs to Operations/{existing}")
    for path in (operation, SITES / operation_id):
        if os.path.lexists(path):
            sys.exit(f"seed: {path.relative_to(REPO_ROOT)} already exists")
    if operation_id in (registered_ids(structure) or ()):
        sys.exit(f"seed: id {operation_id} is already registered")

    values = dict(operation_id=operation_id, operation_name=name,
                  kernel_range=default_range(catalog["profiles"]["kernel"]),
                  created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    planned = {operation / item["path"]: render(item["template"], values)
               for item in structure["operation_files"]}

    operation.mkdir()
    created = [operation]
    try:
        for path, content in planned.items():
            missing = [p for p in path.parents if not p.exists()]
            for directory in reversed(missing):
                directory.mkdir()
                created.append(directory)
            with path.open("xb") as handle:
                created.append(path)
                handle.write(content)
    except BaseException:
        for path in reversed(created):
            path.rmdir() if path.is_dir() else path.unlink()
        raise

    for path in planned:
        print(f"created {path.relative_to(REPO_ROOT)}")
    print("next:")
    print(f"  author Operations/{name}/")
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


def legacy_adoption(data) -> bool:
    if not isinstance(data, dict):
        return False
    if "format" not in data:  # Shipped format-1 files had no explicit format marker.
        return "core_release_version" in data
    return type(data["format"]) is int and data["format"] == 1


def adoption_shape(data, expected_format: int) -> None:
    if not isinstance(data, dict) or set(data) != {"format", "kernel", "profiles"}:
        raise ValueError("keys must be exactly format, kernel, profiles")
    if type(data["format"]) is not int or data["format"] != expected_format:
        raise ValueError(f"adoption format must be {expected_format}")
    if not isinstance(data["profiles"], dict):
        raise ValueError("profiles must be an object")


def optional_profile(name: str, profiles: dict) -> dict:
    if name not in profiles:
        raise ValueError(f"unknown profile {name!r}")
    profile = profiles[name]
    if name == "kernel" or profile["status"] != "optional":
        raise ValueError(f"profile {name!r} is {profile['status']}; only optional profiles belong in profiles")
    return profile


def check_range(name: str, wanted, profile: dict) -> str | None:
    match = RANGE_RE.fullmatch(wanted) if isinstance(wanted, str) else None
    if not match:
        raise ValueError(f"{name} range {wanted!r} must be ^MAJOR.MINOR without leading zeros")
    wanted_major, wanted_minor = match.groups()
    major, minor, _ = profile["version"].split(".")
    # Compare canonical digit strings without a conversion limit on input ranges.
    if wanted_major == major:
        if (len(wanted_minor), wanted_minor) <= (len(minor), minor):
            return None
    elif wanted_major in map(str, profile["previous_majors"]):
        return f"{name} range {wanted!r} uses a previous major; migrate to {default_range(profile)}"
    raise ValueError(f"{name} range {wanted!r} is not satisfied by {profile['version']}")


def check_adoption_entry(name: str | None, entry, profiles: dict) -> str | None:
    # None denotes the required entry; a stray "kernel" key in profiles is invalid.
    if name is None:
        return check_range("kernel", entry, profiles["kernel"])
    profile = optional_profile(name, profiles)
    if not isinstance(entry, dict) or "range" not in entry or entry.keys() - {"range", "roles"}:
        raise ValueError(f"profile {name!r} must have range and optionally roles")
    notice = check_range(name, entry["range"], profile)
    roles = entry.get("roles", [])
    if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
        raise ValueError(f"profile {name!r} roles must be a list of strings")
    if len(roles) != len(set(roles)):
        raise ValueError(f"profile {name!r} roles must not contain duplicates")
    for role in roles:
        if role not in profile["roles"]:
            raise ValueError(f"unknown role {role!r} for profile {name!r}")
    return notice


def adoption_diagnostics(data: dict, profiles: dict, skip=()) -> tuple[list[str], list[str]]:
    failures, notices = [], []
    for name, entry in ((None, data["kernel"]), *data["profiles"].items()):
        if name in skip:
            continue
        try:
            if notice := check_adoption_entry(name, entry, profiles):
                notices.append(notice)
        except ValueError as error:
            failures.append(str(error))
    return failures, notices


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


def check_operation(name: str, catalog: dict, registered: list[str] | None,
                    ids: dict[str, str | None]) -> list[str]:
    operation = OPERATIONS / name
    structure = catalog["seed_profile"]["operation_structure"]
    policy = catalog["profile_policy"]["adoption"]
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
    adoption_path = operation / policy["path"]
    if adoption_path.is_file():
        try:
            data = read_strict_json(adoption_path)
            if legacy_adoption(data):
                raise ValueError("adoption format 1 is retired; run: "
                                 f"python3 Core/tools/seed.py adopt {name} kernel")
            adoption_shape(data, policy["format"])
            invalid, notices = adoption_diagnostics(data, catalog["profiles"])
            failures.extend(f"{policy['path']}: {error}" for error in invalid)
            for notice in notices:
                print(f"notice: {name}: {policy['path']}: {notice}", file=sys.stderr)
        except (OSError, ValueError, RecursionError) as error:
            failures.append(f"{policy['path']}: {error}")

    operation_id = ids[name]
    bases = [operation]
    if operation_id is None or not re.fullmatch(structure["id_pattern"], operation_id):
        failures.append(f"PROJECT_STATE.md /project id must match {structure['id_pattern']}")
    else:
        others = [other for other, value in ids.items() if value == operation_id and other != name]
        if others:
            failures.append(f"id {operation_id} is also declared by {', '.join(others)}")
        site = SITES / operation_id
        if registered is not None and (operation_id in registered or site.is_dir()):
            failures.extend(check_site(name, operation_id, structure, registered))
            bases.append(site)
    for base in bases:
        failures.extend(f"forbidden component file {path.relative_to(REPO_ROOT)}"
                        for path in forbidden_files(base, structure["forbidden_component_files"]))
    return failures


def check(name: str | None, records: Path | None) -> int:
    catalog = verified_catalog()
    names = operation_names()
    if name is not None and name not in names:
        sys.exit(f"seed: Operations/{name} does not exist")
    registered = registered_ids(catalog["seed_profile"]["operation_structure"])
    ids = {each: project_id(OPERATIONS / each) for each in names}
    selected = names if name is None else [name]
    failures = [f"{each}: {failure}" for each in selected
                for failure in check_operation(each, catalog, registered, ids)]
    if name is None and registered is not None:
        # Operation checks cover owned ids; every other registration has no source.
        failures.extend(f"Sites {operation_id}: registered without its source; "
                        "no Operation declares this id"
                        for operation_id in dict.fromkeys(registered)
                        if operation_id not in ids.values())
    if failures:
        print("\n".join(failures), file=sys.stderr)
    bad_records = records is not None and check_record_directory(records, catalog)
    if failures or bad_records:
        return 1
    profiles = ", ".join(f"{key} {profile['version']}" for key, profile in catalog["profiles"].items())
    print(f"OK: Core {catalog['core_release_version']} profiles {profiles} "
          f"conformance of {', '.join(selected) or 'no Operations'}")
    return 0


def adopt(name: str, profile: str, wanted: str | None, roles: list[str], remove: bool) -> int:
    catalog = verified_catalog()
    structure = catalog["seed_profile"]["operation_structure"]
    policy = catalog["profile_policy"]["adoption"]
    profiles = catalog["profiles"]
    if not re.fullmatch(structure["name_pattern"], name):
        sys.exit(f"seed: OperationName {name!r} must match {structure['name_pattern']}")
    if name not in operation_names():
        sys.exit(f"seed: Operations/{name} does not exist")
    operation = OPERATIONS / name
    relative = policy["path"]
    missing = [item["path"] for item in structure["operation_files"]
               if item["path"] != relative and not (operation / item["path"]).is_file()]
    if missing:
        sys.exit(f"seed: Operations/{name} is not a seeded Operation: missing {', '.join(missing)}")
    if profile == "kernel":
        if roles or remove:
            raise ValueError("kernel accepts only a range (no --role or --remove)")
        definition = profiles["kernel"]
    else:
        definition = optional_profile(profile, profiles)
        if remove and (wanted is not None or roles):
            raise ValueError("--remove cannot be combined with a range or --role")

    path = operation / relative
    try:
        data = read_strict_json(path)
    except FileNotFoundError:
        migrate = True
    else:
        migrate = legacy_adoption(data)
    if migrate:
        data = {"format": policy["format"], "kernel": default_range(profiles["kernel"]), "profiles": {}}
    else:
        adoption_shape(data, policy["format"])
    key = None if profile == "kernel" else profile
    if remove:
        if profile not in data["profiles"]:
            print(f"seed: profile {profile!r} is not declared", file=sys.stderr)
            return 1
        del data["profiles"][profile]
    else:
        wanted = default_range(definition) if wanted is None else wanted
        if key is None:
            check_adoption_entry(key, wanted, profiles)
            data["kernel"] = wanted
        else:
            entry = {"range": wanted}
            if roles:
                entry["roles"] = roles
            check_adoption_entry(key, entry, profiles)
            data["profiles"][profile] = entry
    data["profiles"] = dict(sorted(data["profiles"].items()))
    warnings, _ = adoption_diagnostics(data, profiles, skip=(key,))
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_file(path, (format_adoption(data) + "\n").encode("utf-8", "backslashreplace"))
    print(f"updated {path.relative_to(REPO_ROOT)}")
    for warning in warnings:
        print(f"warning: {path.relative_to(REPO_ROOT)}: {warning}", file=sys.stderr)
    return 0


def format_adoption(value, depth: int = 0) -> str:
    """Indent JSON without rounding numbers in untouched, invalid entries."""
    if isinstance(value, dict):
        start, end = "{", "}"
        parts = [f"{json.dumps(key, ensure_ascii=False)}: {format_adoption(item, depth + 1)}"
                 for key, item in value.items()]
    elif isinstance(value, list):
        start, end = "[", "]"
        parts = [format_adoption(item, depth + 1) for item in value]
    elif isinstance(value, Decimal):
        # Keep an integral Decimal a JSON decimal (adoption format checks distinguish these).
        text = str(value)
        return text if "." in text or "E" in text else text + ".0"
    else:
        return json.dumps(value, ensure_ascii=False)
    if not parts:
        return start + end
    indent = "  " * depth
    return start + "\n" + ",\n".join(indent + "  " + part for part in parts) + "\n" + indent + end


def read_strict_json(path: Path):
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


def check_core_term(record: dict, pins: dict, terms: dict) -> list[str]:
    errors = []
    expected = pins.copy()
    term_id = record["term_id"]
    if term_id not in terms:
        errors.append(f"/term_id: {term_id!r} is not in the local semantic bundle")
    else:
        term = terms[term_id]
        expected.update(definition=term["definition"], term_kind=term["kind"], relation_ids=term["relations"])
    errors.extend(f"/{key}: must equal {value!r} in the local semantic bundle"
                  for key, value in expected.items() if record[key] != value)
    return errors


def validate_record_files(type_name: str, files: list[str], catalog: dict | None = None) -> int | None:
    from validator import validate

    path = CORE / "schemas" / f"{type_name}.schema.json"
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", type_name) or not path.is_file():
        print(f"seed: unknown Type {type_name!r}", file=sys.stderr)
        return None
    schema = read_strict_json(path)
    if type_name == "SemanticTerm":
        bundle = (release.load_catalog() if catalog is None else catalog)["semantic_bundle"]
        pins = dict(package_id=bundle["package_id"], package_version=bundle["version"],
                    package_digest=release.digest({k: v for k, v in bundle.items() if k != "digest"}))
        terms = {term["id"]: term for term in bundle["terms"]}
    valid = 0
    for name in files:
        try:
            record = read_strict_json(Path(name))
            errors = validate(schema, record)
            if not errors and type_name == "SemanticTerm" and record["namespace"] == "agentfabric.core":
                errors = check_core_term(record, pins, terms)
        except (OSError, ValueError, RecursionError) as error:
            errors = [str(error)]
        if errors:
            for error in errors:
                print(f"{name}: {error}", file=sys.stderr)
        else:
            print(f"OK {name}")
            valid += 1
    return valid


def check_record_directory(directory: Path, catalog: dict) -> bool:
    groups: dict[str, list[str]] = {}
    failed = False
    for path in sorted(directory.iterdir()):
        if path.is_dir():
            continue
        type_name = path.name.partition(".")[0]
        if not path.is_file() or path.suffix != ".json" or type_name not in catalog["types"]:
            print(f"{path}: expected a catalog record named <Type>.json or <Type>.<name>.json", file=sys.stderr)
            failed = True
        else:
            groups.setdefault(type_name, []).append(str(path))
    valid = 0
    for type_name, files in groups.items():
        count = validate_record_files(type_name, files, catalog)
        failed |= count != len(files)
        valid += count or 0
    print(f"validated {valid} record{'s' if valid != 1 else ''}")
    return failed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    init_parser = commands.add_parser("init", help="create missing environment files and directories")
    init_parser.add_argument("root", nargs="?", type=Path, default=REPO_ROOT)
    new_parser = commands.add_parser("new", help="create an Operation")
    new_parser.add_argument("name", metavar="OperationName")
    new_parser.add_argument("--id", help="operation id (default: the lowercased name)")
    check_parser = commands.add_parser("check", help="verify every Operation or one (read-only)")
    check_parser.add_argument("name", metavar="OperationName", nargs="?")
    check_parser.add_argument("--records", type=Path, metavar="dir")
    adopt_parser = commands.add_parser("adopt", help="record or remove an adopted profile range")
    adopt_parser.add_argument("name", metavar="OperationName")
    adopt_parser.add_argument("profile")
    adopt_parser.add_argument("range", nargs="?")
    adopt_parser.add_argument("--role", action="append", default=[])
    adopt_parser.add_argument("--remove", action="store_true")
    validate_parser = commands.add_parser("validate", help="validate JSON files against a Core schema")
    validate_parser.add_argument("type", metavar="Type")
    validate_parser.add_argument("files", metavar="file", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            return init(args.root.resolve())
        if args.command == "new":
            return new(args.name, args.id)
        if args.command == "check":
            return check(args.name, args.records)
        if args.command == "validate":
            valid = validate_record_files(args.type, args.files)
            return 2 if valid is None else int(valid != len(args.files))
        return adopt(args.name, args.profile, args.range, args.role, args.remove)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        sys.exit(f"seed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    raise SystemExit(main())
