"""Pulse executor models."""

from enum import Enum
from typing import Any, Dict, Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from maeyr.models.serverless import ServerlessExecutionMetadata


class AgentType(str, Enum):
    CLOUD = "cloud"
    SECURE = "secure"
    SERVERLESS = "serverless"


class A2AEnvelopeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol_version: Literal[1] = 1
    run_id: str = Field(min_length=1, max_length=128)
    parent_step_id: Optional[str] = None
    caller_agent: Optional[str] = None
    callee_agent: Optional[str] = None
    idempotency_key: Optional[str] = None
    deadline_at: Optional[str] = None


class EndpointExecutionRequest(BaseModel):
    agent_id: str
    agent_type: AgentType
    endpoint: str
    inputs: Dict[str, Any] = Field(default_factory=dict)
    task_queue: Optional[str] = None
    timeout: Optional[int] = None
    envelope: Optional[A2AEnvelopeIn] = None

    @model_validator(mode="after")
    def validate_secure_agent_queue(self) -> "EndpointExecutionRequest":
        if self.agent_type == AgentType.SECURE and not self.task_queue:
            raise ValueError("task_queue is mandatory for secure agents")
        if self.agent_type == AgentType.SERVERLESS:
            if self.task_queue is not None:
                raise ValueError("serverless agents do not accept task_queue")
            if self.timeout is not None and not 1 <= self.timeout <= 900:
                raise ValueError("serverless timeout must be between 1 and 900 seconds")
        return self


class EndpointExecutionMetadata(ServerlessExecutionMetadata):
    """Worker details and policy outcomes returned by any hosting type."""

    model_config = ConfigDict(extra="allow", strict=True)
    input_warnings: list[str] = Field(default_factory=list)
    cached: bool | None = None
    fallback_behavior: str | None = None


class EndpointExecutionResponse(BaseModel):
    status: str
    execution_id: str
    endpoint: str
    response: Optional[Any] = None
    error: Optional[str] = None
    duration_ms: Optional[int] = None
    runtime_metadata: Optional[EndpointExecutionMetadata] = None


class AgentInvokeRequest(BaseModel):
    envelope: Optional[A2AEnvelopeIn] = None
    agent_id: str
    agent_type: AgentType
    endpoint: str
    inputs: Dict[str, Any] = Field(default_factory=dict)
    task_queue: Optional[str] = None
    timeout: Optional[int] = None


    @model_validator(mode="after")
    def validate_runtime_routing(self) -> "AgentInvokeRequest":
        if self.agent_type == AgentType.SECURE and not self.task_queue:
            raise ValueError("task_queue is mandatory for secure agents")
        if self.agent_type == AgentType.SERVERLESS:
            if self.task_queue is not None:
                raise ValueError("serverless agents do not accept task_queue")
            if self.timeout is not None and not 1 <= self.timeout <= 900:
                raise ValueError("serverless timeout must be between 1 and 900 seconds")
        return self


class AgentInvokeResponse(BaseModel):
    status: str
    invocation_id: str = Field(validation_alias=AliasChoices("invoke_id", "invocation_id"))
    endpoint: str
    message: Optional[str] = None
    error: Optional[str] = None
    runtime_metadata: Optional[EndpointExecutionMetadata] = None
