# Freestyle VM REST API v5 Contract (Phase 0)

> Source: OpenAPI `3.1.0` embedded in `<script id="api-reference" type="application/json">` on `https://api.freestyle.sh/` (title: `Freestyle`, version: `0.1.0`, fetched on 2026-12-22).

## Authentication

Two `securitySchemes` are defined in the OpenAPI spec:

| Scheme | Type | Header | Scope |
| --- | --- | --- | --- |
| `apiKey` (default) | HTTP Bearer | `Authorization: Bearer <api key>` | Full account API access |
| `identityAccessToken` | API Key Header | `x-freestyle-identity-access-token: <token>` | Restricted to VMs granted to that identity (`exec` and terminal routes) |

## Error Response Format (`PublicErrorBody`)

All error responses return a JSON object with `code` and `message` (some errors include extra fields):

```json
{
  "code": "SCREAMING_SNAKE_CASE",
  "message": "Human-readable explanation"
}
```

Observed live error on `GET /v5/vms` (HTTP `401`):

```json
{
  "code": "INVALID_API_KEY",
  "message": "Invalid or unknown API key"
}
```

---

## Core Endpoint Matrix

### 1. VM Lifecycle (`/v5/vms`)

| Method | Path | Purpose | Status Codes |
| --- | --- | --- | --- |
| `GET` | `/v5/vms` | List account VMs with per-state counts (`ListVmsResponse`) | `200` |
| `POST` | `/v5/vms` | Create a VM (`CreateVmRequest`) | `200` / `201` (spec) |
| `GET` | `/v5/vms/{vmIdOrSlug}` | Fetch a single VM (`Vm`) | `200` |
| `PATCH` | `/v5/vms/{vmIdOrSlug}` | Update VM metadata/limits (`UpdateVmRequest`) | `200` |
| `DELETE` | `/v5/vms/{vmIdOrSlug}` | Delete VM and its owned rules | `200` / `204` |
| `POST` | `/v5/vms/{vmIdOrSlug}/pause` | Freeze running VM (preserving memory) | `200`, `404`, `409` |
| `POST` | `/v5/vms/{vmIdOrSlug}/start` | Boot stopped VM or resume paused VM | `200`, `404`, `409`, `503` |
| `POST` | `/v5/vms/{vmIdOrSlug}/resize` | Resize VM resources | `200` |
| `POST` | `/v5/vms/{vmIdOrSlug}/snapshot` | Snapshot VM | `200` |

#### `CreateVmRequest` key fields

- `firewall` (**required**): `FirewallSpec`. A VM gets **no implicit outbound or inbound network access**. To allow outbound internet:
  ```json
  {
    "firewall": {
      "rules": [
        {
          "action": "allow",
          "source": {},
          "destination": { "public": true },
          "description": "Allow outbound internet"
        }
      ]
    }
  }
  ```
  `{"rules": []}` is also valid (reachable only via mapped domain or SSH).
  Note: `action: "allow"` is **required** on every rule (no default). `FirewallEndpoint` rejects unknown fields (`additionalProperties: false`).
- `snapshotId` (`string | null`): e.g. `"freestyle/ubuntu-sm"`. Omit for platform default.
- `slug` (`string | null`): 1–63 chars of `[a-z0-9-]`, unique within account.
- `metadata` (`object`): up to 64 entries, keys and values ≤ 63 chars.
- `maxRunSeconds` (`int64 | null`): pause once a single run lasts this many seconds; `-1` or omit means no cap.
- `idleTimeoutSeconds` (`int64 | null`): pause after this many seconds without network activity; `-1` or omit means never.
- `maxRunTotalSeconds` (`int64 | null`): lifetime running budget; later `start` returns `409` once spent.
- `ttlSeconds` (`int64 | null`): hard delete deadline from creation time.
- `autoDeleteSeconds` (`int64 | null`): delete after this many seconds not running (`0` = ephemeral).
- `automaticRestart` (`boolean | null`): defaults to `true`; does not override manual pause/stop/idle timeout.

