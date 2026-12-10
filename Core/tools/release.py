#!/usr/bin/env python3
"""Verify, generate, freeze or check compatibility of Core contract profiles."""
import argparse
import hashlib
import json
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

from schema import CATALOG, generate, ownership, pointer, value_at, version_parts

CORE = Path(__file__).resolve().parents[1]
LEVELS = ("none", "patch", "minor", "major")
MISSING = object()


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
    """Project each explicit or implicit claim, cutting out foreign subtrees."""
    def project(value, path, owner, start):
        if claims.get(path, owner) != owner:
            return MISSING
        # Compat classifies each type separately, even under a same-owner ancestor.
        if for_compat and start != path and len(path) == 2 and path[0] == "types":
            return MISSING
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
    owned = owned_content(catalog, claims)
    profiles = {name: {"version": profile["version"], "status": profile["status"],
                       "digest": digest({pointer(path): value for path, value in owned[name].items()})}
                for name, profile in catalog["profiles"].items()}
    body = {
        "core_release_version": catalog["core_release_version"],
        "profiles": {name: record["version"] for name, record in profiles.items()},
        "files": [{"path": p, "sha256": hashlib.sha256((CORE / p).read_bytes()).hexdigest()}
                  for p in sorted(paths)],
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


def verified():
    """Return the frozen manifest and its exact bytes after verification."""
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


def freeze(catalog, claims):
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


def bump(catalog, claims, name, level):
    def advance(version, level):
        parts = list(version_parts(version))
        index = 3 - LEVELS.index(level)
        parts[index:] = [parts[index] + 1] + [0] * (2 - index)
        return ".".join(map(str, parts))

    if name not in catalog["profiles"]:
        raise ValueError(f"unknown profile: {name}")
    profile = catalog["profiles"][name]
    previous = profile["version"]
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


def value_changes(path, old, new, note):
    if old is MISSING:
        note("minor", path, "added key")
    elif new is MISSING:
        note("major", path, "removed key")
    elif isinstance(old, dict) and isinstance(new, dict):
        for key in old.keys() | new.keys():
            value_changes((*path, key), old.get(key, MISSING), new.get(key, MISSING), note)
    elif not same(old, new):
        note("minor", path, "changed value; review meaning: compat cannot detect semantic change")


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
        elif key in ("type", "record_type", "unknown_fields", "constraints", "item_constraints") or keyword == "pattern":
            note("major", at, f"changed {key}")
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


def git(cwd, *args):
    try:
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout
    except FileNotFoundError:
        raise ValueError("compat requires git on PATH") from None
    except subprocess.CalledProcessError as error:
        raise ValueError(f"compat: git {args[0]} failed: {error.stderr.decode(errors='replace').strip()}") from None


def base_catalog(catalog, base):
    root = Path(git(CORE, "rev-parse", "--show-toplevel").decode().rstrip("\n"))
    if base is None:
        path = (CORE / catalog["digest_policy"]["manifest_path"]).relative_to(root).as_posix()
        base = git(root, "--literal-pathspecs", "log", "-1", "--format=%H", "--", path).decode().strip()
        if not base:
            raise ValueError(f"compat: no commit changed {path}; provide --base <git-rev>")
    revision = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}").decode().strip()
    path = (CORE / CATALOG).relative_to(root).as_posix()
    return json.loads(git(root, "show", f"{revision}:{path}"))


def compat(catalog, claims, base):
    previous = base_catalog(catalog, base)
    if "profiles" not in previous:
        print("base predates profiles (initial profile release)")
        return 0
    old_content = owned_content(previous, ownership(previous), for_compat=True)
    new_content = owned_content(catalog, claims, for_compat=True)
    failed = False
    for name in sorted(old_content.keys() | new_content.keys()):
        old = previous["profiles"].get(name)
        new = catalog["profiles"].get(name)
        reasons = set()

        def note(level, path, rule):
            reasons.add((pointer(path), LEVELS.index(level), rule))

        actual = 0
        if new is None:
            note("major", ("profiles", name), "removed profile")
        elif old is not None:
            before, after = version_parts(old["version"]), version_parts(new["version"])
            actual = -1 if after < before else next(
                (3 - i for i, (a, b) in enumerate(zip(before, after)) if a != b), 0)
            if actual < 0:
                note("none", ("profiles", name, "version"), "version decreased")
            for path in old_content[name].keys() | new_content[name].keys():
                left = old_content[name].get(path, MISSING)
                right = new_content[name].get(path, MISSING)
                if len(path) == 2 and path[0] == "types":
                    type_changes(path, left, right, old["types"].get(path[1]), new["types"].get(path[1]), note)
                else:
                    value_changes(path, left, right, note)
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
    commands.add_parser("freeze", help="freeze the manifest after generating the payload")
    bump_parser = commands.add_parser("bump", help="increment a profile and the display version")
    bump_parser.add_argument("profile")
    bump_parser.add_argument("level", choices=LEVELS[1:])
    compat_parser = commands.add_parser("compat", help="check profile bumps against git history")
    compat_parser.add_argument("--base", metavar="GIT-REV")
    args = parser.parse_args()
    try:
        if args.command is None:
            print_identity(*verified())
            return 0
        catalog = load_catalog()
        claims = ownership(catalog)
        if args.command == "generate":
            regenerate(generate(catalog, claims))
        elif args.command == "freeze":
            print_identity(*freeze(catalog, claims))
        elif args.command == "bump":
            bump(catalog, claims, args.profile, args.level)
        elif args.command == "compat":
            return compat(catalog, claims, args.base)
    except (OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"release: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
