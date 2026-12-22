"""On-demand isolated Linux VM sandbox powered by Freestyle."""

from .artifacts import build_rclone_copy_command, pull_file, upload_artifacts_rclone
from .client import ExecResult, FreestyleClient, build_firewall_spec
from .config import (
    DEFAULT_BASE_URL,
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENT_VMS,
    DEFAULT_MAX_MINUTES,
    DEFAULT_SNAPSHOT,
    DEFAULT_SSH_HOST,
    MANAGED_BY_LABEL,
    SandboxConfig,
    redact_secret,
)
from .exceptions import (
    ArtifactSecurityError,
    ConfigurationError,
    FreestyleApiError,
    QuotaGuardError,
    SandboxError,
    SandboxTimeoutError,
)
from .sandbox import SandboxRunner, SandboxRunResult
from .ssh import SshAccess, issue_ssh_access, revoke_ssh_access

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_CONCURRENT_VMS",
    "DEFAULT_MAX_MINUTES",
    "DEFAULT_SNAPSHOT",
    "DEFAULT_SSH_HOST",
    "MANAGED_BY_LABEL",
    "ArtifactSecurityError",
    "ConfigurationError",
    "ExecResult",
    "FreestyleApiError",
    "FreestyleClient",
    "QuotaGuardError",
    "SandboxConfig",
    "SandboxError",
    "SandboxRunResult",
    "SandboxRunner",
    "SandboxTimeoutError",
    "SshAccess",
    "__version__",
    "build_firewall_spec",
    "build_rclone_copy_command",
    "issue_ssh_access",
    "pull_file",
    "redact_secret",
    "revoke_ssh_access",
    "upload_artifacts_rclone",
]
