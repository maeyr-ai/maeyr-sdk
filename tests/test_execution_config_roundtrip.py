import pytest
from pydantic import ValidationError

from maeyr.models.agent import (
    AgentCreationRequest,
    AgentEndpoint,
    AgentUpdateRequest,
    ExecutionConfig,
)


def test_all_execution_defaults_roundtrip_through_public_requests():
    config = {
        "requires_approval": True,
        "retry_count": 2,
        "retry_delay_seconds": 0,
        "retry_backoff_multiplier": 1.5,
        "timeout_seconds": 77,
        "rate_limit_per_minute": 5,
        "max_concurrent": 3,
        "cool_down_seconds": 4,
        "confidence_threshold": 0.8,
        "fallback_behavior": "default_value",
        "fallback_value": False,
        "logging_level": "verbose",
        "input_validation_mode": "auto_fix",
    }
    assert config.keys() == ExecutionConfig.model_fields.keys()
    endpoint = {
        "name": "run",
        "module": "main",
        "description": "run",
        "execution_config": {"requires_approval": False, "retry_count": 0, "max_concurrent": None},
        "cache_ttl": 0,
        "access_level": "admin",
        "subject_binding": "strict",
        "approval_policy": "required",
        "approver_roles": ["owner"],
    }
    values = {
        "agent_name": "clock",
        "agent_alias": "clock",
        "agent_description": "clock service",
        "ai_guidelines": "Prefer named zones",
        "execution_config": config,
        "agent_endpoints": [endpoint],
    }
    for model in (AgentCreationRequest, AgentUpdateRequest):
        saved = model.model_validate(values).model_dump(mode="json", exclude_none=True)
        assert saved["execution_config"] == config
        assert saved["ai_guidelines"] == values["ai_guidelines"]
        for key in endpoint:
            assert saved["agent_endpoints"][0][key] == endpoint[key]


@pytest.mark.parametrize(
    "key,value",
    [
        ("requires_approval", {}),
        ("retry_count", -1),
        ("retry_delay_seconds", 61),
        ("timeout_seconds", 0),
        ("retry_backoff_multiplier", 0.5),
        ("rate_limit_per_minute", 0),
        ("max_concurrent", 101),
        ("cool_down_seconds", 3601),
        ("confidence_threshold", 1.5),
        ("fallback_behavior", "surprise"),
        ("input_validation_mode", "ignore"),
        ("logging_level", "secret"),
    ],
)
def test_invalid_policy_is_rejected_before_serialization(key, value):
    with pytest.raises(ValidationError):
        AgentEndpoint(name="run", module="main", description="run", execution_config={key: value})


def test_typed_endpoint_override_preserves_explicit_values_and_field_selection():
    overrides = ExecutionConfig(retry_count=0, max_concurrent=None)
    ep = AgentEndpoint(name="run", module="clock", description="Time", execution_config=overrides)
    assert ep.model_dump(exclude_none=True)["execution_config"] == {
        "retry_count": 0,
        "max_concurrent": None,
    }
    assert ep.model_dump(include={"execution_config": {"retry_count"}}) == {
        "execution_config": {"retry_count": 0}
    }
    assert ep.model_dump(exclude={"execution_config": {"retry_count"}})["execution_config"] == {
        "max_concurrent": None
    }
