"""JSON-first CLI entry point for freestyle-mcp-sandbox."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .artifacts import pull_file, redact_rclone_secrets, upload_artifacts_rclone
from .client import FreestyleClient
from .config import DEFAULT_SNAPSHOT, SandboxConfig, load_rclone_conf_bytes
from .exceptions import (
    ArtifactSecurityError,
    ConfigurationError,
    FreestyleApiError,
    QuotaGuardError,
    SandboxError,
    SandboxTimeoutError,
)
from .sandbox import SandboxRunner
from .ssh import issue_ssh_access, revoke_ssh_access

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_USAGE_OR_GUARD = 2
EXIT_TIMEOUT = 124


def _emit_ok(data: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"ok": True, "data": data}, indent=2, ensure_ascii=False))
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False))


def _emit_error(
    exc: Exception,
    *,
    as_json: bool,
    config: SandboxConfig | None = None,
) -> int:
    err_type = type(exc).__name__
    code = getattr(exc, "code", "ERROR")
    message = redact_rclone_secrets(
        str(exc),
        api_key=config.api_key if config else None,
        rclone_conf_base64=config.rclone_conf_base64 if config else None,
    )

    if isinstance(exc, SandboxTimeoutError):
        exit_code = EXIT_TIMEOUT
    elif isinstance(exc, (ConfigurationError, QuotaGuardError, ArtifactSecurityError)):
        exit_code = EXIT_USAGE_OR_GUARD
    elif isinstance(exc, (FreestyleApiError, SandboxError)):
        exit_code = EXIT_RUNTIME_ERROR
    else:
        exit_code = EXIT_RUNTIME_ERROR

    if as_json:
        payload = {
            "ok": False,
            "error": {
                "type": err_type,
                "code": code,
                "message": message,
            },
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"ERROR [{code}] {err_type}: {message}", file=sys.stderr)
    return exit_code


def _parse_pull_file_spec(spec: str) -> tuple[str, str]:
    if ":" not in spec:
        raise ConfigurationError(
            f"Invalid --pull-file value {spec!r}; expected '/remote/path:/local/path'."
        )
    remote_path, local_path = spec.split(":", 1)
    if not remote_path or not local_path:
        raise ConfigurationError(
            f"Invalid --pull-file value {spec!r}; both remote and local paths are required."
        )
    return remote_path, local_path


def _parse_env_items(items: list[str] | None) -> dict[str, str] | None:
    if not items:
        return None
    env: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ConfigurationError(f"Invalid --env entry {item!r}; expected KEY=VALUE.")
        key, val = item.split("=", 1)
        env[key] = val
    return env


def _build_parser() -> argparse.ArgumentParser:
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output machine-readable JSON envelope {ok, data|error}.",
    )

    parser = argparse.ArgumentParser(
        prog="freestyle-sandbox",
        description="On-demand isolated Linux VM sandbox powered by Freestyle v5 API.",
        parents=[json_parent],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser(
        "run",
        help="Run a command in an isolated ephemeral VM with automatic cleanup.",
        parents=[json_parent],
    )
    p_run.add_argument("--cmd", required=True, help="Shell command to execute inside the VM.")
    p_run.add_argument("--agent", default="default", help="Agent identifier for isolation path.")
    p_run.add_argument(
        "--task-id", default=None, help="Task identifier (auto-generated if omitted)."
    )
    p_run.add_argument(
        "--snapshot",
        default=None,
        help=f"VM snapshot ID (default: {DEFAULT_SNAPSHOT}).",
    )
    p_run.add_argument(
        "--network",
        choices=("public", "none"),
        default="public",
        help="Firewall outbound network mode.",
    )
    p_run.add_argument(
        "--max-minutes",
        type=int,
        default=None,
        help="Server-side maxRunSeconds = max_minutes * 60 (default: config/60).",
    )
    p_run.add_argument(
        "--idle-timeout",
        type=int,
        default=None,
        help="Server-side idleTimeoutSeconds (default: config/300).",
    )
    p_run.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Command execution timeout in seconds (default: 300).",
    )
    p_run.add_argument(
        "--on-exit",
        choices=("delete", "pause"),
        default="delete",
        help="Action guaranteed in finally block (default: delete).",
    )
    p_run.add_argument(
        "--pull-file",
        action="append",
        default=None,
        metavar="/REMOTE:/LOCAL",
        help="Pull a file from the VM before cleanup (repeatable).",
    )
    p_run.add_argument("--user", default=None, help="Guest Linux user for exec-await.")
    p_run.add_argument(
        "--env",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Environment variable for the command (repeatable).",
    )

    # vm
    p_vm = sub.add_parser("vm", help="Low-level VM lifecycle commands.", parents=[json_parent])
    vm_sub = p_vm.add_subparsers(dest="vm_action", required=True)

    vm_sub.add_parser("list", help="List VMs and state counts.", parents=[json_parent])

    p_vm_create = vm_sub.add_parser("create", help="Create a VM.", parents=[json_parent])
    p_vm_create.add_argument(
        "--snapshot", default=None, help=f"Snapshot ID (default: {DEFAULT_SNAPSHOT})."
    )
    p_vm_create.add_argument("--network", choices=("public", "none"), default="public")
    p_vm_create.add_argument("--slug", default=None)
    p_vm_create.add_argument("--max-minutes", type=int, default=None)
    p_vm_create.add_argument("--idle-timeout", type=int, default=None)

    p_vm_get = vm_sub.add_parser("get", help="Get VM details.", parents=[json_parent])
    p_vm_get.add_argument("vm_id")

    p_vm_exec = vm_sub.add_parser("exec", help="Execute command on a VM.", parents=[json_parent])
    p_vm_exec.add_argument("vm_id")
    p_vm_exec.add_argument("--cmd", required=True)
    p_vm_exec.add_argument("--timeout", type=float, default=30.0)
    p_vm_exec.add_argument("--user", default=None)
    p_vm_exec.add_argument("--env", action="append", default=None, metavar="KEY=VALUE")
    p_vm_exec.add_argument("--background-after-secs", type=int, default=None)

    p_vm_pause = vm_sub.add_parser("pause", help="Pause a running VM.", parents=[json_parent])
    p_vm_pause.add_argument("vm_id")
    p_vm_pause.add_argument("--wait", action="store_true")

    p_vm_start = vm_sub.add_parser("start", help="Start or resume a VM.", parents=[json_parent])
    p_vm_start.add_argument("vm_id")
    p_vm_start.add_argument("--wait", action="store_true")

    p_vm_delete = vm_sub.add_parser("delete", help="Delete a VM.", parents=[json_parent])
    p_vm_delete.add_argument("vm_id")

    # ssh
    p_ssh = sub.add_parser("ssh", help="Manage scoped temporary SSH access.", parents=[json_parent])
    ssh_sub = p_ssh.add_subparsers(dest="ssh_action", required=True)

    p_ssh_issue = ssh_sub.add_parser(
        "issue", help="Issue scoped SSH token for a VM.", parents=[json_parent]
    )
    p_ssh_issue.add_argument("vm_id")
    p_ssh_issue.add_argument("--user", default="ubuntu")
    p_ssh_issue.add_argument("--ssh-host", default=None)
    p_ssh_issue.add_argument("--expires-at", default=None, help="Optional RFC 3339 expiration.")
    p_ssh_issue.add_argument(
        "--reveal-token",
        action="store_true",
        help="Include full SSH token in output (masked by default).",
    )

    p_ssh_revoke = ssh_sub.add_parser(
        "revoke", help="Revoke tokens and delete temporary Identity.", parents=[json_parent]
    )
    p_ssh_revoke.add_argument("identity_id")

    # artifacts
    p_art = sub.add_parser(
        "artifacts", help="Pull files or run guarded rclone copy.", parents=[json_parent]
    )
    art_sub = p_art.add_subparsers(dest="art_action", required=True)

    p_art_pull = art_sub.add_parser(
        "pull", help="Pull a file via v5 Files API.", parents=[json_parent]
    )
    p_art_pull.add_argument("vm_id")
    p_art_pull.add_argument("--remote-path", required=True)
    p_art_pull.add_argument("--local-path", required=True)

    p_art_rc = art_sub.add_parser(
        "rclone-copy",
        help="Validate or execute strictly guarded `rclone copy`.",
        parents=[json_parent],
    )
    p_art_rc.add_argument(
        "vm_id", nargs="?", default=None, help="Target VM ID (optional if --dry-run)."
    )
    p_art_rc.add_argument("--source-dir", required=True)
    p_art_rc.add_argument("--agent", required=True)
    p_art_rc.add_argument("--task-id", required=True)
    p_art_rc.add_argument(
        "--root-folder-id",
        default=None,
        help="Google Drive root folder ID (falls back to RCLONE_ROOT_FOLDER_ID).",
    )
    p_art_rc.add_argument(
        "--remote",
        default=None,
        help="rclone remote name (falls back to RCLONE_REMOTE or 'gdrive').",
    )
    p_art_rc.add_argument(
        "--base-path",
        default=None,
        help="Remote base path (falls back to RCLONE_BASE_PATH or 'freestyle-sandbox').",
    )
    p_art_rc.add_argument("--op", default="copy", help="rclone operation (only 'copy' is allowed).")
    p_art_rc.add_argument(
        "--rclone-conf-path",
        default=None,
        help="Override path to local rclone.conf (highest precedence before RCLONE_CONF_BASE64).",
    )
    p_art_rc.add_argument(
        "--no-auto-install-rclone",
        action="store_true",
        help="Do not attempt to auto-install rclone inside the VM if missing.",
    )
    p_art_rc.add_argument("--dry-run", action="store_true")

    # cleanup
    p_clean = sub.add_parser(
        "cleanup",
        help="List (dry-run) or delete VMs managed by freestyle-mcp-sandbox.",
        parents=[json_parent],
    )
    p_clean.add_argument("--apply", action="store_true", help="Actually delete candidate VMs.")
    p_clean.add_argument(
        "--include-paused",
        action="store_true",
        help="Include paused/stopped managed VMs in cleanup candidates.",
    )

    return parser


def _dispatch(args: argparse.Namespace, config: SandboxConfig) -> tuple[Any, int]:
    cmd = args.command

    # Support dry-run rclone-copy without requiring API key.
    if cmd == "artifacts" and args.art_action == "rclone-copy" and args.dry_run:
        data = upload_artifacts_rclone(
            source_dir=args.source_dir,
            agent=args.agent,
            task_id=args.task_id,
            root_folder_id=args.root_folder_id or config.rclone_root_folder_id,
            remote=args.remote or config.rclone_remote,
            base_path=args.base_path or config.rclone_base_path,
            operation=args.op,
            dry_run=True,
            vm_id=args.vm_id,
            auto_install_rclone=not args.no_auto_install_rclone,
        )
        return data, EXIT_OK

    with FreestyleClient(config) as client:
        runner = SandboxRunner(client, config)

        if cmd == "run":
            pull_specs = [_parse_pull_file_spec(s) for s in (args.pull_file or [])]
            result = runner.run(
                args.cmd,
                agent=args.agent,
                task_id=args.task_id,
                snapshot_id=args.snapshot,
                network=args.network,
                max_minutes=args.max_minutes,
                idle_timeout_seconds=args.idle_timeout,
                timeout_seconds=args.timeout,
                env=_parse_env_items(args.env),
                linux_user=args.user,
                on_exit=args.on_exit,
                pull_files=pull_specs,
            )
            exit_code = (
                EXIT_OK if result.exec_result.ok and result.cleanup_ok else EXIT_RUNTIME_ERROR
            )
            return result.to_dict(), exit_code

        if cmd == "vm":
            action = args.vm_action
            if action == "list":
                return client.list_vms(), EXIT_OK
            if action == "create":
                max_run_s = args.max_minutes * 60 if args.max_minutes is not None else None
                data = client.create_vm(
                    snapshot_id=args.snapshot,
                    network=args.network,
                    slug=args.slug,
                    max_run_seconds=max_run_s,
                    idle_timeout_seconds=args.idle_timeout,
                )
                return data, EXIT_OK
            if action == "get":
                return client.get_vm(args.vm_id), EXIT_OK
            if action == "exec":
                res = client.exec_command(
                    args.vm_id,
                    args.cmd,
                    timeout_seconds=args.timeout,
                    env=_parse_env_items(args.env),
                    linux_user=args.user,
                    background_after_secs=args.background_after_secs,
                )
                return res.to_dict(), (EXIT_OK if res.ok else EXIT_RUNTIME_ERROR)
            if action == "pause":
                return client.pause_vm(args.vm_id, wait=args.wait), EXIT_OK
            if action == "start":
                return client.start_vm(args.vm_id, wait=args.wait), EXIT_OK
            if action == "delete":
                deleted = client.delete_vm(args.vm_id)
                return {"vm_id": args.vm_id, "deleted": deleted}, EXIT_OK

        if cmd == "ssh":
            if args.ssh_action == "issue":
                access = issue_ssh_access(
                    client,
                    args.vm_id,
                    linux_user=args.user,
                    ssh_host=args.ssh_host,
                    expires_at=args.expires_at,
                )
                return access.to_dict(reveal_token=args.reveal_token), EXIT_OK
            if args.ssh_action == "revoke":
                return revoke_ssh_access(client, args.identity_id), EXIT_OK

        if cmd == "artifacts":
            if args.art_action == "pull":
                data = pull_file(client, args.vm_id, args.remote_path, args.local_path)
                return data, EXIT_OK
            if args.art_action == "rclone-copy":
                rclone_conf_bytes = (
                    load_rclone_conf_bytes(config, override_path=args.rclone_conf_path)
                    if (not args.dry_run and args.vm_id)
                    else None
                )
                data = upload_artifacts_rclone(
                    source_dir=args.source_dir,
                    agent=args.agent,
                    task_id=args.task_id,
                    root_folder_id=args.root_folder_id or config.rclone_root_folder_id,
                    remote=args.remote or config.rclone_remote,
                    base_path=args.base_path or config.rclone_base_path,
                    operation=args.op,
                    dry_run=args.dry_run,
                    client=client if args.vm_id else None,
                    vm_id=args.vm_id,
                    rclone_conf_bytes=rclone_conf_bytes,
                    auto_install_rclone=not args.no_auto_install_rclone,
                )
                status = data.get("status_code")
                exit_code = EXIT_OK if status in (None, 0) else EXIT_RUNTIME_ERROR
                return data, exit_code

        if cmd == "cleanup":
            data = runner.cleanup_managed_vms(
                apply=args.apply,
                include_paused=args.include_paused,
            )
            exit_code = EXIT_OK if not data.get("errors") else EXIT_RUNTIME_ERROR
            return data, exit_code

    raise ConfigurationError(f"Unsupported command: {cmd!r}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    config: SandboxConfig | None = None

    try:
        config = SandboxConfig.from_env()
        data, exit_code = _dispatch(args, config)
        _emit_ok(data, as_json=as_json)
        return exit_code
    except Exception as exc:
        return _emit_error(exc, as_json=as_json, config=config)


if __name__ == "__main__":
    sys.exit(main())
