"""Resolve and evaluate an endpoint's JSON inputs before dispatch."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
from typing import Any

from pydantic_core import SchemaError, SchemaValidator, ValidationError, core_schema


class InputContractError(ValueError):
    """Safe to present to a caller. Messages contain field names, never argument values."""

    def __init__(self, issues: list[str]):
        self.issues = issues
        super().__init__("; ".join(issues))


def resolve_input_definitions(
    definitions: Sequence[Mapping[str, Any]], references: Sequence[Any]
) -> list[dict[str, Any]]:
    """Resolve stored references and older inline declarations into endpoint parameters."""
    by_name = {item["name"]: item for item in definitions}
    resolved = []
    for ref in references:
        if isinstance(ref, str):
            ref = {"input_ref": ref}
        if not isinstance(ref, Mapping) or not (name := ref.get("input_ref") or ref.get("name")):
            raise InputContractError(["invalid endpoint input reference"])
        if ref.get("input_ref") and name not in by_name:
            raise InputContractError([f"endpoint references unknown input '{name}'"])
        item = dict(by_name.get(name, {}))
        item.update({key: value for key, value in ref.items() if value is not None})
        item["name"] = name
        resolved.append(item)
    return resolved


@lru_cache(maxsize=256)
def _pattern(expression: str) -> SchemaValidator:
    try:
        # The Rust engine bounds evaluation of tenant-defined expressions on request data.
        return SchemaValidator(core_schema.str_schema(pattern=expression))
    except SchemaError as exc:
        raise InputContractError(["invalid or unsupported input regex pattern"]) from exc


_VALIDATORS = {
    "integer": SchemaValidator(core_schema.int_schema()),
    "float": SchemaValidator(core_schema.float_schema(allow_inf_nan=False)),
    "boolean": SchemaValidator(core_schema.bool_schema()),
    "string": SchemaValidator(core_schema.str_schema(coerce_numbers_to_str=True)),
    "dict": SchemaValidator(core_schema.dict_schema()),
    "list": SchemaValidator(core_schema.list_schema()),
}
_ALIASES = {
    "int": "integer",
    "number": "float",
    "bool": "boolean",
    "object": "dict",
    "array": "list",
}


def _same_json_value(value: Any, candidate: Any) -> bool:
    """Compare enum values using JSON types, including inside objects and arrays."""
    if isinstance(value, bool) or isinstance(candidate, bool):
        return value is candidate
    if isinstance(value, dict) and isinstance(candidate, dict):
        return value.keys() == candidate.keys() and all(
            _same_json_value(item, candidate[key]) for key, item in value.items()
        )
    if isinstance(value, list) and isinstance(candidate, list):
        return len(value) == len(candidate) and all(
            _same_json_value(left, right) for left, right in zip(value, candidate)
        )
    return value == candidate


def _validate_value(
    spec: Mapping[str, Any], value: Any, *, auto_fix: bool = False
) -> tuple[Any, list[str]]:
    name = spec["name"]
    raw_type = str(spec.get("type", "string")).lower()
    kind = _ALIASES.get(raw_type, raw_type)
    if kind not in _VALIDATORS:
        raise InputContractError([f"input '{name}': unsupported type"])
    try:
        # Booleans are distinct JSON values even though Python subclasses int.
        if type(value) is bool and kind in ("integer", "float"):
            return value, [f"input '{name}': expected {kind}"]
        value = _VALIDATORS[kind].validate_python(value, strict=not auto_fix)
    except ValidationError:
        return value, [f"input '{name}': expected {kind}"]

    issues = []
    if spec.get("allowed_values") and not any(
        _same_json_value(value, candidate) for candidate in spec["allowed_values"]
    ):
        issues.append(f"input '{name}': not in allowed_values")
    if kind in ("integer", "float"):
        if spec.get("min_value") is not None and value < spec["min_value"]:
            issues.append(f"input '{name}': below min_value")
        if spec.get("max_value") is not None and value > spec["max_value"]:
            issues.append(f"input '{name}': above max_value")
    if kind == "string":
        if spec.get("min_length") is not None and len(value) < spec["min_length"]:
            issues.append(f"input '{name}': shorter than min_length")
        if spec.get("max_length") is not None and len(value) > spec["max_length"]:
            issues.append(f"input '{name}': longer than max_length")
        if spec.get("pattern"):
            try:
                _pattern(spec["pattern"]).validate_python(value)
            except ValidationError:
                issues.append(f"input '{name}': does not match pattern")
    return value, issues


def check_input_definition(spec: Mapping[str, Any]) -> None:
    """Reject impossible limits and invalid configured values when saving a definition."""
    kind = spec.get("type", "string")
    if kind not in ("float", "number", "integer", "int") and any(
        spec.get(k) is not None for k in ("min_value", "max_value")
    ):
        raise InputContractError([f"input '{spec['name']}': numeric bounds require a numeric type"])
    if kind != "string" and any(
        spec.get(k) is not None for k in ("min_length", "max_length", "pattern")
    ):
        raise InputContractError(
            [f"input '{spec['name']}': string constraints require a string type"]
        )
    if any(spec.get(k) is not None and spec[k] < 0 for k in ("min_length", "max_length")):
        raise InputContractError([f"input '{spec['name']}': negative length bound"])
    for lower, upper in (("min_value", "max_value"), ("min_length", "max_length")):
        if (
            spec.get(lower) is not None
            and spec.get(upper) is not None
            and spec[lower] > spec[upper]
        ):
            raise InputContractError([f"input '{spec['name']}': {lower} exceeds {upper}"])
    if spec.get("pattern"):
        _pattern(spec["pattern"])
    for value in [spec.get("default"), spec.get("value"), *(spec.get("allowed_values") or [])]:
        if value is not None:
            _, issues = _validate_value(spec, value)
            if issues:
                raise InputContractError(issues)


def _ordered_definitions(definitions: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    specs = {item["name"]: item for item in definitions}
    if len(specs) != len(definitions):
        raise InputContractError(["duplicate endpoint input definition"])
    dependencies = {}
    for name, spec in specs.items():
        parent = spec.get("depends_on")
        if parent and parent not in specs:
            raise InputContractError(
                [f"input '{name}' depends on unknown endpoint input '{parent}'"]
            )
        dependencies[name] = (parent,) if parent else ()
    try:
        return [specs[name] for name in TopologicalSorter(dependencies).static_order()]
    except CycleError as exc:
        raise InputContractError(["cyclic endpoint input dependencies"]) from exc


def check_agent_input_contract(agent: Mapping[str, Any]) -> None:
    """Validate stored inputs and their dependency graphs at configuration write time."""
    definitions = agent.get("inputs") or []
    for item in _ordered_definitions(definitions):
        check_input_definition(item)
    for endpoint in agent.get("agent_endpoints") or agent.get("endpoints") or []:
        for item in _ordered_definitions(
            resolve_input_definitions(definitions, endpoint.get("inputs") or [])
        ):
            if item.get("source") == "constant" and item.get("value") is None:
                raise InputContractError([f"input '{item['name']}': constant value is required"])
            if item.get("source") == "invoker" and not (item.get("bind") or "").strip():
                raise InputContractError([f"input '{item['name']}': invoker bind is required"])


def evaluate_inputs(
    definitions: Sequence[Mapping[str, Any]],
    supplied: Mapping[str, Any],
    *,
    mode: str = "strict",
    context: Mapping[str, Any] | None = None,
    invoker_values: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Return conditioned inputs and warnings. Trusted bindings must come from the caller's scope.

    Endpoint schemas historically allow extra arguments. Only declared parameters are conditioned.
    A dependency activates on a present, non-null, nonblank value, including false or zero.
    """
    if mode not in {"strict", "lenient", "auto_fix"}:
        raise InputContractError(["unknown input validation mode"])
    result = dict(supplied)
    issues = []
    for spec in _ordered_definitions(definitions):
        name = spec["name"]
        source = spec.get("source") or "llm"
        if source not in {"llm", "constant", "context", "invoker"}:
            raise InputContractError([f"input '{name}': unsupported source"])
        parent = spec.get("depends_on")
        parent_value = result.get(parent)
        if parent and (
            parent_value is None or isinstance(parent_value, str) and not parent_value.strip()
        ):
            if name in supplied and supplied[name] is not None and source == "llm":
                issues.append(f"input '{name}' requires '{parent}'")
            result.pop(name, None)
            continue

        if source == "constant":
            value = spec.get("value")
        elif source == "context":
            value = (context or {}).get(spec.get("bind") or name)
        elif source == "invoker":
            value = (invoker_values or {}).get(name)
        else:
            value = supplied.get(name, deepcopy(spec.get("default")))
        if value is None:
            if spec.get("required", True):
                issue = f"required input '{name}' is missing"
                if source != "llm":
                    raise InputContractError([issue])
                issues.append(issue)
            if source != "llm":
                result.pop(name, None)
            continue
        normalized, value_issues = _validate_value(spec, value, auto_fix=mode == "auto_fix")
        result[name] = normalized
        issues.extend(value_issues)
    if issues and mode != "lenient":
        raise InputContractError(issues)
    return result, issues
