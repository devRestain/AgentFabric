"""Read live Core release data for an explicit Operation adoption, without importing Core."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from shlex import quote
from typing import Any, Never

from .canonical import digest, sha256

_NUMBER = r"(0|[1-9][0-9]*)"
_RANGE_RE = re.compile(rf"\^{_NUMBER}\.{_NUMBER}")
_VERSION_RE = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}")
_RECORD_TYPE_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_ID_RE = re.compile(r"[a-z][a-z0-9_-]*(\.[a-z0-9][a-z0-9_-]*)*")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MAX_ID = 96


class AdoptionError(ValueError):
    """The requested Core data or adoption is missing, malformed, or incompatible."""


def core_digest(value: Any) -> str:
    """Return the SHA-256 digest of canonical JSON, in Core's prefixed form."""
    return prefixed(digest(value))


def prefixed(hex_digest: str) -> str:
    """Add the Core SHA-256 prefix if absent; the caller supplies the digest."""
    return hex_digest if hex_digest.startswith("sha256:") else "sha256:" + hex_digest


def core_id(value: str, kind: str) -> str:
    """Keep a valid lowercase dotted ID (up to 96 characters), otherwise hash it.

    The fallback is ``<kind>.sha256-<SHA-256 hex of the original UTF-8 value>``.
    When used, ``kind`` must be a valid ID prefix short enough to fit.
    """
    if len(value) <= _MAX_ID and _ID_RE.fullmatch(value):
        return value
    fallback = f"{kind}.sha256-{sha256(value.encode('utf-8'))}"
    if len(fallback) > _MAX_ID or not _ID_RE.fullmatch(kind):
        raise ValueError(f"invalid Core identifier prefix {kind!r}")
    return fallback


def semver(version: Any) -> str:
    """Normalize one to three ASCII decimal components to MAJOR.MINOR.PATCH."""
    text = str(version)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", text):
        raise ValueError(f"version {version!r} must have one to three numeric components")
    parts = [part.lstrip("0") or "0" for part in text.split(".")]
    return ".".join((parts + ["0", "0"])[:3])


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate object key {key!r}")
        result[key] = value
    return result


def _nonfinite(token: str) -> Never:
    raise ValueError(f"non-finite JSON number {token!r}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not isfinite(value):
        _nonfinite(token)
    return value


def _read_object(path: Path, expected_hash: str | None = None) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            raise AdoptionError(f"{path} must be a regular file, not a symlink")
        raw = path.read_bytes()
        if expected_hash is not None and sha256(raw) != expected_hash:
            raise AdoptionError(f"{path} differs from the live Core manifest")
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_nonfinite, parse_float=_finite_float)
    except AdoptionError:
        raise
    except (OSError, ValueError, RecursionError) as error:
        raise AdoptionError(f"{path}: {error}") from error
    if not isinstance(value, dict):
        raise AdoptionError(f"{path} must contain a JSON object")
    return value


def _core_path(root: Path, relative: str) -> Path:
    # Only internal, fixed-depth names or a validated record type arrive here.
    path = root / relative
    try:
        symlink = path.parent.is_symlink()
    except OSError as error:
        raise AdoptionError(f"{path.parent}: {error}") from error
    if symlink:
        raise AdoptionError(f"{path.parent} must not be a symlink")
    return path


def _frozen_object(root: Path, relative: str, hashes: dict[str, str]) -> dict:
    if relative not in hashes:
        raise AdoptionError(f"{relative} is not listed in the live Core manifest")
    return _read_object(_core_path(root, relative), hashes[relative])


@dataclass(frozen=True)
class AdoptedCore:
    """Verified live catalog and manifest snapshot; schemas are checked on each read."""

    _root: Path
    _hashes: dict[str, str]
    _profiles: dict[str, tuple[str, frozenset[str]]]
    _common_pins: dict[str, str]
    _limits: dict[str, Any]

    @property
    def limits(self) -> dict[str, Any]:
        """Return a copy of the live catalog's limits mapping."""
        return deepcopy(self._limits)

    def _profile(self, profile: str) -> tuple[str, frozenset[str]]:
        if not isinstance(profile, str) or profile not in self._profiles:
            raise AdoptionError(f"Core profile {profile!r} is not adopted")
        return self._profiles[profile]

    def profile_version(self, profile: str) -> str:
        """Return the live version of an adopted profile, even during a major transition."""
        return self._profile(profile)[0]

    def pins(self, profile: str) -> dict[str, str]:
        """Return live release, owning profile, and semantic bundle pins for production."""
        return {**self._common_pins, "schema_version": self.profile_version(profile)}

    def supports_major(self, profile: str, version: Any) -> bool:
        """Check a record version's major against the adopted profile's live and previous majors."""
        current, previous = self._profile(profile)
        match = _VERSION_RE.fullmatch(version) if isinstance(version, str) else None
        return match is not None and (match[1] == current.split(".")[0] or match[1] in previous)

    def schema(self, record_type: str) -> dict:
        """Read the manifest-pinned live schema (not a historical-major schema)."""
        if not isinstance(record_type, str) or not _RECORD_TYPE_RE.fullmatch(record_type):
            raise AdoptionError(f"invalid Core record type {record_type!r}")
        return _frozen_object(self._root, f"schemas/{record_type}.schema.json", self._hashes)


