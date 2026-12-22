---
name: freestyle-sandbox
description: Run isolated Linux commands, Docker jobs, or multi-step builds in on-demand Freestyle v5 VMs via the JSON-first `freestyle-sandbox` CLI with built-in free-tier quota guardrails, artifact sync, and scoped SSH escape hatch.
---

# Freestyle Sandbox Skill

Use this skill when a task needs an isolated Linux environment (Docker, clean Python/Node build, untrusted script execution, or parallel task isolation) without leaving lingering cloud VMs behind.

## Trigger Scenarios

- Running tests, builds, or untrusted commands inside a clean Ubuntu 24.04 + Docker sandbox.
- Executing short or long-running (>300 s) shell jobs with automatic background polling.
- Pulling lightweight files back from a VM (including paused VMs) or generating guarded `rclone copy` commands.
- Issuing a temporary, single-VM scoped SSH access token for interactive debugging and revoking it afterward.

## Recommended Usage (`--json` first)

Always pass `--json` so stdout is a single machine-readable envelope:
- Success: `{"ok": true, "data": ...}`
- Failure: `{"ok": false, "error": {"type": "...", "code": "...", "message": "..."}}`

Exit codes: `0` success, `1` runtime/API error, `2` usage/guardrail rejection, `124` timeout.

### 1. One-shot isolated execution (preferred)

```bash
freestyle-sandbox run \
  --cmd "echo ok && pwd && nproc" \
  --agent my-agent \
  --task-id build-001 \
  --on-exit delete \
  --json
```

- Default snapshot: `freestyle/ubuntu-sm` (2 vCPU / 4 GiB / 16 GB).
- Runs inside `/workspace/<agent>/<task_id>`.
- Always cleans up in `finally` (`--on-exit delete` or `--on-exit pause`).

### 2. Inspect and clean up managed VMs

```bash
freestyle-sandbox vm list --json
freestyle-sandbox cleanup --json                  # dry-run inventory (managed VMs only)
freestyle-sandbox cleanup --apply --json          # delete running/starting managed VMs
freestyle-sandbox cleanup --apply --include-paused --json
```

### 3. Artifacts (Files API & guarded `rclone copy`)

```bash
# Lightweight file pull via v5 Files API (works even when paused)
freestyle-sandbox artifacts pull <vm_id> \
  --remote-path /workspace/my-agent/build-001/report.json \
  --local-path ./report.json \
  --json

# Guarded rclone copy (strictly forbids sync/purge/delete and requires root folder ID)
freestyle-sandbox artifacts rclone-copy <vm_id> \
  --source-dir /workspace/my-agent/build-001/out \
  --agent my-agent \
  --task-id build-001 \
  --root-folder-id <GDRIVE_FOLDER_ID> \
  --dry-run \
  --json
```

### 4. Scoped SSH escape hatch

```bash
# Issue single-VM identity & token (token masked by default)
freestyle-sandbox ssh issue <vm_id> --user ubuntu --json

# Reveal full token ONLY when the user explicitly requests it
freestyle-sandbox ssh issue <vm_id> --user ubuntu --reveal-token --json

# Always revoke and delete the temporary Identity when done
freestyle-sandbox ssh revoke <identity_id> --json
```

## Free-Tier & Safety Guardrails

1. **Snapshot default**: Always defaults to `freestyle/ubuntu-sm`.
2. **Server-side caps**: Every created VM injects `maxRunSeconds = max_minutes * 60` (default `3600`) and `idleTimeoutSeconds` (default `300`).
3. **Concurrency limit**: Refuses to create a new VM when `runningCount + startingCount >= 4` (`SANDBOX_MAX_CONCURRENT_VMS`), leaving headroom below the Free-tier limit of 5.
4. **No leaked VMs**: Use `--on-exit delete` for ephemeral runs and verify `runningCount: 0` with `freestyle-sandbox vm list --json`.
5. **No destructive rclone ops**: Only `rclone copy` with `--drive-root-folder-id` and destination `<remote>:<base>/<agent>/<task_id>/` is permitted.
6. **Secret hygiene**: Never print or log `FREESTYLE_API_KEY` or unmasked SSH tokens.
