from maeyr_platform.orchestration.input_schema import input_parameters_schema
from maeyr_platform.orchestration.system_prompt import build_system_prompt
from maeyr_platform.orchestration.tool_schema import build_openai_tools
from maeyr_platform.execution.public_denials import policy_denial


def test_exposed_schema_respects_sources_defaults_conditions_and_annotations():
    definitions = [
        None, {},
        {"name": "scope", "type": "boolean", "default": False},
        {"name": "zone", "type": "string", "mapping_id": "tz", "description": "IANA",
         "ai_note": "Use canonical names", "min_length": 0, "max_length": 50,
         "pattern": "^UTC$", "allowed_values": ["UTC"], "depends_on": "scope"},
        {"name": "n", "type": "integer", "default": 0, "min_value": 0, "max_value": 9},
        {"name": "alternate", "depends_on": "n", "default": "", "mapping_id": "missing"},
        {"name": "user", "source": "invoker"},
        {"name": "from_context", "source": "context"},
        {"name": "readable", "source": "constant"},
    ]
    refs = [0, {}, *[i["name"] for i in definitions if i and "name" in i and i["name"] != "readable"],
            {"input_ref": "readable", "source": "llm"}, {"name": "optional", "required": False}]
    schema = input_parameters_schema(definitions, refs, {"tz": "Use UTC for Zulu"})
    props = schema["properties"]
    assert set(props) == {"scope", "zone", "n", "alternate", "readable", "optional"}
    assert schema["required"] == ["readable"]
    assert props["n"] == {"type": "integer", "default": 0, "minimum": 0, "maximum": 9}
    assert props["scope"] == {"type": "boolean", "default": False}
    assert props["zone"] == {
        "type": "string", "description": "IANA Note: Use canonical names Use UTC for Zulu Required only when 'scope' has a value.",
        "minLength": 0, "maxLength": 50, "pattern": "^UTC$", "enum": ["UTC"],
    }
    assert props["alternate"]["default"] == ""
    assert "Applicable only" in props["alternate"]["description"]
    assert "missing" in props["alternate"]["description"]
    assert input_parameters_schema([], []) == {"type": "object", "properties": {}}


def test_native_tool_and_its_prompt_keep_the_same_agent_scope():
    agent = {"agent_alias": "tz", "ai_guidelines": "Use IANA zones.",
             "inputs": [{"name": "location", "source": "invoker"}],
             "agent_endpoints": [{"name": "now", "inputs": ["location"]}]}
    tools, _ = build_openai_tools([agent])
    assert tools[0]["function"]["parameters"]["properties"] == {}
    prompt = build_system_prompt([{}, agent], mapping_context="UTC", allow_user_input=True, extra_context="today")
    assert "### tz\nUse IANA zones." in prompt and "## Project mappings" in prompt
    assert "Use IANA zones." not in build_system_prompt([])


def test_policy_denials_never_echo_arbitrary_downstream_details():
    assert policy_denial(None) is None
    assert policy_denial({"code": []}) is None
    assert policy_denial({"code": "other"}) is None
    assert policy_denial({"code": "endpoint_rate_limit", "message": "sensitive"}) == {
        "code": "endpoint_rate_limit", "message": "The endpoint request rate limit has been reached.",
    }
