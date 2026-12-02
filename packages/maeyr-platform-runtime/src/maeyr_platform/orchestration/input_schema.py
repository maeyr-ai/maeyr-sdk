"""Project endpoint inputs into the caller-facing MCP and model tool contract."""

from __future__ import annotations

from typing import Any, Mapping

_JSON_TYPES = {
    "string": "string", "integer": "integer", "int": "integer",
    "float": "number", "number": "number", "boolean": "boolean", "bool": "boolean",
    "dict": "object", "object": "object", "list": "array", "array": "array",
}


def input_parameters_schema(
    agent_inputs: list[dict[str, Any]],
    endpoint_inputs: list[Any],
    mapping_hints: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Only user-supplied inputs belong in a tool's argument list.

    Conditional fields carry prose hints for model providers which accept only
    a subset of JSON Schema. Pulse resolves dependencies after applying defaults.
    """
    definitions = {item["name"]: item for item in agent_inputs if isinstance(item, dict) and item.get("name")}
    properties: dict[str, Any] = {}
    required: list[str] = []
    for ref in endpoint_inputs:
        if isinstance(ref, str):
            ref = {"input_ref": ref}
        if not isinstance(ref, dict):
            continue
        name = ref.get("input_ref") or ref.get("name")
        if not name:
            continue
        definition = definitions.get(name, ref)
        if (ref.get("source") or definition.get("source") or "llm") != "llm":
            continue
        prop = {"type": _JSON_TYPES.get(str(definition.get("type", "")).lower(), "string")}
        description = []
        if definition.get("description"):
            description.append(str(definition["description"]))
        if definition.get("ai_note"):
            description.append(f"Note: {definition['ai_note']}")
        if definition.get("mapping_id"):
            mapping_id = str(definition["mapping_id"])
            description.append((mapping_hints or {}).get(mapping_id) or f"Resolve via mapping_id '{mapping_id}' (see project mappings).")
        dependency = definition.get("depends_on")
        is_required = ref.get("required", True) and definition.get("default") is None
        if dependency:
            qualifier = "Required" if is_required else "Applicable"
            description.append(f"{qualifier} only when '{dependency}' has a value.")
        elif is_required:
            required.append(name)
        if description:
            prop["description"] = " ".join(description)

        for field, keyword in (
            ("default", "default"), ("min_value", "minimum"), ("max_value", "maximum"),
            ("min_length", "minLength"), ("max_length", "maxLength"),
        ):
            if definition.get(field) is not None:
                prop[keyword] = definition[field]
        if definition.get("allowed_values"):
            prop["enum"] = definition["allowed_values"]
        if definition.get("pattern"):
            prop["pattern"] = definition["pattern"]
        properties[name] = prop

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema
