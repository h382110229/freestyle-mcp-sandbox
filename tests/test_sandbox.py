"""Unit tests for SandboxRunner guardrails, finally cleanup, and managed cleanup."""

from __future__ import annotations

import json

import httpx
import pytest

from freestyle_sandbox import (
    MANAGED_BY_LABEL,
    FreestyleClient,
    QuotaGuardError,
    SandboxConfig,
    SandboxRunner,
)


def _cfg(**kwargs) -> SandboxConfig:
    return SandboxConfig(api_key="fs_test_key_123456", **kwargs)


def test_default_config_guardrails() -> None:
    cfg = SandboxConfig(api_key="test")
    assert cfg.default_snapshot == "freestyle/ubuntu-sm"
    assert cfg.max_minutes == 60
    assert cfg.max_run_seconds == 3600
    assert cfg.idle_timeout_seconds == 300
    assert cfg.max_concurrent_vms == 4


def test_concurrency_quota_blocks_creation() -> None:
    created = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal created
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200,
                json={"totalCount": 4, "runningCount": 3, "startingCount": 1, "vms": []},
            )
        if req.method == "POST" and req.url.path == "/v5/vms":
            created = True
            return httpx.Response(201, json={"id": "vm-should-not-exist", "state": "running"})
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        runner = SandboxRunner(client)
        with pytest.raises(QuotaGuardError):
            runner.run("echo hi", agent="alpha", task_id="t1")

    assert created is False


def test_runner_executes_in_isolated_workdir_and_deletes_on_exit() -> None:
    events: list[str] = []
    create_payload: dict = {}
    exec_payload: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal create_payload, exec_payload
        events.append(f"{req.method} {req.url.path}")
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200, json={"totalCount": 0, "runningCount": 0, "startingCount": 0, "vms": []}
            )
        if req.method == "POST" and req.url.path == "/v5/vms":
            create_payload = json.loads(req.content.decode())
            return httpx.Response(201, json={"id": "vm-run-1", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-run-1/exec-await":
            exec_payload = json.loads(req.content.decode())
            return httpx.Response(200, json={"statusCode": 0, "stdout": "ok\n", "stderr": ""})
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-run-1":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        runner = SandboxRunner(client)
        result = runner.run("echo ok", agent="agent-a", task_id="task-42", on_exit="delete")

    assert create_payload["snapshotId"] == "freestyle/ubuntu-sm"
    assert create_payload["maxRunSeconds"] == 3600
    assert create_payload["idleTimeoutSeconds"] == 300
    assert create_payload["metadata"] == {
        "managed_by": MANAGED_BY_LABEL,
        "agent": "agent-a",
        "task_id": "task-42",
    }
    assert "/workspace/agent-a/task-42" in exec_payload["command"]
    assert result.exec_result.ok is True
    assert result.cleanup_action == "delete"
    assert result.cleanup_ok is True
    assert events[-1] == "DELETE /v5/vms/vm-run-1"


def test_runner_finally_cleans_up_on_exec_exception() -> None:
    deleted = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal deleted
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200, json={"totalCount": 0, "runningCount": 0, "startingCount": 0, "vms": []}
            )
        if req.method == "POST" and req.url.path == "/v5/vms":
            return httpx.Response(201, json={"id": "vm-err-1", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-err-1/exec-await":
            return httpx.Response(500, json={"code": "INTERNAL_ERROR", "message": "boom"})
        if req.method == "DELETE" and req.url.path == "/v5/vms/vm-err-1":
            deleted = True
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        runner = SandboxRunner(client)
        with pytest.raises(Exception, match="boom"):
            runner.run("echo hi", agent="alpha", task_id="err-1", on_exit="delete")

    assert deleted is True


def test_runner_pause_on_exit() -> None:
    paused = False
    events: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal paused
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(
                200, json={"totalCount": 0, "runningCount": 0, "startingCount": 0, "vms": []}
            )
        if req.method == "POST" and req.url.path == "/v5/vms":
            return httpx.Response(201, json={"id": "vm-pause-1", "state": "running"})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-pause-1/exec-await":
            body = json.loads(req.content.decode())
            events.append("sync" if body.get("command") == "sync" else "exec")
            return httpx.Response(200, json={"statusCode": 0, "stdout": "", "stderr": ""})
        if req.method == "POST" and req.url.path == "/v5/vms/vm-pause-1/pause":
            events.append("pause")
            paused = True
            return httpx.Response(200, json={"id": "vm-pause-1", "state": "paused"})
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        result = SandboxRunner(client).run("echo hi", on_exit="pause")

    assert paused is True
    assert events == ["exec", "sync", "pause"]
    assert result.cleanup_action == "pause"
    assert result.cleanup_ok is True


def test_cleanup_managed_vms_dry_run_and_apply() -> None:
    deleted_ids: list[str] = []
    vms = [
        {
            "id": "vm-managed-run",
            "slug": "a",
            "state": "running",
            "metadata": {"managed_by": MANAGED_BY_LABEL},
        },
        {
            "id": "vm-managed-pause",
            "slug": "b",
            "state": "paused",
            "metadata": {"managed_by": MANAGED_BY_LABEL},
        },
        {
            "id": "vm-other",
            "slug": "c",
            "state": "running",
            "metadata": {"managed_by": "someone-else"},
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v5/vms":
            return httpx.Response(200, json={"totalCount": 3, "runningCount": 2, "vms": vms})
        if req.method == "DELETE":
            deleted_ids.append(req.url.path.split("/")[-1])
            return httpx.Response(204)
        raise AssertionError(f"Unexpected: {req.method} {req.url}")

    with FreestyleClient(_cfg(), transport=httpx.MockTransport(handler)) as client:
        runner = SandboxRunner(client)
        dry = runner.cleanup_managed_vms(apply=False, include_paused=False)
        assert dry["candidate_count"] == 1
        assert dry["skipped_unmanaged_count"] == 1
        assert deleted_ids == []

        applied = runner.cleanup_managed_vms(apply=True, include_paused=True)
        assert applied["candidate_count"] == 2
        assert deleted_ids == ["vm-managed-run", "vm-managed-pause"]
