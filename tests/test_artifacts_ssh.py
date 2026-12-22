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


def test_load_rclone_conf_bytes_precedence_and_errors(tmp_path: Path) -> None:
    import base64

    from freestyle_sandbox import ConfigurationError, load_rclone_conf_bytes

    override_file = tmp_path / "override.conf"
    override_file.write_bytes(b"[override]\ntype = local\n")
    env_file = tmp_path / "env.conf"
    env_file.write_bytes(b"[envfile]\ntype = local\n")
    b64_payload = base64.b64encode(b"[b64]\ntype = drive\n").decode("ascii")

    # 1. override_path wins over base64 and path
    cfg_all = SandboxConfig(
        api_key="fs_test",
        rclone_conf_base64=b64_payload,
        rclone_conf_path=str(env_file),
    )
    assert (
        load_rclone_conf_bytes(cfg_all, override_path=override_file)
        == b"[override]\ntype = local\n"
    )

    # 2. base64 wins over path
    assert load_rclone_conf_bytes(cfg_all) == b"[b64]\ntype = drive\n"

    # 3. path fallback
    cfg_path = SandboxConfig(api_key="fs_test", rclone_conf_path=str(env_file))
    assert load_rclone_conf_bytes(cfg_path) == b"[envfile]\ntype = local\n"

    # 4. invalid base64 raises ConfigurationError without leaking raw value
    bad_b64 = "!!!not-valid-base64-secret!!!"
    cfg_bad = SandboxConfig(api_key="fs_test", rclone_conf_base64=bad_b64)
    with pytest.raises(ConfigurationError, match="RCLONE_CONF_BASE64") as exc_info:
        load_rclone_conf_bytes(cfg_bad)
    assert bad_b64 not in str(exc_info.value)

    # 5. none configured raises ConfigurationError with guidance
    cfg_none = SandboxConfig(api_key="fs_test")
    with pytest.raises(ConfigurationError, match="RCLONE_CONF_BASE64"):
        load_rclone_conf_bytes(cfg_none)


def test_rclone_copy_command_with_config_path_and_validation() -> None:
    cmd = build_rclone_copy_command(
        source_dir="/workspace/a/t/out",
        agent="a",
        task_id="t",
        root_folder_id="1AbCdEfGhIjKlMnOp",
        config_path="/tmp/.freestyle-rclone-0123456789abcdef.conf",
    )
    assert cmd[-2:] == ["--config", "/tmp/.freestyle-rclone-0123456789abcdef.conf"]

    with pytest.raises(ArtifactSecurityError):
        build_rclone_copy_command(
            source_dir="/workspace/a/t/out",
            agent="a",
            task_id="t",
            root_folder_id="1AbCdEfGhIjKlMnOp",
            config_path="/tmp/../evil.conf",
        )


def test_ensure_rclone_installed_skip_and_install() -> None:
    from freestyle_sandbox import SandboxError, ensure_rclone_installed

    # Already installed -> False, no apt-get
    cmds_skip: list[str] = []

    def handler_present(req: httpx.Request) -> httpx.Response:
        cmds_skip.append(json.loads(req.content)["command"])
        return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler_present)) as client:
        assert ensure_rclone_installed(client, "vm-1") is False
    assert len(cmds_skip) == 1
    assert "command -v rclone" in cmds_skip[0]

    # Missing -> installs via apt-get and returns True
    cmds_install: list[str] = []

    def handler_install(req: httpx.Request) -> httpx.Response:
        c = json.loads(req.content)["command"]
        cmds_install.append(c)
        if "command -v rclone" in c:
            return httpx.Response(200, json={"statusCode": 1, "stdout": "", "stderr": ""})
        return httpx.Response(
            200, json={"statusCode": 0, "stdout": "rclone v1.60.1\n", "stderr": ""}
        )

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler_install)) as client:
        assert ensure_rclone_installed(client, "vm-1") is True
    assert len(cmds_install) == 2
    assert "apt-get install -y -qq rclone" in cmds_install[1]

    # Install failure -> SandboxError
    def handler_fail(req: httpx.Request) -> httpx.Response:
        c = json.loads(req.content)["command"]
        if "command -v rclone" in c:
            return httpx.Response(200, json={"statusCode": 1, "stdout": "", "stderr": ""})
        return httpx.Response(200, json={"statusCode": 100, "stdout": "", "stderr": "apt boom"})

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler_fail)) as client:
        with pytest.raises(SandboxError, match="Failed to install rclone"):
            ensure_rclone_installed(client, "vm-1")


