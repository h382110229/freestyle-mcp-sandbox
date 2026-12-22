"""Scoped temporary SSH access issuance and revocation via /v5/identities."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .client import FreestyleClient
from .config import DEFAULT_SSH_HOST, redact_secret


@dataclass(frozen=True)
class SshAccess:
    """Scoped single-VM SSH credentials (masked by default when serialized)."""

    identity_id: str
    token_id: str
    vm_id: str
    linux_user: str
    ssh_host: str
    expires_at: str | None
    _token: str

    @property
    def token_preview(self) -> str:
        return redact_secret(self._token)

    def ssh_command(self, *, reveal_token: bool = False) -> str:
        token_part = self._token if reveal_token else self.token_preview
        return f"ssh {self.linux_user}+{self.vm_id}:{token_part}@{self.ssh_host}"

    def to_dict(self, *, reveal_token: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "identity_id": self.identity_id,
            "token_id": self.token_id,
            "vm_id": self.vm_id,
            "linux_user": self.linux_user,
            "ssh_host": self.ssh_host,
            "expires_at": self.expires_at,
            "token_preview": self.token_preview,
            "ssh_command": self.ssh_command(reveal_token=reveal_token),
        }
        if reveal_token:
            payload["token"] = self._token
        return payload


def issue_ssh_access(
    client: FreestyleClient,
    vm_id: str,
    *,
    linux_user: str = "ubuntu",
    ssh_host: str | None = None,
    expires_at: str | None = None,
) -> SshAccess:
    """Create a non-managed, single-VM scoped Identity and token for SSH access."""
    host = (ssh_host or client.config.ssh_host or DEFAULT_SSH_HOST).strip()
    identity = client.create_identity(managed=False)
    identity_id = str(identity["id"])
    try:
        client.grant_vm_permission(
            identity_id,
            vm_id,
            allowed_linux_users=[linux_user],
        )
        token_obj = client.create_identity_token(identity_id, expires_at=expires_at)
    except Exception:
        try:
            client.delete_identity(identity_id)
        except Exception:
            pass
        raise

    return SshAccess(
        identity_id=identity_id,
        token_id=str(token_obj["id"]),
        vm_id=vm_id,
        linux_user=linux_user,
        ssh_host=host,
        expires_at=token_obj.get("expiresAt"),
        _token=str(token_obj["token"]),
    )


def revoke_ssh_access(client: FreestyleClient, identity_id: str) -> dict[str, Any]:
    """Revoke all tokens on a temporary Identity and delete the Identity."""
    revoked_tokens: list[str] = []
    tokens = client.list_identity_tokens(identity_id)
    for tok in tokens:
        token_id = tok.get("id")
        if token_id:
            client.revoke_identity_token(identity_id, str(token_id))
            revoked_tokens.append(str(token_id))
    client.delete_identity(identity_id)
    return {
        "identity_id": identity_id,
        "revoked_token_ids": revoked_tokens,
        "deleted": True,
    }
