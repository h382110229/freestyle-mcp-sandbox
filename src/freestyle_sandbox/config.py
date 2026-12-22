"""Configuration loading, guardrail defaults, and secret redaction helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

from .exceptions import ConfigurationError

DEFAULT_BASE_URL = "https://api.freestyle.sh"
DEFAULT_SSH_HOST = "beta-ssh.freestyle.sh"
DEFAULT_SNAPSHOT = "freestyle/ubuntu-sm"
DEFAULT_MAX_MINUTES = 60
DEFAULT_IDLE_TIMEOUT_SECONDS = 300
DEFAULT_MAX_CONCURRENT_VMS = 4
MANAGED_BY_LABEL = "freestyle-mcp-sandbox"


def redact_secret(value: str | None, *, keep: int = 4) -> str:
    """Return a masked representation of a secret without exposing its value."""
    if not value:
        return "<unset>"
    if len(value) <= keep * 2:
        return "***"
    return f"{value[:keep]}...{value[-keep:]}"


def _parse_int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        parsed = int(raw.strip())
    except ValueError as exc:
        raise ConfigurationError(f"Environment variable {name} must be an integer.") from exc
    if parsed < minimum:
        raise ConfigurationError(f"Environment variable {name} must be >= {minimum}.")
    return parsed


@dataclass(frozen=True)
class SandboxConfig:
    """Runtime configuration for FreestyleClient and SandboxRunner."""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    ssh_host: str = DEFAULT_SSH_HOST
    default_snapshot: str = DEFAULT_SNAPSHOT
    max_minutes: int = DEFAULT_MAX_MINUTES
    idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS
    max_concurrent_vms: int = DEFAULT_MAX_CONCURRENT_VMS
    http_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not self.default_snapshot or not self.default_snapshot.strip():
            raise ConfigurationError("default_snapshot cannot be empty.")
        if self.max_minutes < 1:
            raise ConfigurationError("max_minutes must be >= 1.")
        if self.idle_timeout_seconds < 1:
            raise ConfigurationError("idle_timeout_seconds must be >= 1.")
        if self.max_concurrent_vms < 1:
            raise ConfigurationError("max_concurrent_vms must be >= 1.")
        if not self.base_url.startswith(("https://", "http://")):
            raise ConfigurationError("base_url must start with http:// or https://.")

    @property
    def max_run_seconds(self) -> int:
        return self.max_minutes * 60

    @property
    def masked_api_key(self) -> str:
        return redact_secret(self.api_key)

    def require_api_key(self) -> str:
        if not self.api_key or not self.api_key.strip():
            raise ConfigurationError(
                "FREESTYLE_API_KEY is not set. Export it in your environment or .env file."
            )
        return self.api_key.strip()

    @classmethod
    def from_env(cls, *, load_dotenv_file: bool = True) -> SandboxConfig:
        """Load configuration from environment variables (with .env fallback)."""
        if load_dotenv_file:
            load_dotenv(override=False)

        snapshot = os.environ.get("SANDBOX_DEFAULT_SNAPSHOT", "").strip() or DEFAULT_SNAPSHOT
        base_url = (
            os.environ.get("FREESTYLE_API_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        ).rstrip("/")
        ssh_host = (
            os.environ.get("FREESTYLE_SSH_HOST", DEFAULT_SSH_HOST).strip() or DEFAULT_SSH_HOST
        )
        api_key = os.environ.get("FREESTYLE_API_KEY", "").strip()

        return cls(
            api_key=api_key,
            base_url=base_url,
            ssh_host=ssh_host,
            default_snapshot=snapshot,
            max_minutes=_parse_int_env("SANDBOX_MAX_MINUTES", DEFAULT_MAX_MINUTES, minimum=1),
            idle_timeout_seconds=_parse_int_env(
                "SANDBOX_IDLE_TIMEOUT_SECONDS", DEFAULT_IDLE_TIMEOUT_SECONDS, minimum=1
            ),
            max_concurrent_vms=_parse_int_env(
                "SANDBOX_MAX_CONCURRENT_VMS", DEFAULT_MAX_CONCURRENT_VMS, minimum=1
            ),
        )
