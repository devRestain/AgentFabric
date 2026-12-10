"""Project the Core catalog into schemas, the common ontology and the ownership index."""
import json
import re

CATALOG = "contracts/catalog.json"
FIELD_METADATA = {"owner": "owner", "privacy": "privacy", "requiredness": "requiredness",
                  "term": "semantic_term"}
KEYWORDS = {"max_length": "maxLength", "min_length": "minLength", "pattern": "pattern",
            "enum": "enum", "minimum": "minimum", "maximum": "maximum", "format": "format",
            "max_items": "maxItems", "min_items": "minItems", "unique_items": "uniqueItems"}


SEMVER = r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?![\s\S])"
SHA256 = r"^sha256:[0-9a-f]{64}(?![\s\S])"
PIN_PATTERNS = {source: SEMVER for source in
                ("core_release_version", "profile_version", "semantic_bundle.version")}
PIN_PATTERNS["semantic_bundle.digest"] = SHA256


def version_parts(version):
    if not isinstance(version, str) or not re.fullmatch(SEMVER, version):
        raise ValueError(f"version {version!r} must be MAJOR.MINOR.PATCH")
    return tuple(map(int, version.split(".")))


def pointer(path):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)


def _pointer_parts(text):
    if text == "":
        return ()  # The empty JSON pointer names the document root.
    if not text.startswith("/") or re.search(r"~(?![01])", text):
        raise ValueError(f"invalid ownership pointer: {text!r}")
    return tuple(part.replace("~1", "/").replace("~0", "~") for part in text[1:].split("/"))


def value_at(value, path):
    for part in path:
        if isinstance(value, dict):
            value = value[part]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part):
            value = value[int(part)]
        else:
            raise KeyError(part)
    return value


def ownership(catalog):
    """Return validated prefix claims; None denotes an unowned meta subtree."""
    if version_parts(catalog["core_release_version"])[0] != 1:
        raise ValueError("core_release_version major must be 1")
    meta = {_pointer_parts(key) for key in catalog["profile_policy"]["meta_keys"]}
    claims = dict.fromkeys(meta)

    def claim(path, profile):
        if any(path[:len(key)] == key for key in meta):
            raise ValueError(f"meta pointer cannot be owned: {pointer(path)}")
        if path in claims:
            raise ValueError(f"pointer owned twice: {pointer(path)} ({claims[path]}, {profile})")
        try:
            value_at(catalog, path)
        except (KeyError, IndexError):
            raise ValueError(f"ownership pointer does not resolve: {pointer(path)} ({profile})") from None
        claims[path] = profile

    listed = set()
    for name, profile in catalog["profiles"].items():
        try:
            major = version_parts(profile["version"])[0]
        except ValueError as error:
            raise ValueError(f"profile {name}: {error}") from error
        previous = profile.get("previous_majors", [])
        if (not isinstance(previous, list) or any(type(v) is not int or not 0 <= v < major for v in previous)
                or len(set(previous)) != len(previous)):
            raise ValueError(f"profile {name}: previous_majors must list distinct older major numbers")
        if profile["status"] not in ("required", "optional", "legacy"):
            raise ValueError(f"profile {name}: unknown status {profile['status']!r}")
        for type_name, stability in profile["types"].items():
            if stability not in ("stable", "draft", "legacy"):
                raise ValueError(f"/types/{type_name}: unknown stability {stability!r}")
            claim(("types", type_name), name)
            listed.add(type_name)
        for text in profile["owns"]:
            claim(_pointer_parts(text), name)
    for type_name in sorted(catalog["types"].keys() - listed):
        raise ValueError(f"type has no profile: {pointer(('types', type_name))}")
    for key in catalog:
        if key != "types" and () not in claims and (key,) not in claims:
            raise ValueError(f"unowned catalog key: {pointer((key,))}")
    for name, record in catalog["types"].items():
        profile = claims["types", name]
        for field_path, field in _field_paths(record["fields"]):
            if "record_type" not in field:
                continue
            target = field["record_type"]
            owner = claims.get(("types", target))
            if owner not in (profile, "kernel"):
                detail = f"belongs to profile {owner}" if owner else "is not a known type"
                raise ValueError(f"{name}.{field_path}: record_type {target} {detail}; "
                                 "only same-profile or kernel types may be embedded")
    return claims


def _encode(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def _schemas(catalog, claims):
    types = catalog["types"]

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
            source = field["pin_source"]
            schema.setdefault("pattern", PIN_PATTERNS[source])
            schema["x-agentfabric-pin"] = source
            schema["x-agentfabric-error"] = field["pin_error"]
        schema["x-agentfabric-field"] = {key: field[name] for name, key in FIELD_METADATA.items()}
        return schema

    for name, record in sorted(types.items()):
        profile = claims["types", name]
        definition = catalog["profiles"][profile]
        version = definition["version"]
        unknown = record["unknown_fields"]
        schema = object_schema(record["fields"], unknown)
        schema.update({
            "$id": f"urn:agentfabric:core:schema:{profile}:{name}:{version}",
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": name, "description": record["description"],
            "x-agentfabric-contract": {
                "catalog_id": catalog["catalog_id"], "owner": record["owner"],
                "profile": profile, "profile_version": version, "stability": definition["types"][name],
                "source_of_truth": CATALOG, "unknown_field_policy": unknown,
            },
        })
        if "max_bytes" in record:
            schema["x-agentfabric-contract"]["max_bytes"] = record["max_bytes"]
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


def schema_paths(catalog):
    for entry in catalog["generated_sources"]:
        if entry["generated_from"] == f"{CATALOG}:types":
            return {name: entry["path"].replace("<type>", name) for name in catalog["types"]}
    raise ValueError("missing generated source for catalog types")


def generate(catalog: dict, claims=None) -> dict[str, bytes]:
    """Return the generated Core-relative paths and their exact JSON bytes."""
    if claims is None:
        claims = ownership(catalog)
    outputs, inventory = {}, []
    ownership_source = f"{CATALOG}:generated_sources"
    sources = {entry["generated_from"]: entry for entry in catalog["generated_sources"]}
    for source, entry in sources.items():
        path = entry["path"]
        if source == ownership_source:
            continue  # The index describes the other projections, not itself.
        if source == f"{CATALOG}:types":
            paths = schema_paths(catalog)
            derived = {paths[name]: schema for name, schema in _schemas(catalog, claims)}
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
