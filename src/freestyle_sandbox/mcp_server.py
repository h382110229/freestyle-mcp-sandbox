"""MCP Server for freestyle-mcp-sandbox (supports stdio and Streamable HTTP).

Reuses the Python Core layer (`SandboxConfig`, `FreestyleClient`, `SandboxRunner`,
`artifacts`, `ssh`) with zero duplicated HTTP logic and strict secret redaction.

Compatible with both `mcp` 1.x (`FastMCP`) and `mcp` 2.x (`MCPServer`).
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from typing import Any, Literal

from . import __version__
from .artifacts import pull_file, redact_rclone_secrets, upload_artifacts_rclone
from .client import FreestyleClient, NetworkMode
from .config import DEFAULT_SNAPSHOT, MANAGED_BY_LABEL, SandboxConfig, load_rclone_conf_bytes
from .exceptions import ConfigurationError, SandboxError
from .sandbox import OnExitMode, SandboxRunner
from .ssh import issue_ssh_access, revoke_ssh_access

try:
    # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _MCPServerClass

    _IS_MCP_V2 = True
except ModuleNotFoundError:
    # mcp 1.x (>= 1.2)
    from mcp.server.fastmcp import FastMCP as _MCPServerClass  # type: ignore[no-redef]

    _IS_MCP_V2 = False

ConfigFactory = Callable[[], SandboxConfig]
ClientFactory = Callable[[SandboxConfig], FreestyleClient]

DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
DEFAULT_HTTP_PATH = "/mcp"
DEFAULT_LOG_LEVEL = "WARNING"

logger = logging.getLogger("freestyle_sandbox.mcp_server")


def _configure_stderr_logging(level: str = DEFAULT_LOG_LEVEL) -> None:
    """Route all logging strictly to stderr so stdio JSON-RPC stdout stays clean."""
    numeric = getattr(logging, level.upper(), logging.WARNING)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(numeric)


def _sanitize_error_message(
    message: str,
    api_key: str | None = None,
    *,
    rclone_conf_bytes: bytes | None = None,
    rclone_conf_base64: str | None = None,
) -> str:
    """Redact potential Bearer tokens, SSH tokens, API keys, and rclone secrets."""
    text = redact_rclone_secrets(
        message or "",
        api_key=api_key,
        rclone_conf_bytes=rclone_conf_bytes,
        rclone_conf_base64=rclone_conf_base64,
    )
    return text[:500]


def _ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _err(
    exc: Exception,
    api_key: str | None = None,
    *,
    rclone_conf_base64: str | None = None,
) -> dict[str, Any]:
    if isinstance(exc, SandboxError):
        code = exc.code
        err_type = type(exc).__name__
        message = _sanitize_error_message(
            exc.message, api_key=api_key, rclone_conf_base64=rclone_conf_base64
        )
    else:
        code = "INTERNAL_ERROR"
        err_type = type(exc).__name__
        message = _sanitize_error_message(
            str(exc), api_key=api_key, rclone_conf_base64=rclone_conf_base64
        )
    return {
        "ok": False,
        "error": {
            "type": err_type,
            "code": code,
            "message": message,
        },
    }


def _normalize_pull_files(
    pull_files: list[dict[str, str]] | None,
) -> list[tuple[str, str]]:
    if not pull_files:
        return []
    specs: list[tuple[str, str]] = []
    for idx, entry in enumerate(pull_files):
        if not isinstance(entry, dict):
            raise ConfigurationError(
                f"pull_files[{idx}] must be an object with 'remote_path' and 'local_path'."
            )
        remote_path = str(entry.get("remote_path") or "").strip()
        local_path = str(entry.get("local_path") or "").strip()
        if not remote_path or not local_path:
            raise ConfigurationError(
                f"pull_files[{idx}] requires non-empty 'remote_path' and 'local_path'."
            )
        specs.append((remote_path, local_path))
    return specs


def _filter_vm_inventory(
    inventory: dict[str, Any],
    *,
    state: str | None = None,
    managed_only: bool = False,
) -> dict[str, Any]:
    vms = list(inventory.get("vms") or [])
    if managed_only:
        vms = [
            vm
            for vm in vms
            if isinstance(vm.get("metadata"), dict)
            and vm["metadata"].get("managed_by") == MANAGED_BY_LABEL
        ]
    if state is not None and state.strip():
        target = state.strip().lower()
        vms = [vm for vm in vms if str(vm.get("state") or "").lower() == target]

    result = dict(inventory)
    result["vms"] = vms
    if state is not None or managed_only:
        result["filteredCount"] = len(vms)
        result["filter"] = {
            "state": state,
            "managed_only": managed_only,
        }
    return result


def _format_ssh_issue_result(access: Any, *, reveal_token: bool) -> dict[str, Any]:
    """Return masked SSH command by default; expose raw token only on explicit opt-in."""
    payload: dict[str, Any] = {
        "identity_id": access.identity_id,
        "token_id": access.token_id,
        "vm_id": access.vm_id,
        "linux_user": access.linux_user,
        "ssh_host": access.ssh_host,
        "expires_at": access.expires_at,
        "token_preview": access.token_preview,
        "ssh_command_masked": access.ssh_command(reveal_token=False),
        "token_revealed": bool(reveal_token),
    }
    if reveal_token:
        full = access.to_dict(reveal_token=True)
        payload["ssh_command"] = full["ssh_command"]
        payload["token"] = full["token"]
    return payload


def create_mcp_server(
    *,
    config_factory: ConfigFactory | None = None,
    client_factory: ClientFactory | None = None,
    name: str = "freestyle-sandbox",
    log_level: str = DEFAULT_LOG_LEVEL,
) -> Any:
    """Create and configure an MCP server exposing all 12 Freestyle sandbox tools.

    All configuration and HTTP client instances are created per tool call via
    the injected factories so tests can pass mock transports without global state.
    """
    resolve_config: ConfigFactory = config_factory or SandboxConfig.from_env
    build_client: ClientFactory = client_factory or (lambda cfg: FreestyleClient(cfg))

    server_kwargs: dict[str, Any] = {
        "name": name,
        "log_level": log_level.upper(),
        "instructions": (
            "On-demand isolated Linux VM sandbox powered by Freestyle v5 REST API. "
            "Always prefer sandbox_run with on_exit='delete', use dry_run=True before "
            "artifact uploads, and leave reveal_token=False on sandbox_ssh_issue unless "
            "the user explicitly asks for the raw SSH token."
        ),
    }
    if _IS_MCP_V2:
        server_kwargs["version"] = __version__

    mcp = _MCPServerClass(**server_kwargs)

    def _run_with_client(fn: Callable[[SandboxConfig, FreestyleClient], Any]) -> dict[str, Any]:
        api_key: str | None = None
        rclone_conf_base64: str | None = None
        try:
            config = resolve_config()
            api_key = config.api_key
            rclone_conf_base64 = config.rclone_conf_base64
            with build_client(config) as client:
                data = fn(config, client)
            return _ok(data)
        except Exception as exc:
            logger.debug("MCP tool error: %s", type(exc).__name__)
            return _err(exc, api_key=api_key, rclone_conf_base64=rclone_conf_base64)

    @mcp.tool(
        name="sandbox_run",
        description=(
            "Run a shell command inside an isolated ephemeral Freestyle VM with "
            "concurrency quota guards and guaranteed finally cleanup (delete/pause)."
        ),
    )
    def sandbox_run(
        command: str,
        agent: str = "default",
        task_id: str | None = None,
        snapshot_id: str = DEFAULT_SNAPSHOT,
        network: NetworkMode = "public",
        on_exit: OnExitMode = "delete",
        max_minutes: int = 60,
        idle_timeout_seconds: int | None = None,
        timeout_seconds: float = 300.0,
        env: dict[str, str] | None = None,
        linux_user: str | None = None,
        pull_files: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        def _op(config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            specs = _normalize_pull_files(pull_files)
            runner = SandboxRunner(client, config)
            result = runner.run(
                command,
                agent=agent,
                task_id=task_id,
                snapshot_id=snapshot_id,
                network=network,
                max_minutes=max_minutes,
                idle_timeout_seconds=idle_timeout_seconds,
                timeout_seconds=timeout_seconds,
                env=env,
                linux_user=linux_user,
                on_exit=on_exit,
                pull_files=specs,
            )
            return result.to_dict()

        return _run_with_client(_op)

    @mcp.tool(
        name="sandbox_vm_list",
        description=(
            "List Freestyle VMs and state counts. Optionally filter by VM state "
            "and/or restrict to VMs managed by freestyle-mcp-sandbox."
        ),
    )
    def sandbox_vm_list(
        state: str | None = None,
        managed_only: bool = False,
    ) -> dict[str, Any]:
        def _op(_config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            inventory = client.list_vms()
            return _filter_vm_inventory(inventory, state=state, managed_only=managed_only)

        return _run_with_client(_op)

    @mcp.tool(
        name="sandbox_vm_get",
        description="Fetch details for a single Freestyle VM by ID or slug.",
    )
    def sandbox_vm_get(vm_id: str) -> dict[str, Any]:
        return _run_with_client(lambda _cfg, client: client.get_vm(vm_id))

    @mcp.tool(
        name="sandbox_vm_exec",
        description=(
            "Execute a shell command inside a running Freestyle VM via exec-await "
            "(supports automatic background polling for long-running commands)."
        ),
    )
    def sandbox_vm_exec(
        vm_id: str,
        command: str,
        timeout_seconds: float = 30.0,
        linux_user: str | None = None,
        env: dict[str, str] | None = None,
        background_after_secs: int | None = None,
    ) -> dict[str, Any]:
        def _op(_config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            res = client.exec_command(
                vm_id,
                command,
                timeout_seconds=timeout_seconds,
                env=env,
                linux_user=linux_user,
                background_after_secs=background_after_secs,
            )
            return res.to_dict()

        return _run_with_client(_op)

    @mcp.tool(
        name="sandbox_vm_pause",
        description="Pause a running Freestyle VM.",
    )
    def sandbox_vm_pause(vm_id: str, wait: bool = False) -> dict[str, Any]:
        return _run_with_client(lambda _cfg, client: client.pause_vm(vm_id, wait=wait))

    @mcp.tool(
        name="sandbox_vm_start",
        description="Start or resume a paused/stopped Freestyle VM.",
    )
    def sandbox_vm_start(vm_id: str, wait: bool = False) -> dict[str, Any]:
        return _run_with_client(lambda _cfg, client: client.start_vm(vm_id, wait=wait))

    @mcp.tool(
        name="sandbox_vm_delete",
        description="Delete a Freestyle VM permanently.",
    )
    def sandbox_vm_delete(vm_id: str) -> dict[str, Any]:
        def _op(_config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            deleted = client.delete_vm(vm_id)
            return {"vm_id": vm_id, "deleted": deleted}

        return _run_with_client(_op)

    @mcp.tool(
        name="sandbox_artifacts_pull",
        description=(
            "Pull a lightweight artifact file from a Freestyle VM to a local path "
            "via the v5 Files API (works on running and paused VMs)."
        ),
    )
    def sandbox_artifacts_pull(
        vm_id: str,
        remote_path: str,
        local_path: str,
    ) -> dict[str, Any]:
        return _run_with_client(
            lambda _cfg, client: pull_file(client, vm_id, remote_path, local_path)
        )

    @mcp.tool(
        name="sandbox_artifacts_rclone_copy",
        description=(
            "Validate or execute a strictly guarded `rclone copy` upload. "
            "Only `copy` is allowed (`sync`/`purge`/`delete` are rejected), "
            "`root_folder_id` is mandatory (or set RCLONE_ROOT_FOLDER_ID), and "
            "`dry_run` defaults to True. When executing inside a VM, injects "
            "rclone.conf via Files API only and deletes it in a finally block."
        ),
    )
    def sandbox_artifacts_rclone_copy(
        source_dir: str,
        agent: str,
        task_id: str,
        root_folder_id: str | None = None,
        remote: str | None = None,
        base_path: str | None = None,
        operation: str = "copy",
        dry_run: bool = True,
        vm_id: str | None = None,
        timeout_seconds: float = 300.0,
        auto_install_rclone: bool = True,
        rclone_conf_path: str | None = None,
    ) -> dict[str, Any]:
        if dry_run:
            api_key: str | None = None
            rclone_conf_base64: str | None = None
            try:
                config = resolve_config()
                api_key = config.api_key
                rclone_conf_base64 = config.rclone_conf_base64
                data = upload_artifacts_rclone(
                    source_dir=source_dir,
                    agent=agent,
                    task_id=task_id,
                    root_folder_id=root_folder_id or config.rclone_root_folder_id,
                    remote=remote or config.rclone_remote,
                    base_path=base_path or config.rclone_base_path,
                    operation=operation,
                    dry_run=True,
                    vm_id=vm_id,
                    timeout_seconds=timeout_seconds,
                    auto_install_rclone=auto_install_rclone,
                )
                return _ok(data)
            except Exception as exc:
                return _err(exc, api_key=api_key, rclone_conf_base64=rclone_conf_base64)

        if vm_id:

            def _op_vm(config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
                conf_bytes = load_rclone_conf_bytes(config, override_path=rclone_conf_path)
                return upload_artifacts_rclone(
                    source_dir=source_dir,
                    agent=agent,
                    task_id=task_id,
                    root_folder_id=root_folder_id or config.rclone_root_folder_id,
                    remote=remote or config.rclone_remote,
                    base_path=base_path or config.rclone_base_path,
                    operation=operation,
                    dry_run=False,
                    client=client,
                    vm_id=vm_id,
                    timeout_seconds=timeout_seconds,
                    rclone_conf_bytes=conf_bytes,
                    auto_install_rclone=auto_install_rclone,
                )

            return _run_with_client(_op_vm)

        api_key = None
        rclone_conf_base64 = None
        try:
            config = resolve_config()
            api_key = config.api_key
            rclone_conf_base64 = config.rclone_conf_base64
            data = upload_artifacts_rclone(
                source_dir=source_dir,
                agent=agent,
                task_id=task_id,
                root_folder_id=root_folder_id or config.rclone_root_folder_id,
                remote=remote or config.rclone_remote,
                base_path=base_path or config.rclone_base_path,
                operation=operation,
                dry_run=False,
                timeout_seconds=timeout_seconds,
                auto_install_rclone=auto_install_rclone,
            )
            return _ok(data)
        except Exception as exc:
            return _err(exc, api_key=api_key, rclone_conf_base64=rclone_conf_base64)

    @mcp.tool(
        name="sandbox_ssh_issue",
        description=(
            "Issue a scoped, single-VM temporary SSH Identity and token. "
            "Returns `ssh_command_masked` by default; raw token is only included "
            "when `reveal_token=True`."
        ),
    )
    def sandbox_ssh_issue(
        vm_id: str,
        linux_user: str = "ubuntu",
        ssh_host: str | None = None,
        expires_at: str | None = None,
        reveal_token: bool = False,
    ) -> dict[str, Any]:
        def _op(_config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            access = issue_ssh_access(
                client,
                vm_id,
                linux_user=linux_user,
                ssh_host=ssh_host,
                expires_at=expires_at,
            )
            return _format_ssh_issue_result(access, reveal_token=reveal_token)

        return _run_with_client(_op)

    @mcp.tool(
        name="sandbox_ssh_revoke",
        description="Revoke all tokens on a temporary SSH Identity and delete the Identity.",
    )
    def sandbox_ssh_revoke(identity_id: str) -> dict[str, Any]:
        return _run_with_client(lambda _cfg, client: revoke_ssh_access(client, identity_id))

    @mcp.tool(
        name="sandbox_cleanup",
        description=(
            "List (dry-run by default) or delete VMs managed by freestyle-mcp-sandbox. "
            "Set `apply=True` to actually delete candidate VMs."
        ),
    )
    def sandbox_cleanup(
        apply: bool = False,
        include_paused: bool = False,
    ) -> dict[str, Any]:
        def _op(config: SandboxConfig, client: FreestyleClient) -> dict[str, Any]:
            runner = SandboxRunner(client, config)
            return runner.cleanup_managed_vms(apply=apply, include_paused=include_paused)

        return _run_with_client(_op)

    return mcp


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="freestyle-sandbox-mcp",
        description="MCP Server for freestyle-mcp-sandbox (stdio & Streamable HTTP).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport protocol (default: stdio).",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HTTP_HOST,
        help=f"Bind host for streamable-http (default: {DEFAULT_HTTP_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_HTTP_PORT,
        help=f"Bind port for streamable-http (default: {DEFAULT_HTTP_PORT}).",
    )
    parser.add_argument(
        "--path",
        default=DEFAULT_HTTP_PATH,
        help=f"HTTP endpoint path for streamable-http (default: {DEFAULT_HTTP_PATH}).",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default=DEFAULT_LOG_LEVEL,
        help=f"Logging level written strictly to stderr (default: {DEFAULT_LOG_LEVEL}).",
    )
    return parser


def run_server(
    *,
    transport: Literal["stdio", "streamable-http"] = "stdio",
    host: str = DEFAULT_HTTP_HOST,
    port: int = DEFAULT_HTTP_PORT,
    path: str = DEFAULT_HTTP_PATH,
    log_level: str = DEFAULT_LOG_LEVEL,
    config_factory: ConfigFactory | None = None,
    client_factory: ClientFactory | None = None,
) -> None:
    """Create and run the MCP server using the selected transport."""
    _configure_stderr_logging(log_level)
    server = create_mcp_server(
        config_factory=config_factory,
        client_factory=client_factory,
        log_level=log_level,
    )

    if transport == "stdio":
        server.run(transport="stdio")
        return

    if transport == "streamable-http":
        if not path.startswith("/"):
            raise ConfigurationError(f"HTTP --path must start with '/', got {path!r}.")
        if _IS_MCP_V2:
            server.run(
                transport="streamable-http",
                host=host,
                port=port,
                streamable_http_path=path,
            )
        else:
            server.settings.host = host
            server.settings.port = port
            server.settings.streamable_http_path = path
            server.run(transport="streamable-http")
        return

    raise ConfigurationError(f"Unsupported transport: {transport!r}.")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        run_server(
            transport=args.transport,
            host=args.host,
            port=args.port,
            path=args.path,
            log_level=args.log_level,
        )
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        _configure_stderr_logging(args.log_level)
        logger.error("Failed to start MCP server: %s", _sanitize_error_message(str(exc)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
