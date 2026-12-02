"""Public, stable descriptions of Pulse endpoint policy admission decisions."""

from typing import Any


_MESSAGES = {
    "endpoint_approval_required": "Run this endpoint in Maeyr Chat and have an authorized user confirm the approval request there.",
    "endpoint_admin_required": "This endpoint requires a verified administrator.",
    "endpoint_unavailable": "This endpoint is unavailable for execution.",
    "invalid_inputs": "The arguments do not satisfy this endpoint's input configuration.",
    "endpoint_cooldown": "The endpoint cooldown is active.",
    "endpoint_rate_limit": "The endpoint request rate limit has been reached.",
    "endpoint_concurrency_limit": "The endpoint is at its concurrent execution limit.",
    "endpoint_policy_unavailable": "Endpoint policy is temporarily unavailable.",
    "endpoint_admission_busy": "Endpoint admission is temporarily busy.",
}


def policy_denial(detail: Any) -> dict[str, str] | None:
    code = detail.get("code") if isinstance(detail, dict) else None
    if isinstance(code, str) and code in _MESSAGES:
        return {"code": code, "message": _MESSAGES[code]}
    return None