def _read_adoption(path: Path) -> dict:
    data = _read_object(path)
    marker = data.get("format")
    if (type(marker) is int and marker == 1) or ("format" not in data and "core_release_version" in data):
        name = "<OperationName>"
        if path.name == "core-adoption.json" and path.parent.name == "config":
            operation = path.absolute().parent.parent.name
            if operation:
                name = quote(operation)
        raise AdoptionError(f"adoption format 1 is retired; run: python3 Core/tools/seed.py adopt {name} kernel")
    if set(data) != {"format", "kernel", "profiles"}:
        raise AdoptionError("keys must be exactly format, kernel, profiles")
    if type(marker) is not int or marker != 2:
        raise AdoptionError("adoption format must be 2")
    if not isinstance(data["profiles"], dict):
        raise AdoptionError("profiles must be an object")
    return data


def _version(value: Any) -> str:
    if not isinstance(value, str) or not _VERSION_RE.fullmatch(value):
        raise AdoptionError(f"Core version {value!r} must be MAJOR.MINOR.PATCH without leading zeros")
    return value


def _check_range(name: str, wanted: Any, profile: dict) -> tuple[str, frozenset[str]]:
    match = _RANGE_RE.fullmatch(wanted) if isinstance(wanted, str) else None
    if not match:
        raise AdoptionError(f"{name} range {wanted!r} must be ^MAJOR.MINOR without leading zeros")
    wanted_major, wanted_minor = match.groups()
    version = _version(profile["version"])
    major, minor, _ = version.split(".")
    previous = profile.get("previous_majors", [])
    if (not isinstance(previous, list)
            or any(type(item) is not int or not 0 <= item < int(major) for item in previous)
            or len(set(previous)) != len(previous)):
        raise AdoptionError(f"{name} previous_majors must list distinct older major numbers")
    older = frozenset(map(str, previous))
    if wanted_major == major:
        if (len(wanted_minor), wanted_minor) <= (len(minor), minor):
            return version, older
    elif wanted_major in older:
        return version, older
    raise AdoptionError(f"{name} range {wanted!r} is not satisfied by {version}")


def _selected_profiles(adoption: dict, profiles: dict) -> dict[str, tuple[str, frozenset[str]]]:
    selected = {"kernel": _check_range("kernel", adoption["kernel"], profiles["kernel"])}
    for name, entry in adoption["profiles"].items():
        if name == "kernel" or name not in profiles or profiles[name]["status"] != "optional":
            raise AdoptionError(f"{name!r} is not an optional Core profile")
        if not isinstance(entry, dict) or "range" not in entry or entry.keys() - {"range", "roles"}:
            raise AdoptionError(f"profile {name!r} must have range and optionally roles")
        profile = profiles[name]
        selected[name] = _check_range(name, entry["range"], profile)
        roles = entry.get("roles", [])
        allowed_roles = profile.get("roles", [])
        if (not isinstance(allowed_roles, list) or not isinstance(roles, list)
                or any(not isinstance(role, str) or role not in allowed_roles for role in roles)
                or len(set(roles)) != len(roles)):
            raise AdoptionError(f"profile {name!r} has invalid adoption roles")
    return selected


def _load(root: Path, adoption: dict) -> AdoptedCore:
    manifest = _read_object(_core_path(root, "release/manifest.json"))
    if type(manifest.get("manifest_version")) is not int or manifest["manifest_version"] != 2:
        raise AdoptionError("expected a version-2 Core manifest")
    core_version = _version(manifest["core_release_version"])
    versions = {name: _version(profile["version"]) for name, profile in manifest["profiles"].items()}
    files = manifest["files"]
    if not isinstance(files, list):
        raise AdoptionError("Core manifest files must be a list")
    hashes = {}
    for entry in files:
        path, checksum = entry["path"], entry["sha256"]
        if (not isinstance(path, str) or not path or path in hashes
                or not isinstance(checksum, str) or not _SHA256_RE.fullmatch(checksum)):
            raise AdoptionError(f"invalid or duplicate Core manifest file entry for {path!r}")
        hashes[path] = checksum
    core_pin = manifest["release_digest"]
    if core_pin != core_digest({"core_release_version": core_version, "profiles": versions, "files": files}):
        raise AdoptionError("invalid live Core release digest")

    catalog = _frozen_object(root, "contracts/catalog.json", hashes)
    profiles = catalog["profiles"]
    if (catalog["core_release_version"] != core_version
            or {name: profile["version"] for name, profile in profiles.items()} != versions):
        raise AdoptionError("live Core manifest and catalog versions differ")
    selected = _selected_profiles(adoption, profiles)
    semantic = {key: value for key, value in catalog["semantic_bundle"].items() if key != "digest"}
    common_pins = {"core_version": core_version, "core_digest": core_pin,
                   "semantic_version": _version(semantic["version"]), "semantic_digest": core_digest(semantic)}
    limits = catalog["limits"]
    if not isinstance(limits, dict):
        raise AdoptionError("Core catalog limits must be an object")
    return AdoptedCore(root, hashes, selected, common_pins, limits)


def load_adopted_core(core_root: Path, adoption_path: Path) -> AdoptedCore:
    """Load a format-2 adoption and verify against the explicitly supplied Core release.

    Verify the manifest's release digest and the hashes of the catalog and any
    requested schemas. This checks local consistency, not release provenance.
    """
    try:
        adoption = _read_adoption(adoption_path)
        return _load(core_root.resolve(), adoption)
    except AdoptionError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError) as error:
        raise AdoptionError(f"invalid Core release or adoption ({core_root}, {adoption_path}): {error}") from error
