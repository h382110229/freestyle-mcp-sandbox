# Changelog

All notable changes to `freestyle-mcp-sandbox` will be documented in this file.

## [0.1.1] - 2026-12-22

Implements **Plan B**: zero-local-relay VM-direct `rclone copy` uploads with automatic `rclone` installation, Files API credential injection, and `finally` burn-after-reading cleanup.

### Added
- **`config.py` & `.env.example`**:
  - Optional rclone settings on `SandboxConfig`: `rclone_conf_base64` (`RCLONE_CONF_BASE64`), `rclone_conf_path` (`RCLONE_CONF_PATH`), `rclone_remote` (`RCLONE_REMOTE`, default `"gdrive"`), `rclone_base_path` (`RCLONE_BASE_PATH`, default `"freestyle-sandbox"`), and `rclone_root_folder_id` (`RCLONE_ROOT_FOLDER_ID`).
  - `load_rclone_conf_bytes(config, override_path=None)` with strict precedence (`override_path` > `RCLONE_CONF_BASE64` > `RCLONE_CONF_PATH`), strict base64 validation, and clear error guidance without leaking secret values.
- **`artifacts.py`**:
  - `config_path` parameter (validated) on `build_rclone_copy_command(...)` appending `--config <path>`.
  - `ensure_rclone_installed(client, vm_id, timeout_seconds=180.0)` checking `command -v rclone` and installing silently via `sudo apt-get` when missing.
  - `redact_rclone_secrets(...)` masking `access_token`, `refresh_token`, `client_secret`, INI `token = {...}`, `RCLONE_CONF_BASE64`, Bearer tokens, SSH tokens, and API keys.
  - Upgraded `upload_artifacts_rclone(...)` with `rclone_conf_bytes` and `auto_install_rclone=True`: injects config solely via `client.write_file()` (Files API, never shell command line) to random `/tmp/.freestyle-rclone-<16hex>.conf`, applies `chmod 600`, executes `rclone copy --config ...`, and always removes the temp file in `finally` returning `rclone_installed_now` and `config_cleaned`.
- **CLI & MCP passthrough**:
  - CLI `freestyle-sandbox artifacts rclone-copy`: added `--rclone-conf-path`, `--no-auto-install-rclone`, and env fallback for `--root-folder-id`, `--remote`, and `--base-path`.
  - MCP `sandbox_artifacts_rclone_copy`: added `auto_install_rclone: bool = True`, `rclone_conf_path: str | None = None`, env fallback, and expanded secret redaction.

## [0.1.0] - 2026-12-22

First release of `freestyle-mcp-sandbox`: on-demand isolated Linux VM sandboxes for AI agents powered by the Freestyle v5 REST API.

### Added
- **Python Core (`freestyle_sandbox`)**:
  - `SandboxConfig` environment-first configuration with free-tier defaults and `redact_secret()` masking.
  - Typed exception hierarchy (`SandboxError`, `ConfigurationError`, `FreestyleApiError`, `QuotaGuardError`, `SandboxTimeoutError`, `ArtifactSecurityError`).
  - `FreestyleClient` (`httpx.Client(follow_redirects=False)`) covering `/v5/vms`, `/exec-await` (with `202` async background polling), `/fs/*` Files API, and `/v5/identities` scoped tokens.
  - `SandboxRunner` with concurrency quota guardrail (`runningCount + startingCount < 4`), isolated `/workspace/<agent>/<task_id>` workdir, guaranteed `try ... finally` cleanup (`delete` / `pause`), and label-scoped `cleanup_managed_vms`.
  - `artifacts`: `pull_file` (works on running and paused VMs) and strictly guarded `rclone copy` builder/executor (`copy`-only allowlist, rejects `sync`/`purge`/`delete`/etc., mandatory `--drive-root-folder-id`, path traversal protection).
  - `ssh`: single-VM scoped temporary Identity & token issuance (`issue_ssh_access`, masked by default) and revocation (`revoke_ssh_access`).
- **JSON-first CLI (`freestyle-sandbox`)**:
  - Unified `{"ok": true|false, ...}` envelopes and standard exit codes (`0` ok, `1` runtime/API error, `2` usage/guardrail error, `124` timeout).
  - Subcommands: `run`, `vm {list,create,get,exec,pause,start,delete}`, `ssh {issue,revoke}`, `artifacts {pull,rclone-copy}`, `cleanup`.
- **MCP Server (`freestyle-sandbox-mcp`)**:
  - 12 tools reusing the Core layer 100% with redacted error messages and strict stderr logging.
  - Compatible with both `mcp` 1.x (`FastMCP`) and `mcp` 2.x (`MCPServer`, verified on `mcp 2.4.0`).
  - Supports `stdio` and local Streamable HTTP (`127.0.0.1:8765/mcp` default).
- **Agent Skill & Docs**:
  - `skill/SKILL.md` documenting CLI and MCP tool mapping and guardrails.
  - `docs/api-contract-v5.md` recording the verified Freestyle v5 OpenAPI 3.1.0 contract and live probe metrics.
  - `scripts/probe_api.py` (Phase 0 live API probe) and `scripts/e2e_verify.py` (Phase 3 full-chain E2E verifier).

### Fixed (Phase 3 Live E2E)
- **`ssh.py`**: Fixed Freestyle SSH gateway username order from `<linux_user>+<vm_id>:<token>@<host>` to the verified `<vm_id>+<linux_user>:<token>@<host>` format.
- **`sandbox.py`**: Added best-effort guest `sync` before `pause_vm` when `on_exit="pause"` so newly written files are flushed to disk and immediately readable via paused-state `GET /v5/vms/{id}/fs/read`.

### Known Limitations
- **Real Google Drive uploads**: `artifacts rclone-copy --dry-run` works offline, but real uploads require `rclone` and a locally configured `~/.config/rclone/rclone.conf` OAuth token.
- **Guest shell**: Freestyle `exec-await` runs under POSIX `/bin/sh` (`dash`), not `bash` (avoid bashisms like `set -o pipefail` unless invoking `bash -c`).
