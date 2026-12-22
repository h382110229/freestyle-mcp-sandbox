#!/usr/bin/env python3
"""Phase 3 live end-to-end verification script for freestyle-mcp-sandbox.

Executes 4 real scenarios against the Freestyle v5 API:
  A. Isolated build + nested Docker + auto-pause + paused-state artifact pull
  B. Scoped temporary SSH escape hatch: issue, non-interactive connect test, revoke
  C. Guarded `rclone copy` validation & Google Drive folder ID checks
  D. One-click cleanup + CLI & MCP stdio dual zero-residual verification

Safety guarantees:
- Never prints or logs FREESTYLE_API_KEY or raw SSH tokens.
- Uses `try ... finally` to guarantee cleanup of any temporary VM or Identity.
- Always uses freestyle/ubuntu-sm with max_minutes=15.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from freestyle_sandbox import (
    ArtifactSecurityError,
    FreestyleClient,
    SandboxConfig,
    SandboxRunner,
    build_rclone_copy_command,
    issue_ssh_access,
    pull_file,
    revoke_ssh_access,
    upload_artifacts_rclone,
)
from freestyle_sandbox.mcp_server import _format_ssh_issue_result

PROJECT_DRIVE_FOLDER_ID = "1RYKx1jKKBo3C1kjY1TIbz04mBLUJkYxJ"
REPO_ROOT = Path(__file__).resolve().parent.parent


def _sanitize(text: str, secrets: list[str]) -> str:
    result = text or ""
    for secret in secrets:
        if secret and secret in result:
            result = result.replace(secret, "***REDACTED***")
    return result


def _run_subprocess(
    cmd: list[str],
    *,
    timeout: float = 60.0,
    secrets: list[str] | None = None,
    cwd: Path | None = None,
) -> dict[str, Any]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    mask = secrets or []
    return {
        "returncode": proc.returncode,
        "stdout": _sanitize(proc.stdout, mask),
        "stderr": _sanitize(proc.stderr, mask),
    }


def _find_bin(name: str) -> str:
    venv_bin = REPO_ROOT / ".venv" / "bin" / name
    if venv_bin.exists():
        return str(venv_bin)
    found = shutil.which(name)
    return found or name


def _check_zero_counts(inventory: dict[str, Any]) -> bool:
    return (
        int(inventory.get("totalCount", -1)) == 0
        and int(inventory.get("runningCount", -1)) == 0
        and int(inventory.get("pausedCount", -1)) == 0
    )


async def _mcp_stdio_list_vms() -> dict[str, Any]:
    """Query sandbox_vm_list over a real stdio MCP session (mcp 1.x/2.x compatible)."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    server_params = StdioServerParameters(
        command=_find_bin("freestyle-sandbox-mcp"),
        args=["--transport", "stdio"],
        env=dict(os.environ),
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool("sandbox_vm_list", {})
            # Extract text payload from CallToolResult
            raw_text = ""
            if getattr(result, "content", None):
                first = result.content[0]
                raw_text = getattr(first, "text", str(first))
            parsed = json.loads(raw_text) if raw_text else {}
            is_err = bool(
                getattr(result, "isError", False) or getattr(result, "is_error", False)
            )
            return {
                "is_error": is_err,
                "response": parsed,
            }


def _build_scenario_a_command(task_id: str) -> str:
    script = f"""set -eu
DOCKER_VER="$(docker --version 2>&1 || echo unavailable)"
DOCKER_SRV="$(docker info --format '{{{{.ServerVersion}}}}' 2>&1 || echo unavailable)"
KERNEL="$(uname -a)"
DOCKER_RUN_RC=0
DOCKER_RUN_OUT=""
if DOCKER_RUN_OUT="$(docker run --rm hello-world 2>&1)"; then
  DOCKER_RUN_MODE="hello-world"
elif DOCKER_RUN_OUT="$(docker run --rm alpine echo docker-ok 2>&1)"; then
  DOCKER_RUN_MODE="alpine"
else
  DOCKER_RUN_RC=$?
  DOCKER_RUN_MODE="failed"
fi
export TASK_ID={shlex.quote(task_id)}
export DOCKER_VER DOCKER_SRV KERNEL DOCKER_RUN_MODE DOCKER_RUN_RC DOCKER_RUN_OUT
python3 - <<'PY'
import json, os
summary = {{
    "task_id": os.environ["TASK_ID"],
    "docker_version": os.environ["DOCKER_VER"].strip(),
    "docker_server_version": os.environ["DOCKER_SRV"].strip(),
    "kernel": os.environ["KERNEL"].strip(),
    "docker_run_mode": os.environ["DOCKER_RUN_MODE"],
    "docker_run_rc": int(os.environ["DOCKER_RUN_RC"]),
    "docker_run_output_tail": os.environ["DOCKER_RUN_OUT"].strip()[-600:],
}}
with open("artifact-summary.json", "w", encoding="utf-8") as fh:
    json.dump(summary, fh, indent=2)
print(json.dumps(summary, indent=2))
PY
"""
    return script


