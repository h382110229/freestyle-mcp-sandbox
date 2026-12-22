"""Artifact retrieval and strict rclone copy helpers."""

from __future__ import annotations

import re
import secrets
import shlex
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .exceptions import ArtifactSecurityError, ConfigurationError, SandboxError

if TYPE_CHECKING:
    from .client import FreestyleClient

ALLOWED_RCLONE_OPERATION = "copy"
FORBIDDEN_RCLONE_OPERATIONS = frozenset(
    {"sync", "purge", "delete", "deletefile", "move", "moveto", "rmdir", "rmdirs"}
)

TEMP_RCLONE_CONF_PREFIX = "/tmp/.freestyle-rclone-"
TEMP_RCLONE_CONF_SUFFIX = ".conf"
DEFAULT_RCLONE_INSTALL_TIMEOUT = 180.0

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")
_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{5,128}$")
_SAFE_PATH_RE = re.compile(r"^/?[A-Za-z0-9._/@-]+$")

_BEARER_SECRET_RE = re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+|bearer\s+)[^\s\"',;]+")
_SSH_SECRET_RE = re.compile(r"(ssh\s+[A-Za-z0-9._+-]+:)[^@\s\"']+@")
_RCLONE_KV_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:access_token|refresh_token|client_secret|id_token|rclone_conf_base64)["\']?'
    r"\s*[:=]\s*)"
    r'(?:"[^"]*"|\'[^\']*\'|[^\s,}\]]+)'
)
_RCLONE_INI_TOKEN_RE = re.compile(r"(?im)^(\s*token\s*=\s*)\{[^\n]*\}")
_RCLONE_INI_SECRET_RE = re.compile(r"(?im)^(\s*(?:client_secret|pass)\s*=\s*)[^\n]+")


def redact_rclone_secrets(
    text: str,
    *,
    api_key: str | None = None,
    rclone_conf_bytes: bytes | None = None,
    rclone_conf_base64: str | None = None,
) -> str:
    """Redact API keys, tokens, and rclone config secrets from text."""
    result = text or ""
    if api_key and api_key.strip():
        result = result.replace(api_key.strip(), "***REDACTED***")
    if rclone_conf_base64 and rclone_conf_base64.strip():
        raw_b64 = rclone_conf_base64.strip()
        if raw_b64 in result:
            result = result.replace(raw_b64, "***REDACTED***")
    if rclone_conf_bytes:
        try:
            decoded_conf = rclone_conf_bytes.decode("utf-8", errors="ignore").strip()
        except Exception:
            decoded_conf = ""
        if decoded_conf and decoded_conf in result:
            result = result.replace(decoded_conf, "***REDACTED***")
        for line in decoded_conf.splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                key_l = key.strip().lower()
                val_s = val.strip()
                if val_s and key_l in (
                    "token",
                    "access_token",
                    "refresh_token",
                    "client_secret",
                    "pass",
                ):
                    result = result.replace(val_s, "***REDACTED***")

    result = _BEARER_SECRET_RE.sub(r"\1***REDACTED***", result)
    result = _SSH_SECRET_RE.sub(r"\1***REDACTED***@", result)
    result = _RCLONE_INI_TOKEN_RE.sub(r"\1***REDACTED***", result)
    result = _RCLONE_INI_SECRET_RE.sub(r"\1***REDACTED***", result)
    result = _RCLONE_KV_SECRET_RE.sub(r"\1***REDACTED***", result)
    return result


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


def _validate_config_path(config_path: str) -> str:
    if not config_path or not config_path.strip():
        raise ArtifactSecurityError("config_path cannot be empty.")
    cleaned = config_path.strip()
    _check_no_traversal(cleaned, "config_path")
    if not _SAFE_PATH_RE.match(cleaned):
        raise ArtifactSecurityError(f"config_path contains unsafe characters: {cleaned!r}.")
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
    config_path: str | None = None,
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
    if config_path is not None:
        clean_config_path = _validate_config_path(config_path)
        cmd.extend(["--config", clean_config_path])
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def ensure_rclone_installed(
    client: FreestyleClient,
    vm_id: str,
    timeout_seconds: float = DEFAULT_RCLONE_INSTALL_TIMEOUT,
) -> bool:
    """Ensure `rclone` is installed inside the VM.

    Returns `False` if `rclone` was already present, or `True` if installed now.
    Raises `SandboxError` if installation or version verification fails.
    """
    check_res = client.exec_command(
        vm_id,
        "command -v rclone >/dev/null 2>&1",
        timeout_seconds=min(timeout_seconds, 30.0),
    )
    if check_res.status_code == 0:
        return False

    install_cmd = (
        "sudo apt-get update -qq && "
        "DEBIAN_FRONTEND=noninteractive sudo apt-get install -y -qq rclone && "
        "rclone version"
    )
    install_res = client.exec_command(
        vm_id,
        install_cmd,
        timeout_seconds=timeout_seconds,
    )
    if install_res.status_code != 0:
        api_key = getattr(getattr(client, "config", None), "api_key", None)
        stderr_preview = redact_rclone_secrets(
            (install_res.stderr or install_res.stdout or "").strip(),
            api_key=api_key,
        )[:300]
        raise SandboxError(
            f"Failed to install rclone in VM {vm_id} (status={install_res.status_code}): "
            f"{stderr_preview}",
            code="RCLONE_INSTALL_FAILED",
        )
    return True


