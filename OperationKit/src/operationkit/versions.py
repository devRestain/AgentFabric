"""Select a caller-installed schema by exact version, without fallback."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, TypeGuard

from .core import AdoptedCore, AdoptionError, semver

__all__ = ["SchemaRegistry", "SchemaRegistryBuilder", "UnsupportedContract"]

_Key = tuple[str, str, str]
_Validator = Callable[[dict[str, Any], Any], Any]
_Entry = tuple[dict[str, Any], _Validator]
_PROFILE = re.compile(r"[a-z][a-z0-9_-]*")
_RECORD_TYPE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def _exact_version(value: object) -> TypeGuard[str]:
    if not isinstance(value, str):
        return False
    try:
        return semver(value) == value
    except ValueError:
        return False


class UnsupportedContract(ValueError):
    """The marker is missing, malformed, not declared, or not installed."""

    code = "UNSUPPORTED_CONTRACT"

    def __init__(self, profile: str, record_type: str, marker: object, accepted_versions: frozenset[str]):
        self.profile = profile
        self.record_type = record_type
        self.marker = marker
        self.accepted_versions = accepted_versions
        super().__init__(f"{profile}/{record_type}: unsupported marker {marker!r}; "
                         f"accepted versions: {sorted(accepted_versions, key=repr)!r}")


@dataclass(frozen=True, slots=True, init=False, eq=False)
class SchemaRegistry:
    """Read-only snapshot created by SchemaRegistryBuilder.build()."""

    __entries: Mapping[_Key, _Entry] = field(repr=False)

    def __init__(self, builder: SchemaRegistryBuilder):
        object.__setattr__(self, "_SchemaRegistry__entries", MappingProxyType(dict(builder._entries)))

    def validate(self, profile: str, record_type: str, marker: object,
                 accepted_versions: Iterable[str], record: Any) -> Any:
        """Call validator(schema, record) once, passing through its result or exception.

        An unsupported marker raises UnsupportedContract before calling any
        validator. A fresh schema dict keeps callback mutations out of the registry.
        The result is the validator's own: a caller whose validator returns an
        error list must treat a non-empty result as rejection.
        """
        accepted = frozenset(accepted_versions)
        if _exact_version(marker) and marker in accepted:
            entry = self.__entries.get((profile, marker, record_type))
            if entry is not None:
                schema, validator = entry
                return validator(deepcopy(schema), record)
        raise UnsupportedContract(profile, record_type, marker, accepted)

    def versions(self, profile: str, record_type: str) -> frozenset[str]:
        """Exact versions registered for a type, so a caller can check its declared set at startup."""
        return frozenset(version for (owner, version, kind) in self.__entries if (owner, kind) == (profile, record_type))


class SchemaRegistryBuilder:
    """Register current schemas and any explicitly supplied historical schemas."""

    def __init__(self):
        self._entries: dict[_Key, _Entry] = {}

    @classmethod
    def from_adopted_core(cls, core: AdoptedCore, record_types: Iterable[str],
                          validator: _Validator) -> SchemaRegistryBuilder:
        """Start a builder with current manifest-pinned schemas of adopted profiles."""
        builder = cls()
        for record_type in record_types:
            schema = core.schema(record_type)
            contract = schema.get("x-agentfabric-contract")
            profile = contract.get("profile") if isinstance(contract, dict) else None
            if not isinstance(profile, str):
                raise AdoptionError(f"Core schema {record_type!r} lacks an owning profile")
            version = core.profile_version(profile)
            if schema.get("$id") != f"urn:agentfabric:core:schema:{profile}:{record_type}:{version}":
                raise AdoptionError(f"Core schema {record_type!r} does not identify {profile} {version}")
            builder.register(profile, version, record_type, schema, validator)
        return builder

    def register(self, profile: str, version: str, record_type: str,
                 schema: dict[str, Any], validator: _Validator) -> None:
        """Add one exact key; the caller vouches for the supplied schema and validator."""
        if (not isinstance(profile, str) or not _PROFILE.fullmatch(profile)
                or not _exact_version(version)
                or not isinstance(record_type, str) or not _RECORD_TYPE.fullmatch(record_type)):
            raise ValueError(f"invalid schema registry key {(profile, version, record_type)!r}")
        key = profile, version, record_type
        if key in self._entries:
            raise ValueError(f"duplicate schema registry key {key!r}")
        if not isinstance(schema, dict) or not callable(validator):
            raise TypeError("registration requires a schema dict and a callable validator")
        self._entries[key] = deepcopy(schema), validator

    def build(self) -> SchemaRegistry:
        """Create a registry unaffected by subsequent builder registrations."""
        return SchemaRegistry(self)
