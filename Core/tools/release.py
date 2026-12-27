#!/usr/bin/env python3
"""Verify, generate, freeze or check compatibility of Core contract profiles."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict, deque
from fnmatch import fnmatchcase
from io import BytesIO
from pathlib import Path

from schema import CATALOG, generate, ownership, pointer, schema_paths, value_at, version_parts

CORE = Path(__file__).resolve().parents[1]
LEVELS = ("none", "patch", "minor", "major")
MISSING = object()
PROFILE_METADATA = ("status", "roles", "owns", "types", "previous_majors")
REVIEW = "review meaning: compat cannot detect semantic change"
RANGE_RE = re.compile(r"\^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(value):
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def encode(manifest):
    return (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def load_catalog():
    return json.loads((CORE / CATALOG).read_bytes())


def owned_content(catalog, claims, *, for_compat=False):
    """Project claims for read-only use. Uncut subtrees share the catalog's objects."""
    ancestors = {path[:i] for path in claims for i in range(len(path))}
    if for_compat:
        ancestors |= {(), ("types",)}  # Descend to the per-type boundary even without a claim.

    def project(value, path, owner, start):
        if claims.get(path, owner) != owner:
            return MISSING
        # Compat classifies each type separately, even under a same-owner ancestor.
        if for_compat and start != path and len(path) == 2 and path[0] == "types":
            return MISSING
        if path not in ancestors:
            return value
        if isinstance(value, dict):
            return {key: item for key, child in value.items()
                    if (item := project(child, (*path, key), owner, start)) is not MISSING}
        if isinstance(value, list):
            return [item for index, child in enumerate(value)
                    if (item := project(child, (*path, str(index)), owner, start)) is not MISSING]
        return value

    content = {name: {} for name in catalog["profiles"]}
    for path, owner in claims.items():
        if owner is None:
            continue
        if for_compat and len(path) > 2 and path[0] == "types" and claims.get(path[:2]) == owner:
            continue  # Already classified as part of the owning type.
        content[owner][path] = project(value_at(catalog, path), path, owner, path)
    return content


def profile_metadata(profile):
    return {key: profile.get(key, []) if key == "previous_majors" else profile[key]
            for key in PROFILE_METADATA}


def build_manifest(catalog, claims):
    policy = catalog["digest_policy"]
    excluded = policy["excluded_path_parts"]
    # Payload directories include generated contract families, not neighboring guidance.
    generated = [Path(entry["path"].replace("<type>", "*")) for entry in catalog["generated_sources"]]
    paths = set()
    for name in policy["release_payload_paths"]:
        path = CORE / name
        if not (path.is_dir() or path.is_file()):
            raise ValueError(f"missing release payload path: {name}")
        directory = path.is_dir()
        for candidate in path.rglob("*") if directory else (path,):
            relative = candidate.relative_to(CORE)
            if directory and not any(len(relative.parts) == len(pattern.parts)
                                     and relative.match(pattern, case_sensitive=True) for pattern in generated):
                continue
            if candidate.is_file() and not any(fnmatchcase(part, pattern)
                                               for part in relative.parts for pattern in excluded):
                paths.add(relative.as_posix())
    paths.discard(policy["manifest_path"])
    files = {p: hashlib.sha256((CORE / p).read_bytes()).hexdigest() for p in sorted(paths)}
    owned = owned_content(catalog, claims)
    schemas = schema_paths(catalog)
    if missing := sorted(set(schemas.values()) - files.keys()):
        raise ValueError(f"generated schemas missing from release payload: {', '.join(missing)}")
    profiles = {
        name: {"version": profile["version"], "status": profile["status"], "digest": digest({
            "owned": {pointer(path): value for path, value in owned[name].items()},
            "metadata": profile_metadata(profile),
            "schemas": {t: files[schemas[t]] for t in profile["types"]},
        })}
        for name, profile in catalog["profiles"].items()
    }
    body = {
        "core_release_version": catalog["core_release_version"],
        "profiles": {name: record["version"] for name, record in profiles.items()},
        "files": [{"path": p, "sha256": checksum} for p, checksum in files.items()],
    }
    manifest = dict(body, manifest_version=2, profiles=profiles, release_digest=digest(body))
    return CORE / policy["manifest_path"], manifest


