"""Finite public errors; never expose runtime stderr or credentials."""


class ServiceError(Exception):
    def __init__(self, code: str, message: str, status: int = 503) -> None:
        self.code = code
        self.message = message
        self.status_code = status
        self.detail = {"code": code, "message": message}
        super().__init__(message)


TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
SOURCE_ERRORS = {
    "source_module_missing": "Python could not find a module while loading an endpoint. Check the declared module path and the agent’s requirements.",
    "source_import_failed": "Python could not import a name while loading an endpoint. Check the import statement and the installed dependency version.",
    "source_syntax_error": "Python found a syntax error while loading an endpoint. Check the source against the worker’s Python version.",
    "endpoint_not_callable": "A declared endpoint function is missing or is not callable. Check its module and function name.",
}
BUILD_ERRORS = {
    **SOURCE_ERRORS,
    "dependency_installation_failed": "The serverless build could not install the declared dependencies.",
    "source_validation_failed": "The serverless build could not import or validate the declared endpoints.",
    "build_timed_out": "The serverless build exceeded its deadline.",
    "artifact_validation_failed": "The prepared runtime artifact could not be verified.",
    "artifact_storage_capacity_unavailable": "Prepared artifact storage needs more free space before this build can be published. Contact your platform operator.",
    "build_infrastructure_unavailable": "The serverless build infrastructure is temporarily unavailable.",
}
RESERVATION_POLICY_ERRORS = {
    "serverless_grants_incomplete": "Serverless resource limits are incomplete. An administrator must configure the account, organization, and project allocations in Resource Manager.",
    "serverless_rate_card_unavailable": "The account has no valid approved serverless rate card. An administrator must configure serverless billing.",
    "serverless_spending_not_authorized": "Serverless spending has not been authorized for this account.",
    "serverless_compute_budget_exceeded": "The serverless compute allowance is exhausted or reserved by other attempts.",
    "serverless_spend_budget_exceeded": "The serverless spending allowance is exhausted or reserved by other attempts.",
}
ERRORS = {
    **BUILD_ERRORS,
    **RESERVATION_POLICY_ERRORS,
    "serverless_license_denied": "Serverless compute is not authorized for this workspace. Check the plan, runtime allowance, and spending policy.",
    "execution_failed": "The agent could not complete this execution.",
    "execution_timed_out": "The execution exceeded its deadline.",
    "execution_indeterminate": "The worker connection was lost. External actions may have completed; inspect the trace before trying again.",
    "runtime_unavailable": "Isolated execution capacity is temporarily unavailable.",
    "runtime_capacity": "All isolated execution slots are busy; try again later.",
    "credentials_unavailable": "The agent's credentials could not be resolved. Check its Vault bindings.",
    "artifact_unavailable": "The prepared agent runtime is unavailable; rebuild the agent.",
    "publication_rejected": "The prepared build could not be saved. Check permissions, storage quota and the agent's current build status.",
    "output_limit": "Execution output exceeded the configured size limit.",
    "cancelled": "The execution was cancelled.",
}


def failure(code: str) -> dict[str, object]:
    selected = code if code in ERRORS else "execution_failed"
    return {"status": "failed", "error": {"code": selected, "message": ERRORS[selected]}}


def build_failure_code(code: object) -> str:
    """Keep worker diagnostics finite across the manager and Builder boundary."""
    return code if isinstance(code, str) and code in BUILD_ERRORS else "build_infrastructure_unavailable"
