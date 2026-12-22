"""Exception hierarchy for freestyle-mcp-sandbox."""

from __future__ import annotations


class SandboxError(Exception):
    """Base exception for all sandbox errors."""

    def __init__(self, message: str, *, code: str = "SANDBOX_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class ConfigurationError(SandboxError):
    """Raised when required configuration is missing or invalid."""

    def __init__(self, message: str, *, code: str = "CONFIG_ERROR") -> None:
        super().__init__(message, code=code)


class FreestyleApiError(SandboxError):
    """Raised when the Freestyle REST API returns a non-success response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str = "API_ERROR",
        raw_body: str | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.status_code = status_code
        self.raw_body = raw_body


class QuotaGuardError(SandboxError):
    """Raised when a free-tier or concurrency guardrail blocks an operation."""

    def __init__(self, message: str, *, code: str = "QUOTA_GUARD_REJECTED") -> None:
        super().__init__(message, code=code)


class SandboxTimeoutError(SandboxError):
    """Raised when waiting for a VM state or background exec exceeds timeout."""

    def __init__(self, message: str, *, code: str = "TIMEOUT") -> None:
        super().__init__(message, code=code)


class ArtifactSecurityError(SandboxError):
    """Raised when an artifact transfer violates safety or path validation rules."""

    def __init__(self, message: str, *, code: str = "ARTIFACT_SECURITY_ERROR") -> None:
        super().__init__(message, code=code)
