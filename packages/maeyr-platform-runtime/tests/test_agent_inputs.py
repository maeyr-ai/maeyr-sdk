import pytest

from maeyr_platform.agent_inputs import (
    InputContractError,
    check_input_definition,
    evaluate_inputs,
    resolve_input_definitions,
)


def field(name="arg", **rules):
    return {"name": name, "type": "string", **rules}


def test_resolve_new_references_inline_and_legacy_strings():
    stored = field(default="z", required=False, source="context", bind="org_id")
    refs = ["arg", {"input_ref": "arg", "source": "llm", "bind": None}, field("inline")]
    string, override, inline = resolve_input_definitions([stored], refs)
    assert string["default"] == override["default"] == "z"
    assert (string["source"], override["source"], override["bind"]) == ("context", "llm", "org_id")
    assert inline == field("inline")


@pytest.mark.parametrize("refs", [["absent"], [{}], [True]])
def test_malformed_references_fail_closed(refs):
    with pytest.raises(InputContractError):
        resolve_input_definitions([], refs)


@pytest.mark.parametrize(
    "kind,value",
    [
        ("string", "hi"),
        ("integer", 0),
        ("float", 1.5),
        ("number", 1),
        ("bool", False),
        ("object", {"a": [1]}),
        ("array", ["z", 1]),
    ],
)
def test_json_types_omitted_defaults_and_explicit_values(kind, value):
    contract = [field(type=kind, default=value)]
    assert evaluate_inputs(contract, {}) == ({"arg": value}, [])
    assert evaluate_inputs(contract, {"arg": value}) == ({"arg": value}, [])


@pytest.mark.parametrize(
    ("kind", "allowed", "supplied", "valid"),
    [
        ("dict", {"flags": [True]}, {"flags": [1]}, False),
        ("dict", {"flag": 0}, {"flag": False}, False),
        ("dict", {"a": 1, "b": [False]}, {"b": [False], "a": 1.0}, True),
        ("dict", {"a": 1}, {"b": 1}, False),
        ("list", [1], [1, 2], False),
        ("list", [1, 2], [2, 1], False),
        ("list", [None, {"a": [0, True]}], [None, {"a": [0.0, True]}], True),
        ("list", [[1]], [{"0": 1}], False),
    ],
)
def test_typed_nested_enum_applies_to_defaults_and_invocations(kind, allowed, supplied, valid):
    definition = field(type=kind, allowed_values=[allowed])
    if valid:
        check_input_definition({**definition, "default": supplied})
        assert evaluate_inputs([definition], {"arg": supplied}) == ({"arg": supplied}, [])
    else:
        with pytest.raises(InputContractError, match="not in allowed_values"):
            check_input_definition({**definition, "default": supplied})
        with pytest.raises(InputContractError, match="not in allowed_values"):
            evaluate_inputs([definition], {"arg": supplied})
        assert evaluate_inputs([definition], {"arg": supplied}, mode="lenient")[1]


@pytest.mark.parametrize(
    "kind,value",
    [
        ("integer", False),
        ("float", True),
        ("float", "3"),
        ("float", float("inf")),
        ("list", {}),
        ("dict", []),
        ("boolean", 0),
        ("string", 44),
        ("integer", 1.1),
    ],
)
def test_strict_json_types(kind, value):
    with pytest.raises(InputContractError, match="expected"):
        evaluate_inputs([field(type=kind)], {"arg": value})


def test_missing_null_and_extra_inputs_and_independent_defaults():
    contract = [field(default="D"), field("optional", required=False)]
    assert evaluate_inputs(contract, {"extra": 1}) == ({"extra": 1, "arg": "D"}, [])
    assert evaluate_inputs(contract, {"optional": None})[0] == {"arg": "D", "optional": None}
    with pytest.raises(InputContractError, match="required input"):
        evaluate_inputs(contract, {"arg": None})
    nested = [field(type="dict", default={"rows": []})]
    evaluate_inputs(nested, {})[0]["arg"]["rows"].append(1)
    assert evaluate_inputs(nested, {})[0]["arg"] == {"rows": []}


def test_validation_modes_and_inclusive_bounds():
    numeric = [field(type="integer", min_value=0, max_value=5)]
    for value in (0, 5):
        assert evaluate_inputs(numeric, {"arg": str(value)}, mode="auto_fix") == (
            {"arg": value},
            [],
        )
    with pytest.raises(InputContractError, match="below min_value"):
        evaluate_inputs(numeric, {"arg": "-1"}, mode="auto_fix")
    values, warnings = evaluate_inputs(numeric, {"arg": 6}, mode="lenient")
    assert values == {"arg": 6}
    assert warnings == ["input 'arg': above max_value"]
    args = [field(min_length=2, max_length=3, pattern="^[a-z]+$", allowed_values=["ab", "abc"])]
    assert evaluate_inputs(args, {"arg": "ab"}) == ({"arg": "ab"}, [])
    assert evaluate_inputs(args, {"arg": "abc"}) == ({"arg": "abc"}, [])
    with pytest.raises(InputContractError) as error:
        evaluate_inputs(args, {"arg": "S"})
    assert error.value.issues == [
        "input 'arg': not in allowed_values",
        "input 'arg': shorter than min_length",
        "input 'arg': does not match pattern",
    ]
    with pytest.raises(InputContractError, match="longer than max_length"):
        evaluate_inputs(args, {"arg": "long"})
    for bad_contract in ([field(type="point")], [field(source="mystery")]):
        with pytest.raises(InputContractError, match="unsupported"):
            evaluate_inputs(bad_contract, {"arg": 1}, mode="lenient")
    with pytest.raises(InputContractError, match="unknown input validation mode"):
        evaluate_inputs([], {}, mode="arbitrary")