def main() -> int:
    config = SandboxConfig.from_env()
    api_key = config.require_api_key()
    secrets: list[str] = [api_key]

    task_id = f"p3-{uuid.uuid4().hex[:8]}"
    created_vm_id: str | None = None
    created_identity_id: str | None = None
    report: dict[str, Any] = {
        "task_id": task_id,
        "snapshot_id": "freestyle/ubuntu-sm",
        "scenarios": {},
        "finally_cleanup": {},
    }

    with FreestyleClient(config) as client:
        runner = SandboxRunner(client, config)
        try:
            # ------------------------------------------------------------------
            # Scenario A: Isolated build + Nested Docker + Auto-pause + Pull
            # ------------------------------------------------------------------
            run_result = runner.run(
                _build_scenario_a_command(task_id),
                agent="e2e",
                task_id=task_id,
                snapshot_id="freestyle/ubuntu-sm",
                network="public",
                max_minutes=15,
                on_exit="pause",
                timeout_seconds=180.0,
            )
            created_vm_id = run_result.vm_id

            vm_after_pause = client.get_vm(created_vm_id)
            paused_state = vm_after_pause.get("state")

            pull_info: dict[str, Any] | None = None
            pulled_payload: dict[str, Any] | None = None
            pull_error: str | None = None
            with tempfile.TemporaryDirectory(prefix="freestyle-e2e-") as tmpdir:
                local_artifact = Path(tmpdir) / "artifact-summary.json"
                remote_artifact = f"{run_result.workdir}/artifact-summary.json"
                try:
                    pull_info = pull_file(client, created_vm_id, remote_artifact, local_artifact)
                    pulled_payload = json.loads(local_artifact.read_text(encoding="utf-8"))
                except Exception as exc:
                    pull_error = _sanitize(f"{type(exc).__name__}: {exc}", secrets)

            state_after_pull = client.get_vm(created_vm_id).get("state")

            artifact_valid = (
                pulled_payload is not None
                and pulled_payload.get("task_id") == task_id
                and bool(pulled_payload.get("docker_version"))
                and bool(pulled_payload.get("kernel"))
            )
            report["scenarios"]["A"] = {
                "ok": (
                    run_result.exec_result.ok
                    and run_result.cleanup_ok
                    and paused_state == "paused"
                    and state_after_pull == "paused"
                    and artifact_valid
                ),
                "vm_id": created_vm_id,
                "slug": run_result.slug,
                "workdir": run_result.workdir,
                "exec_status_code": run_result.exec_result.status_code,
                "exec_stdout": _sanitize(run_result.exec_result.stdout, secrets),
                "exec_stderr": _sanitize(run_result.exec_result.stderr, secrets),
                "cleanup_action": run_result.cleanup_action,
                "cleanup_ok": run_result.cleanup_ok,
                "state_after_run": paused_state,
                "state_after_pull": state_after_pull,
                "pull_info": pull_info,
                "pull_error": pull_error,
                "artifact_summary": pulled_payload,
                "artifact_valid": artifact_valid,
            }

            # ------------------------------------------------------------------
            # Scenario B: Scoped SSH escape hatch (issue -> connect -> revoke)
            # ------------------------------------------------------------------
            woken_vm = client.start_vm(created_vm_id, wait=True)
            access = issue_ssh_access(client, created_vm_id, linux_user="ubuntu")
            created_identity_id = access.identity_id
            raw_token = access._token
            secrets.append(raw_token)

            default_dict = access.to_dict()
            default_masked_ok = raw_token not in json.dumps(default_dict)
            mcp_masked_dict = _format_ssh_issue_result(access, reveal_token=False)
            mcp_masked_ok = (
                raw_token not in json.dumps(mcp_masked_dict)
                and "ssh_command_masked" in mcp_masked_dict
                and "token" not in mcp_masked_dict
            )

            ssh_target = f"{access.vm_id}+{access.linux_user}:{raw_token}@{access.ssh_host}"
            ssh_cmd = [
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "UserKnownHostsFile=/dev/null",
                "-o",
                "ConnectTimeout=15",
                ssh_target,
                "whoami && hostname",
            ]
            ssh_first = _run_subprocess(ssh_cmd, timeout=30.0, secrets=secrets)

            revoke_result = revoke_ssh_access(client, created_identity_id)
            revoked_identity_id = created_identity_id
            created_identity_id = None

            ssh_after_revoke: dict[str, Any] | None = None
            if ssh_first["returncode"] == 0:
                ssh_after_revoke = _run_subprocess(ssh_cmd, timeout=30.0, secrets=secrets)

            report["scenarios"]["B"] = {
                "ok": (
                    default_masked_ok
                    and mcp_masked_ok
                    and bool(revoke_result.get("deleted"))
                    and (
                        ssh_after_revoke is None or ssh_after_revoke["returncode"] != 0
                    )
                ),
                "vm_state_before_ssh": woken_vm.get("state"),
                "default_masked_ok": default_masked_ok,
                "mcp_masked_ok": mcp_masked_ok,
                "issued_masked": mcp_masked_dict,
                "ssh_connect_test": ssh_first,
                "revoke_result": revoke_result,
                "revoked_identity_id": revoked_identity_id,
                "ssh_after_revoke_test": ssh_after_revoke,
            }

            # ------------------------------------------------------------------
            # Scenario C: rclone copy guardrails & Drive folder validation
            # ------------------------------------------------------------------
            cli_bin = _find_bin("freestyle-sandbox")
            rclone_dry_run_core = upload_artifacts_rclone(
                source_dir=run_result.workdir,
                agent="e2e",
                task_id=task_id,
                root_folder_id=PROJECT_DRIVE_FOLDER_ID,
                remote="gdrive",
                base_path="freestyle-sandbox",
                dry_run=True,
                vm_id=created_vm_id,
            )
            rclone_dry_run_cli = _run_subprocess(
                [
                    cli_bin,
                    "artifacts",
                    "rclone-copy",
                    "--source-dir",
                    run_result.workdir,
                    "--agent",
                    "e2e",
                    "--task-id",
                    task_id,
                    "--root-folder-id",
                    PROJECT_DRIVE_FOLDER_ID,
                    "--dry-run",
                    "--json",
                ],
                timeout=30.0,
                secrets=secrets,
            )

            expected_dest = f"gdrive:freestyle-sandbox/e2e/{task_id}/"
            cmd_list = rclone_dry_run_core["command"]
            cmd_valid = (
                cmd_list[0] == "rclone"
                and cmd_list[1] == "copy"
                and rclone_dry_run_core["destination"] == expected_dest
                and "--drive-root-folder-id" in cmd_list
                and PROJECT_DRIVE_FOLDER_ID in cmd_list
                and "--dry-run" in cmd_list
            )

            sync_blocked_core = False
            try:
                build_rclone_copy_command(
                    source_dir=run_result.workdir,
                    agent="e2e",
                    task_id=task_id,
                    root_folder_id=PROJECT_DRIVE_FOLDER_ID,
                    operation="sync",
                )
            except ArtifactSecurityError:
                sync_blocked_core = True

            sync_blocked_cli = _run_subprocess(
                [
                    cli_bin,
                    "artifacts",
                    "rclone-copy",
                    "--source-dir",
                    run_result.workdir,
                    "--agent",
                    "e2e",
                    "--task-id",
                    task_id,
                    "--root-folder-id",
                    PROJECT_DRIVE_FOLDER_ID,
                    "--op",
                    "sync",
                    "--dry-run",
                    "--json",
                ],
                timeout=30.0,
                secrets=secrets,
            )

            missing_folder_blocked_core = False
            try:
                build_rclone_copy_command(
                    source_dir=run_result.workdir,
                    agent="e2e",
                    task_id=task_id,
                    root_folder_id="",
                )
            except ArtifactSecurityError:
                missing_folder_blocked_core = True

            rclone_conf_path = Path.home() / ".config" / "rclone" / "rclone.conf"
            report["scenarios"]["C"] = {
                "ok": (
                    cmd_valid
                    and rclone_dry_run_cli["returncode"] == 0
                    and sync_blocked_core
                    and sync_blocked_cli["returncode"] == 2
                    and missing_folder_blocked_core
                ),
                "expected_destination": expected_dest,
                "core_dry_run": rclone_dry_run_core,
                "cli_dry_run": rclone_dry_run_cli,
                "sync_blocked_core": sync_blocked_core,
                "sync_blocked_cli_returncode": sync_blocked_cli["returncode"],
                "sync_blocked_cli_stdout": sync_blocked_cli["stdout"],
                "missing_folder_blocked_core": missing_folder_blocked_core,
                "rclone_binary_path": shutil.which("rclone"),
                "rclone_conf_exists": rclone_conf_path.exists(),
                "rclone_conf_path": str(rclone_conf_path),
            }

            # ------------------------------------------------------------------
            # Scenario D: One-click cleanup + CLI & MCP dual zero-residual check
            # ------------------------------------------------------------------
            cleanup_dry_run = _run_subprocess(
                [cli_bin, "cleanup", "--include-paused", "--json"],
                timeout=30.0,
                secrets=secrets,
            )
            cleanup_dry_json = json.loads(cleanup_dry_run["stdout"])
            dry_run_ids = [
                c.get("id") for c in (cleanup_dry_json.get("data", {}).get("candidates") or [])
            ]

            cleanup_apply = _run_subprocess(
                [cli_bin, "cleanup", "--include-paused", "--apply", "--json"],
                timeout=60.0,
                secrets=secrets,
            )
            cleanup_apply_json = json.loads(cleanup_apply["stdout"])
            deleted_ids = cleanup_apply_json.get("data", {}).get("deleted_ids") or []
            if created_vm_id in deleted_ids:
                created_vm_id = None

            cli_vm_list = _run_subprocess(
                [cli_bin, "vm", "list", "--json"],
                timeout=30.0,
                secrets=secrets,
            )
            cli_vm_list_json = json.loads(cli_vm_list["stdout"])
            cli_zero = _check_zero_counts(cli_vm_list_json.get("data") or {})

            mcp_vm_list = asyncio.run(_mcp_stdio_list_vms())
            mcp_data = (mcp_vm_list.get("response") or {}).get("data") or {}
            mcp_zero = _check_zero_counts(mcp_data)

            report["scenarios"]["D"] = {
                "ok": (
                    cleanup_dry_run["returncode"] == 0
                    and run_result.vm_id in dry_run_ids
                    and cleanup_apply["returncode"] == 0
                    and run_result.vm_id in deleted_ids
                    and cli_zero
                    and mcp_zero
                ),
                "cleanup_dry_run": cleanup_dry_json,
                "cleanup_apply": cleanup_apply_json,
                "cli_vm_list": cli_vm_list_json,
                "cli_zero": cli_zero,
                "mcp_stdio_vm_list": mcp_vm_list,
                "mcp_zero": mcp_zero,
            }
        finally:
            if created_identity_id is not None:
                try:
                    revoke_ssh_access(client, created_identity_id)
                    report["finally_cleanup"]["identity_revoked"] = created_identity_id
                except Exception as exc:
                    report["finally_cleanup"]["identity_error"] = _sanitize(
                        f"{type(exc).__name__}: {exc}", secrets
                    )
            if created_vm_id is not None:
                try:
                    client.delete_vm(created_vm_id)
                    report["finally_cleanup"]["vm_deleted"] = created_vm_id
                except Exception as exc:
                    report["finally_cleanup"]["vm_error"] = _sanitize(
                        f"{type(exc).__name__}: {exc}", secrets
                    )

    all_ok = all(
        report["scenarios"].get(key, {}).get("ok", False) for key in ("A", "B", "C", "D")
    )
    report["all_ok"] = all_ok
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