def _generate_temp_rclone_conf_path() -> str:
    return f"{TEMP_RCLONE_CONF_PREFIX}{secrets.token_hex(8)}{TEMP_RCLONE_CONF_SUFFIX}"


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
    rclone_conf_bytes: bytes | None = None,
    auto_install_rclone: bool = True,
) -> dict[str, Any]:
    """Validate and optionally execute an `rclone copy` upload.

    When `dry_run=True`, returns the validated command and destination without
    executing anything, installing `rclone`, or requiring credentials.

    When `client` and `vm_id` are supplied with `dry_run=False`:
    1. Requires `rclone_conf_bytes` (injected strictly via Files API `write_file`,
       never placed on the shell command line).
    2. Optionally installs `rclone` inside the VM via `ensure_rclone_installed`.
    3. Writes config to a random `/tmp/.freestyle-rclone-<16hex>.conf`, applies
       `chmod 600`, executes `rclone copy --config ...`, and always removes the
       temp file in a `finally` block.
    """
    base_cmd = build_rclone_copy_command(
        source_dir=source_dir,
        remote=remote,
        base_path=base_path,
        agent=agent,
        task_id=task_id,
        root_folder_id=root_folder_id,
        operation=operation,
        dry_run=dry_run,
    )
    destination = base_cmd[3]

    if dry_run:
        return {
            "executed": False,
            "dry_run": True,
            "vm_id": vm_id,
            "destination": destination,
            "command": base_cmd,
        }

    if client is not None and vm_id:
        if not rclone_conf_bytes or not rclone_conf_bytes.strip():
            raise ConfigurationError(
                "rclone_conf_bytes is required for VM direct upload. "
                "Set RCLONE_CONF_BASE64 or RCLONE_CONF_PATH (or pass --rclone-conf-path)."
            )

        cfg = getattr(client, "config", None)
        api_key = getattr(cfg, "api_key", None)
        conf_b64 = getattr(cfg, "rclone_conf_base64", None)

        rclone_installed_now = False
        if auto_install_rclone:
            rclone_installed_now = ensure_rclone_installed(client, vm_id)

        tmp_conf = _generate_temp_rclone_conf_path()
        cmd = build_rclone_copy_command(
            source_dir=source_dir,
            remote=remote,
            base_path=base_path,
            agent=agent,
            task_id=task_id,
            root_folder_id=root_folder_id,
            operation=operation,
            dry_run=False,
            config_path=tmp_conf,
        )
        shell_cmd = f"chmod 600 {shlex.quote(tmp_conf)} && {shlex.join(cmd)}"
        config_cleaned = False

        try:
            # Security invariant: write raw config bytes via Files API only, never via shell.
            client.write_file(vm_id, tmp_conf, rclone_conf_bytes)
            res = client.exec_command(vm_id, shell_cmd, timeout_seconds=timeout_seconds)
        finally:
            try:
                quoted_tmp = shlex.quote(tmp_conf)
                clean_res = client.exec_command(
                    vm_id,
                    f"rm -f {quoted_tmp} && test ! -e {quoted_tmp}",
                    timeout_seconds=30.0,
                )
                config_cleaned = clean_res.status_code == 0
            except Exception:
                config_cleaned = False

        return {
            "executed": True,
            "dry_run": False,
            "vm_id": vm_id,
            "destination": destination,
            "command": cmd,
            "config_path": tmp_conf,
            "rclone_installed_now": rclone_installed_now,
            "config_cleaned": config_cleaned,
            "status_code": res.status_code,
            "stdout": redact_rclone_secrets(
                res.stdout,
                api_key=api_key,
                rclone_conf_bytes=rclone_conf_bytes,
                rclone_conf_base64=conf_b64,
            ),
            "stderr": redact_rclone_secrets(
                res.stderr,
                api_key=api_key,
                rclone_conf_bytes=rclone_conf_bytes,
                rclone_conf_base64=conf_b64,
            ),
        }

    proc = subprocess.run(
        base_cmd,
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
        "command": base_cmd,
        "status_code": proc.returncode,
        "stdout": redact_rclone_secrets(proc.stdout, rclone_conf_bytes=rclone_conf_bytes),
        "stderr": redact_rclone_secrets(proc.stderr, rclone_conf_bytes=rclone_conf_bytes),
    }
