# freestyle-mcp-sandbox

On-demand isolated Linux VM sandbox (Ubuntu 24.04 + Docker) for AI agents powered by the [Freestyle](https://freestyle.sh) v5 REST API — pure Python Core (`httpx`), JSON-first CLI (`freestyle-sandbox`), and MCP Server (`freestyle-sandbox-mcp`, compatible with `mcp` 1.x & 2.x).

Give any AI coding agent (OpenCode, Claude Code, Cursor, Windsurf, Cline, etc.) a clean cloud Linux VM for untrusted code, Docker builds, or parallel jobs — **with built-in Free-tier guardrails, zero leftover VMs, VM-direct Google Drive artifact uploads, and a scoped temporary SSH escape hatch**.

---

## Why Use This?

- **One-prompt Agent installation**: Paste a single prompt to your AI agent; it creates the venv, installs the MCP server, configures your client, and only pauses when you need to enter your API key or click Google OAuth.
- **Free-tier safe by default**: Uses `freestyle/ubuntu-sm` (2 vCPU / 4 GiB / 16 GB), server-side `maxRunSeconds` fuse (default 60 min), concurrency cap (default 4, leaving headroom below the 5-VM limit), and `try ... finally` VM deletion (`on_exit="delete"`).
- **VM-direct Google Drive uploads (no local relay)**: Auto-installs `rclone` inside the VM if missing, injects `RCLONE_CONF_BASE64` strictly via the Files API (`chmod 600` in `/tmp`), enforces `rclone copy --drive-root-folder-id <ID>` (forbids `sync`/`purge`/`delete`), and deletes the temp config in `finally`.
- **Zero-leak secret hygiene**: Redacts API keys, Bearer tokens, SSH tokens, and `rclone` OAuth tokens across logs, CLI envelopes, and MCP error payloads.

---

## Quickstart: Let Your AI Agent Install It (Recommended)

You don't need to manually create virtualenvs, edit MCP JSON files, or Base64-encode `rclone.conf`. Pick your mode below and paste the prompt into your AI Agent (**OpenCode, Claude Code, Cursor, Windsurf, Cline**, etc.).

> Full prompt library (including **End-to-End Smoke Test**, **Upgrade**, and **Windows/macOS/Linux masked secret one-liners**): see [`docs/agent-setup-prompts.md`](docs/agent-setup-prompts.md).

### Option A — Sandbox Only (Fastest, ~1 min)

Only requires a free `FREESTYLE_API_KEY`. Paste this into your AI Agent:

```text
Please install and configure `freestyle-mcp-sandbox` from:
https://github.com/h382110229/freestyle-mcp-sandbox

Rules: NEVER print, echo, or write plaintext secrets into chat, logs, or config files.

1. Check my OS, Python (>= 3.11), git, and HTTPS connectivity to `github.com` and `https://api.freestyle.sh`.
2. Create an isolated venv at `~/.freestyle-sandbox-mcp/.venv` and run:
   pip install "git+https://github.com/h382110229/freestyle-mcp-sandbox.git"
3. Register `freestyle-sandbox-mcp` (`["--transport", "stdio"]`) in your native MCP config, referencing `FREESTYLE_API_KEY` via env expansion (e.g. `{env:FREESTYLE_API_KEY}` or `${FREESTYLE_API_KEY}`).
4. Verify the MCP server connects and list all 12 `sandbox_*` tools.
5. Check whether `FREESTYLE_API_KEY` is set (length only, never print its value). If missing, give me a single masked terminal command for my OS to save it to my user environment (on Windows PowerShell use `[Environment]::SetEnvironmentVariable(..., "User")`, NOT `setx`), and tell me if I need to restart you.
6. Once loaded, call `sandbox_vm_list()` to confirm authentication works. Do NOT create any VM yet.
```

### Option B — Full Setup (Sandbox + VM-Direct Google Drive Uploads)

Lets Freestyle VMs upload outputs directly into a locked Google Drive folder (`--drive-root-folder-id`). Replace `<YOUR_GDRIVE_FOLDER_ID>` and paste into your AI Agent:

```text
Please install and configure `freestyle-mcp-sandbox` with VM-direct Google Drive uploads from:
https://github.com/h382110229/freestyle-mcp-sandbox
Target Google Drive Folder ID: <YOUR_GDRIVE_FOLDER_ID>

Follow the "Option B — Full Install" procedure in `docs/agent-setup-prompts.md`:
1. Install into `~/.freestyle-sandbox-mcp/.venv` and register `freestyle-sandbox-mcp` (`stdio`) with env references for `FREESTYLE_API_KEY` and `RCLONE_CONF_BASE64`, plus `RCLONE_REMOTE="gdrive"`, `RCLONE_BASE_PATH="freestyle-sandbox"`, `RCLONE_ROOT_FOLDER_ID="<YOUR_GDRIVE_FOLDER_ID>"`.
2. Check/install `rclone` on my machine. If `rclone listremotes` has no `gdrive:`, guide me through one-time `rclone config` (choose scope `1` = `drive`, NOT `drive.file`, so pre-existing folders are writable).
3. Base64-encode `rclone.conf` into user env `RCLONE_CONF_BASE64` without printing its value (on Windows PowerShell use `[Environment]::SetEnvironmentVariable(..., "User")`, never `setx` which truncates at 1024 chars), and give me a masked command to set `FREESTYLE_API_KEY` if missing.
4. Tell me how to fully restart you so the new env vars take effect, then run `sandbox_vm_list()` to verify.
```

---

## Freestyle Free-Tier Quotas & Built-In Guardrails

Freestyle's free tier requires no credit card and hard-stops when monthly allowances are reached (resetting monthly). Below are the verified Free-tier allowances and simultaneous capacity limits:

### Monthly Free Allowances

| Resource | Free Allowance / Month | Effective Runtime on Default `freestyle/ubuntu-sm` (2 vCPU / 4 GiB / 16 GB) |
| --- | --- | --- |
| **vCPU time** | `100 vCPU-hrs` | ~50 hours of active VM runtime |
| **Memory time** | `200 GiB-hrs` | ~50 hours of active VM runtime |
| **VM & snapshot storage time** | `30,000 GiB-hrs` | Accrues on allocated disk & saved memory **even while stopped/paused**, until deleted |
| **Data transfer** | `25 GB` | Network egress/ingress |

### Simultaneous Account Capacity Limits

| Cap | Free Limit | `freestyle-mcp-sandbox` Default Guardrail |
| --- | --- | --- |
| **Running VMs** | `5` | `SANDBOX_MAX_CONCURRENT_VMS=4` (rejects creation at ≥4 active/starting VMs) |
| **Total VMs** | `5` | `on_exit="delete"` default in `sandbox_run` (`try ... finally` cleanup) |
| **Snapshots** | `5` | Reuses base `freestyle/ubuntu-sm` without creating extra snapshots |
| **Provisioned vCPU** | `20 vCPU` | 2 vCPU per default VM (`freestyle/ubuntu-sm`) |
| **Provisioned memory** | `40 GiB` | 4 GiB per default VM |
| **Provisioned storage** | `160 GiB` | 16 GB per default VM |

> **Tip:** Because storage time accrues until a VM is deleted (even while paused), keep `on_exit="delete"` for ephemeral runs and use `sandbox_cleanup` / `sandbox_vm_list` to verify `totalCount == 0` when finished.

---

## MCP Client Configuration Examples

The MCP server (`freestyle-sandbox-mcp`) supports both `stdio` and local `streamable-http` transports, and is compatible with both `mcp` 1.x (`FastMCP`) and `mcp` 2.x (`MCPServer`). All logs are routed to `stderr` so `stdio` JSON-RPC `stdout` stays clean.

### OpenCode V2 (`~/.config/opencode/opencode.jsonc`)

OpenCode V2 registers local MCP servers under `mcp.servers` with `type: "local"`, a `command` array, and `{env:...}` secret expansion:

```jsonc
{
  "mcp": {
    "servers": {
      "freestyle-sandbox": {
        "type": "local",
        "command": [
          "/path/to/.freestyle-sandbox-mcp/.venv/bin/freestyle-sandbox-mcp",
          "--transport",
          "stdio"
        ],
        "environment": {
          "FREESTYLE_API_KEY": "{env:FREESTYLE_API_KEY}",
          "RCLONE_CONF_BASE64": "{env:RCLONE_CONF_BASE64}",
          "RCLONE_REMOTE": "gdrive",
          "RCLONE_BASE_PATH": "freestyle-sandbox",
          "RCLONE_ROOT_FOLDER_ID": "<YOUR_GDRIVE_FOLDER_ID>"
        }
      }
    }
  }
}
```

> **Windows OpenCode note:** On Windows the binary path is `...\Scripts\freestyle-sandbox-mcp.exe`. After adding/updating User environment variables, close OpenCode and terminate any background `opencode-cli` daemon before reopening so `{env:...}` picks up the new values:
> ```powershell
> Get-Process *opencode* -ErrorAction SilentlyContinue | Stop-Process -Force
> ```

### Claude Code / Cursor / Windsurf (Standard `mcpServers`)

```json
{
  "mcpServers": {
    "freestyle-sandbox": {
      "command": "/path/to/.freestyle-sandbox-mcp/.venv/bin/freestyle-sandbox-mcp",
      "args": ["--transport", "stdio"],
      "env": {
        "FREESTYLE_API_KEY": "${FREESTYLE_API_KEY}",
        "RCLONE_CONF_BASE64": "${RCLONE_CONF_BASE64}",
        "RCLONE_REMOTE": "gdrive",
        "RCLONE_BASE_PATH": "freestyle-sandbox",
        "RCLONE_ROOT_FOLDER_ID": "<YOUR_GDRIVE_FOLDER_ID>"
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

---

## MCP Tool Reference (12 Tools)

All 12 tools reuse the Python Core layer and return redacted JSON envelopes (`{"ok": true, "data": ...}` or `{"ok": false, "error": {...}}`):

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

---

## Manual Installation & CLI Quickstart

Requires **Python ≥ 3.11**.

```bash
# Install directly from GitHub into an isolated venv
python3 -m venv ~/.freestyle-sandbox-mcp/.venv
~/.freestyle-sandbox-mcp/.venv/bin/pip install "git+https://github.com/h382110229/freestyle-mcp-sandbox.git"

# Or clone for local development
git clone https://github.com/h382110229/freestyle-mcp-sandbox.git
cd freestyle-mcp-sandbox
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### CLI Examples (`--json` first)

```bash
# Run an isolated command and auto-delete the VM in finally
freestyle-sandbox run --cmd "echo hello && pwd && nproc" --agent demo --on-exit delete --json

# Check current VM inventory (confirm zero leftover VMs)
freestyle-sandbox vm list --json

# Dry-run managed VM cleanup
freestyle-sandbox cleanup --json

# Guarded rclone copy dry-run (rejects sync, missing root folder ID, or '..')
freestyle-sandbox artifacts rclone-copy \
  --source-dir /workspace/demo/task1/out \
  --agent demo \
  --task-id task1 \
  --root-folder-id <YOUR_GDRIVE_FOLDER_ID> \
  --dry-run \
  --json

# Issue & revoke temporary single-VM SSH credentials (masked by default)
freestyle-sandbox ssh issue <vm_id> --user ubuntu --json
# Connection format: ssh <vm_id>+<linux_user>:<token>@beta-ssh.freestyle.sh
freestyle-sandbox ssh revoke <identity_id> --json
```

---

## VM-Direct Google Drive Uploads (`rclone copy`)

`--dry-run` works offline without `rclone` or OAuth credentials. For real VM-direct uploads (`dry_run=False`) without relaying files through your local machine:

1. Configure a Google Drive remote named `gdrive` once via `rclone config` (select scope **`1` (`drive`)**, not `drive.file`, so pre-existing target folders are writable).
2. Encode `rclone.conf` as single-line Base64 into `RCLONE_CONF_BASE64` (never commit or paste in chat):
   - **Linux**: `export RCLONE_CONF_BASE64="$(base64 -w 0 < ~/.config/rclone/rclone.conf)"`
   - **macOS**: `export RCLONE_CONF_BASE64="$(base64 -i ~/.config/rclone/rclone.conf | tr -d '\n')"`
   - **Windows (PowerShell)** — use `SetEnvironmentVariable`, **NOT `setx`** (which silently truncates >1024 chars):
     ```powershell
     $p = (rclone config file | Select-Object -Last 1).Trim()
     $b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($p))
     [Environment]::SetEnvironmentVariable("RCLONE_CONF_BASE64", $b64, "User")
     ```
3. Set `RCLONE_ROOT_FOLDER_ID="<YOUR_GDRIVE_FOLDER_ID>"` (or pass `root_folder_id` per call to target a different folder).
4. When invoked with `vm_id` and `dry_run=False`, `freestyle-mcp-sandbox`:
   - Auto-installs `rclone` inside the VM if missing (skip with `--no-auto-install-rclone` / `auto_install_rclone=False`),
   - Writes the config solely via the v5 Files API to `/tmp/.freestyle-rclone-<16hex>.conf` with `chmod 600` (never in shell CLI args),
   - Executes `rclone copy --drive-root-folder-id <ID> ... <remote>:<base>/<agent>/<task_id>/`,
   - Always deletes the temp config inside `finally` (reporting `config_cleaned: true`).

Credential precedence: `--rclone-conf-path` / `rclone_conf_path` > `RCLONE_CONF_BASE64` > `RCLONE_CONF_PATH`.

> **Note on paused-state reads:** `SandboxRunner.run(..., on_exit="pause")` executes a best-effort `sync` before calling `pause_vm` so newly written files are flushed and immediately readable via `artifacts pull` while the VM stays `paused`.

---

## Environment Variables

Copy `.env.example` to `.env` or export in your user environment (environment variables take precedence):

| Variable | Default | Description |
| --- | --- | --- |
| `FREESTYLE_API_KEY` | *(required)* | Freestyle Bearer API key (never printed/logged) |
| `FREESTYLE_API_BASE_URL` | `https://api.freestyle.sh` | Freestyle API base URL |
| `FREESTYLE_SSH_HOST` | `beta-ssh.freestyle.sh` | Freestyle SSH gateway host |
| `SANDBOX_DEFAULT_SNAPSHOT` | `freestyle/ubuntu-sm` | Default VM snapshot (2 vCPU / 4 GiB / 16 GB) |
| `SANDBOX_MAX_MINUTES` | `60` | Server-side `maxRunSeconds = max_minutes * 60` |
| `SANDBOX_IDLE_TIMEOUT_SECONDS` | `300` | Server-side idle pause timeout |
| `SANDBOX_MAX_CONCURRENT_VMS` | `4` | Concurrency guardrail limit before rejecting creation |
| `RCLONE_CONF_BASE64` | *(optional)* | Base64-encoded `rclone.conf` for VM-direct uploads (recommended) |
| `RCLONE_CONF_PATH` | *(optional)* | Fallback local path to `rclone.conf` |
| `RCLONE_REMOTE` | `gdrive` | Default `rclone` remote name |
| `RCLONE_BASE_PATH` | `freestyle-sandbox` | Default remote base directory |
| `RCLONE_ROOT_FOLDER_ID` | *(optional)* | Default Google Drive root folder ID (`--drive-root-folder-id`) |

---

## Architecture Overview

- **`src/freestyle_sandbox/config.py`**: Environment-first configuration (`SandboxConfig`), free-tier defaults, and `redact_secret()` masking.
- **`src/freestyle_sandbox/exceptions.py`**: Typed error hierarchy (`SandboxError`, `ConfigurationError`, `FreestyleApiError`, `QuotaGuardError`, `SandboxTimeoutError`, `ArtifactSecurityError`).
- **`src/freestyle_sandbox/client.py`**: Strict `FreestyleClient` built on `httpx.Client(follow_redirects=False)` matching [`docs/api-contract-v5.md`](docs/api-contract-v5.md) (VM lifecycle, `exec-await` with `202` background polling, Files API, Identities API).
- **`src/freestyle_sandbox/sandbox.py`**: `SandboxRunner` with concurrency quota guard, isolated `/workspace/<agent>/<task_id>` workdir, guaranteed `try ... finally` cleanup (`delete` / `pause`), and label-scoped `cleanup_managed_vms`.
- **`src/freestyle_sandbox/artifacts.py`**: Lightweight `pull_file` via v5 Files API and strictly guarded `rclone copy` builder/executor.
- **`src/freestyle_sandbox/ssh.py`**: Single-VM scoped temporary SSH Identity/Token issuance (masked by default) and revocation.
- **`src/freestyle_sandbox/cli.py`**: JSON-first CLI (`freestyle-sandbox`) with unified `{"ok": true|false, ...}` envelopes and standard exit codes (`0`, `1`, `2`, `124`).
- **`src/freestyle_sandbox/mcp_server.py`**: MCP Server (`freestyle-sandbox-mcp`) reusing the Core layer 100%, compatible with `mcp` 1.x (`FastMCP`) and 2.x (`MCPServer`).
- **`skill/SKILL.md`**: Agent skill specification for invoking the CLI and MCP tools safely.
- **`docs/agent-setup-prompts.md`**: Ready-to-paste Agent-driven setup, smoke test, and upgrade prompts.

---

## Development & Tests

```bash
.venv/bin/ruff check .
.venv/bin/pytest -v
```