#### `ListVmsResponse` skeleton

```json
{
  "totalCount": 0,
  "runningCount": 0,
  "startingCount": 0,
  "pausingCount": 0,
  "pausedCount": 0,
  "stoppedCount": 0,
  "vms": [
    {
      "id": "string",
      "slug": "string | null",
      "state": "starting | running | pausing | paused | stopped",
      "resources": { "cpu": 2, "memory": 4096, "storage": 0 },
      "createdAt": "date-time",
      "updatedAt": "date-time"
    }
  ]
}
```

### 2. Command Execution & Async Background Polling

| Method | Path | Purpose | Status Codes |
| --- | --- | --- | --- |
| `POST` | `/v5/vms/{vmIdOrSlug}/exec-await` | Execute command through guest shell | `200`, `400`, `403`, `404`, `409` |
| `GET` | `/v5/background-requests/{requestId}` | Poll async background request | `200`, `202`, `404` |

#### `ExecRequest`

```json
{
  "command": "string (required)",
  "env": { "KEY": "VALUE" },
  "linuxUser": "string | null",
  "stdin": "base64 string | null (max 1 MiB decoded)",
  "timeoutMs": 30000
}
```

- `timeoutMs`: default `30000` (30 s); up to `300000` normally, or `86400000` with background requests and a native-exec-capable agent.
- `additionalProperties: false`.

#### `ExecResponse`

A non-zero command exit code is **still HTTP `200`**:

```json
{
  "statusCode": 0,
  "stdout": "string | null",
  "stderr": "string | null"
}
```

#### Background Polling

Send request header `x-freestyle-background-after-secs`. Once elapsed, the server answers `202 Accepted` with `requestId` (and header `x-freestyle-background-request-id`). Poll `GET /v5/background-requests/{requestId}`:
- `202`: `{ "requestId": "...", "status": "pending" }`
- Finished: replays the original call's exact status, headers, and body (results expire after 10 minutes).

### 3. Filesystem API (`/v5/vms/{vmIdOrSlug}/fs/*`)

| Method | Path | Purpose | Status Codes |
| --- | --- | --- | --- |
| `GET` | `/v5/vms/{vmIdOrSlug}/fs/dir` | List directory entries | `200` |
| `GET` | `/v5/vms/{vmIdOrSlug}/fs/exists` | Check path existence | `200` |
| `GET` | `/v5/vms/{vmIdOrSlug}/fs/stat` | Fetch path metadata | `200` |
| `POST` | `/v5/vms/{vmIdOrSlug}/fs/mkdir` | Create directory | `200` / `204` |
| `DELETE` | `/v5/vms/{vmIdOrSlug}/fs/remove` | Remove file or directory | `200` / `204` |
| `GET` | `/v5/vms/{vmIdOrSlug}/fs/read` | Stream raw bytes (supports `Range: bytes=...`) | `200`, `206`, `400`, `404`, `409`, `416` |
| `PUT` | `/v5/vms/{vmIdOrSlug}/fs/write` | Atomic write (raw body up to 16 GiB, or JSON body up to 32 MiB) | `204`, `400`, `404`, `409`, `413` |
| `POST` | `/v5/vms/{vmIdOrSlug}/fs/uploads` | Start chunked upload session (up to 16 GiB) | `200` / `201` |
| `GET` | `/v5/vms/{vmIdOrSlug}/fs/uploads/{uploadId}` | Get upload progress (`receivedBytes`) | `200` |
| `PUT` | `/v5/vms/{vmIdOrSlug}/fs/uploads/{uploadId}` | Append chunk bytes at offset | `200` / `204` |
| `DELETE` | `/v5/vms/{vmIdOrSlug}/fs/uploads/{uploadId}` | Abandon upload session | `200` / `204` |
| `POST` | `/v5/vms/{vmIdOrSlug}/fs/uploads/{uploadId}/commit` | Verify size/sha256 and atomically commit | `200` / `204` |