def test_upload_artifacts_rclone_vm_injects_via_files_api_and_cleans_up() -> None:
    import re

    from freestyle_sandbox import ConfigurationError, upload_artifacts_rclone

    secret_conf = (
        b"[gdrive]\n"
        b"type = drive\n"
        b'token = {"access_token":"ya29.supersecret","refresh_token":"1//refreshsecret"}\n'
        b"client_secret = my_client_secret_xyz\n"
    )
    writes: list[tuple[str, bytes]] = []
    execs: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and req.url.path == "/v5/vms/vm-1/fs/write":
            writes.append((req.url.params["path"], req.content))
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-1/exec-await":
            cmd = json.loads(req.content)["command"]
            execs.append(cmd)
            if "command -v rclone" in cmd:
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
            if cmd.startswith("chmod 600 "):
                return httpx.Response(
                    200,
                    json={
                        "statusCode": 0,
                        "stdout": "copied ok access_token=ya29.supersecret",
                        "stderr": "client_secret=my_client_secret_xyz",
                    },
                )
            if cmd.startswith("rm -f "):
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        # Missing rclone_conf_bytes rejected before any VM call
        with pytest.raises(ConfigurationError, match="RCLONE_CONF_BASE64"):
            upload_artifacts_rclone(
                source_dir="/workspace/a/t/out",
                agent="a",
                task_id="t",
                root_folder_id="1AbCdEfGhIjKlMnOp",
                dry_run=False,
                client=client,
                vm_id="vm-1",
            )

        out = upload_artifacts_rclone(
            source_dir="/workspace/a/t/out",
            agent="a",
            task_id="t",
            root_folder_id="1AbCdEfGhIjKlMnOp",
            dry_run=False,
            client=client,
            vm_id="vm-1",
            rclone_conf_bytes=secret_conf,
        )

    assert len(writes) == 1
    tmp_path_written, written_bytes = writes[0]
    assert re.fullmatch(r"/tmp/\.freestyle-rclone-[0-9a-f]{16}\.conf", tmp_path_written)
    assert written_bytes == secret_conf

    # Verify secrets never appeared in any shell command line
    for cmd in execs:
        assert "ya29.supersecret" not in cmd
        assert "1//refreshsecret" not in cmd
        assert "my_client_secret_xyz" not in cmd

    assert any(
        cmd.startswith(f"chmod 600 {tmp_path_written} && rclone copy ") for cmd in execs
    )
    assert execs[-1] == f"rm -f {tmp_path_written} && test ! -e {tmp_path_written}"

    assert out["executed"] is True
    assert out["rclone_installed_now"] is False
    assert out["config_cleaned"] is True
    assert out["status_code"] == 0
    assert "ya29.supersecret" not in out["stdout"]
    assert "my_client_secret_xyz" not in out["stderr"]


def test_upload_artifacts_rclone_cleans_up_on_exec_exception() -> None:
    from freestyle_sandbox import SandboxTimeoutError, upload_artifacts_rclone

    cleaned_cmds: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and req.url.path == "/v5/vms/vm-1/fs/write":
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-1/exec-await":
            cmd = json.loads(req.content)["command"]
            if "command -v rclone" in cmd:
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
            if cmd.startswith("chmod 600 "):
                raise SandboxTimeoutError("simulated exec timeout")
            if cmd.startswith("rm -f "):
                cleaned_cmds.append(cmd)
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(SandboxTimeoutError, match="simulated exec timeout"):
            upload_artifacts_rclone(
                source_dir="/workspace/a/t/out",
                agent="a",
                task_id="t",
                root_folder_id="1AbCdEfGhIjKlMnOp",
                dry_run=False,
                client=client,
                vm_id="vm-1",
                rclone_conf_bytes=b"[localtest]\ntype = local\n",
            )

    assert len(cleaned_cmds) == 1
    assert "/tmp/.freestyle-rclone-" in cleaned_cmds[0]
