# freestyle-mcp-sandbox

On-demand isolated Linux VM sandbox for AI agents powered by Freestyle v5 REST API (Python Core, JSON-first CLI, and `mcp>=1.2.0` MCP Server).

## Architecture Overview

- **`src/freestyle_sandbox/config.py`**: Environment-first configuration (`SandboxConfig`), free-tier defaults, and `redact_secret()` masking.
- **`src/freestyle_sandbox/exceptions.py`**: Typed error hierarchy (`SandboxError`, `ConfigurationError`, `FreestyleApiError`, `QuotaGuardError`, `SandboxTimeoutError`, `ArtifactSecurityError`).
- **`src/freestyle_sandbox/client.py`**: Strict `FreestyleClient` built on `httpx.Client(follow_redirects=False)` matching `docs/api-contract-v5.md` (VM lifecycle, `exec-await` with `202` background polling, Files API, Identities API).
- **`src/freestyle_sandbox/sandbox.py`**: `SandboxRunner` with concurrency quota guard, isolated `/workspace/<agent>/<task_id>` workdir, guaranteed `try ... finally` cleanup (`delete` / `pause`), and label-scoped `cleanup_managed_vms`.
- **`src/freestyle_sandbox/artifacts.py`**: Lightweight `pull_file` via v5 Files API and strictly guarded `rclone copy` builder/executor (forbids `sync`/`purge`/`delete`, requires `--drive-root-folder-id`, validates against path traversal).
- **`src/freestyle_sandbox/ssh.py`**: Single-VM scoped temporary SSH Identity/Token issuance (masked by default) and revocation.
- **`src/freestyle_sandbox/cli.py`**: JSON-first CLI (`freestyle-sandbox`) with unified `{"ok": true|false, ...}` envelopes and standard exit codes (`0`, `1`, `2`, `124`).
- **`src/freestyle_sandbox/mcp_server.py`**: MCP Server (`freestyle-sandbox-mcp`) reusing the Core layer 100%, compatible with `mcp` 1.x (`FastMCP`) and 2.x (`MCPServer`), supporting `stdio` and local Streamable HTTP (`127.0.0.1` default).
- **`skill/SKILL.md`**: Agent skill specification for invoking the CLI and MCP tools safely.

## Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## Environment Variables

Copy `.env.example` to `.env` or export directly (environment variables take precedence):

| Variable | Default | Description |
| --- | --- | --- |
| `FREESTYLE_API_KEY` | *(required)* | Freestyle Bearer API key (never printed/logged) |
| `FREESTYLE_API_BASE_URL` | `https://api.freestyle.sh` | Freestyle API base URL |
| `FREESTYLE_SSH_HOST` | `beta-ssh.freestyle.sh` | Freestyle SSH gateway host |
| `SANDBOX_DEFAULT_SNAPSHOT` | `freestyle/ubuntu-sm` | Default VM snapshot (2 vCPU / 4 GiB / 16 GB) |
| `SANDBOX_MAX_MINUTES` | `60` | Server-side `maxRunSeconds = max_minutes * 60` |
| `SANDBOX_IDLE_TIMEOUT_SECONDS` | `300` | Server-side idle pause timeout |
| `SANDBOX_MAX_CONCURRENT_VMS` | `4` | Concurrency guardrail limit before rejecting creation |
| `RCLONE_CONF_BASE64` | *(optional)* | Base64-encoded `rclone.conf` for VM-direct uploads (recommended; never put on shell CLI) |
| `RCLONE_CONF_PATH` | *(optional)* | Fallback local path to `rclone.conf` |
| `RCLONE_REMOTE` | `gdrive` | Default `rclone` remote name |
| `RCLONE_BASE_PATH` | `freestyle-sandbox` | Default remote base directory |
| `RCLONE_ROOT_FOLDER_ID` | *(optional)* | Default Google Drive root folder ID (`--drive-root-folder-id`) |

## Quickstart CLI Examples

```bash
# Run an isolated command and auto-delete the VM in finally
freestyle-sandbox run --cmd "echo hello && pwd && nproc" --agent demo --on-exit delete --json

# Check current VM inventory (confirm zero leftover running VMs)
freestyle-sandbox vm list --json

# Dry-run managed VM cleanup
freestyle-sandbox cleanup --json

# Guarded rclone copy dry-run (rejects sync, missing root folder ID, or '..')
freestyle-sandbox artifacts rclone-copy \
  --source-dir /workspace/demo/task1/out \
  --agent demo \
  --task-id task1 \
  --root-folder-id 1AbCdEfGhIjKlMnOp \
  --dry-run \
  --json

# Issue & revoke temporary single-VM SSH credentials (masked by default)
freestyle-sandbox ssh issue <vm_id> --user ubuntu --json
# Connection format: ssh <vm_id>+<linux_user>:<token>@beta-ssh.freestyle.sh
freestyle-sandbox ssh revoke <identity_id> --json
```