def parse(actual):
    try:
        frozen = json.loads(actual)
        frozen["core_release_version"], [(f["path"], f["sha256"]) for f in frozen["files"]]
        return frozen
    except (ValueError, KeyError, TypeError):
        raise ValueError("Core/release/manifest.json is not a release manifest; restore it from git") from None


def mismatch(actual, manifest):
    old = {} if actual is None else {f["path"]: f["sha256"] for f in parse(actual)["files"]}
    new = {f["path"]: f["sha256"] for f in manifest["files"]}
    changed = sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))
    return (f"manifest mismatch for {manifest['core_release_version']}: "
            f"{', '.join(changed) or 'manifest metadata or formatting'}")


def changed_outputs(outputs):
    for name, content in outputs.items():
        path = CORE / name
        if not path.resolve().is_relative_to(CORE):
            raise ValueError(f"generated path is outside Core: {name}")
        if not path.is_file() or path.read_bytes() != content:
            yield name, content


def stale_schemas(outputs):
    return {p.relative_to(CORE).as_posix() for p in (CORE / "schemas").glob("*.schema.json")
            if p.is_file() or p.is_symlink()} - outputs.keys()


def regenerate(outputs):
    changes = dict(changed_outputs(outputs))
    stale = stale_schemas(outputs)
    for name, content in changes.items():
        path = CORE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for name in sorted(stale):
        (CORE / name).unlink()
    print(f"rewrote {len(changes)} generated files; removed {len(stale)} stale schemas")


def verified(catalog=None):
    """Return the frozen manifest and its exact bytes after verification."""
    if catalog is None:
        catalog = load_catalog()
    claims = ownership(catalog)
    outputs = generate(catalog, claims)
    changed = {name for name, _ in changed_outputs(outputs)} | stale_schemas(outputs)
    path, manifest = build_manifest(catalog, claims)
    expected = encode(manifest)
    actual = path.read_bytes() if path.is_file() else None
    errors = []
    if actual != expected:
        errors.append(mismatch(actual, manifest))
    if changed:
        errors.append(f"generated files differ: {', '.join(sorted(changed))}")
    if errors:
        raise ValueError("\n".join(errors))
    return manifest, expected


def freeze(catalog, claims, base=None):
    if git(CORE, "rev-parse", "--is-inside-work-tree", absent=(128,)) == b"true\n":
        if compat(catalog, claims, base):
            raise ValueError("freeze refused: compatibility check failed")
    elif base is not None:
        raise ValueError("freeze --base requires a git work tree")
    else:
        print("compat skipped: Core is outside a git work tree")
    path, manifest = build_manifest(catalog, claims)
    actual = path.read_bytes() if path.is_file() else None
    if actual is not None:
        old = parse(actual)
        if old.get("manifest_version") == 2:
            for name, profile in manifest["profiles"].items():
                previous = old["profiles"].get(name)
                if (previous is not None and previous["digest"] != profile["digest"]
                        and version_parts(profile["version"]) <= version_parts(previous["version"])):
                    raise ValueError(f"profile {name}: digest changed without a version increase; "
                                     f"run release.py bump {name} <patch|minor|major>")
        elif old.get("manifest_version") != 1:
            raise ValueError(f"unsupported manifest_version: {old.get('manifest_version')!r}")
    expected = encode(manifest)
    if actual != expected:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(expected)
    return manifest, expected


def print_identity(manifest, content):
    print(f"core_release_version {manifest['core_release_version']}")
    print(f"files {len(manifest['files'])}")
    print(f"release_digest {manifest['release_digest']}")
    print(f"manifest_sha256 sha256:{hashlib.sha256(content).hexdigest()}")


