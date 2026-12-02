"""Agent manifest models (generation, validation, A2A)."""

from __future__ import annotations

import re
import uuid
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

_AUTH_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class AgentFileType(str, Enum):
    PYTHON = "python"
    YAML = "yaml"
    JSON = "json"
    OTHER = "other"


class InputType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DICT = "dict"
    LIST = "list"

    @property
    def python_type(self) -> type:
        return {
            InputType.STRING: str,
            InputType.INTEGER: int,
            InputType.FLOAT: float,
            InputType.BOOLEAN: bool,
            InputType.DICT: dict,
            InputType.LIST: list,
        }[self]

    def validate_value(self, value: Any) -> bool:
        return isinstance(value, self.python_type)


class EndpointStatus(str, Enum):
    ENABLED = "enabled"
    DISABLED = "disabled"


class AgentType(str, Enum):
    CLOUD = "cloud"
    SECURE = "secure"
    SERVERLESS = "serverless"


class AgentFile(BaseModel):
    name: str
    content: str
    mime_type: AgentFileType


class AgentInput(BaseModel):
    name: str
    type: InputType

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, v: Any) -> Any:
        if isinstance(v, str):
            if v.lower() == "dict":
                return InputType.DICT.value
            if v.lower() == "list":
                return InputType.LIST.value
            return v.lower() if v else v
        return v

    description: Optional[str] = None
    default: Optional[Any] = None
    allowed_values: Optional[List[Any]] = None
    min_value: Optional[Union[int, float]] = None
    max_value: Optional[Union[int, float]] = None
    min_length: Optional[int] = None
    max_length: Optional[int] = None
    pattern: Optional[str] = None
    depends_on: Optional[str] = None
    source: str = "llm"
    value: Optional[Any] = None
    bind: Optional[str] = None
    placeholder: Optional[str] = None
    help_text: Optional[str] = None
    multiline: bool = False
    ai_note: Optional[str] = None
    mapping_id: Optional[str] = None


class AgentOutput(BaseModel):
    name: str
    type: InputType

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, v: Any) -> Any:
        if isinstance(v, str):
            if v.lower() == "dict":
                return InputType.DICT.value
            if v.lower() == "list":
                return InputType.LIST.value
            return v.lower() if v else v
        return v

    description: Optional[str] = None
    nullable: bool = False
    example: Optional[Any] = None
    format: Optional[str] = None


class EndpointInputRef(BaseModel):
    input_ref: str
    required: bool = True
    source: Optional[str] = None
    bind: Optional[str] = None


class ExecutionConfig(BaseModel):
    requires_approval: bool = False
    retry_count: int = Field(default=3, ge=0, le=10)
    timeout_seconds: int = Field(default=30, ge=1, le=36000)


    retry_delay_seconds: int = Field(default=1, ge=0, le=60)
    retry_backoff_multiplier: float = Field(default=2.0, ge=1.0, le=5.0)
    rate_limit_per_minute: Optional[int] = Field(default=None, ge=1, le=1000)
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=100)
    cool_down_seconds: int = Field(default=0, ge=0, le=3600)
    fallback_behavior: Literal["error", "skip", "default_value"] = "error"
    fallback_value: Any = None
    confidence_threshold: float = Field(default=0.0, ge=0, le=1)
    input_validation_mode: Literal["strict", "lenient", "auto_fix"] = "strict"
    logging_level: Literal["minimal", "standard", "verbose"] = "standard"


class EndpointExecutionOverrides(ExecutionConfig):
    @model_validator(mode="before")
    @classmethod
    def accept_execution_config(cls, value):
        if isinstance(value, ExecutionConfig) and not isinstance(value, cls):
            return value.model_dump(exclude_unset=True)
        return value

    @model_serializer(mode="wrap")
    def serialize_overrides(self, handler, info):
        serialized = handler(self)
        # Null is a deliberate override for a nullable inherited limit.
        # Preserve it in sparse requests while respecting explicit projections.
        return {
            name: serialized.get(name)
            for name in self.model_fields_set
            if (info.include is None or name in info.include)
            and (info.exclude is None or name not in info.exclude)
        }



