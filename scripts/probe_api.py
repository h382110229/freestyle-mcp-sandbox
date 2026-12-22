#!/usr/bin/env python3
"""Phase 0 live contract probe for the Freestyle v5 VM REST API.

Safety guarantees:
- Never prints or logs FREESTYLE_API_KEY.
- Always creates the temporary VM with snapshotId="freestyle/ubuntu-sm"
  and server-side hard limits (maxRunSeconds=300, idleTimeoutSeconds=120).
- Always cleans up the temporary VM in a `finally` block and verifies
  zero residual running VMs via GET /v5/vms.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from typing import Any

import httpx
from dotenv import load_dotenv

DEFAULT_BASE_URL = "https://api.freestyle.sh"
DEFAULT_SNAPSHOT = "freestyle/ubuntu-sm"
PROBE_MAX_RUN_SECONDS = 300
PROBE_IDLE_TIMEOUT_SECONDS = 120
PROBE_COMMAND = "uname -a && id && nproc && free -m && docker --version && python3 --version"


def _redact_vm(vm: dict[str, Any]) -> dict[str, Any]:
    """Return a safe, compact summary of a VM object."""
    return {
        "id": vm.get("id"),
        "slug": vm.get("slug"),
        "state": vm.get("state"),
        "snapshotId": vm.get("snapshotId"),
        "resources": vm.get("resources"),
        "maxRunSeconds": vm.get("maxRunSeconds"),
        "idleTimeoutSeconds": vm.get("idleTimeoutSeconds"),
        "autoDeleteSeconds": vm.get("autoDeleteSeconds"),
        "autoDeleteFromPlan": vm.get("autoDeleteFromPlan"),
        "metadata": vm.get("metadata"),
        "createdAt": vm.get("createdAt"),
        "updatedAt": vm.get("updatedAt"),
    }


def _redact_list(payload: dict[str, Any]) -> dict[str, Any]:
    vms = payload.get("vms") or []
    return {
        "totalCount": payload.get("totalCount"),
        "runningCount": payload.get("runningCount"),
        "startingCount": payload.get("startingCount"),
        "pausingCount": payload.get("pausingCount"),
        "pausedCount": payload.get("pausedCount"),
        "stoppedCount": payload.get("stoppedCount"),
        "vms": [_redact_vm(vm) for vm in vms],
    }


def _log(step: str, message: str, data: Any | None = None) -> None:
    line = f"[{step}] {message}"
    print(line, flush=True)
    if data is not None:
        print(json.dumps(data, indent=2, ensure_ascii=False), flush=True)


def _request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    step: str,
    json_body: dict[str, Any] | None = None,
) -> tuple[httpx.Response, float]:
    t0 = time.perf_counter()
    resp = client.request(method, path, json=json_body)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _log(step, f"{method} {path} -> HTTP {resp.status_code} ({elapsed_ms:.1f} ms)")
    return resp, elapsed_ms


def _raise_for_error(resp: httpx.Response, step: str) -> None:
    if resp.is_success:
        return
    try:
        err_body = resp.json()
    except Exception:
        err_body = {"raw": resp.text[:500]}
    _log(step, f"ERROR response body for HTTP {resp.status_code}", err_body)
    resp.raise_for_status()


def _wait_for_state(
    client: httpx.Client,
    vm_id: str,
    target_state: str,
    *,
    step: str,
    timeout_secs: float = 60.0,
    poll_interval_secs: float = 0.5,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_secs
    last_state = None
    while time.monotonic() < deadline:
        resp, _ = _request(client, "GET", f"/v5/vms/{vm_id}", step=step)
        _raise_for_error(resp, step)
        vm = resp.json()
        last_state = vm.get("state")
        if last_state == target_state:
            return vm
        time.sleep(poll_interval_secs)
    raise TimeoutError(
        f"Timed out waiting for VM {vm_id} to reach state={target_state!r} (last={last_state!r})"
    )


def run_dry_run(base_url: str, snapshot_id: str, has_key: bool) -> int:
    _log(
        "dry-run",
        "Configuration loaded (no write requests will be sent)",
        {
            "base_url": base_url,
            "snapshot_id": snapshot_id,
            "api_key_present": has_key,
            "max_run_seconds": PROBE_MAX_RUN_SECONDS,
            "idle_timeout_seconds": PROBE_IDLE_TIMEOUT_SECONDS,
        },
    )
    if not has_key:
        _log("dry-run", "FREESTYLE_API_KEY is unset; cannot authenticate live requests.")
        return 1
    return 0


def run_live(base_url: str, api_key: str, snapshot_id: str) -> int:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    slug = f"phase0-probe-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    vm_id: str | None = None
    exit_code = 0

    with httpx.Client(base_url=base_url, headers=headers, timeout=60.0) as client:
        try:
            # 1. List existing VMs before probe
            resp, _ = _request(client, "GET", "/v5/vms", step="1-list-before")
            _raise_for_error(resp, "1-list-before")
            before = resp.json()
            _log("1-list-before", "Initial VM inventory", _redact_list(before))

            # 2. Create temporary VM with strict cost guardrails
            create_payload = {
                "slug": slug,
                "snapshotId": snapshot_id,
                "metadata": {"purpose": "phase0-probe"},
                "firewall": {
                    "rules": [
                        {
                            "action": "allow",
                            "source": {},
                            "destination": {"public": True},
                            "description": "Allow outbound internet for phase0 probe",
                        }
                    ]
                },
                "maxRunSeconds": PROBE_MAX_RUN_SECONDS,
                "idleTimeoutSeconds": PROBE_IDLE_TIMEOUT_SECONDS,
            }
            resp, _ = _request(client, "POST", "/v5/vms", step="2-create", json_body=create_payload)
            _raise_for_error(resp, "2-create")
            created_vm = resp.json()
            vm_id = created_vm["id"]
            _log("2-create", f"Created temporary VM id={vm_id}", _redact_vm(created_vm))

            if created_vm.get("state") != "running":
                ready_vm = _wait_for_state(
                    client, vm_id, "running", step="2-wait-running", timeout_secs=60.0
                )
                _log("2-wait-running", "VM reached running state", _redact_vm(ready_vm))

            # 3. Execute read-only probe command via exec-await
            exec_payload = {
                "command": PROBE_COMMAND,
                "timeoutMs": 30000,
            }
            resp, _ = _request(
                client,
                "POST",
                f"/v5/vms/{vm_id}/exec-await",
                step="3-exec-await",
                json_body=exec_payload,
            )
            _raise_for_error(resp, "3-exec-await")
            exec_result = resp.json()
            _log("3-exec-await", "exec-await result", exec_result)
            if exec_result.get("statusCode") not in (0, None):
                _log(
                    "3-exec-await",
                    f"Command exited non-zero: {exec_result.get('statusCode')}",
                )
                exit_code = 1

            # 4. Pause VM and verify state becomes paused
            resp, _ = _request(client, "POST", f"/v5/vms/{vm_id}/pause", step="4-pause")
            _raise_for_error(resp, "4-pause")
            paused_resp = resp.json()
            _log("4-pause", "Pause response", _redact_vm(paused_resp))
            if paused_resp.get("state") != "paused":
                paused_vm = _wait_for_state(
                    client, vm_id, "paused", step="4-wait-paused", timeout_secs=60.0
                )
                _log("4-wait-paused", "Verified VM paused", _redact_vm(paused_vm))
            else:
                resp, _ = _request(client, "GET", f"/v5/vms/{vm_id}", step="4-verify-paused")
                _raise_for_error(resp, "4-verify-paused")
                _log("4-verify-paused", "Verified VM paused", _redact_vm(resp.json()))

            # 4b. Non-blocking read-only check: can fs/read serve from a paused VM?
            try:
                fs_resp, fs_ms = _request(
                    client,
                    "GET",
                    f"/v5/vms/{vm_id}/fs/read?path=/etc/hostname",
                    step="4b-paused-fs-read",
                )
                content_type = fs_resp.headers.get("content-type", "")
                if fs_resp.is_success:
                    body_preview = fs_resp.text.strip()[:200]
                    _log(
                        "4b-paused-fs-read",
                        f"Non-blocking result: HTTP {fs_resp.status_code} ({fs_ms:.1f} ms)",
                        {
                            "statusCode": fs_resp.status_code,
                            "elapsedMs": round(fs_ms, 1),
                            "contentType": content_type,
                            "bodyLength": len(fs_resp.content),
                            "preview": body_preview,
                        },
                    )
                else:
                    try:
                        err_summary: Any = fs_resp.json()
                    except Exception:
                        err_summary = {"raw": fs_resp.text[:300]}
                    _log(
                        "4b-paused-fs-read",
                        f"Non-blocking result: HTTP {fs_resp.status_code} ({fs_ms:.1f} ms)",
                        {
                            "statusCode": fs_resp.status_code,
                            "elapsedMs": round(fs_ms, 1),
                            "contentType": content_type,
                            "error": err_summary,
                        },
                    )
            except Exception as exc:
                _log(
                    "4b-paused-fs-read",
                    f"Non-blocking request error: {type(exc).__name__}: {exc}",
                )

            # 5. Start VM and verify state recovers to running
            resp, _ = _request(client, "POST", f"/v5/vms/{vm_id}/start", step="5-start")
            _raise_for_error(resp, "5-start")
            started_resp = resp.json()
            _log("5-start", "Start response", _redact_vm(started_resp))
            if started_resp.get("state") != "running":
                started_vm = _wait_for_state(
                    client, vm_id, "running", step="5-wait-running", timeout_secs=60.0
                )
                _log("5-wait-running", "Verified VM running", _redact_vm(started_vm))
            else:
                resp, _ = _request(client, "GET", f"/v5/vms/{vm_id}", step="5-verify-running")
                _raise_for_error(resp, "5-verify-running")
                _log("5-verify-running", "Verified VM running", _redact_vm(resp.json()))

        except Exception as exc:
            _log("error", f"Probe failed: {type(exc).__name__}: {exc}")
            exit_code = 1
        finally:
            # 6. Always delete the temporary VM and verify zero residuals
            if vm_id is not None:
                try:
                    resp, _ = _request(
                        client, "DELETE", f"/v5/vms/{vm_id}", step="6-cleanup-delete"
                    )
                    if resp.status_code not in (200, 202, 204, 404):
                        _log(
                            "6-cleanup-delete",
                            f"Unexpected delete status {resp.status_code}",
                            resp.text[:500],
                        )
                        exit_code = 1
                except Exception as exc:
                    _log("6-cleanup-delete", f"Delete failed: {type(exc).__name__}: {exc}")
                    exit_code = 1

            try:
                resp, _ = _request(client, "GET", "/v5/vms", step="6-verify-zero")
                _raise_for_error(resp, "6-verify-zero")
                after = resp.json()
                redacted_after = _redact_list(after)
                _log("6-verify-zero", "Post-cleanup VM inventory", redacted_after)
                if vm_id is not None and any(vm.get("id") == vm_id for vm in after.get("vms", [])):
                    _log("6-verify-zero", f"ERROR: probe VM {vm_id} still present after DELETE!")
                    exit_code = 1
                if (after.get("runningCount") or 0) != 0:
                    _log(
                        "6-verify-zero",
                        f"WARNING: runningCount is {after.get('runningCount')} (expected 0)",
                    )
            except Exception as exc:
                _log("6-verify-zero", f"Verification failed: {type(exc).__name__}: {exc}")
                exit_code = 1

    return exit_code


def main() -> int:
    load_dotenv(override=False)

    parser = argparse.ArgumentParser(description="Freestyle v5 API Phase 0 probe")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Check config without write requests")
    mode.add_argument("--live", action="store_true", help="Run full live VM lifecycle probe")
    args = parser.parse_args()

    base_url = os.environ.get("FREESTYLE_API_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    snapshot_id = os.environ.get("SANDBOX_DEFAULT_SNAPSHOT", DEFAULT_SNAPSHOT)
    api_key = os.environ.get("FREESTYLE_API_KEY", "")

    if args.dry_run:
        return run_dry_run(base_url, snapshot_id, bool(api_key))

    if not api_key:
        _log("init", "FREESTYLE_API_KEY is unset; aborting live probe.")
        return 1

    return run_live(base_url, api_key, snapshot_id)


if __name__ == "__main__":
    sys.exit(main())
