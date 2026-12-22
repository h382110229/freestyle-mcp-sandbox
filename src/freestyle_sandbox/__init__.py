"""On-demand isolated Linux VM sandbox powered by Freestyle."""

from .artifacts import (
    build_rclone_copy_command,
    ensure_rclone_installed,
    pull_file,
    redact_rclone_secrets,
    upload_artifacts_rclone,
)
from .client import ExecResult, FreestyleClient, build_firewall_spec
from .config import (
    DEFAULT_BASE_URL,
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENT_VMS,
    DEFAULT_MAX_MINUTES,
    DEFAULT_RCLONE_BASE_PATH,
    DEFAULT_RCLONE_REMOTE,
    DEFAULT_SNAPSHOT,
    DEFAULT_SSH_HOST,
    MANAGED_BY_LABEL,
    SandboxConfig,
    load_rclone_conf_bytes,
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

__version__ = "0.1.1"

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_MAX_CONCURRENT_VMS",
    "DEFAULT_MAX_MINUTES",
    "DEFAULT_RCLONE_BASE_PATH",
    "DEFAULT_RCLONE_REMOTE",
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
    "ensure_rclone_installed",
    "issue_ssh_access",
    "load_rclone_conf_bytes",
    "pull_file",
    "redact_rclone_secrets",
    "redact_secret",
    "revoke_ssh_access",
    "upload_artifacts_rclone",
]