@pytest.mark.parametrize("parent", [False, 0, "enabled", [], {}])
def test_dependency_chain_uses_active_defaults_in_any_order(parent):
    kind = {bool: "boolean", int: "integer", str: "string", list: "list", dict: "dict"}[
        type(parent)
    ]
    contract = [
        field("leaf", depends_on="middle"),
        field("middle", depends_on="parent", default="yes"),
        field("parent", type=kind, default=parent),
    ]
    with pytest.raises(InputContractError, match="required input 'leaf'"):
        evaluate_inputs(contract, {})
    assert evaluate_inputs(contract, {"leaf": "ok"})[0] == {
        "leaf": "ok",
        "middle": "yes",
        "parent": parent,
    }


@pytest.mark.parametrize("parent", [None, "", "  "])
def test_inactive_dependency_suppresses_default_and_forbids_supplied_value(parent):
    contract = [
        field("leaf", depends_on="middle"),
        field("middle", depends_on="parent", default="x"),
        field("parent", required=False),
    ]
    assert evaluate_inputs(contract, {"parent": parent})[0] == {"parent": parent}
    with pytest.raises(InputContractError, match="requires 'parent'"):
        evaluate_inputs(contract, {"middle": "user", "leaf": "child"})
    assert evaluate_inputs(contract, {"middle": None})[0] == {}


@pytest.mark.parametrize(
    "contract,message",
    [
        ([field(), field()], "duplicate"),
        ([field(depends_on="other")], "unknown"),
        ([field("a", depends_on="b"), field("b", depends_on="a")], "cyclic"),
    ],
)
def test_invalid_graph_is_always_an_error(contract, message):
    with pytest.raises(InputContractError, match=message):
        evaluate_inputs(contract, {}, mode="lenient")


def test_bound_sources_always_use_trusted_values_and_validate_them():
    defs = [
        field("scope", source="context", bind="project_id"),
        field("constant", source="constant", value="fixed"),
        field("owner", source="invoker"),
        field("optional", source="invoker", required=False),
    ]
    spoofed = dict.fromkeys(("scope", "constant", "owner", "optional"), "override")
    assert evaluate_inputs(
        defs, spoofed, context={"project_id": "P"}, invoker_values={"owner": "resolved"}
    ) == ({"scope": "P", "constant": "fixed", "owner": "resolved"}, [])
    for mode in ("strict", "lenient", "auto_fix"):
        with pytest.raises(InputContractError, match="required input 'owner'"):
            evaluate_inputs(defs, spoofed, mode=mode, context={"project_id": "P"})
    assert evaluate_inputs(
        [field(source="constant", depends_on="parent", value="x"), field("parent", required=False)],
        {"arg": "ignored"},
    ) == ({}, [])


@pytest.mark.parametrize(
    "spec,message",
    [
        (field(min_length=8, max_length=2), "exceeds"),
        (field(type="integer", min_value=1, max_value=0), "exceeds"),
        (field(pattern="["), "regex"),
        (field(default="x", allowed_values=["a"]), "allowed_values"),
        (field(type="integer", value=False), "expected"),
        (field(pattern="^a$", allowed_values=["x"]), "pattern"),
    ],
)
def test_invalid_saved_input_rejected(spec, message):
    with pytest.raises(InputContractError, match=message):
        check_input_definition(spec)


def test_valid_definition_and_partial_pattern():
    check_input_definition(
        field(pattern="mid", default="amidst", allowed_values=["amidst", "middle"])
    )
    check_input_definition(field())
    assert evaluate_inputs([field(pattern="mid")], {"arg": "amidst"}) == ({"arg": "amidst"}, [])


def test_validate_complete_manifest_and_endpoint_binding_overrides():
    from maeyr_platform.agent_inputs import check_agent_input_contract

    inputs = [field("parent"), field(depends_on="parent")]
    manifest = {"inputs": inputs, "agent_endpoints": [{"inputs": ["parent", "arg"]}]}
    check_agent_input_contract(manifest)
    for override, message in [
        ({"source": "constant"}, "constant value"),
        ({"source": "invoker"}, "invoker bind"),
    ]:
        with pytest.raises(InputContractError, match=message):
            check_agent_input_contract(
                {"inputs": inputs, "endpoints": [{"inputs": [{"input_ref": "parent", **override}]}]}
            )
    for spec, message in [
        (field(min_value=0), "numeric bounds"),
        (field(type="float", max_length=1), "string constraints"),
        (field(min_length=-1), "negative length"),
    ]:
        with pytest.raises(InputContractError, match=message):
            check_agent_input_contract({"inputs": [spec]})
