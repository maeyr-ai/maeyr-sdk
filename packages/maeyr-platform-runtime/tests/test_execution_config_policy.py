import pytest

from maeyr_platform.execution.execution_config import (
    ResolvedExecutionConfig,
    get_endpoint_execution_config,
    resolve_execution_config,
    should_require_approval,
)


def test_every_setting_has_a_default_inherits_and_can_be_overridden():
    defaults = ResolvedExecutionConfig().to_dict()
    assert resolve_execution_config().to_dict() == defaults
    agent = {
        "requires_approval": True,
        "retry_count": 5,
        "retry_delay_seconds": 6,
        "retry_backoff_multiplier": 3.0,
        "timeout_seconds": 50,
        "rate_limit_per_minute": 20,
        "max_concurrent": 2,
        "cool_down_seconds": 7,
        "fallback_behavior": "default_value",
        "fallback_value": {"message": "unavailable"},
        "confidence_threshold": 0.8,
        "input_validation_mode": "auto_fix",
        "logging_level": "verbose",
        "cache_ttl": 35,
    }
    assert set(agent) == set(defaults)
    assert resolve_execution_config(agent).to_dict() == agent
    assert (
        get_endpoint_execution_config(
            {"execution_config": agent}, {"execution_config": defaults}
        ).to_dict()
        == defaults
    )
    overrides = {k: None for k in agent}
    nullable = {"rate_limit_per_minute", "max_concurrent", "cache_ttl", "fallback_value"}
    assert resolve_execution_config(agent, overrides).to_dict() == {
        k: None if k in nullable else v for k, v in agent.items()
    }


def test_legacy_zero_retries_and_delay_and_endpoint_precedence():
    legacy = {
        "timeout": 13,
        "rate_limit": 12,
        "cache_ttl": 11,
        "retry_policy": {"count": 0, "delay": 0, "retry_backoff_multiplier": 3},
    }
    config = get_endpoint_execution_config(
        {"execution_config": {"retry_count": 8, "timeout_seconds": 2}},
        {**legacy, "execution_config": {"timeout_seconds": 12}},
    )
    assert (config.retry_count, config.retry_delay_seconds, config.retry_backoff_multiplier) == (
        0,
        0,
        3,
    )
    assert (config.timeout_seconds, config.rate_limit_per_minute, config.cache_ttl) == (12, 12, 11)
    partial = resolve_execution_config(
        endpoint_legacy={"retry_policy": {"delay": None, "retry_count": 0}}
    )
    assert (partial.retry_count, partial.retry_delay_seconds) == (0, 1)


@pytest.mark.parametrize(
    ("required", "annotations", "threshold", "confidence", "expected"),
    [
        (False, {}, 0, None, False),
        (True, {}, 0, 1, True),
        (True, {}, 0.8, None, True),
        (True, {}, 0.8, 0.79, True),
        (True, {}, 0.8, 0.8, False),
        (True, {}, 0.8, 1.1, True),
        (False, {"destructive": True}, 0, 1, True),
        (False, {"destructiveHint": True}, 0, None, True),
        (False, {"destructiveHint": False}, 0, None, False),
    ],
)
def test_approval_uses_only_supplied_confidence(
    required, annotations, threshold, confidence, expected
):
    cfg = ResolvedExecutionConfig(requires_approval=required, confidence_threshold=threshold)
    assert should_require_approval(cfg, confidence, annotations) is expected


def test_legacy_string_config_serializes():
    cfg = ResolvedExecutionConfig(
        fallback_behavior="skip", input_validation_mode="lenient", logging_level="minimal"
    )
    assert cfg.to_dict()["fallback_behavior"] == "skip"
    assert cfg.to_dict()["logging_level"] == "minimal"
    assert cfg.to_dict()["input_validation_mode"] == "lenient"
