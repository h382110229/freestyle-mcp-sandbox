# freestyle-mcp-sandbox

On-demand isolated Linux VM sandbox for AI agents powered by Freestyle v5 REST API (Python Core, JSON-first CLI, and upcoming Phase 2 MCP Server).

## Architecture Overview

- **`src/freestyle_sandbox/config.py`**: Environment-first configuration (`SandboxConfig`), free-tier defaults, and `redact_secret()` masking.
- **`src/freestyle_sandbox/exceptions.py`**: Typed error hierarchy (`SandboxError`, `ConfigurationError`, `FreestyleApiError`, `QuotaGuardError`, `SandboxTimeoutError`, `ArtifactSecurityError`).
- **`src/freestyle_sandbox/client.py`**: Strict `FreestyleClient` built on `httpx.Client(follow_redirects=False)` matching `docs/api-contract-v5.md` (VM lifecycle, `exec-await` with `202` background polling, Files API, Identities API).
- **`src/freestyle_sandbox/sandbox.py`**: `SandboxRunner` with concurrency quota guard, isolated `/workspace/<agent>/<task_id>` workdir, guaranteed `try ... finally` cleanup (`delete` / `pause`), and label-scoped `cleanup_managed_vms`.
- **`src/freestyle_sandbox/artifacts.py`**: Lightweight `pull_file` via v5 Files API and strictly guarded `rclone copy` builder/executor (forbids `sync`/`purge`/`delete`, requires `--drive-root-folder-id`, validates against path traversal).
- **`src/freestyle_sandbox/ssh.py`**: Single-VM scoped temporary SSH Identity/Token issuance (masked by default) and revocation.
- **`src/freestyle_sandbox/cli.py`**: JSON-first CLI (`freestyle-sandbox`) with unified `{"ok": true|false, ...}` envelopes and standard exit codes (`0`, `1`, `2`, `124`).
- **`skill/SKILL.md`**: Agent skill specification for invoking the CLI safely.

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
freestyle-sandbox ssh revoke <identity_id> --json
```

## Development & Tests

```bash
.venv/bin/ruff check .
.venv/bin/pytest -v
```
