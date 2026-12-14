"""Internal JSON decoding shared by Core adoption and strict InterOps framing."""

from __future__ import annotations

import json
from math import isfinite
from typing import Any, Never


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


def strict_loads(data: str | bytes) -> Any:
    return json.loads(data, object_pairs_hook=_unique_object,
                      parse_constant=_nonfinite, parse_float=_finite_float)
