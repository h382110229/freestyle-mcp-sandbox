"""Unit tests for the JSON-first CLI output envelopes and exit codes."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from freestyle_sandbox import FreestyleClient, SandboxConfig, cli
from freestyle_sandbox.exceptions import FreestyleApiError, SandboxTimeoutError


def _patch_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    monkeypatch.setenv("FREESTYLE_API_KEY", "fs_cli_test_key_123456")

    def _factory(config: SandboxConfig) -> FreestyleClient:
        return FreestyleClient(config, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(cli, "FreestyleClient", _factory)


def test_cli_vm_list_json_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"totalCount": 0, "runningCount": 0, "vms": []})

    _patch_client(monkeypatch, handler)
    rc = cli.main(["vm", "list", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["runningCount"] == 0


def test_cli_run_json_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200, json={"totalCount": 0, "runningCount": 0, "startingCount": 0, "vms": []}
            )
        if req.method == "POST" and req.url.path == "/v5/vms":
            return httpx.Response(201, json={"id": "vm-cli-1", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-cli-1/exec-await":
            return httpx.Response(200, json={"statusCode": 0, "stdout": "hi\n", "stderr": ""})
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-cli-1":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    _patch_client(monkeypatch, handler)
    rc = cli.main(
        [
            "run",
            "--cmd",
            "echo hi",
            "--agent",
            "smoke",
            "--task-id",
            "t1",
            "--on-exit",
            "delete",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["workdir"] == "/workspace/smoke/t1"
    assert payload["data"]["cleanup"] == {"action": "delete", "ok": True, "error": None}


def test_cli_quota_guard_exit_code_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"totalCount": 4, "runningCount": 4, "startingCount": 0, "vms": []}
        )

    _patch_client(monkeypatch, handler)
    rc = cli.main(["run", "--cmd", "echo hi", "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["type"] == "QuotaGuardError"


def test_cli_rclone_dry_run_and_sync_rejection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("FREESTYLE_API_KEY", raising=False)
    rc_ok = cli.main(
        [
            "artifacts",
            "rclone-copy",
            "--source-dir",
            "/workspace/a/t/out",
            "--agent",
            "a",
            "--task-id",
            "t",
            "--root-folder-id",
            "1AbCdEfGhIjKlMnOp",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_ok == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["ok"] is True
    assert ok_payload["data"]["destination"] == "gdrive:freestyle-sandbox/a/t/"

    rc_bad = cli.main(
        [
            "artifacts",
            "rclone-copy",
            "--source-dir",
            "/workspace/a/t/out",
            "--agent",
            "a",
            "--task-id",
            "t",
            "--root-folder-id",
            "1AbCdEfGhIjKlMnOp",
            "--op",
            "sync",
            "--dry-run",
            "--json",
        ]
    )
    assert rc_bad == 2
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["ok"] is False
    assert bad_payload["error"]["type"] == "ArtifactSecurityError"


def test_cli_timeout_and_api_error_exit_codes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FREESTYLE_API_KEY", "fs_cli_test_key_123456")

    def raise_timeout(*_: Any, **__: Any) -> Any:
        raise SandboxTimeoutError("timed out")

    monkeypatch.setattr(cli, "_dispatch", raise_timeout)
    rc_timeout = cli.main(["vm", "list", "--json"])
    assert rc_timeout == 124
    assert json.loads(capsys.readouterr().out)["error"]["type"] == "SandboxTimeoutError"

    def raise_api(*_: Any, **__: Any) -> Any:
        raise FreestyleApiError("bad request", status_code=400, code="BAD_REQUEST")

    monkeypatch.setattr(cli, "_dispatch", raise_api)
    rc_api = cli.main(["vm", "list", "--json"])
    assert rc_api == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "BAD_REQUEST"


def test_cli_rclone_vm_upload_with_env_base64_and_fallback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import base64

    conf = b"[gdrive]\ntype = drive\nclient_secret = cli_secret_val\n"
    b64 = base64.b64encode(conf).decode("ascii")
    monkeypatch.setenv("RCLONE_CONF_BASE64", b64)
    monkeypatch.setenv("RCLONE_ROOT_FOLDER_ID", "1EnvFolderId12345")

    writes: list[bytes] = []
    execs: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and req.url.path == "/v5/vms/vm-rc/fs/write":
            writes.append(req.content)
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-rc/exec-await":
            cmd = json.loads(req.content)["command"]
            execs.append(cmd)
            if "command -v rclone" in cmd:
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
            return httpx.Response(200, json={"statusCode": 0, "stdout": "done\n", "stderr": ""})
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    _patch_client(monkeypatch, handler)
    rc = cli.main(
        [
            "artifacts",
            "rclone-copy",
            "vm-rc",
            "--source-dir",
            "/workspace/a/t/out",
            "--agent",
            "a",
            "--task-id",
            "t",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["data"]["config_cleaned"] is True
    assert payload["data"]["rclone_installed_now"] is False
    assert writes == [conf]
    assert all("cli_secret_val" not in c for c in execs)
    assert any(c.startswith("rm -f /tmp/.freestyle-rclone-") for c in execs)
