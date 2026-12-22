"""Freestyle v5 REST API client based strictly on docs/api-contract-v5.md."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from .config import DEFAULT_SNAPSHOT, SandboxConfig
from .exceptions import ConfigurationError, FreestyleApiError, SandboxTimeoutError

NetworkMode = Literal["public", "none"]
BACKGROUND_AFTER_HEADER = "x-freestyle-background-after-secs"
BACKGROUND_REQUEST_ID_HEADER = "x-freestyle-background-request-id"
SYNC_EXEC_TIMEOUT_MAX_SECONDS = 300.0


@dataclass(frozen=True)
class ExecResult:
    """Structured result from POST /v5/vms/{vmIdOrSlug}/exec-await."""

    status_code: int
    stdout: str
    stderr: str
    request_id: str | None = None

    @property
    def ok(self) -> bool:
        return self.status_code == 0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "statusCode": self.status_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }
        if self.request_id is not None:
            payload["requestId"] = self.request_id
        return payload


def build_firewall_spec(network: NetworkMode = "public") -> dict[str, Any]:
    """Build a strict FirewallSpec matching the v5 OpenAPI schema."""
    if network == "public":
        return {
            "rules": [
                {
                    "action": "allow",
                    "source": {},
                    "destination": {"public": True},
                    "description": "Allow outbound internet",
                }
            ]
        }
    if network == "none":
        return {"rules": []}
    raise ConfigurationError(f"Invalid network mode {network!r}. Expected 'public' or 'none'.")


class FreestyleClient:
    """Synchronous HTTP client for the Freestyle v5 VM REST API.

    Always configures `follow_redirects=False` so Bearer credentials are never
    forwarded across origins.
    """

    def __init__(
        self,
        config: SandboxConfig | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep_fn: Any = time.sleep,
    ) -> None:
        self.config = config or SandboxConfig.from_env()
        api_key = self.config.require_api_key()
        self._api_key = api_key
        self._sleep = sleep_fn
        self._client = httpx.Client(
            base_url=self.config.base_url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
            timeout=self.config.http_timeout_seconds,
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> FreestyleClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _sanitize_text(self, text: str) -> str:
        if self._api_key and self._api_key in text:
            return text.replace(self._api_key, "***REDACTED***")
        return text

    def _raise_for_error(self, resp: httpx.Response) -> None:
        if resp.is_success:
            return
        raw_preview = self._sanitize_text(resp.text[:500])
        code = f"HTTP_{resp.status_code}"
        message = f"Freestyle API returned HTTP {resp.status_code}"
        try:
            body = resp.json()
            if isinstance(body, dict):
                code = str(body.get("code") or code)
                message = self._sanitize_text(str(body.get("message") or message))
        except Exception:
            if raw_preview:
                message = f"{message}: {raw_preview}"
        raise FreestyleApiError(
            message,
            status_code=resp.status_code,
            code=code,
            raw_body=raw_preview,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        return self._client.request(
            method,
            path,
            params=params,
            json=json_body,
            content=content,
            headers=headers,
            timeout=timeout if timeout is not None else self.config.http_timeout_seconds,
        )

    # ------------------------------------------------------------------
    # VM Lifecycle (/v5/vms)
    # ------------------------------------------------------------------

    def list_vms(self) -> dict[str, Any]:
        resp = self._request("GET", "/v5/vms")
        self._raise_for_error(resp)
        return resp.json()

    def create_vm(
        self,
        *,
        snapshot_id: str | None = None,
        network: NetworkMode = "public",
        slug: str | None = None,
        metadata: dict[str, str] | None = None,
        max_run_seconds: int | None = None,
        idle_timeout_seconds: int | None = None,
        max_run_total_seconds: int | None = None,
        ttl_seconds: int | None = None,
        auto_delete_seconds: int | None = None,
        automatic_restart: bool | None = None,
    ) -> dict[str, Any]:
        resolved_snapshot = (
            snapshot_id or self.config.default_snapshot or DEFAULT_SNAPSHOT
        ).strip()
        if not resolved_snapshot:
            raise ConfigurationError("snapshot_id cannot be empty.")

        resolved_max_run = (
            self.config.max_run_seconds if max_run_seconds is None else int(max_run_seconds)
        )
        resolved_idle = (
            self.config.idle_timeout_seconds
            if idle_timeout_seconds is None
            else int(idle_timeout_seconds)
        )

        payload: dict[str, Any] = {
            "snapshotId": resolved_snapshot,
            "firewall": build_firewall_spec(network),
            "maxRunSeconds": resolved_max_run,
            "idleTimeoutSeconds": resolved_idle,
        }
        if slug is not None:
            payload["slug"] = slug
        if metadata is not None:
            payload["metadata"] = {str(k): str(v) for k, v in metadata.items()}
        if max_run_total_seconds is not None:
            payload["maxRunTotalSeconds"] = int(max_run_total_seconds)
        if ttl_seconds is not None:
            payload["ttlSeconds"] = int(ttl_seconds)
        if auto_delete_seconds is not None:
            payload["autoDeleteSeconds"] = int(auto_delete_seconds)
        if automatic_restart is not None:
            payload["automaticRestart"] = bool(automatic_restart)

        resp = self._request("POST", "/v5/vms", json_body=payload)
        self._raise_for_error(resp)
        return resp.json()

    def get_vm(self, vm_id_or_slug: str) -> dict[str, Any]:
        resp = self._request("GET", f"/v5/vms/{vm_id_or_slug}")
        self._raise_for_error(resp)
        return resp.json()

    def patch_vm(
        self,
        vm_id_or_slug: str,
        *,
        slug: str | None = None,
        display_name: str | None = None,
        metadata: dict[str, str] | None = None,
        max_run_seconds: int | None = None,
        idle_timeout_seconds: int | None = None,
        max_run_total_seconds: int | None = None,
        ttl_seconds: int | None = None,
        auto_delete_seconds: int | None = None,
        automatic_restart: bool | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if slug is not None:
            payload["slug"] = slug
        if display_name is not None:
            payload["displayName"] = display_name
        if metadata is not None:
            payload["metadata"] = {str(k): str(v) for k, v in metadata.items()}
        if max_run_seconds is not None:
            payload["maxRunSeconds"] = int(max_run_seconds)
        if idle_timeout_seconds is not None:
            payload["idleTimeoutSeconds"] = int(idle_timeout_seconds)
        if max_run_total_seconds is not None:
            payload["maxRunTotalSeconds"] = int(max_run_total_seconds)
        if ttl_seconds is not None:
            payload["ttlSeconds"] = int(ttl_seconds)
        if auto_delete_seconds is not None:
            payload["autoDeleteSeconds"] = int(auto_delete_seconds)
        if automatic_restart is not None:
            payload["automaticRestart"] = bool(automatic_restart)

        resp = self._request("PATCH", f"/v5/vms/{vm_id_or_slug}", json_body=payload)
        self._raise_for_error(resp)
        return resp.json()

    def pause_vm(
        self,
        vm_id_or_slug: str,
        *,
        wait: bool = False,
        timeout_secs: float = 60.0,
    ) -> dict[str, Any]:
        resp = self._request("POST", f"/v5/vms/{vm_id_or_slug}/pause")
        self._raise_for_error(resp)
        vm = resp.json()
        if wait and vm.get("state") != "paused":
            return self._wait_for_state(vm_id_or_slug, "paused", timeout_secs=timeout_secs)
        return vm

    def start_vm(
        self,
        vm_id_or_slug: str,
        *,
        wait: bool = False,
        timeout_secs: float = 60.0,
    ) -> dict[str, Any]:
        resp = self._request("POST", f"/v5/vms/{vm_id_or_slug}/start")
        self._raise_for_error(resp)
        vm = resp.json()
        if wait and vm.get("state") != "running":
            return self._wait_for_state(vm_id_or_slug, "running", timeout_secs=timeout_secs)
        return vm

    def delete_vm(self, vm_id_or_slug: str) -> bool:
        resp = self._request("DELETE", f"/v5/vms/{vm_id_or_slug}")
        if resp.status_code in (200, 202, 204):
            return True
        self._raise_for_error(resp)
        return True

    def _wait_for_state(
        self,
        vm_id_or_slug: str,
        target_state: str,
        *,
        timeout_secs: float = 60.0,
        poll_interval_secs: float = 0.5,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_secs
        last_state: str | None = None
        while time.monotonic() < deadline:
            vm = self.get_vm(vm_id_or_slug)
            last_state = vm.get("state")
            if last_state == target_state:
                return vm
            self._sleep(poll_interval_secs)
        raise SandboxTimeoutError(
            f"Timed out waiting for VM {vm_id_or_slug} to reach state={target_state!r} "
            f"(last={last_state!r})."
        )

    # ------------------------------------------------------------------
    # Command Execution (/exec-await & /v5/background-requests)
    # ------------------------------------------------------------------

    def exec_command(
        self,
        vm_id_or_slug: str,
        command: str,
        *,
        timeout_seconds: float = 30.0,
        env: dict[str, str] | None = None,
        linux_user: str | None = None,
        stdin_b64: str | None = None,
        background_after_secs: int | None = None,
        poll_interval_secs: float = 1.0,
    ) -> ExecResult:
        if timeout_seconds <= 0:
            raise ConfigurationError("timeout_seconds must be > 0.")

        payload: dict[str, Any] = {
            "command": command,
            "timeoutMs": int(timeout_seconds * 1000),
        }
        if env is not None:
            payload["env"] = {str(k): str(v) for k, v in env.items()}
        if linux_user is not None:
            payload["linuxUser"] = linux_user
        if stdin_b64 is not None:
            payload["stdin"] = stdin_b64

        headers: dict[str, str] = {}
        effective_bg_after = background_after_secs
        if effective_bg_after is None and timeout_seconds > SYNC_EXEC_TIMEOUT_MAX_SECONDS:
            effective_bg_after = int(SYNC_EXEC_TIMEOUT_MAX_SECONDS)
        if effective_bg_after is not None:
            if effective_bg_after < 0:
                raise ConfigurationError("background_after_secs must be >= 0.")
            headers[BACKGROUND_AFTER_HEADER] = str(effective_bg_after)

        http_timeout = max(self.config.http_timeout_seconds, min(timeout_seconds, 300.0) + 15.0)
        resp = self._request(
            "POST",
            f"/v5/vms/{vm_id_or_slug}/exec-await",
            json_body=payload,
            headers=headers or None,
            timeout=http_timeout,
        )

        request_id: str | None = None
        if resp.status_code == 202:
            request_id = self._extract_background_request_id(resp)
            resp = self._poll_background_request(
                request_id,
                timeout_seconds=timeout_seconds,
                poll_interval_secs=poll_interval_secs,
            )

        self._raise_for_error(resp)
        body = resp.json()
        return ExecResult(
            status_code=int(body.get("statusCode", -1)),
            stdout=str(body.get("stdout") or ""),
            stderr=str(body.get("stderr") or ""),
            request_id=request_id,
        )

    def _extract_background_request_id(self, resp: httpx.Response) -> str:
        req_id = resp.headers.get(BACKGROUND_REQUEST_ID_HEADER)
        if req_id:
            return req_id
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("requestId"):
                return str(body["requestId"])
        except Exception:
            pass
        raise FreestyleApiError(
            "HTTP 202 response missing background requestId.",
            status_code=202,
            code="MISSING_REQUEST_ID",
        )

    def _poll_background_request(
        self,
        request_id: str,
        *,
        timeout_seconds: float,
        poll_interval_secs: float = 1.0,
    ) -> httpx.Response:
        deadline = time.monotonic() + timeout_seconds
        while True:
            resp = self._request("GET", f"/v5/background-requests/{request_id}")
            if resp.status_code != 202:
                return resp
            if time.monotonic() >= deadline:
                raise SandboxTimeoutError(
                    f"Timed out polling background request {request_id} after {timeout_seconds}s."
                )
            self._sleep(poll_interval_secs)

    # ------------------------------------------------------------------
    # Filesystem API (/v5/vms/{vmIdOrSlug}/fs/*)
    # ------------------------------------------------------------------

    def read_file(
        self,
        vm_id_or_slug: str,
        path: str,
        *,
        byte_range: str | None = None,
    ) -> bytes:
        headers = {"Range": byte_range} if byte_range else None
        resp = self._request(
            "GET",
            f"/v5/vms/{vm_id_or_slug}/fs/read",
            params={"path": path},
            headers=headers,
        )
        self._raise_for_error(resp)
        return resp.content

    def write_file(
        self,
        vm_id_or_slug: str,
        path: str,
        data: bytes | str,
        *,
        mode: int | None = None,
        sha256: str | None = None,
    ) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        params: dict[str, Any] = {"path": path}
        if mode is not None:
            params["mode"] = int(mode)
        if sha256 is not None:
            params["sha256"] = sha256
        resp = self._request(
            "PUT",
            f"/v5/vms/{vm_id_or_slug}/fs/write",
            params=params,
            content=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        self._raise_for_error(resp)

    # ------------------------------------------------------------------
    # Identities & Scoped Tokens (/v5/identities)
    # ------------------------------------------------------------------

    def list_identities(self) -> dict[str, Any]:
        resp = self._request("GET", "/v5/identities")
        self._raise_for_error(resp)
        return resp.json()

    def create_identity(self, *, managed: bool = False) -> dict[str, Any]:
        resp = self._request("POST", "/v5/identities", json_body={"managed": bool(managed)})
        self._raise_for_error(resp)
        return resp.json()

    def get_identity(self, identity_id: str) -> dict[str, Any]:
        resp = self._request("GET", f"/v5/identities/{identity_id}")
        self._raise_for_error(resp)
        return resp.json()

    def delete_identity(self, identity_id: str) -> None:
        resp = self._request("DELETE", f"/v5/identities/{identity_id}")
        if resp.status_code in (200, 204):
            return
        self._raise_for_error(resp)

    def grant_vm_permission(
        self,
        identity_id: str,
        vm_id: str,
        *,
        allowed_linux_users: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"vmId": vm_id}
        if allowed_linux_users is not None:
            payload["allowedLinuxUsers"] = list(allowed_linux_users)
        resp = self._request(
            "POST",
            f"/v5/identities/{identity_id}/permissions/vm",
            json_body=payload,
        )
        self._raise_for_error(resp)
        return resp.json()

    def list_identity_tokens(self, identity_id: str) -> list[dict[str, Any]]:
        resp = self._request("GET", f"/v5/identities/{identity_id}/tokens")
        self._raise_for_error(resp)
        return resp.json()

    def create_identity_token(
        self,
        identity_id: str,
        *,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"expiresAt": expires_at} if expires_at is not None else {}
        resp = self._request(
            "POST",
            f"/v5/identities/{identity_id}/tokens",
            json_body=body,
        )
        self._raise_for_error(resp)
        return resp.json()

    def revoke_identity_token(self, identity_id: str, token_id: str) -> None:
        resp = self._request("DELETE", f"/v5/identities/{identity_id}/tokens/{token_id}")
        if resp.status_code in (200, 204):
            return
        self._raise_for_error(resp)
