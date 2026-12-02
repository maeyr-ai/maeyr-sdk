from contextvars import ContextVar
from copy import deepcopy
from typing import Any, Dict, Optional, TypedDict

A2A_PAYLOAD_KEY = "__maeyr_a2a__"

_A2A_PAYLOAD_KEY = A2A_PAYLOAD_KEY
_A2A_ENVELOPE: ContextVar[Optional[Dict[str, Any]]] = ContextVar("maeyr_a2a", default=None)


class A2AContext(TypedDict, total=False):
    """Common keys in the per-call A2A envelope (``context()``)."""

    protocol_version: int
    run_id: str
    parent_step_id: str
    caller_agent: str
    callee_agent: str
    endpoint: str
    idempotency_key: str
    deadline_at: str
    metadata: Dict[str, Any]


def attach_envelope(
    inputs: Dict[str, Any],
    envelope: Dict[str, Any],
) -> Dict[str, Any]:
    """Attach an A2A envelope to workflow inputs under the reserved key."""
    out = dict(inputs)
    out[A2A_PAYLOAD_KEY] = envelope
    return out


def _set_envelope(envelope: Optional[Dict[str, Any]]) -> None:
    """Internal: importer-side hook to install the per-call envelope."""
    _A2A_ENVELOPE.set(deepcopy(envelope))


def _strip_envelope(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Internal: importer-side hook to pop the envelope key from inputs."""
    if not isinstance(inputs, dict):
        _set_envelope(None)
        return inputs
    envelope = inputs.pop(_A2A_PAYLOAD_KEY, None)
    _set_envelope(envelope)
    return inputs


def context() -> Dict[str, Any]:
    """Returns the A2A envelope for the current call (or {} if absent).

    Example:
        ctx = maeyr.context()
        run_id = ctx.get("run_id")
        parent = ctx.get("parent_step_id")
    """
    return deepcopy(_A2A_ENVELOPE.get() or {})