**Paused-state read note:** The OpenAPI description for `GET /fs/read` states bytes are *"streamed from the guest"*, and HTTP `409` indicates `VM_NON_RESPONSIVE`. In the 2026-12-22 live probe, calling `GET /v5/vms/{vmId}/fs/read?path=/etc/hostname` while the VM was confirmed `paused` returned **HTTP `200`** (`179.1 ms`, `application/octet-stream`, `13` bytes: `"freestyle-vm"`). Note: the probe did not re-check `GET /v5/vms/{vmId}` between `4b` and `5-start`, so whether the backend served directly from paused state or transparently woke the VM is unverified; from the caller's perspective, no explicit `/start` or `409` handling was triggered.

### 4. Identities & Scoped Tokens (`/v5/identities`)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/v5/identities` | List identities |
| `POST` | `/v5/identities` | Create identity (`{ "managed": bool }`) → `idn-<uuid>` |
| `GET` | `/v5/identities/{identity_id}` | Fetch identity |
| `DELETE` | `/v5/identities/{identity_id}` | Delete identity, its tokens, and grants |
| `GET` | `/v5/identities/{identity_id}/permissions/vm` | List VM grants for identity |
| `POST` | `/v5/identities/{identity_id}/permissions/vm` | Grant VM access (`{ "vmId": "...", "allowedLinuxUsers": [...] }`) → `vmp-<uuid>` |
| `GET` | `/v5/identities/{identity_id}/permissions/vm/{vm_id}` | Fetch grant on VM |
| `PATCH` | `/v5/identities/{identity_id}/permissions/vm/{vm_id}` | Update `allowedLinuxUsers` |
| `DELETE` | `/v5/identities/{identity_id}/permissions/vm/{vm_id}` | Revoke VM grant |
| `GET` | `/v5/identities/{identity_id}/tokens` | List identity access tokens |
| `POST` | `/v5/identities/{identity_id}/tokens` | Mint token (`{ "expiresAt": "rfc3339 | null" }`) → `tok-<uuid>` + `token` |
| `DELETE` | `/v5/identities/{identity_id}/tokens/{token_id}` | Revoke identity access token |

---

## Notable Gotchas & Differences vs. Expectations

1. **No standalone `/openapi.json` URL found in root HTML:** The OpenAPI `3.1.0` JSON is embedded directly in `GET https://api.freestyle.sh/` inside `<script id="api-reference" type="application/json">`.
2. **`firewall` is REQUIRED on `POST /v5/vms`:** Omitting it fails validation. Also, VMs have **no implicit outbound internet access**, and every rule requires explicit `action: "allow"`.
3. **Strict schemas (`additionalProperties: false`):** `FirewallSpec`, `CreateFirewallRuleRequest`, and `ExecRequest` reject unknown fields.
4. **Non-zero exit codes return HTTP `200`:** Check `ExecResponse.statusCode`, not HTTP status, for command success/failure.
5. **No `x-freestyle-background-after-secs` declared in OpenAPI `parameters` for `exec-await`:** It is documented in `GET /v5/background-requests/{requestId}` description, so Phase 1 clients should inject it explicitly as a header when needed.
6. **Live probe auth status (2026-12-22):** Previously returned HTTP `401` (`INVALID_API_KEY`); after updating `FREESTYLE_API_KEY`, the full live lifecycle probe (`scripts/probe_api.py --live`) passed with exit code `0`.

---

## Live Probe Results (2026-12-22)

Command: `.venv/bin/python scripts/probe_api.py --live` (exit code `0`)
Guardrails: `snapshotId="freestyle/ubuntu-sm"`, `maxRunSeconds=300`, `idleTimeoutSeconds=120`, temporary VM `vm-c1b190e34e2a490eb6b469cf8366e32b` deleted in `finally`.

