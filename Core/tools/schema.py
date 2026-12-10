"""Project the Core catalog into schemas, the common ontology and the ownership index."""
import hashlib
import json

CATALOG = "contracts/catalog.json"
FIELD_METADATA = {"owner": "owner", "privacy": "privacy", "requiredness": "requiredness",
                  "term": "semantic_term"}
KEYWORDS = {"max_length": "maxLength", "min_length": "minLength", "pattern": "pattern",
            "enum": "enum", "minimum": "minimum", "maximum": "maximum", "format": "format",
            "max_items": "maxItems", "min_items": "minItems", "unique_items": "uniqueItems"}


def _encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def _schemas(catalog):
    types = catalog["types"]
    bundle = {k: v for k, v in catalog["semantic_bundle"].items() if k != "digest"}
    canonical = json.dumps(bundle, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode("utf-8")
    algorithm = bundle["digest_algorithm"]
    digest = f"{algorithm}:{hashlib.new(algorithm, canonical).hexdigest()}"

    def pin(source):
        if source == "semantic_bundle.digest":
            return digest
        value = catalog
        for key in source.split("."):
            value = value[key]
        return value

    def object_schema(fields, unknown_fields="reject"):
        return {"type": "object", "additionalProperties": unknown_fields != "reject",
                "properties": {f["name"]: field_schema(f) for f in fields},
                "required": sorted(f["name"] for f in fields if f["requiredness"] == "required")}

    def field_schema(field):
        kind = field["type"]
        schema = {"type": kind, **{key: field[name] for name, key in KEYWORDS.items()
                                  if name in field}}
        if kind == "string" and "enum" in field and "max_length" not in field:
            schema["maxLength"] = max(map(len, field["enum"]))
        record = types[field["record_type"]] if "record_type" in field else field
        if kind == "object" and "fields" in record:
            schema.update(object_schema(record["fields"], record.get("unknown_fields", "reject")))
        if kind == "array":
            items = (object_schema(record["fields"], record.get("unknown_fields", "reject"))
                     if "fields" in record else {})
            for name, key in KEYWORDS.items():
                if f"items_{name}" in field:
                    items.setdefault("type", "string")
                    items[key] = field[f"items_{name}"]
            if "item_constraints" in field:
                items["allOf"] = field["item_constraints"]
            if items:
                schema["items"] = items
        if "pin_source" in field:
            schema["const"] = pin(field["pin_source"])
            schema["x-agentfabric-error"] = field["pin_error"]
        schema["x-agentfabric-field"] = {key: field[name] for name, key in FIELD_METADATA.items()}
        return schema

    version = catalog["core_release_version"]
    for name, record in sorted(types.items()):
        unknown = record["unknown_fields"]
        schema = object_schema(record["fields"], unknown)
        schema.update({
            "$id": f"urn:agentfabric:core:schema:{name}:{version}",
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": name, "description": record["description"],
            "x-agentfabric-contract": {
                "catalog_id": catalog["catalog_id"], "catalog_version": catalog["catalog_version"],
                "owner": record["owner"], "release_version": version, "source_of_truth": CATALOG,
                "unknown_field_policy": unknown,
            },
        })
        # Serialization byte limits remain in the catalog, outside JSON Schema.
        if "constraints" in record:
            schema["allOf"] = record["constraints"]
        yield name, schema


def _field_paths(fields, prefix=""):
    for field in fields:
        name = prefix + field["name"]
        yield name, field
        suffix = "[]" if field["type"] == "array" else ""
        yield from _field_paths(field.get("fields", []), f"{name}{suffix}.")


def _ownership(types, inventory):
    fields, constraints, field_constraints = [], {}, {}
    excluded = FIELD_METADATA.keys() | {"name", "type", "fields", "item_constraints"}
    for contract, record in sorted(types.items()):
        if "constraints" in record:
            constraints[contract] = record["constraints"]
        for name, field in sorted(_field_paths(record["fields"])):
            bounds = {key: value for key, value in field.items() if key not in excluded}
            fields.append({"contract": contract, "field": name, "source": CATALOG,
                           "bounds": bounds or {"type": field["type"]},
                           **{key: field[attr] for attr, key in FIELD_METADATA.items()}})
            if "item_constraints" in field:
                field_constraints[f"{contract}.{name}"] = {"item_constraints": field["item_constraints"]}
    return {"source_of_truth": CATALOG,
            "generated_by": "AgentFabric catalog derivation; maintained generators belong in Core/tools",
            "generated_files": inventory, "catalog_fields": fields,
            "catalog_constraints": constraints, "catalog_field_constraints": field_constraints}


def generate(catalog: dict) -> dict[str, bytes]:
    """Return the generated Core-relative paths and their exact JSON bytes."""
    outputs, inventory = {}, []
    ownership_source = f"{CATALOG}:generated_sources"
    sources = {entry["generated_from"]: entry for entry in catalog["generated_sources"]}
    for source, entry in sources.items():
        path = entry["path"]
        if source == ownership_source:
            continue  # The index describes the other projections, not itself.
        if source == f"{CATALOG}:types":
            derived = {path.replace("<type>", name): schema for name, schema in _schemas(catalog)}
        elif source == f"{CATALOG}:semantic_bundle":
            derived = {path: catalog["semantic_bundle"]}
        else:
            raise ValueError(f"unknown generated source: {source}")
        for output, document in derived.items():
            outputs[output] = _encode(document)
            inventory.append({"path": output, "generated_from": source,
                              "mutable_by_hand": entry["authority"] != "generated"})
    outputs[sources[ownership_source]["path"]] = _encode(_ownership(catalog["types"], inventory))
    return outputs