### `rclone.conf` Setup (VM-Direct Google Drive Uploads, No Local Relay)

`--dry-run` works offline without `rclone` or OAuth credentials. For real VM-direct uploads via `rclone copy` (never `sync`/`purge`/`delete`), configure your Google Drive remote locally once and export it as `RCLONE_CONF_BASE64`:

```bash
# 1. Create a remote named e.g. "gdrive" once on your machine
rclone config

# 2. Encode rclone.conf as single-line Base64 (store in .env or secret manager, never commit)
export RCLONE_CONF_BASE64="$(base64 -w 0 < ~/.config/rclone/rclone.conf)"   # macOS: base64 -i ~/.config/rclone/rclone.conf | tr -d '\n'
export RCLONE_ROOT_FOLDER_ID="<GDRIVE_FOLDER_ID>"

# 3. Upload directly from inside the VM (auto-installs rclone if missing, injects config via
#    Files API to /tmp/.freestyle-rclone-<16hex>.conf with chmod 600, and deletes it in finally)
freestyle-sandbox artifacts rclone-copy <vm_id> \
  --source-dir /workspace/demo/task1/out \
  --agent demo \
  --task-id task1 \
  --json
```

Credential precedence: `--rclone-conf-path` / `rclone_conf_path` > `RCLONE_CONF_BASE64` > `RCLONE_CONF_PATH`. Pass `--no-auto-install-rclone` (`auto_install_rclone=False` in MCP) if `rclone` is already baked into a custom snapshot.

> **Note on paused-state reads:** `SandboxRunner.run(..., on_exit="pause")` executes a best-effort `sync` before calling `pause_vm` so newly written files are flushed and immediately readable via `artifacts pull` while the VM remains `paused`.

## MCP Server (`freestyle-sandbox-mcp`)

The MCP server exposes 12 tools backed strictly by the Python Core layer and returns redacted JSON envelopes (`{"ok": true, "data": ...}` or `{"ok": false, "error": {...}}`). Compatible with `mcp>=1.2.0` (both 1.x `FastMCP` and 2.x `MCPServer`).

### `stdio` Client Configuration Example

```json
{
  "mcpServers": {
    "freestyle-sandbox": {
      "command": "freestyle-sandbox-mcp",
      "args": ["--transport", "stdio"],
      "env": {
        "FREESTYLE_API_KEY": "${FREESTYLE_API_KEY}"
      }
    }
  }
}
```

### Streamable HTTP Mode (Local Loopback Default)

```bash
# Default binds strictly to 127.0.0.1:8765/mcp (never exposes 0.0.0.0 by default)
freestyle-sandbox-mcp --transport streamable-http --host 127.0.0.1 --port 8765 --path /mcp
```

All logs are routed to `stderr` so `stdio` JSON-RPC `stdout` remains unpolluted.

### MCP Tool Reference (12 Tools)

| Tool | Purpose | Key Defaults / Guardrails |
| --- | --- | --- |
| `sandbox_run` | Run isolated command via `SandboxRunner.run()` | `snapshot_id="freestyle/ubuntu-sm"`, `network="public"`, `on_exit="delete"`, `max_minutes=60`, `timeout_seconds=300`, concurrency quota guard |
| `sandbox_vm_list` | List VMs and state counts | Optional `state` and `managed_only` filters |
| `sandbox_vm_get` | Get single VM details | Read-only lookup by ID or slug |
| `sandbox_vm_exec` | Execute command on an existing VM | Supports `timeout_seconds`, `linux_user`, `env`, `background_after_secs` |
| `sandbox_vm_pause` | Pause a running VM | Optional `wait=False` |
| `sandbox_vm_start` | Start/resume a paused or stopped VM | Optional `wait=False` |
| `sandbox_vm_delete` | Permanently delete a VM | Returns `{"vm_id", "deleted"}` |
| `sandbox_artifacts_pull` | Pull file via v5 Files API | Blocks path traversal; works on running & paused VMs |
| `sandbox_artifacts_rclone_copy` | Guarded `rclone copy` validator/runner | Rejects `sync`/`purge`/`delete`, requires `root_folder_id`, `dry_run=True` default |
| `sandbox_ssh_issue` | Issue scoped temporary SSH Identity/Token | Returns `ssh_command_masked` only unless `reveal_token=True` |
| `sandbox_ssh_revoke` | Revoke tokens and delete temporary Identity | Removes all tokens then deletes Identity |
| `sandbox_cleanup` | Inventory or delete managed VMs | `apply=False` (dry-run) by default; scoped to `managed_by=freestyle-mcp-sandbox` |

## Development & Tests

```bash
.venv/bin/ruff check .
.venv/bin/pytest -v
```
