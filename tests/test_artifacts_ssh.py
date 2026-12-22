"""Unit tests for artifact guards, rclone copy validation, and scoped SSH access."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from freestyle_sandbox import (
    ArtifactSecurityError,
    FreestyleClient,
    SandboxConfig,
    build_rclone_copy_command,
    issue_ssh_access,
    pull_file,
    revoke_ssh_access,
)


def _cfg() -> SandboxConfig:
    return SandboxConfig(api_key="fs_test_key_123456")


def test_rclone_copy_command_valid() -> None:
    cmd = build_rclone_copy_command(
        source_dir="/workspace/agent-a/task-1/out",
        remote="gdrive",
        base_path="freestyle-sandbox",
        agent="agent-a",
        task_id="task-1",
        root_folder_id="1AbCdEfGhIjKlMnOp",
        dry_run=True,
    )
    assert cmd == [
        "rclone",
        "copy",
        "/workspace/agent-a/task-1/out",
        "gdrive:freestyle-sandbox/agent-a/task-1/",
        "--drive-root-folder-id",
        "1AbCdEfGhIjKlMnOp",
        "--dry-run",
    ]


@pytest.mark.parametrize("bad_op", ["sync", "purge", "delete", "move", "rmdir"])
def test_rclone_rejects_forbidden_operations(bad_op: str) -> None:
    with pytest.raises(ArtifactSecurityError, match="Only 'copy' is allowed"):
        build_rclone_copy_command(
            source_dir="/workspace/a/t/out",
            agent="a",
            task_id="t",
            root_folder_id="1AbCdEfGhIjKlMnOp",
            operation=bad_op,
        )


@pytest.mark.parametrize("bad_folder", [None, "", "   "])
def test_rclone_requires_root_folder_id(bad_folder: str | None) -> None:
    with pytest.raises(ArtifactSecurityError, match="root_folder_id"):
        build_rclone_copy_command(
            source_dir="/workspace/a/t/out",
            agent="a",
            task_id="t",
            root_folder_id=bad_folder,
        )


@pytest.mark.parametrize(
    ("source_dir", "base_path", "agent", "task_id"),
    [
        ("/workspace/../etc", "freestyle-sandbox", "a", "t"),
        ("/workspace/a/t;rm -rf /", "freestyle-sandbox", "a", "t"),
        ("/workspace/a/t", "foo/../bar", "a", "t"),
        ("/workspace/a/t", "freestyle-sandbox", "../evil", "t"),
        ("/workspace/a/t", "freestyle-sandbox", "a", "t/../evil"),
        ("/workspace/a/t", "freestyle-sandbox", "a/b", "t"),
    ],
)
def test_rclone_rejects_traversal_and_injection(
    source_dir: str, base_path: str, agent: str, task_id: str
) -> None:
    with pytest.raises(ArtifactSecurityError):
        build_rclone_copy_command(
            source_dir=source_dir,
            base_path=base_path,
            agent=agent,
            task_id=task_id,
            root_folder_id="1AbCdEfGhIjKlMnOp",
        )


def test_pull_file_writes_local_and_validates_path(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v5/vms/vm-1/fs/read"
        return httpx.Response(200, content=b"report-bytes")

    local = tmp_path / "nested" / "report.bin"
    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        out = pull_file(client, "vm-1", "/workspace/a/t/report.bin", local)
        assert out["bytes_written"] == 12
        assert local.read_bytes() == b"report-bytes"

        with pytest.raises(ArtifactSecurityError):
            pull_file(client, "vm-1", "relative/path", local)
        with pytest.raises(ArtifactSecurityError):
            pull_file(client, "vm-1", "/workspace/../etc/passwd", local)


def test_ssh_issue_masks_by_default_and_revokes_cleanly() -> None:
    secret_token = "fstok_secret_value_abcdef987654"
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        if req.method == "POST" and req.url.path == "/v5/identities":
            body = json.loads(req.content.decode())
            assert body == {"managed": False}
            return httpx.Response(200, json={"id": "idn-123", "managed": False})
        if req.method == "POST" and req.url.path == "/v5/identities/idn-123/permissions/vm":
            body = json.loads(req.content.decode())
            assert body == {"vmId": "vm-1", "allowedLinuxUsers": ["ubuntu"]}
            return httpx.Response(
                200,
                json={
                    "id": "vmp-1",
                    "identityId": "idn-123",
                    "vmId": "vm-1",
                    "grantedAt": "2026-12-22T00:00:00Z",
                    "grantedBy": "acct-1",
                },
            )
        if req.method == "POST" and req.url.path == "/v5/identities/idn-123/tokens":
            return httpx.Response(
                200, json={"id": "tok-1", "token": secret_token, "expiresAt": None}
            )
        if req.method == "GET" and req.url.path == "/v5/identities/idn-123/tokens":
            return httpx.Response(200, json=[{"id": "tok-1", "expiresAt": None}])
        if req.method == "DELETE" and req.url.path == "/v5/identities/idn-123/tokens/tok-1":
            return httpx.Response(204)
        if req.method == "DELETE" and req.url.path == "/v5/identities/idn-123":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        access = issue_ssh_access(client, "vm-1", linux_user="ubuntu")
        masked = access.to_dict(reveal_token=False)
        assert "token" not in masked
        assert secret_token not in masked["ssh_command"]
        assert masked["ssh_command"] == "ssh vm-1+ubuntu:fsto...7654@beta-ssh.freestyle.sh"

        revealed = access.to_dict(reveal_token=True)
        assert revealed["token"] == secret_token
        assert revealed["ssh_command"] == f"ssh vm-1+ubuntu:{secret_token}@beta-ssh.freestyle.sh"

        revoked = revoke_ssh_access(client, access.identity_id)
        assert revoked == {
            "identity_id": "idn-123",
            "revoked_token_ids": ["tok-1"],
            "deleted": True,
        }

    assert "DELETE /v5/identities/idn-123/tokens/tok-1" in calls
    assert "DELETE /v5/identities/idn-123" in calls


def test_ssh_issue_cleans_up_identity_on_grant_failure() -> None:
    deleted_identity = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal deleted_identity
        if req.method == "POST" and req.url.path == "/v5/identities":
            return httpx.Response(200, json={"id": "idn-fail", "managed": False})
        if req.method == "POST" and req.url.path == "/v5/identities/idn-fail/permissions/vm":
            return httpx.Response(404, json={"code": "NOT_FOUND", "message": "vm not found"})
        if req.method == "DELETE" and req.url.path == "/v5/identities/idn-fail":
            deleted_identity = True
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(Exception, match="vm not found"):
            issue_ssh_access(client, "vm-missing")

    assert deleted_identity is True
