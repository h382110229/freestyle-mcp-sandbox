"""High-level SandboxRunner with quota guards and guaranteed finally cleanup."""

from __future__ import annotations

import re
import shlex
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .artifacts import pull_file
from .client import ExecResult, FreestyleClient, NetworkMode
from .config import MANAGED_BY_LABEL, SandboxConfig
from .exceptions import ConfigurationError, QuotaGuardError

OnExitMode = Literal["delete", "pause"]
_LABEL_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_SLUG_INVALID_RE = re.compile(r"[^a-z0-9-]+")


def _validate_label_segment(value: str, field_name: str) -> str:
    cleaned = (value or "").strip()
    if not cleaned or ".." in cleaned or not _LABEL_SEGMENT_RE.match(cleaned):
        raise ConfigurationError(
            f"Invalid {field_name} {value!r}; use 1-63 chars matching [A-Za-z0-9._-]."
        )
    return cleaned


def _make_slug(agent: str, task_id: str) -> str:
    raw = f"sbx-{agent}-{task_id}".lower()
    normalized = _SLUG_INVALID_RE.sub("-", raw).strip("-")
    if len(normalized) > 63:
        normalized = normalized[:63].rstrip("-")
    return normalized or f"sbx-{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class SandboxRunResult:
    """Structured outcome of a managed SandboxRunner execution."""

    vm_id: str
    slug: str
    agent: str
    task_id: str
    workdir: str
    snapshot_id: str
    network: NetworkMode
    on_exit: OnExitMode
    exec_result: ExecResult
    pulled_files: list[dict[str, Any]] = field(default_factory=list)
    cleanup_action: str = "none"
    cleanup_ok: bool = True
    cleanup_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "vm_id": self.vm_id,
            "slug": self.slug,
            "agent": self.agent,
            "task_id": self.task_id,
            "workdir": self.workdir,
            "snapshot_id": self.snapshot_id,
            "network": self.network,
            "on_exit": self.on_exit,
            "exec": self.exec_result.to_dict(),
            "pulled_files": self.pulled_files,
            "cleanup": {
                "action": self.cleanup_action,
                "ok": self.cleanup_ok,
                "error": self.cleanup_error,
            },
        }


