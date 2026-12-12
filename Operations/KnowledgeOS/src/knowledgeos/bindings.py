"""KnowledgeOS's admitted pi executors and owner-editable role selection."""

from operationkit import models

from .catalog import Catalog
from .core_records import core_id

# Supported exact harness/model/effort tuples. Adding a route is a source change;
# selecting an already admitted route is not. No provider fallback is configured.
EXECUTORS = {
    f"pi:{model}:high": (f"openai-codex/{model}", "high")
    for model in ("gpt-6.1-sol", "gpt-6.1-terra")
}
CORE_EXECUTORS = {key: core_id(key.replace(":", "."), "executor") for key in EXECUTORS}
if len(set(CORE_EXECUTORS.values())) != len(EXECUTORS):
    raise ValueError("pi executor identifiers collide")


def _path(catalog: Catalog):
    return catalog.root / "config/role-bindings.json"


def load(catalog: Catalog) -> models.Bindings:
    snapshot = models.load_bindings(_path(catalog))
    if problems := models.check_bindings(snapshot, roles=catalog.roles(), admitted=EXECUTORS):
        raise models.BindingsError(problems)
    return snapshot


def set_role(catalog: Catalog, role: str, executors: list[str]) -> models.Bindings:
    _, after = models.rebind(_path(catalog), {role: executors}, roles=catalog.roles(), admitted=EXECUTORS)
    return after


def pin(snapshot: models.Bindings, role: str) -> dict:
    keys = models.resolve(snapshot, role)
    route, effort = EXECUTORS[keys[0]]
    return {"selected": keys[0], "eligible": list(keys), "model_route": route, "reasoning_effort": effort}