def adopters(name, major):
    operations = []
    for path in sorted((CORE.parent / "Operations").glob("*/config/core-adoption.json")):
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError) as error:
            raise ValueError(f"cannot read {path.relative_to(CORE.parent)}: {error}") from error
        if not isinstance(data, dict):
            continue
        if name == "kernel":
            wanted = data.get("kernel")
        else:
            profiles = data.get("profiles")
            entry = profiles.get(name) if isinstance(profiles, dict) else None
            wanted = entry.get("range") if isinstance(entry, dict) else None
        match = RANGE_RE.fullmatch(wanted) if isinstance(wanted, str) else None
        if match and match[1] == str(major):
            operations.append(path.parents[1].name)
    return operations


def bump(catalog, claims, name, level, *, retire=None):
    def advance(version, level):
        parts = list(version_parts(version))
        index = 3 - LEVELS.index(level)
        parts[index:] = [parts[index] + 1] + [0] * (2 - index)
        return ".".join(map(str, parts))

    if name not in catalog["profiles"]:
        raise ValueError(f"unknown profile: {name}")
    profile = catalog["profiles"][name]
    previous = profile["version"]
    majors = profile.setdefault("previous_majors", [])
    if retire is not None:
        if retire not in majors:
            raise ValueError(f"profile {name}: major {retire} is not in previous_majors")
        if operations := adopters(name, retire):
            raise ValueError(f"cannot narrow profile {name}: major {retire} is still declared by "
                             f"Operations: {', '.join(operations)}")
        majors.remove(retire)
        print(f"profile {name}: removed major {retire} from previous_majors")
    elif level == "major":
        old_major = version_parts(previous)[0]
        majors.append(old_major)
        print(f"profile {name}: added major {old_major} to previous_majors")
    profile["version"] = advance(previous, level)
    catalog["core_release_version"] = advance(catalog["core_release_version"],
                                              "patch" if level == "patch" else "minor")
    outputs = generate(catalog, claims)
    (CORE / CATALOG).write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", "utf-8")
    print(f"profile {name} {previous} -> {profile['version']}")
    regenerate(outputs)
    print("next: release.py freeze")


def same(old, new):
    if old is MISSING or new is MISSING:
        return old is new
    return canonical(old) == canonical(new)


def list_changes(path, old, new, note):
    if same(old, new):
        return

    def unmatched(items, other):
        counts = Counter(map(canonical, other))
        for index, item in enumerate(items):
            key = canonical(item)
            if counts[key]:
                counts[key] -= 1
            else:
                yield index, item

    def identity(item):
        if isinstance(item, dict):
            for key in ("id", "name"):
                if key in item:
                    return key, canonical(item[key])
        return None

    # Cancel exact matches first, preserving multiplicity even for repeated identities.
    previous = defaultdict(deque)
    for index, item in unmatched(old, new):
        previous[identity(item)].append((index, item))
    added = list(unmatched(new, old))
    if not previous and not added:
        note("minor", path, f"reordered list items; {REVIEW}")
    for index, item in added:
        at = (*path, index)
        if (key := identity(item)) is not None and previous.get(key):
            _, before = previous[key].popleft()
            value_changes(at, before, item, note)
        else:
            note("minor", at, f"added list item; {REVIEW}")
    for remaining in previous.values():
        for index, _ in remaining:
            note("major", (*path, index), "removed list item")


def value_changes(path, old, new, note):
    if (path[:1] == ("digest_policy",) and str(path[-1]).endswith("_fields")
            and (isinstance(old, list) or isinstance(new, list)) and not same(old, new)):
        note("major", path, "changed digest field list")
    elif old is MISSING:
        note("minor", path, f"added key; {REVIEW}")
    elif new is MISSING:
        note("major", path, "removed key")
    elif isinstance(old, dict) and not isinstance(new, dict) and old:
        note("major", path, "removed keys")
    elif isinstance(old, dict) and isinstance(new, dict):
        for key in old.keys() | new.keys():
            value_changes((*path, key), old.get(key, MISSING), new.get(key, MISSING), note)
    elif path[:1] == ("limits",) and type(old) in (int, float) and type(new) in (int, float) and new < old:
        note("major", path, "decreased limit")
    elif isinstance(old, list) and isinstance(new, list):
        list_changes(path, old, new, note)
    elif isinstance(old, list) and old:
        note("major", path, "removed list item")
    elif not same(old, new):
        note("minor", path, f"changed value; {REVIEW}")


