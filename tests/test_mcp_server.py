"""Unit and real dual-transport protocol tests for freestyle_sandbox.mcp_server."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import anyio
import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from freestyle_sandbox.client import FreestyleClient
from freestyle_sandbox.config import MANAGED_BY_LABEL, SandboxConfig
from freestyle_sandbox.mcp_server import (
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PATH,
    DEFAULT_HTTP_PORT,
    _build_parser,
    _sanitize_error_message,
    create_mcp_server,
)

FAKE_API_KEY = "fs_test_secret_key_1234567890"
FAKE_SSH_TOKEN = "tok_live_supersecret_abcdef987654"

EXPECTED_TOOLS = {
    "sandbox_run",
    "sandbox_vm_list",
    "sandbox_vm_get",
    "sandbox_vm_exec",
    "sandbox_vm_pause",
    "sandbox_vm_start",
    "sandbox_vm_delete",
    "sandbox_artifacts_pull",
    "sandbox_artifacts_rclone_copy",
    "sandbox_ssh_issue",
    "sandbox_ssh_revoke",
    "sandbox_cleanup",
}


def _make_config(*, max_concurrent_vms: int = 4) -> SandboxConfig:
    return SandboxConfig(
        api_key=FAKE_API_KEY,
        base_url="https://api.freestyle.test",
        max_concurrent_vms=max_concurrent_vms,
    )


def _extract_tool_payload(call_result: Any) -> dict[str, Any]:
    """Decode JSON envelope returned by MCPServer/FastMCP call_tool."""
    # mcp 2.x returns CallToolResult or tuple depending on version/API.
    if isinstance(call_result, tuple):
        content_blocks = call_result[0]
        if len(call_result) > 1 and isinstance(call_result[1], dict):
            return call_result[1]
    elif hasattr(call_result, "structured_content") and isinstance(
        call_result.structured_content, dict
    ):
        return call_result.structured_content
    else:
        content_blocks = getattr(call_result, "content", call_result)

    for block in content_blocks:
        text = getattr(block, "text", None)
        if text:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
    raise AssertionError(f"Could not extract JSON dict payload from {call_result!r}")


def _make_server(
    handler: Any,
    *,
    max_concurrent_vms: int = 4,
    config_override: SandboxConfig | None = None,
) -> Any:
    cfg = config_override or _make_config(max_concurrent_vms=max_concurrent_vms)
    transport = httpx.MockTransport(handler)
    return create_mcp_server(
        config_factory=lambda: cfg,
        client_factory=lambda c: FreestyleClient(c, transport=transport, sleep_fn=lambda _s: None),
    )


def _call_tool(server: Any, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = anyio.run(lambda: server.call_tool(name, arguments or {}))
    return _extract_tool_payload(raw)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"Server did not start listening on {host}:{port} within {timeout_s}s.")


# ---------------------------------------------------------------------------
# CLI defaults & redaction helper
# ---------------------------------------------------------------------------


def test_cli_defaults_are_safe() -> None:
    parser = _build_parser()
    args = parser.parse_args([])
    assert args.transport == "stdio"
    assert args.host == DEFAULT_HTTP_HOST == "127.0.0.1"
    assert args.host != "0.0.0.0"
    assert args.port == DEFAULT_HTTP_PORT == 8765
    assert args.path == DEFAULT_HTTP_PATH == "/mcp"


def test_sanitize_error_message_redacts_secrets() -> None:
    raw = (
        f"Failed with api_key={FAKE_API_KEY}, "
        f"Authorization: Bearer another_secret_tok, "
        f"cmd=ssh vm1+ubuntu:{FAKE_SSH_TOKEN}@beta-ssh.freestyle.sh, "
        'refresh_token="1//ref_secret", access_token="ya29.acc_secret", '
        "client_secret=cs_secret_val"
    )
    sanitized = _sanitize_error_message(raw, api_key=FAKE_API_KEY)
    assert FAKE_API_KEY not in sanitized
    assert "another_secret_tok" not in sanitized
    assert FAKE_SSH_TOKEN not in sanitized
    assert "1//ref_secret" not in sanitized
    assert "ya29.acc_secret" not in sanitized
    assert "cs_secret_val" not in sanitized
    assert "***REDACTED***" in sanitized


# ---------------------------------------------------------------------------
# Offline unit tests for all 12 MCP tools & safety guardrails
# ---------------------------------------------------------------------------


def test_all_12_tools_registered() -> None:
    server = _make_server(lambda _req: httpx.Response(200, json={}))
    tools = anyio.run(server.list_tools)
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    assert len(names) == 12


def test_sandbox_run_happy_path_and_pull_file(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    local_out = tmp_path / "out.txt"

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(200, json={"totalCount": 0, "runningCount": 0, "vms": []})
        if req.method == "POST" and req.url.path == "/v5/vms":
            body = json.loads(req.content)
            assert body["snapshotId"] == "freestyle/ubuntu-sm"
            assert body["maxRunSeconds"] == 3600
            assert body["metadata"]["managed_by"] == MANAGED_BY_LABEL
            return httpx.Response(200, json={"id": "vm-run-1", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-run-1/exec-await":
            return httpx.Response(
                200, json={"statusCode": 0, "stdout": "hello sandbox\n", "stderr": ""}
            )
        if req.method == "GET" and req.url.path == "/v5/vms/vm-run-1/fs/read":
            return httpx.Response(200, content=b"artifact-bytes")
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-run-1":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    server = _make_server(handler)
    res = _call_tool(
        server,
        "sandbox_run",
        {
            "command": "echo hello sandbox",
            "agent": "helium",
            "task_id": "t-01",
            "pull_files": [
                {"remote_path": "/workspace/helium/t-01/out.txt", "local_path": str(local_out)}
            ],
        },
    )
    assert res["ok"] is True
    data = res["data"]
    assert data["vm_id"] == "vm-run-1"
    assert data["exec"]["stdout"] == "hello sandbox\n"
    assert data["cleanup"] == {"action": "delete", "ok": True, "error": None}
    assert local_out.read_bytes() == b"artifact-bytes"
    assert ("DELETE", "/v5/vms/vm-run-1") in calls


def test_sandbox_run_concurrency_quota_guard() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200,
                json={"totalCount": 4, "runningCount": 3, "startingCount": 1, "vms": []},
            )
        raise AssertionError(f"Should not create VM when quota full: {req.method} {req.url}")

    server = _make_server(handler, max_concurrent_vms=4)
    res = _call_tool(server, "sandbox_run", {"command": "echo blocked"})
    assert res["ok"] is False
    assert res["error"]["type"] == "QuotaGuardError"
    assert res["error"]["code"] == "QUOTA_GUARD_REJECTED"


def test_vm_lifecycle_tools() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200,
                json={
                    "totalCount": 2,
                    "runningCount": 1,
                    "pausedCount": 1,
                    "vms": [
                        {
                            "id": "vm-m",
                            "state": "running",
                            "metadata": {"managed_by": MANAGED_BY_LABEL},
                        },
                        {"id": "vm-u", "state": "paused", "metadata": {}},
                    ],
                },
            )
        if req.method == "GET" and req.url.path == "/v5/vms/vm-m":
            return httpx.Response(200, json={"id": "vm-m", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-m/exec-await":
            return httpx.Response(200, json={"statusCode": 0, "stdout": "ok\n", "stderr": ""})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-m/pause":
            return httpx.Response(200, json={"id": "vm-m", "state": "paused"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-m/start":
            return httpx.Response(200, json={"id": "vm-m", "state": "running"})
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-m":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    server = _make_server(handler)

    listed = _call_tool(server, "sandbox_vm_list", {"state": "running", "managed_only": True})
    assert listed["ok"] is True
    assert listed["data"]["filteredCount"] == 1
    assert [vm["id"] for vm in listed["data"]["vms"]] == ["vm-m"]

    got = _call_tool(server, "sandbox_vm_get", {"vm_id": "vm-m"})
    assert got == {"ok": True, "data": {"id": "vm-m", "state": "running"}}

    exec_res = _call_tool(
        server,
        "sandbox_vm_exec",
        {"vm_id": "vm-m", "command": "echo ok", "timeout_seconds": 10.0, "env": {"FOO": "bar"}},
    )
    assert exec_res["ok"] is True
    assert exec_res["data"]["stdout"] == "ok\n"

    paused = _call_tool(server, "sandbox_vm_pause", {"vm_id": "vm-m"})
    assert paused["ok"] is True and paused["data"]["state"] == "paused"

    started = _call_tool(server, "sandbox_vm_start", {"vm_id": "vm-m"})
    assert started["ok"] is True and started["data"]["state"] == "running"

    deleted = _call_tool(server, "sandbox_vm_delete", {"vm_id": "vm-m"})
    assert deleted == {"ok": True, "data": {"vm_id": "vm-m", "deleted": True}}


def test_artifacts_pull_and_rclone_guardrails(tmp_path: Path) -> None:
    target = tmp_path / "report.json"

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms/vm-1/fs/read":
            return httpx.Response(200, content=b'{"ok":true}')
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    server = _make_server(
        handler,
        config_override=SandboxConfig(api_key=FAKE_API_KEY, base_url="https://api.freestyle.test"),
    )

    pulled = _call_tool(
        server,
        "sandbox_artifacts_pull",
        {"vm_id": "vm-1", "remote_path": "/workspace/a/t/report.json", "local_path": str(target)},
    )
    assert pulled["ok"] is True
    assert pulled["data"]["bytes_written"] == len(b'{"ok":true}')
    assert target.read_bytes() == b'{"ok":true}'

    # dry_run=True succeeds without hitting HTTP or requiring API key.
    no_key_server = create_mcp_server(
        config_factory=lambda: SandboxConfig(api_key="", base_url="https://api.freestyle.test"),
    )
    rc_ok = _call_tool(
        no_key_server,
        "sandbox_artifacts_rclone_copy",
        {
            "source_dir": "/workspace/a/t/out",
            "agent": "agent1",
            "task_id": "task1",
            "root_folder_id": "1AbCdEfGhIjKlMnOp",
            "dry_run": True,
        },
    )
    assert rc_ok["ok"] is True
    assert rc_ok["data"]["dry_run"] is True
    assert rc_ok["data"]["command"][1] == "copy"

    # rclone sync MUST be rejected.
    rc_sync = _call_tool(
        no_key_server,
        "sandbox_artifacts_rclone_copy",
        {
            "source_dir": "/workspace/a/t/out",
            "agent": "agent1",
            "task_id": "task1",
            "root_folder_id": "1AbCdEfGhIjKlMnOp",
            "operation": "sync",
            "dry_run": True,
        },
    )
    assert rc_sync["ok"] is False
    assert rc_sync["error"]["type"] == "ArtifactSecurityError"


def test_mcp_rclone_vm_direct_upload_and_cleanup() -> None:
    import base64

    conf = (
        b"[gdrive]\n"
        b"type = drive\n"
        b'token = {"access_token":"ya29.mcp_tok","refresh_token":"1//mcp_ref"}\n'
    )
    b64 = base64.b64encode(conf).decode("ascii")
    writes: list[bytes] = []
    execs: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and req.url.path == "/v5/vms/vm-mcp/fs/write":
            writes.append(req.content)
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-mcp/exec-await":
            cmd = json.loads(req.content)["command"]
            execs.append(cmd)
            if "command -v rclone" in cmd:
                return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
            return httpx.Response(
                200,
                json={
                    "statusCode": 0,
                    "stdout": "ok refresh_token=1//mcp_ref",
                    "stderr": "",
                },
            )
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    cfg = SandboxConfig(
        api_key=FAKE_API_KEY,
        base_url="https://api.freestyle.test",
        rclone_conf_base64=b64,
        rclone_root_folder_id="1McpFolderId12345",
    )
    server = _make_server(handler, config_override=cfg)
    res = _call_tool(
        server,
        "sandbox_artifacts_rclone_copy",
        {
            "source_dir": "/workspace/a/t/out",
            "agent": "agent1",
            "task_id": "task1",
            "vm_id": "vm-mcp",
            "dry_run": False,
        },
    )
    assert res["ok"] is True
    assert res["data"]["config_cleaned"] is True
    assert res["data"]["rclone_installed_now"] is False
    assert writes == [conf]
    assert all("ya29.mcp_tok" not in c and "1//mcp_ref" not in c for c in execs)
    assert "1//mcp_ref" not in json.dumps(res)
    assert any(c.startswith("rm -f /tmp/.freestyle-rclone-") for c in execs)


def test_ssh_issue_masked_by_default_and_revoke() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST" and req.url.path == "/v5/identities":
            return httpx.Response(200, json={"id": "id-temp-1"})
        if req.method == "POST" and req.url.path == "/v5/identities/id-temp-1/permissions/vm":
            body = json.loads(req.content)
            assert body["vmId"] == "vm-1"
            return httpx.Response(200, json={"ok": True})
        if req.method == "POST" and req.url.path == "/v5/identities/id-temp-1/tokens":
            return httpx.Response(
                200,
                json={"id": "tok-1", "token": FAKE_SSH_TOKEN, "expiresAt": "2027-01-01T00:00:00Z"},
            )
        if req.method == "GET" and req.url.path == "/v5/identities/id-temp-1/tokens":
            return httpx.Response(200, json=[{"id": "tok-1"}])
        if req.method == "DELETE" and req.url.path == "/v5/identities/id-temp-1/tokens/tok-1":
            return httpx.Response(204)
        if req.method == "DELETE" and req.url.path == "/v5/identities/id-temp-1":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    server = _make_server(handler)

    masked = _call_tool(server, "sandbox_ssh_issue", {"vm_id": "vm-1"})
    assert masked["ok"] is True
    assert masked["data"]["token_revealed"] is False
    assert "ssh_command_masked" in masked["data"]
    assert "ssh_command" not in masked["data"]
    assert "token" not in masked["data"]
    assert FAKE_SSH_TOKEN not in json.dumps(masked)

    revealed = _call_tool(server, "sandbox_ssh_issue", {"vm_id": "vm-1", "reveal_token": True})
    assert revealed["ok"] is True
    assert revealed["data"]["token_revealed"] is True
    assert revealed["data"]["token"] == FAKE_SSH_TOKEN
    assert FAKE_SSH_TOKEN in revealed["data"]["ssh_command"]
    assert FAKE_SSH_TOKEN not in revealed["data"]["ssh_command_masked"]

    revoked = _call_tool(server, "sandbox_ssh_revoke", {"identity_id": "id-temp-1"})
    assert revoked == {
        "ok": True,
        "data": {"identity_id": "id-temp-1", "revoked_token_ids": ["tok-1"], "deleted": True},
    }


def test_cleanup_dry_run_and_apply() -> None:
    deleted: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200,
                json={
                    "vms": [
                        {
                            "id": "vm-managed",
                            "slug": "sbx-a-1",
                            "state": "running",
                            "metadata": {"managed_by": MANAGED_BY_LABEL},
                        },
                        {"id": "vm-other", "slug": "other", "state": "running", "metadata": {}},
                    ]
                },
            )
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-managed":
            deleted.append("vm-managed")
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    server = _make_server(handler)

    dry = _call_tool(server, "sandbox_cleanup", {})
    assert dry["ok"] is True
    assert dry["data"]["apply"] is False
    assert dry["data"]["candidate_count"] == 1
    assert deleted == []

    applied = _call_tool(server, "sandbox_cleanup", {"apply": True})
    assert applied["ok"] is True
    assert applied["data"]["deleted_ids"] == ["vm-managed"]
    assert deleted == ["vm-managed"]


def test_unexpected_exception_is_structured_and_redacted() -> None:
    def failing_handler(_req: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"boom Authorization: Bearer {FAKE_API_KEY}")

    server = _make_server(failing_handler)
    res = _call_tool(server, "sandbox_vm_list", {})
    assert res["ok"] is False
    assert res["error"]["code"] == "INTERNAL_ERROR"
    assert FAKE_API_KEY not in json.dumps(res)
    assert "***REDACTED***" in res["error"]["message"]


# ---------------------------------------------------------------------------
# Real protocol integration tests (stdio & Streamable HTTP)
# ---------------------------------------------------------------------------


def test_stdio_protocol_handshake_and_list_tools() -> None:
    env = dict(os.environ)
    env.pop("FREESTYLE_API_KEY", None)

    async def _run() -> set[str]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "freestyle_sandbox.mcp_server", "--transport", "stdio"],
            env=env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                assert init.server_info.name == "freestyle-sandbox"
                listed = await session.list_tools()
                return {tool.name for tool in listed.tools}

    names = anyio.run(_run)
    assert names == EXPECTED_TOOLS


def test_streamable_http_protocol_handshake_and_list_tools() -> None:
    port = _find_free_port()
    env = dict(os.environ)
    env.pop("FREESTYLE_API_KEY", None)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "freestyle_sandbox.mcp_server",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--path",
            "/mcp",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        _wait_for_port("127.0.0.1", port, timeout_s=10.0)

        async def _run() -> set[str]:
            url = f"http://127.0.0.1:{port}/mcp"
            async with streamable_http_client(url) as (read, write):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    assert init.server_info.name == "freestyle-sandbox"
                    listed = await session.list_tools()
                    return {tool.name for tool in listed.tools}

        names = anyio.run(_run)
        assert names == EXPECTED_TOOLS
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
