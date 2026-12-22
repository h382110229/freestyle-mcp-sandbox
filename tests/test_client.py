"""Offline unit tests for FreestyleClient based on docs/api-contract-v5.md."""

from __future__ import annotations

import json

import httpx
import pytest

from freestyle_sandbox import (
    ConfigurationError,
    FreestyleApiError,
    FreestyleClient,
    SandboxConfig,
    SandboxTimeoutError,
)
from freestyle_sandbox.client import BACKGROUND_AFTER_HEADER, BACKGROUND_REQUEST_ID_HEADER


def _make_config(api_key: str = "fs_test_secret_key_123456") -> SandboxConfig:
    return SandboxConfig(api_key=api_key)


def test_follow_redirects_disabled() -> None:
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"totalCount": 0, "vms": []})
    )
    with FreestyleClient(_make_config(), transport=transport) as client:
        assert client._client.follow_redirects is False


def test_create_vm_firewall_public_and_none() -> None:
    captured: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert req.url.path == "/v5/vms"
        body = json.loads(req.content.decode())
        captured.append(body)
        return httpx.Response(201, json={"id": "vm-001", "state": "running"})

    with FreestyleClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
        client.create_vm(network="public")
        client.create_vm(network="none")

    assert len(captured) == 2
    pub_body = captured[0]
    assert set(pub_body.keys()) == {"snapshotId", "firewall", "maxRunSeconds", "idleTimeoutSeconds"}
    assert pub_body["snapshotId"] == "freestyle/ubuntu-sm"
    assert pub_body["maxRunSeconds"] == 3600
    assert pub_body["idleTimeoutSeconds"] == 300
    assert pub_body["firewall"] == {
        "rules": [
            {
                "action": "allow",
                "source": {},
                "destination": {"public": True},
                "description": "Allow outbound internet",
            }
        ]
    }

    none_body = captured[1]
    assert none_body["firewall"] == {"rules": []}


def test_create_vm_invalid_network_rejected() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(201, json={}))
    with FreestyleClient(
        _make_config(), transport=httpx.MockTransport(lambda r: httpx.Response(200))
    ) as client:
        with pytest.raises(ConfigurationError):
            client.create_vm(network="invalid")  # type: ignore[arg-type]
    _ = transport


def test_delete_vm_accepts_200_and_204() -> None:
    statuses = iter([204, 200])

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "DELETE"
        return httpx.Response(next(statuses))

    with FreestyleClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
        assert client.delete_vm("vm-a") is True
        assert client.delete_vm("vm-b") is True


def test_exec_await_sync_nonzero_status_is_returned() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert req.url.path == "/v5/vms/vm-1/exec-await"
        body = json.loads(req.content.decode())
        assert set(body.keys()) == {"command", "timeoutMs", "env", "linuxUser"}
        assert body["timeoutMs"] == 15000
        assert BACKGROUND_AFTER_HEADER not in req.headers
        return httpx.Response(
            200,
            json={"statusCode": 42, "stdout": "partial", "stderr": "boom"},
        )

    with FreestyleClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
        res = client.exec_command(
            "vm-1",
            "exit 42",
            timeout_seconds=15.0,
            env={"FOO": "bar"},
            linux_user="ubuntu",
        )
    assert res.ok is False
    assert res.status_code == 42
    assert res.stdout == "partial"
    assert res.stderr == "boom"


def test_exec_await_long_timeout_triggers_background_polling() -> None:
    calls: list[tuple[str, str, str | None]] = []
    poll_count = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        calls.append((req.method, req.url.path, req.headers.get(BACKGROUND_AFTER_HEADER)))
        if req.method == "POST" and req.url.path == "/v5/vms/vm-1/exec-await":
            return httpx.Response(
                202,
                headers={BACKGROUND_REQUEST_ID_HEADER: "req-abc"},
                json={"requestId": "req-abc", "status": "pending"},
            )
        if req.method == "GET" and req.url.path == "/v5/background-requests/req-abc":
            poll_count += 1
            if poll_count == 1:
                return httpx.Response(202, json={"requestId": "req-abc", "status": "pending"})
            return httpx.Response(200, json={"statusCode": 0, "stdout": "done\n", "stderr": ""})
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    with FreestyleClient(
        _make_config(),
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    ) as client:
        res = client.exec_command("vm-1", "long-job", timeout_seconds=600.0)

    assert res.ok is True
    assert res.request_id == "req-abc"
    assert res.stdout == "done\n"
    assert calls[0] == ("POST", "/v5/vms/vm-1/exec-await", "300")
    assert calls[1][1] == "/v5/background-requests/req-abc"
    assert calls[2][1] == "/v5/background-requests/req-abc"


def test_exec_await_background_poll_timeout() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json={"requestId": "req-never", "status": "pending"})

    with FreestyleClient(
        _make_config(),
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    ) as client:
        with pytest.raises(SandboxTimeoutError):
            client.exec_command(
                "vm-1",
                "sleep 999",
                timeout_seconds=0.01,
                background_after_secs=1,
                poll_interval_secs=0.01,
            )


def test_api_error_parses_public_error_body_and_redacts_key() -> None:
    secret = "fs_super_secret_token_xyz"

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "code": "INVALID_API_KEY",
                "message": f"Invalid key: {secret}",
            },
        )

    with FreestyleClient(
        _make_config(api_key=secret), transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(FreestyleApiError) as exc_info:
            client.list_vms()

    assert exc_info.value.status_code == 401
    assert exc_info.value.code == "INVALID_API_KEY"
    assert secret not in str(exc_info.value)
    assert "***REDACTED***" in str(exc_info.value)


def test_read_and_write_file() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT" and req.url.path == "/v5/vms/vm-1/fs/write":
            assert req.url.params["path"] == "/workspace/test.txt"
            assert req.content == b"hello"
            return httpx.Response(204)
        if req.method == "GET" and req.url.path == "/v5/vms/vm-1/fs/read":
            assert req.url.params["path"] == "/workspace/test.txt"
            return httpx.Response(200, content=b"hello")
        raise AssertionError(f"Unexpected request: {req.method} {req.url}")

    with FreestyleClient(_make_config(), transport=httpx.MockTransport(handler)) as client:
        client.write_file("vm-1", "/workspace/test.txt", "hello")
        assert client.read_file("vm-1", "/workspace/test.txt") == b"hello"
