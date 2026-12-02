import pytest
from pydantic import ValidationError

from maeyr.models.agent import AgentCreationRequest, AgentType
from maeyr.models.executor import AgentInvokeRequest, EndpointExecutionRequest
from maeyr.models.executor import AgentType as ExecutorAgentType


def test_serverless_creation_and_execution_preserve_runtime_without_worker_queue():
    created = AgentCreationRequest(
        agent_name="Demo", agent_alias="demo", agent_description="Demo", agent_type="serverless"
    )
    assert created.agent_type == AgentType.SERVERLESS
    for request_type in (EndpointExecutionRequest, AgentInvokeRequest):
        request = request_type(agent_id="AI-1", agent_type="serverless", endpoint="demo.main.run")
        assert request.agent_type == ExecutorAgentType.SERVERLESS
        assert request.task_queue is None
        assert request.model_dump(mode="json")["agent_type"] == "serverless"


def test_secure_execution_still_requires_selected_queue():
    with pytest.raises(ValidationError, match="task_queue is mandatory"):
        EndpointExecutionRequest(agent_id="AI-1", agent_type="secure", endpoint="demo.main.run")


@pytest.mark.parametrize("structured_logs", [True, False])
def test_public_response_accepts_scoped_logs_and_full_receipt_with_notices(structured_logs):
    from maeyr.models.executor import EndpointExecutionResponse

    scope = {
        "account_id": "AC-1",
        "org_id": "OI-1",
        "project_id": "PI-1",
        "execution_id": "EI-1",
        "attempt": 1,
    }
    receipt = {
        **scope,
        "schema": "maeyr-runtime-usage-v1",
        "receipt_id": "c" * 64,
        "boot_id": "boot",
        "broker_id": "SW-1",
        "sandbox_id": "maeyr-" + "a" * 48,
        "started_at": "2026-12-02T00:00:00Z",
        "finished_at": "2026-12-02T00:00:01Z",
        "outcome": "succeeded",
        "termination_confirmed": True,
        "occupied_micros": 1000000,
        "cpu_millis": 1000,
        "memory_bytes": 134217728,
    }
    scoped_logs = {**scope, "text": "worker output", "truncated": True}
    metadata = {
        "input_warnings": ["input 'flag': expected boolean"],
        "logs": scoped_logs if structured_logs else "legacy log",
        "usage": receipt,
    }
    result = EndpointExecutionResponse.model_validate(
        {
            "status": "success",
            "execution_id": "EI-1",
            "endpoint": "clock.main.run",
            "response": 0,
            "runtime_metadata": metadata,
        }
    )
    assert result.response == 0
    assert result.runtime_metadata.model_dump(exclude_unset=True) == metadata


@pytest.mark.asyncio
@pytest.mark.parametrize("hosting", ["cloud", "secure", "serverless"])
async def test_pulse_client_retains_success_policy_metadata(hosting):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from maeyr.client.pulse import PulseClient

    metadata = {
        "input_warnings": ["input 'flag': expected boolean"],
        "cached": False,
        "fallback_behavior": "default_value",
        "future_observation": {"sequence": 3},
    }
    response = {
        "status": "success",
        "execution_id": "EX-1",
        "endpoint": "clock.main.run",
        "response": False,
        "runtime_metadata": metadata,
    }
    client = PulseClient(
        SimpleNamespace(
            _arequest=AsyncMock(return_value=response), _request=Mock(return_value=response)
        )
    )
    request = EndpointExecutionRequest(
        agent_id="AI-1",
        agent_type=hosting,
        endpoint="clock.main.run",
        task_queue="secure-worker" if hosting == "secure" else None,
    )
    for result in (await client.execute(request), client.execute_sync(request)):
        assert result.response is False
        assert result.runtime_metadata.model_dump(exclude_unset=True) == metadata
    client._client._arequest.return_value = {
        "status": "scheduled",
        "invoke_id": "EX-2",
        "endpoint": request.endpoint,
        "runtime_metadata": metadata,
    }
    scheduled = await client.invoke(AgentInvokeRequest.model_validate(request.model_dump()))
    assert scheduled.runtime_metadata.model_dump(exclude_unset=True) == metadata


@pytest.mark.parametrize("request_type", [EndpointExecutionRequest, AgentInvokeRequest])
@pytest.mark.parametrize(
    "override", [{"task_queue": "customer-queue"}, {"timeout": 901}, {"timeout": 0}]
)
def test_serverless_requests_cannot_select_worker_queue_or_exceed_deadline(request_type, override):
    with pytest.raises(ValidationError):
        request_type(agent_id="AI-1", agent_type="serverless", endpoint="main.run", **override)


@pytest.mark.parametrize(
    "override", [
        {"namespace": "pro"}, {"generation": True}, {"generation": 0}, {"pool": "team"},
        {"service_url": "https://serverless-service:8443"},
    ]
)
def test_serverless_placement_rejects_old_or_invalid_worker_authority(override):
    from maeyr.models.serverless import ServerlessPlacement

    with pytest.raises(ValidationError):
        ServerlessPlacement.model_validate(
            {
                "worker_id": "SW-1",
                "worker_name": "Autumn Lynx",
                "namespace": "serverless",
                "task_queue": "maeyr-serverless-SW-1",
                "generation": 1,
                **override,
            }
        )


@pytest.mark.asyncio
async def test_builder_assignment_client_reads_without_customer_routing_input():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from maeyr.client.builder import BuilderClient

    response = {
        "account_id": "AC-1",
        "org_id": "OI-1",
        "project_id": "PI-1",
        "agent_id": "AI-1",
        "assignment": None,
    }
    request = AsyncMock(return_value=response)
    client = BuilderClient(SimpleNamespace(_arequest=request, org_id="OI-1", project_id="PI-1"))
    assert (await client.agents.serverless_assignment("AI-1")).model_dump() == response
    assert request.await_args.args == ("GET", "/builder", "/agent/AI-1/serverless-assignment")
    request.return_value = {**response, "agent_id": "AI-OTHER"}
    with pytest.raises(ValueError, match="does not match"):
        await client.agents.serverless_assignment("AI-1")
    for field in ("org_id", "project_id"):
        request.return_value = {**response, field: "OTHER"}
        with pytest.raises(ValueError, match="does not match"):
            await client.agents.serverless_assignment("AI-1")