def stable_changes(path, old, new, note):
    """Compare stable record and inline field definitions by field name, not order."""
    for key in old.keys() | new.keys():
        before, after = old.get(key, MISSING), new.get(key, MISSING)
        if same(before, after):
            continue
        at = (*path, key)
        keyword = key.removeprefix("items_")
        if key == "fields":
            field_changes(at, old.get(key, []), new.get(key, []), note)
        elif key == "description":
            note("patch", at, "changed description")
        elif key in ("type", "record_type"):
            note("major", at, f"changed {key}")
        elif key in ("constraints", "item_constraints"):
            level = "patch" if same(assertions("allOf", before), assertions("allOf", after)) else "major"
            note(level, at, f"changed {key}")
        elif key == "unknown_fields":
            note("major" if after == "reject" else "minor", at, f"changed {key}")
        elif keyword in ("format", "pattern", "unique_items"):
            tighter = after is not MISSING and after is not False
            note("major" if tighter else "minor", at, f"changed {key}")
        elif key == "requiredness":
            note("major" if after == "required" else "minor", at, "changed requiredness")
        elif keyword in ("max_length", "max_items", "maximum", "max_bytes",
                         "min_length", "min_items", "minimum"):
            tighter = after is not MISSING and (before is MISSING or
                       (after > before if keyword.startswith("min") else after < before))
            note("major" if tighter else "minor", at, "tightened bound" if tighter else "relaxed bound")
        elif keyword == "enum":
            if before is MISSING:
                note("major", at, "restricted to enum values")
            elif after is MISSING:
                note("minor", at, "removed enum restriction")
            else:
                old_values, new_values = set(map(canonical, before)), set(map(canonical, after))
                if old_values - new_values:
                    note("major", at, "removed enum value")
                if new_values - old_values:
                    note("minor", at, "added enum value")
                if old_values == new_values:
                    note("patch", at, "reordered enum values")
        else:
            value_changes(at, before, after, note)


def field_changes(path, old, new, note):
    old_fields = {field.get("name", index): (index, field) for index, field in enumerate(old)}
    new_fields = {field.get("name", index): (index, field) for index, field in enumerate(new)}
    shared = old_fields.keys() & new_fields.keys()
    if [n for n in old_fields if n in shared] != [n for n in new_fields if n in shared]:
        note("patch", path, "reordered fields")
    for name in old_fields.keys() | new_fields.keys():
        if name not in new_fields:
            note("major", (*path, old_fields[name][0]), f"removed field {name}")
        elif name not in old_fields:
            index, field = new_fields[name]
            required = field.get("requiredness") == "required"
            note("major" if required else "minor", (*path, index),
                 f"added {'required' if required else 'optional'} field {name}")
        else:
            index, field = new_fields[name]
            stable_changes((*path, index), old_fields[name][1], field, note)


def type_changes(path, old, new, before, after, note):
    if old is MISSING:
        note("minor" if after == "stable" else "patch", path, f"added {after} type")
    elif new is MISSING:
        note("major" if before == "stable" else "patch", path, f"removed {before} type")
    else:
        if before != after:
            level = "major" if (before, after) == ("stable", "draft") else (
                "minor" if before == "stable" or after == "stable" else "patch")
            note(level, path, f"stability {before} -> {after}")
        if not same(old, new):
            if before == "stable":
                stable_changes(path, old, new, note)
            else:
                note("patch", path, f"changed {before} type")


def assertions(key, value):
    """Strip annotations only in schema positions, not from property names or literals."""
    annotations = {"$id", "$comment", "title", "description", "default", "examples",
                   "deprecated", "readOnly", "writeOnly"}
    if key == "properties":
        return {name: assertions("schema", child) for name, child in value.items()}
    if key in ("allOf", "anyOf", "oneOf") and isinstance(value, list):
        return [assertions("schema", child) for child in value]
    if key in ("schema", "items", "additionalProperties", "not", "if", "then", "else") and isinstance(value, dict):
        return {name: assertions(name, child) for name, child in value.items()
                if name not in annotations and not name.startswith("x-")}
    return value


