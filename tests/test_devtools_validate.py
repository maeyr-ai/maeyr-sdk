import pytest

from maeyr.devtools import AgentValidationError, validate_a2a_envelope, validate_agent_manifest
from maeyr.models.a2a import A2AEnvelope
from maeyr.models.agent import AgentEndpoint, AgentInput, EndpointInputRef, InputType

VALID_MANIFEST = {
    "agent_name": "Test Agent",
    "agent_description": "desc",
    "files": [
        {
            "name": "main.py",
            "mime_type": "python",
            "content": """
from typing import Any, Dict
from maeyr.runtime import mcp_endpoint

@mcp_endpoint("echo")
async def echo(payload: Dict[str, Any]):
    return {"out": payload.get("msg")}
""",
        }
    ],
    "inputs": [{"name": "msg", "type": "string"}],
    "outputs": [{"name": "out", "type": "string"}],
    "agent_endpoints": [
        {
            "name": "echo",
            "module": "main",
            "description": "echo",
            "inputs": [{"input_ref": "msg", "required": True}],
            "outputs": ["out"],
        }
    ],
}


def test_validate_agent_manifest_ok():
    validate_agent_manifest(VALID_MANIFEST)


def test_validate_agent_manifest_missing_endpoint():
    bad = {**VALID_MANIFEST, "agent_endpoints": []}
    with pytest.raises(AgentValidationError):
        validate_agent_manifest(bad)


def test_validate_a2a_envelope_ok():
    issues = validate_a2a_envelope(
        A2AEnvelope(
            run_id="r1",
            callee_agent="test",
            endpoint="test.main.echo",
            payload={"msg": "hi"},
        ),
        AgentEndpoint(
            name="echo",
            module="main",
            endpoint="test.main.echo",
            description="d",
            inputs=[EndpointInputRef(input_ref="msg", required=True)],
        ),
        [AgentInput(name="msg", type=InputType.STRING)],
    )
    assert issues == []


def test_validate_a2a_missing_required():
    issues = validate_a2a_envelope(
        A2AEnvelope(
            run_id="r1",
            callee_agent="test",
            endpoint="test.main.echo",
            payload={},
        ),
        AgentEndpoint(
            name="echo",
            module="main",
            endpoint="test.main.echo",
            description="d",
            inputs=[EndpointInputRef(input_ref="msg", required=True)],
        ),
        [AgentInput(name="msg", type=InputType.STRING)],
    )
    assert any("required" in i for i in issues)


def test_sdk_and_offline_envelope_apply_defaults_regex_and_dependencies():
    endpoint = {"name": "lookup", "module": "main", "description": "", "inputs": [
        {"input_ref": "region"}, {"input_ref": "city", "required": False}]}
    schemas = [
        {"name": "city", "type": "string"},
        {"name": "region", "type": "string", "depends_on": "city", "pattern": "^[A-Z]{2}$", "default": "NZ"},
    ]
    envelope = {"run_id": "r", "endpoint": "a.main.lookup", "callee_agent": "a"}
    for inputs in [{}, {"city": "Auckland"}]:
        assert validate_a2a_envelope({**envelope, "payload": inputs}, endpoint, schemas) == []
    assert validate_a2a_envelope({**envelope, "payload": {"region": "NZ"}}, endpoint, schemas) == ["input 'region' requires 'city'"]
    assert validate_a2a_envelope({**envelope, "payload": {"city": "Wellington", "region": "abc"}}, endpoint, schemas) == ["input 'region': does not match pattern"]
    with pytest.raises(AgentValidationError, match="unknown endpoint input"):
        validate_agent_manifest({**VALID_MANIFEST, "inputs": [{"name": "msg", "type": "string", "depends_on": "absent"}]})


@pytest.mark.asyncio
async def test_sdk_async_invoke_uses_public_pulse_contract():
    from unittest.mock import AsyncMock, Mock

    from maeyr.client.pulse import PulseClient
    from maeyr.models.executor import AgentInvokeRequest, AgentInvokeResponse

    transport = Mock()
    transport._arequest = AsyncMock(return_value={"status": "scheduled", "invoke_id": "run-id", "endpoint": "a.main.run"})
    request = AgentInvokeRequest(agent_id="agent", agent_type="cloud", endpoint="a.main.run", inputs={"enabled": False},
                                 timeout=7, envelope={"run_id": "sdk-run", "idempotency_key": "key"})
    result = await PulseClient(transport).invoke(request)
    assert result.invocation_id == "run-id"
    args = transport._arequest.await_args
    assert args.args == ("POST", "/pulse", "/executor/invoke")
    assert args.kwargs["json"]["inputs"] == {"enabled": False}
    assert args.kwargs["json"]["envelope"]["idempotency_key"] == "key"
    assert args.kwargs["json"]["timeout"] == 7
    assert AgentInvokeResponse(status="scheduled", invocation_id="legacy", endpoint="a.main.run").invocation_id == "legacy"


def test_offline_envelope_reports_protocol_route_and_expired_deadline():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 2, tzinfo=timezone.utc)
    endpoint = {"name": "test", "module": "main", "endpoint": "a.main.test", "description": "test"}
    args = {"run_id": "r", "callee_agent": "a", "endpoint": "a.main.other", "protocol_version": 2}
    issues = validate_a2a_envelope({**args, "deadline_at": "2020-01-01"}, endpoint, [], now=now)
    assert len(issues) == 3
    assert any("protocol_version" in issue for issue in issues)
    assert any("endpoint mismatch" in issue for issue in issues)
    assert any("deadline" in issue for issue in issues)
    assert validate_a2a_envelope(
        {"run_id": "r", "callee_agent": "a", "endpoint": "a.main.test", "deadline_at": "2030-01-01T00:00:00Z"},
        endpoint, [], now=now) == []
