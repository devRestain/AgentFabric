"""Validate JSON values with the Draft 2020-12 subset used by Core's schemas."""
from __future__ import annotations

import math
import re
from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal

KEYWORDS = frozenset("""
    $id $schema additionalProperties allOf anyOf const description enum format if items
    maxItems maxLength maximum minItems minLength minimum not pattern properties required
    then title type uniqueItems
""".split())
DATE_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def validate(schema: dict, instance) -> list[str]:
    """Return errors prefixed with a JSON pointer and ': ' (root pointer is empty).

    Instances are JSON values, including finite floats or Decimals. Integral
    numbers such as 1.0 also satisfy 'integer'; booleans are not numbers.
    Unsupported schema keywords raise ValueError, even in unused subschemas.
    """
    _check_schema(schema)
    return list(_errors(schema, instance, ""))


def _check_schema(schema: dict | bool) -> None:
    if isinstance(schema, bool):
        return
    for key in schema:
        if key not in KEYWORDS and not key.startswith("x-agentfabric-"):
            raise ValueError(f"unsupported schema keyword {key!r}")
    if "format" in schema and schema["format"] != "date-time":
        raise ValueError(f"unsupported schema format {schema['format']!r}")
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for child in schema.get("properties", {}).values():
        _check_schema(child)
    for key in ("additionalProperties", "if", "then", "items", "not"):
        if key in schema:
            _check_schema(schema[key])
    for key in ("allOf", "anyOf"):
        for child in schema.get(key, []):
            _check_schema(child)


def _number(value) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Decimal):
        return value.is_finite()
    return isinstance(value, int) and not isinstance(value, bool)


def _is_type(value, kind: str) -> bool:
    if kind == "integer":
        if isinstance(value, Decimal):
            return value.is_finite() and value == value.to_integral_value()
        return _number(value) and value % 1 == 0
    if kind == "number":
        return _number(value)
    if kind == "null":
        return value is None
    return isinstance(value, {"array": list, "boolean": bool, "object": dict, "string": str}[kind])


def _json_key(value):
    """Hashable JSON equality: object order is immaterial, booleans aren't 0/1."""
    if isinstance(value, dict):
        return dict, frozenset((key, _json_key(item)) for key, item in value.items())
    if isinstance(value, list):
        return list, tuple(map(_json_key, value))
    if isinstance(value, bool):
        return bool, value
    return value


def _pointer(parent: str, token: str | int) -> str:
    return parent + "/" + str(token).replace("~", "~0").replace("/", "~1")


def _date_time(value: str) -> bool:
    # The catalog asserts RFC 3339 with uppercase T/Z and no leap seconds.
    if not DATE_TIME.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _matches(schema: dict | bool, value, pointer: str) -> bool:
    return next(_errors(schema, value, pointer), None) is None


def _errors(schema: dict | bool, value, pointer: str) -> Iterator[str]:
    if isinstance(schema, bool):
        if not schema:
            yield f"{pointer}: value is not allowed"
        return
    if "type" in schema:
        kinds = schema["type"]
        if not any(_is_type(value, kind) for kind in ([kinds] if isinstance(kinds, str) else kinds)):
            yield f"{pointer}: expected type {kinds}"
            return
    if "const" in schema or "enum" in schema:
        key = _json_key(value)
        if "const" in schema and key != _json_key(schema["const"]):
            yield f"{pointer}: must equal {schema['const']!r} (const)"
        if "enum" in schema and not any(key == _json_key(item) for item in schema["enum"]):
            yield f"{pointer}: must be one of {schema['enum']!r} (enum)"

    if isinstance(value, dict):
        for name in schema.get("required", []):
            if name not in value:
                yield f"{pointer}: missing required property {name!r}"
        properties = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for name, item in value.items():
            child = _pointer(pointer, name)
            if name in properties:
                yield from _errors(properties[name], item, child)
            elif extra is False:
                yield f"{child}: additional property is not allowed"
            elif extra is not True:
                yield from _errors(extra, item, child)
    elif isinstance(value, list):
        yield from _bounds(schema, len(value), pointer, "minItems", "maxItems", "item count")
        if schema.get("uniqueItems"):
            seen = {}
            for index, item in enumerate(value):
                key = _json_key(item)
                if key in seen:
                    yield f"{_pointer(pointer, index)}: duplicates item {seen[key]} (uniqueItems)"
                else:
                    seen[key] = index
        if "items" in schema:
            for index, item in enumerate(value):
                yield from _errors(schema["items"], item, _pointer(pointer, index))
    elif isinstance(value, str):
        yield from _bounds(schema, len(value), pointer, "minLength", "maxLength", "string length")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            yield f"{pointer}: does not match pattern {schema['pattern']!r}"
        if "format" in schema and not _date_time(value):
            yield f"{pointer}: expected RFC 3339 date-time with uppercase T/Z and an offset"
    elif _number(value):
        yield from _bounds(schema, value, pointer, "minimum", "maximum", "number")

    for child in schema.get("allOf", []):
        yield from _errors(child, value, pointer)
    if "anyOf" in schema and not any(_matches(child, value, pointer) for child in schema["anyOf"]):
        yield f"{pointer}: must match at least one anyOf schema"
    if "not" in schema and _matches(schema["not"], value, pointer):
        yield f"{pointer}: must not match the forbidden schema (not)"
    if "if" in schema and "then" in schema and _matches(schema["if"], value, pointer):
        yield from _errors(schema["then"], value, pointer)


def _bounds(schema: dict, value, pointer: str, lower: str, upper: str, label: str) -> Iterator[str]:
    if lower in schema and value < schema[lower]:
        yield f"{pointer}: {label} must be at least {schema[lower]} ({lower})"
    if upper in schema and value > schema[upper]:
        yield f"{pointer}: {label} must be at most {schema[upper]} ({upper})"
