"""Artifact retrieval and strict rclone copy helpers."""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .exceptions import ArtifactSecurityError

if TYPE_CHECKING:
    from .client import FreestyleClient

ALLOWED_RCLONE_OPERATION = "copy"
FORBIDDEN_RCLONE_OPERATIONS = frozenset(
    {"sync", "purge", "delete", "deletefile", "move", "moveto", "rmdir", "rmdirs"}
)

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{5,128}$")
_SAFE_PATH_RE = re.compile(r"^/?[A-Za-z0-9._/@-]+$")


def _check_no_traversal(value: str, field_name: str) -> None:
    if "\x00" in value or "\\" in value:
        raise ArtifactSecurityError(f"{field_name} contains forbidden characters.")
    parts = [p for p in value.split("/") if p != ""]
    if any(part in (".", "..") for part in parts):
        raise ArtifactSecurityError(f"{field_name} must not contain path traversal segments.")


def _validate_segment(value: str, field_name: str) -> str:
    if not value or not value.strip():
        raise ArtifactSecurityError(f"{field_name} cannot be empty.")
    cleaned = value.strip()
    _check_no_traversal(cleaned, field_name)
    if "/" in cleaned or not _SAFE_SEGMENT_RE.match(cleaned):
        raise ArtifactSecurityError(
            f"{field_name} must match {_SAFE_SEGMENT_RE.pattern!r} (got {cleaned!r})."
        )
    return cleaned


def _validate_source_dir(source_dir: str) -> str:
    if not source_dir or not source_dir.strip():
        raise ArtifactSecurityError("source_dir cannot be empty.")
    cleaned = source_dir.strip()
    _check_no_traversal(cleaned, "source_dir")
    if not _SAFE_PATH_RE.match(cleaned):
        raise ArtifactSecurityError(f"source_dir contains unsafe characters: {cleaned!r}.")
    return cleaned


def _validate_base_path(base_path: str) -> str:
    if not base_path or not base_path.strip():
        raise ArtifactSecurityError("base_path cannot be empty.")
    cleaned = base_path.strip().strip("/")
    _check_no_traversal(cleaned, "base_path")
    if not cleaned:
        raise ArtifactSecurityError("base_path must contain at least one path segment.")
    for segment in cleaned.split("/"):
        if not _SAFE_SEGMENT_RE.match(segment):
            raise ArtifactSecurityError(f"Invalid base_path segment: {segment!r}.")
    return cleaned


def _validate_remote(remote: str) -> str:
    if not remote or not remote.strip():
        raise ArtifactSecurityError("remote cannot be empty.")
    cleaned = remote.strip().rstrip(":")
    if not _SAFE_REMOTE_RE.match(cleaned):
        raise ArtifactSecurityError(f"Invalid rclone remote name: {cleaned!r}.")
    return cleaned


def _validate_root_folder_id(root_folder_id: str | None) -> str:
    if not root_folder_id or not root_folder_id.strip():
        raise ArtifactSecurityError(
            "root_folder_id (--drive-root-folder-id) is required for rclone copy."
        )
    cleaned = root_folder_id.strip()
    if not _SAFE_FOLDER_ID_RE.match(cleaned):
        raise ArtifactSecurityError(f"Invalid root_folder_id format: {cleaned!r}.")
    return cleaned


def pull_file(
    client: FreestyleClient,
    vm_id: str,
    remote_path: str,
    local_path: str | Path,
) -> dict[str, Any]:
    """Pull a lightweight artifact from a VM via the v5 Files API.

    Works on running VMs and, per Phase 0 live verification, also succeeded on a
    paused VM without explicit /start.
    """
    if not remote_path or not remote_path.startswith("/"):
        raise ArtifactSecurityError("remote_path must be an absolute path inside the VM.")
    _check_no_traversal(remote_path, "remote_path")

    data = client.read_file(vm_id, remote_path)
    target = Path(local_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)

    return {
        "vm_id": vm_id,
        "remote_path": remote_path,
        "local_path": str(target),
        "bytes_written": len(data),
    }


def build_rclone_copy_command(
    *,
    source_dir: str,
    remote: str = "gdrive",
    base_path: str = "freestyle-sandbox",
    agent: str,
    task_id: str,
    root_folder_id: str | None,
    operation: str = ALLOWED_RCLONE_OPERATION,
    dry_run: bool = False,
) -> list[str]:
    """Build a strictly validated `rclone copy` argv list.

    Hard security rules:
    - Only `copy` is permitted; `sync`, `purge`, `delete`, etc. raise ArtifactSecurityError.
    - `--drive-root-folder-id` is mandatory.
    - Destination is strictly `<remote>:<base>/<agent>/<task_id>/`.
    """
    op = (operation or "").strip().lower()
    if op in FORBIDDEN_RCLONE_OPERATIONS or op != ALLOWED_RCLONE_OPERATION:
        raise ArtifactSecurityError(
            f"Forbidden rclone operation {operation!r}. Only 'copy' is allowed."
        )

    clean_source = _validate_source_dir(source_dir)
    clean_remote = _validate_remote(remote)
    clean_base = _validate_base_path(base_path)
    clean_agent = _validate_segment(agent, "agent")
    clean_task_id = _validate_segment(task_id, "task_id")
    clean_folder_id = _validate_root_folder_id(root_folder_id)

    destination = f"{clean_remote}:{clean_base}/{clean_agent}/{clean_task_id}/"
    cmd = [
        "rclone",
        ALLOWED_RCLONE_OPERATION,
        clean_source,
        destination,
        "--drive-root-folder-id",
        clean_folder_id,
    ]
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def upload_artifacts_rclone(
    *,
    source_dir: str,
    agent: str,
    task_id: str,
    root_folder_id: str | None,
    remote: str = "gdrive",
    base_path: str = "freestyle-sandbox",
    operation: str = ALLOWED_RCLONE_OPERATION,
    dry_run: bool = False,
    client: FreestyleClient | None = None,
    vm_id: str | None = None,
    timeout_seconds: float = 300.0,
) -> dict[str, Any]:
    """Validate and optionally execute an `rclone copy` upload.

    When `dry_run=True`, returns the validated command and destination without
    executing anything. When `client` and `vm_id` are supplied, executes inside
    the VM via `exec-await`. Otherwise executes locally with `shell=False`.
    """
    cmd = build_rclone_copy_command(
        source_dir=source_dir,
        remote=remote,
        base_path=base_path,
        agent=agent,
        task_id=task_id,
        root_folder_id=root_folder_id,
        operation=operation,
        dry_run=dry_run,
    )
    destination = cmd[3]

    if dry_run:
        return {
            "executed": False,
            "dry_run": True,
            "vm_id": vm_id,
            "destination": destination,
            "command": cmd,
        }

    if client is not None and vm_id:
        res = client.exec_command(vm_id, shlex.join(cmd), timeout_seconds=timeout_seconds)
        return {
            "executed": True,
            "dry_run": False,
            "vm_id": vm_id,
            "destination": destination,
            "command": cmd,
            "status_code": res.status_code,
            "stdout": res.stdout,
            "stderr": res.stderr,
        }

    proc = subprocess.run(
        cmd,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    return {
        "executed": True,
        "dry_run": False,
        "vm_id": None,
        "destination": destination,
        "command": cmd,
        "status_code": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
    }