class AgentEndpoint(BaseModel):
    name: str
    module: str
    endpoint: str = ""
    description: str
    status: EndpointStatus = EndpointStatus.ENABLED
    inputs: List[EndpointInputRef] = Field(default_factory=list)
    outputs: List[str] = Field(default_factory=list)
    execution_config: Optional[EndpointExecutionOverrides] = None
    timeout: Optional[int] = None
    rate_limit: Optional[int] = None
    retry_policy: Optional[Dict[str, Any]] = None
    cache_ttl: Optional[int] = Field(default=None, ge=0)
    subject_binding: Literal["none", "auto", "strict"] = "auto"
    access_level: Literal["user", "admin"] = "user"
    annotations: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "Optional MCP-style hints about endpoint behavior (readOnly, destructive, idempotent)"
        ),
    )
    approval_policy: str = Field(
        default="none",
        description="Approval policy for this endpoint: none, required, or on_destructive",
    )
    approver_roles: List[str] = Field(
        default_factory=list,
        description="List of roles allowed to approve this endpoint",
    )


class AgentQueue(BaseModel):
    chrona_queues: List[str] = Field(default_factory=list)


class BaseAgentData(BaseModel):
    agent_name: str = Field(..., min_length=1, max_length=256)
    agent_description: str = Field(..., min_length=1)
    agent_type: Optional[AgentType] = None
    chrona_queue: Optional[AgentQueue] = None
    files: List[AgentFile] = Field(default_factory=list)
    requirements: List[str] = Field(default_factory=list)
    inputs: List[AgentInput] = Field(default_factory=list)
    outputs: List[AgentOutput] = Field(default_factory=list)
    ai_guidelines: Optional[str] = None
    execution_config: Optional[ExecutionConfig] = None
    agent_endpoints: List[AgentEndpoint] = Field(default_factory=list)


class AgentGenerationResponse(BaseAgentData):
    @model_validator(mode="after")
    def validate_main_py_exists(self) -> AgentGenerationResponse:
        main_files = [
            f for f in self.files if f.name == "main.py" and f.mime_type == AgentFileType.PYTHON
        ]
        if not main_files:
            raise ValueError(
                "AgentGenerationResponse must include a 'main.py' file with mime_type='python'"
            )
        if self.agent_type == AgentType.SECURE:
            queues = (self.chrona_queue.chrona_queues if self.chrona_queue else []) or []
            if not queues:
                raise ValueError(
                    "agent_type='secure' requires chrona_queue.chrona_queues "
                    "with at least one queue"
                )
        return self


class AgentCreationRequest(BaseModel):
    """Subset of builder ``AgentCreationRequest`` for SDK clients."""

    idempotency_key: str = Field(
        default_factory=lambda: uuid.uuid4().hex,
        exclude=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/+@-]*$",
        description=(
            "Stable local creation identity. Reuse this request object, or pass "
            "the same value explicitly, when retrying an ambiguous create."
        ),
    )
    agent_name: str
    agent_alias: str
    agent_description: str
    agent_type: AgentType = AgentType.CLOUD
    files: List[AgentFile] = Field(default_factory=list)
    requirements: List[str] = Field(default_factory=list)
    inputs: List[AgentInput] = Field(default_factory=list)
    outputs: List[AgentOutput] = Field(default_factory=list)
    ai_guidelines: Optional[str] = None
    execution_config: Optional[ExecutionConfig] = None
    agent_endpoints: List[AgentEndpoint] = Field(default_factory=list)


class AgentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    agent_name: Optional[str] = None
    agent_description: Optional[str] = None
    files: Optional[List[AgentFile]] = None
    inputs: Optional[List[AgentInput]] = None
    outputs: Optional[List[AgentOutput]] = None
    ai_guidelines: Optional[str] = None
    execution_config: Optional[ExecutionConfig] = None
    agent_endpoints: Optional[List[AgentEndpoint]] = None


class AgentDeletionStatus(str, Enum):
    DELETED = "deleted"
    APPROVAL_PENDING = "approval_pending"
    QUOTA_RELEASE_PENDING = "quota_release_pending"


class AgentDeletionResult(BaseModel):
    """Typed Builder deletion saga result; HTTP 202 is not terminal success."""

    agent_id: str
    status: AgentDeletionStatus
    deleted: bool
    quota_released: bool = False
    pending_change_id: Optional[str] = None
    message: str

    @model_validator(mode="after")
    def validate_terminal_state(self) -> "AgentDeletionResult":
        if self.status == AgentDeletionStatus.DELETED and not self.deleted:
            raise ValueError("status=deleted requires deleted=true")
        if self.status == AgentDeletionStatus.APPROVAL_PENDING and self.deleted:
            raise ValueError("approval_pending cannot report a deleted agent")
        return self

    @property
    def complete(self) -> bool:
        return self.status == AgentDeletionStatus.DELETED and self.deleted