def schema_changes(path, old, new, note):
    """Compare schema assertions; classify unrecognized changes conservatively."""
    if same(old, new):
        return
    if old is False or new is True:
        note("minor", path, "relaxed schema")
        return
    if new is False:
        note("major", path, "disallowed by schema")
        return
    old = {} if old is True else old
    new = {} if new is True else new
    for key in old.keys() | new.keys():
        before, after = old.get(key, MISSING), new.get(key, MISSING)
        if same(before, after):
            continue
        at = (*path, key)
        if key == "properties":
            previous, current = old.get(key, {}), new.get(key, {})
            for name in previous.keys() | current.keys():
                if name not in current:
                    note("major", (*at, name), "removed property")
                elif name not in previous:
                    # Report once, but preserve any tightening of the old fallback schema.
                    levels = ["minor"]
                    schema_changes((*at, name), old.get("additionalProperties", True), current[name],
                                   lambda level, _path, _rule: levels.append(level))
                    level = max(levels, key=LEVELS.index)
                    rule = "added property"
                    if level == "major":
                        rule += " restricting previously allowed values"
                    note(level, (*at, name), rule)
                else:
                    schema_changes((*at, name), previous[name], current[name], note)
        elif key == "required":
            previous, current = set(old.get(key, [])), set(new.get(key, []))
            if current - previous:
                note("major", at, "added required property")
            elif previous - current:
                note("minor", at, "relaxed required properties")
        elif key == "type" and before is not MISSING and after is not MISSING:
            previous = set([before] if isinstance(before, str) else before)
            current = set([after] if isinstance(after, str) else after)
            if "number" in current:
                current.add("integer")
            note("major" if previous - current else "minor", at, "changed type")
        elif key in ("items", "additionalProperties"):
            schema_changes(at, old.get(key, True), new.get(key, True), note)
        elif key in ("minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems",
                     "exclusiveMinimum", "exclusiveMaximum", "minProperties", "maxProperties"):
            lower = key.startswith("min") or key == "exclusiveMinimum"
            tighter = after is not MISSING and (before is MISSING or (after > before if lower else after < before))
            note("major" if tighter else "minor", at, "tightened bound" if tighter else "relaxed bound")
        elif key == "enum" and before is not MISSING and after is not MISSING:
            removed = set(map(canonical, before)) - set(map(canonical, after))
            added = set(map(canonical, after)) - set(map(canonical, before))
            note("major" if removed else "minor" if added else "patch", at,
                 "removed enum value" if removed else "added enum value" if added else "reordered enum values")
        else:
            relaxed = (after is MISSING and key not in ("$schema", "allOf", "if", "then", "else")
                       or key == "uniqueItems" and after is False)
            note("minor" if relaxed else "major", at, f"changed {key}")


def version_neutral_schema(raw, profile, name, version):
    # The version bump itself changes these two generated annotations.
    ident = f"urn:agentfabric:core:schema:{profile}:{name}:"
    return (raw.replace(f'"{ident}{version}"'.encode(), f'"{ident}<version>"'.encode(), 1)
            .replace(f'"profile_version": "{version}"'.encode(), b'"profile_version": "<version>"', 1))


def profile_changes(path, old, new, note):
    if old["status"] != new["status"]:
        breaking = old["status"] == "required" or old["status"] == "optional"
        note("major" if breaking else "minor", (*path, "status"), f"status {old['status']} -> {new['status']}")
    for key in ("roles", "owns", "previous_majors"):
        before, after = old[key], new[key]
        removed, added = set(before) - set(after), set(after) - set(before)
        at = (*path, key)
        if removed:
            # Operations outside this checkout may adopt Core; narrowing requires owner confirmation.
            level = "minor" if key == "previous_majors" else "major"
            note(level, at, "removed " + ", ".join(map(str, sorted(removed))))
        if added:
            note("minor", at, "added " + ", ".join(map(str, sorted(added))))
        if not (removed or added) and before != after:
            note("patch", at, f"reordered {key}")