class SandboxRunner:
    """Runs isolated commands in ephemeral Freestyle VMs with hard cost guardrails."""

    def __init__(self, client: FreestyleClient, config: SandboxConfig | None = None) -> None:
        self.client = client
        self.config = config or client.config

    def check_concurrency_quota(self) -> dict[str, int]:
        """Raise QuotaGuardError if runningCount + startingCount >= max_concurrent_vms."""
        inventory = self.client.list_vms()
        running = int(inventory.get("runningCount") or 0)
        starting = int(inventory.get("startingCount") or 0)
        active = running + starting
        limit = self.config.max_concurrent_vms
        if active >= limit:
            raise QuotaGuardError(
                f"Active VM count ({running} running + {starting} starting = {active}) "
                f"reached guardrail limit ({limit}). Clean up or pause existing VMs first."
            )
        return {"running": running, "starting": starting, "active": active, "limit": limit}

    def run(
        self,
        command: str,
        *,
        agent: str = "default",
        task_id: str | None = None,
        snapshot_id: str | None = None,
        network: NetworkMode = "public",
        max_minutes: int | None = None,
        idle_timeout_seconds: int | None = None,
        timeout_seconds: float = 300.0,
        env: dict[str, str] | None = None,
        linux_user: str | None = None,
        on_exit: OnExitMode = "delete",
        pull_files: list[tuple[str, str | Path]] | None = None,
    ) -> SandboxRunResult:
        if on_exit not in ("delete", "pause"):
            raise ConfigurationError(f"Invalid on_exit {on_exit!r}. Expected 'delete' or 'pause'.")

        clean_agent = _validate_label_segment(agent, "agent")
        raw_task_id = task_id or f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
        clean_task_id = _validate_label_segment(raw_task_id, "task_id")

        resolved_snapshot = (snapshot_id or self.config.default_snapshot).strip()
        resolved_max_minutes = self.config.max_minutes if max_minutes is None else int(max_minutes)
        if resolved_max_minutes < 1:
            raise ConfigurationError("max_minutes must be >= 1.")
        resolved_idle = (
            self.config.idle_timeout_seconds
            if idle_timeout_seconds is None
            else int(idle_timeout_seconds)
        )

        # Enforce concurrency quota guardrail BEFORE creating any VM.
        self.check_concurrency_quota()

        slug = _make_slug(clean_agent, clean_task_id)
        metadata = {
            "managed_by": MANAGED_BY_LABEL,
            "agent": clean_agent,
            "task_id": clean_task_id,
        }
        vm = self.client.create_vm(
            snapshot_id=resolved_snapshot,
            network=network,
            slug=slug,
            metadata=metadata,
            max_run_seconds=resolved_max_minutes * 60,
            idle_timeout_seconds=resolved_idle,
        )
        vm_id = str(vm["id"])
        workdir = f"/workspace/{clean_agent}/{clean_task_id}"
        pulled: list[dict[str, Any]] = []
        cleanup_action = on_exit
        cleanup_ok = False
        cleanup_error: str | None = None
        exec_result: ExecResult | None = None

        try:
            if vm.get("state") != "running":
                self.client._wait_for_state(vm_id, "running", timeout_secs=60.0)

            q_workdir = shlex.quote(workdir)
            wrapped_cmd = (
                f"(mkdir -p {q_workdir} 2>/dev/null || "
                f'(sudo mkdir -p {q_workdir} && sudo chown -R "$(id -u):$(id -g)" /workspace)) '
                f"&& cd {q_workdir} && {command}"
            )
            exec_result = self.client.exec_command(
                vm_id,
                wrapped_cmd,
                timeout_seconds=timeout_seconds,
                env=env,
                linux_user=linux_user,
            )

            for remote_path, local_path in pull_files or []:
                pulled.append(pull_file(self.client, vm_id, remote_path, local_path))
        finally:
            try:
                if on_exit == "delete":
                    self.client.delete_vm(vm_id)
                else:
                    # Flush guest page cache so paused-state fs/read sees newly written files.
                    try:
                        self.client.exec_command(vm_id, "sync", timeout_seconds=10.0)
                    except Exception:
                        pass
                    self.client.pause_vm(vm_id)
                cleanup_ok = True
            except Exception as exc:
                cleanup_ok = False
                cleanup_error = f"{type(exc).__name__}: {exc}"

        assert exec_result is not None
        return SandboxRunResult(
            vm_id=vm_id,
            slug=slug,
            agent=clean_agent,
            task_id=clean_task_id,
            workdir=workdir,
            snapshot_id=resolved_snapshot,
            network=network,
            on_exit=on_exit,
            exec_result=exec_result,
            pulled_files=pulled,
            cleanup_action=cleanup_action,
            cleanup_ok=cleanup_ok,
            cleanup_error=cleanup_error,
        )

    def cleanup_managed_vms(
        self,
        *,
        apply: bool = False,
        include_paused: bool = False,
    ) -> dict[str, Any]:
        """Inventory (dry-run by default) or delete VMs managed by this project."""
        inventory = self.client.list_vms()
        vms = inventory.get("vms") or []
        target_states = {"running", "starting", "pausing"}
        if include_paused:
            target_states.update({"paused", "stopped"})

        candidates: list[dict[str, Any]] = []
        skipped_unmanaged = 0
        for vm in vms:
            meta = vm.get("metadata") or {}
            if meta.get("managed_by") != MANAGED_BY_LABEL:
                skipped_unmanaged += 1
                continue
            state = vm.get("state")
            if state in target_states:
                candidates.append(
                    {
                        "id": vm.get("id"),
                        "slug": vm.get("slug"),
                        "state": state,
                        "metadata": meta,
                    }
                )

        deleted_ids: list[str] = []
        errors: list[dict[str, str]] = []
        if apply:
            for item in candidates:
                vm_id = str(item["id"])
                try:
                    self.client.delete_vm(vm_id)
                    deleted_ids.append(vm_id)
                except Exception as exc:
                    errors.append({"id": vm_id, "error": f"{type(exc).__name__}: {exc}"})

        return {
            "apply": apply,
            "include_paused": include_paused,
            "managed_by": MANAGED_BY_LABEL,
            "candidate_count": len(candidates),
            "candidates": candidates,
            "skipped_unmanaged_count": skipped_unmanaged,
            "deleted_ids": deleted_ids,
            "errors": errors,
        }
