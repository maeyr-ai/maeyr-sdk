"""Agent-facing compatibility module for the platform-injected SDK name."""

from maeyr.runtime import (
    MaeyrAuth,
    MaeyrAuthError,
    _set_envelope,
    _strip_envelope,
    context,
    mcp_endpoint,
)

__all__ = [
    "MaeyrAuth",
    "MaeyrAuthError",
    "_set_envelope",
    "_strip_envelope",
    "context",
    "mcp_endpoint",
]