def git(cwd, *args, absent=(), data=None):
    try:
        return subprocess.run(["git", *args], cwd=cwd, env=dict(os.environ, LC_ALL="C"),
                              input=data, check=True, capture_output=True).stdout
    except FileNotFoundError:
        raise ValueError("compat requires git on PATH") from None
    except subprocess.CalledProcessError as error:
        if error.returncode in absent and (error.returncode != 128 or b"not a git repository" in error.stderr):
            return None
        raise ValueError(f"compat: git {args[0]} failed: {error.stderr.decode(errors='replace').strip()}") from None


def frozen_schemas(root, revision, paths):
    """Read exactly the historical schema blobs used for compatibility."""
    if not paths:
        return {}
    specs = {name: f"{revision}:{(CORE / path).relative_to(root).as_posix()}" for name, path in paths.items()}
    # Older Git versions use newline-delimited batch requests.
    if any("\n" in spec for spec in specs.values()):
        return {name: git(root, "cat-file", "blob", spec) for name, spec in specs.items()}

    requests = b"".join(os.fsencode(spec) + b"\n" for spec in specs.values())
    stream = BytesIO(git(root, "cat-file", "--batch", data=requests))
    schemas = {}
    for name, spec in specs.items():
        # Git can report a missing object in-band even on a successful exit.
        header = re.fullmatch(rb"[0-9a-f]+ blob ([0-9]+)\n", stream.readline())
        if not header:
            raise ValueError(f"compat: missing or invalid schema blob {spec}")
        try:
            size = int(header[1])
            content = stream.read(size)
        except (ValueError, OverflowError):
            raise ValueError(f"compat: invalid schema blob size for {spec}") from None
        if len(content) != size or stream.read(1) != b"\n":
            raise ValueError(f"compat: truncated schema blob {spec}")
        schemas[name] = content
    if stream.read(1):
        raise ValueError("compat: unexpected data after schema blobs")
    return schemas


def base_revision(root, catalog, base):
    if base is not None:
        return git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").decode().strip()
    path = (CORE / catalog["digest_policy"]["manifest_path"]).relative_to(root).as_posix()

    def last_change(*revisions):
        return git(root, "--literal-pathspecs", "log", "-1", "--format=%H", *revisions, "--", path).decode().strip()

    for ref in ("refs/remotes/origin/main", "refs/heads/main"):
        if git(root, "show-ref", "--verify", "--quiet", ref, absent=(1,)) is not None:
            if revision := last_change(ref):
                return revision
            break  # Prefer origin/main when present, even if it has no manifest.
    head = ("HEAD",) if git(root, "rev-parse", "--verify", "--quiet", "HEAD", absent=(1,)) else ()
    if revision := last_change("--all", *head):
        return revision
    if not head and not git(root, "rev-list", "--all", "--max-count=1"):
        return None
    raise ValueError(f"compat: no commit changed {path}; provide --base <git-rev>")


def legacy_removable(catalog, name, profile):
    required_by = (entry.get("required_by", ()) for entry in catalog["capsule_functions"])
    return (profile["status"] == "legacy"
            and name not in catalog["profile_policy"]["adoption"]["required_profiles"]
            and not any(name == required if isinstance(required, str) else name in required
                        for required in required_by))


