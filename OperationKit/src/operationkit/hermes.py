"""Pure Hermes profile mappings; no persistence, credentials, sessions or provider calls."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MIN_CONTEXT = 64_000


def profile_settings(*, learning: bool, disabled_toolsets: Sequence[str]) -> dict[str, Any]:
    """Map an owner's explicit tool policy to Hermes settings without fallback/recovery."""
    return {
        "fallback_providers": [],
        "agent": {"auto_recovery_cycles": 0, "disabled_toolsets": list(disabled_toolsets)},
        "platform_toolsets": {"cli": [], "acp": []},
        "tools": {"tool_search": {"enabled": "off"}},
        "skills": {"ledger": learning},
        "curator": {"enabled": learning},
        "auxiliary": {"background_review": {"enabled": learning}},
    }


def model_settings(declared: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and map the declared route, endpoint, context and reasoning effort."""
    route = declared.get("model_route")
    if not isinstance(route, str) or "/" not in route:
        raise ValueError("needs a provider/model route in config/roles.json")
    provider, model = route.split("/", 1)
    if not provider.strip() or not model.strip() or route != route.strip():
        raise ValueError("needs a nonempty provider/model route in config/roles.json")
    block: dict[str, Any] = {"default": model, "provider": provider}
    base_url = declared.get("base_url")
    if base_url is not None:
        try:
            parts = urlsplit(base_url) if isinstance(base_url, str) else None
            valid = parts is not None and parts.scheme in ("http", "https") and bool(parts.hostname)
            if parts is not None:
                parts.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("base_url must be an http(s) URL")
        block["base_url"] = base_url
    num_ctx = declared.get("ollama_num_ctx")
    if num_ctx is not None:
        if type(num_ctx) is not int or num_ctx < MIN_CONTEXT:
            raise ValueError(f"ollama_num_ctx must be an integer of at least {MIN_CONTEXT}")
        block["ollama_num_ctx"] = num_ctx
    settings: dict[str, Any] = {"model": block}
    effort = declared.get("reasoning_effort")
    if effort is not None:
        if effort not in REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {', '.join(REASONING_EFFORTS)}")
        settings["agent"] = {"reasoning_effort": effort}
    return settings


def soul_document(common: str, role: str) -> str:
    return common.rstrip("\n") + "\n\n" + role


def distribution_manifest(profile: str, description: str, owned: Sequence[str], files: Mapping[str, str],
                          *, version: str = "1.0.0") -> dict[str, Any]:
    content = hashlib.sha256(json.dumps(dict(files), sort_keys=True).encode("utf-8")).hexdigest()
    return {"name": profile, "version": f"{version}+{content[:12]}",
            "description": description, "distribution_owned": list(owned)}
