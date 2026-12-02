"""A2A envelope validation against endpoint input schema."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional, Union

from maeyr.devtools._agent_inputs import (
    InputContractError,
    evaluate_inputs,
    resolve_input_definitions,
)
from maeyr.models.a2a import A2A_PROTOCOL_VERSION, A2AEnvelope
from maeyr.models.agent import AgentEndpoint, AgentInput


def validate_a2a_envelope(
    envelope: Union[A2AEnvelope, dict[str, Any]],
    endpoint: Union[AgentEndpoint, dict[str, Any]],
    agent_inputs: List[Union[AgentInput, dict[str, Any]]],
    *,
    now: Optional[datetime] = None,
) -> List[str]:
    """
    Returns a list of validation issues. Empty list means the envelope passes.
    """
    if isinstance(envelope, dict):
        envelope = A2AEnvelope.model_validate(envelope)
    if isinstance(endpoint, dict):
        endpoint = AgentEndpoint.model_validate(endpoint)
    parsed_inputs = [
        AgentInput.model_validate(i) if isinstance(i, dict) else i for i in agent_inputs
    ]

    issues: List[str] = []
    now = now or datetime.now(timezone.utc)

    if envelope.protocol_version != A2A_PROTOCOL_VERSION:
        issues.append(
            f"unsupported protocol_version {envelope.protocol_version} "
            f"(this platform speaks {A2A_PROTOCOL_VERSION})"
        )

    if endpoint.endpoint and envelope.endpoint != endpoint.endpoint:
        issues.append(
            f"endpoint mismatch: envelope={envelope.endpoint!r} "
            f"but agent endpoint={endpoint.endpoint!r}"
        )

    if envelope.deadline_at is not None:
        deadline = envelope.deadline_at
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        if deadline < now:
            issues.append("deadline_at is already in the past")

    try:
        definitions = resolve_input_definitions(
            [item.model_dump(mode="json") for item in parsed_inputs],
            [ref.model_dump(exclude_none=True) for ref in endpoint.inputs],
        )
        evaluate_inputs(definitions, envelope.payload or {})
    except InputContractError as exc:
        issues.extend(exc.issues)
    return issues