def compat(catalog, claims, base):
    root = Path(git(CORE, "rev-parse", "--show-toplevel").decode().rstrip("\n"))
    revision = base_revision(root, catalog, base)
    if revision is None:
        print("compat skipped: git repository has no commits")
        return 0

    previous = json.loads(git(root, "show", f"{revision}:{(CORE / CATALOG).relative_to(root).as_posix()}"))
    if "profiles" not in previous:
        print("base predates profiles (initial profile release)")
        return 0
    old_content = owned_content(previous, ownership(previous), for_compat=True)
    new_content = owned_content(catalog, claims, for_compat=True)
    old_paths, new_paths = schema_paths(previous), schema_paths(catalog)
    outputs = generate(catalog, claims)
    shared = {name: previous["profiles"][name]["types"].keys() & catalog["profiles"][name]["types"].keys()
              for name in previous["profiles"].keys() & catalog["profiles"].keys()}
    frozen = frozen_schemas(root, revision, {t: old_paths[t] for types in shared.values() for t in types})
    failed = False
    for name in sorted(old_content.keys() | new_content.keys()):
        old = previous["profiles"].get(name)
        new = catalog["profiles"].get(name)
        reasons = set()

        def note(level, path, rule):
            reasons.add((pointer(path), LEVELS.index(level), rule))

        actual = 0
        if new is None:
            if legacy_removable(previous, name, old):
                note("none", ("profiles", name), "retired legacy profile with no requirements")
            else:
                note("major", ("profiles", name), "removed profile")
        elif old is not None:
            before, after = version_parts(old["version"]), version_parts(new["version"])
            actual = -1 if after < before else next(
                (3 - i for i, (a, b) in enumerate(zip(before, after)) if a != b), 0)
            if actual < 0:
                note("none", ("profiles", name, "version"), "version decreased")
            profile_changes(("profiles", name), profile_metadata(old), profile_metadata(new), note)
            for path in old_content[name].keys() | new_content[name].keys():
                left = old_content[name].get(path, MISSING)
                right = new_content[name].get(path, MISSING)
                if len(path) == 2 and path[0] == "types":
                    type_changes(path, left, right, old["types"].get(path[1]), new["types"].get(path[1]), note)
                else:
                    value_changes(path, left, right, note)
            for type_name in shared[name]:
                left = version_neutral_schema(frozen[type_name], name, type_name, old["version"])
                right = version_neutral_schema(outputs[new_paths[type_name]], name, type_name, new["version"])
                if left != right:
                    at = ("schemas", type_name)
                    lhs, rhs = assertions("schema", json.loads(left)), assertions("schema", json.loads(right))
                    # Even validator-equivalent byte changes need a patch.
                    count = len(reasons)
                    if old["types"][type_name] == "stable":
                        schema_changes(at, lhs, rhs, note)
                    if len(reasons) == count:
                        note("patch", at, "changed generated schema without a stable assertion change")
        required = max((level for _, level, _ in reasons), default=0)
        ok = actual >= required
        failed |= not ok
        print(f"{name} {old['version'] if old else '-'} -> {new['version'] if new else '-'}: "
              f"requires {LEVELS[required]} {'ok' if ok else 'FAIL'}")
        for at, _, rule in sorted(reasons):
            print(f"  {at}: {rule}")
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("generate", help="regenerate schemas, ontology and ownership")
    freeze_parser = commands.add_parser("freeze", help="check compatibility and freeze the generated payload")
    freeze_parser.add_argument("--base", metavar="GIT-REV")
    bump_parser = commands.add_parser("bump", help="increment a profile and the display version")
    bump_parser.add_argument("profile")
    bump_parser.add_argument("level", choices=LEVELS[1:])
    narrow_parser = commands.add_parser("narrow", help="retire a previous major after every Operation migrates")
    narrow_parser.add_argument("profile")
    narrow_parser.add_argument("major", type=int)
    compat_parser = commands.add_parser("compat", help="check profile bumps against git history")
    compat_parser.add_argument("--base", metavar="GIT-REV")
    args = parser.parse_args()
    try:
        catalog = load_catalog()
        if args.command is None:
            print_identity(*verified(catalog))
            bundle = {k: v for k, v in catalog["semantic_bundle"].items() if k != "digest"}
            print(f"semantic_bundle_digest {digest(bundle)}")
            return 0
        claims = ownership(catalog)
        if args.command == "generate":
            regenerate(generate(catalog, claims))
        elif args.command == "freeze":
            print_identity(*freeze(catalog, claims, args.base))
        elif args.command == "bump":
            bump(catalog, claims, args.profile, args.level)
        elif args.command == "narrow":
            bump(catalog, claims, args.profile, "minor", retire=args.major)
        elif args.command == "compat":
            return compat(catalog, claims, args.base)
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"release: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
