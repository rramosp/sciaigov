"""Platform operations CLI, IAM pre-flight checker, and deployment automation."""

from sciaigov.ops.preflight import (
    OPERATION_PERMISSIONS,
    PreflightResult,
    format_admin_request_email,
    run_iam_preflight,
)

__all__ = [
    "OPERATION_PERMISSIONS",
    "PreflightResult",
    "format_admin_request_email",
    "run_iam_preflight",
]