### Step-by-Step HTTP Status & Latency

| Step | Request | HTTP Status | Latency | Notes |
| --- | --- | --- | --- | --- |
| `1-list-before` | `GET /v5/vms` | `200` | `79.2 ms` | `totalCount=0`, `runningCount=0` |
| `2-create` | `POST /v5/vms` | `201` | `384.0 ms` | Returned `state="running"` immediately |
| `3-exec-await` | `POST /v5/vms/{id}/exec-await` | `200` | `338.9 ms` | `statusCode=0`, `stderr=""` |
| `4-pause` | `POST /v5/vms/{id}/pause` | `200` | `322.7 ms` | Returned `state="paused"` synchronously |
| `4-verify-paused` | `GET /v5/vms/{id}` | `200` | `58.1 ms` | Confirmed `state="paused"` |
| `4b-paused-fs-read` | `GET /v5/vms/{id}/fs/read?path=/etc/hostname` | `200` | `179.1 ms` | `application/octet-stream`, `13` bytes (`"freestyle-vm"`) |
| `5-start` | `POST /v5/vms/{id}/start` | `200` | `179.7 ms` | Returned `state="running"` synchronously |
| `5-verify-running` | `GET /v5/vms/{id}` | `200` | `56.4 ms` | Confirmed `state="running"` |
| `6-cleanup-delete` | `DELETE /v5/vms/{id}` | `204` | `365.1 ms` | Temporary VM deleted |
| `6-verify-zero` | `GET /v5/vms` | `200` | `55.2 ms` | `totalCount=0`, `runningCount=0`, `vms=[]` |

### `freestyle/ubuntu-sm` Guest Environment (Live)

- **Allocated resources (API response):** `cpu: 2`, `memory: 4096` MiB, `storage: 16384` MiB
- **Kernel (`uname -a`):** `Linux freestyle-vm 6.1.102 #1 SMP PREEMPT_DYNAMIC Sun Nov  8 09:00:04 UTC 2026 x86_64 x86_64 x86_64 GNU/Linux`
- **Default user (`id`):** `uid=1000(ubuntu) gid=1000(ubuntu)` (in groups including `sudo`, `docker` (`103`))
- **CPUs (`nproc`):** `2`
- **Memory (`free -m`):** `3915` MiB total, `340` MiB used, `3564` MiB free, `217` MiB buff/cache, `3574` MiB available, `0` MiB swap
- **Docker (`docker --version`):** `Docker version 29.1.3, build 29.1.3-0ubuntu3~24.04.2`
- **Python (`python3 --version`):** `Python 3.12.3`

### `paused`-State `fs/read` Conclusion

- `GET /v5/vms/{id}/fs/read?path=/etc/hostname` while the VM was confirmed `paused` returned **HTTP `200`** in `179.1 ms` with body `"freestyle-vm"` (`13` bytes, `application/octet-stream`), **not** `409`.
- Note: The probe did not query `GET /v5/vms/{id}` between `4b-paused-fs-read` and `5-start`, so it did not distinguish between reading directly from paused state vs. transparent auto-wake.

### Observed State Transitions & Field Differences

1. **Synchronous transitions:** `POST /v5/vms` (`201`) returned `state="running"` immediately; `POST /pause` (`200`) returned `state="paused"` immediately; `POST /start` (`200`) returned `state="running"` immediately. No polling loops were triggered in this run (keeping `_wait_for_state` in Phase 1 is still good defensive practice).
2. **`snapshotId` resolution:** Requesting `snapshotId="freestyle/ubuntu-sm"` returned a resolved internal snapshot ID in the VM object (`sh-dde5b380c75243b69bf0e23f59a26c35`).
3. **Plan defaults:** `autoDeleteSeconds` defaulted to `2592000` (30 days) with `autoDeleteFromPlan: true`.
4. **`DELETE` status code:** Returned HTTP `204` with empty body.

