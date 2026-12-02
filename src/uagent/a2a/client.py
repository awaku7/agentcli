from __future__ import annotations

from typing import Any, Optional

try:
    import httpx
except ImportError:
    from .._pip_auto import install_with_status as _install_httpx

    _install_httpx("httpx")
    import httpx

from ..auth import (
    CredentialKind,
    CredentialStore,
    get_default_credential_store,
    resolve_credential_secret,
)
from ..env_utils import env_get
from ..runtime.observability.bootstrap import get_observability_backend


def _norm(v: str) -> str:
    return (v or "").strip()


class A2AClient:
    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
        timeout_sec: float = 60.0,
        credential_store: CredentialStore | None = None,
        credential_name: str = "a2a/default",
    ) -> None:
        self.base_url = _norm(
            base_url or env_get("UAGENT_A2A_BASE_URL", "http://127.0.0.1:8765")
        )
        self.credential_store = credential_store or get_default_credential_store()
        self.token = _norm(
            token
            or resolve_credential_secret(
                credential_name,
                kind=CredentialKind.A2A,
                store=self.credential_store,
                env_names=("UAGENT_A2A_TOKEN",),
            )
            or ""
        )
        self.timeout_sec = float(timeout_sec)
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout_sec)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def _auth_headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            get_observability_backend().inject_context(headers)
        except Exception:
            pass
        return headers

    def get_agent_card(self) -> dict[str, Any]:
        r = self._client.get("/.well-known/agent-card.json")
        r.raise_for_status()
        return r.json()

    def get_extended_agent_card(self) -> dict[str, Any]:
        r = self._client.get("/extendedAgentCard", headers=self._auth_headers())
        r.raise_for_status()
        return r.json()

    def send_message(
        self, *, text: str, return_immediately: bool = False
    ) -> dict[str, Any]:
        from uuid import uuid4

        payload = {
            "message": {
                "messageId": str(uuid4()),
                "role": "ROLE_USER",
                "parts": [{"text": text}],
            },
            "configuration": {"returnImmediately": bool(return_immediately)},
        }
        r = self._client.post(
            "/message:send", json=payload, headers=self._auth_headers()
        )
        r.raise_for_status()
        return r.json()

    def get_task(self, task_id: str) -> dict[str, Any]:
        r = self._client.get(f"/tasks/{task_id}", headers=self._auth_headers())
        r.raise_for_status()
        return r.json()

    def list_tasks(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        r = self._client.get(
            "/tasks",
            params={"pageSize": int(limit), "pageToken": str(int(offset))},
            headers=self._auth_headers(),
        )
        r.raise_for_status()
        return r.json()

    def poll_task(self, *, task_id: str, interval_ms: int = 500) -> dict[str, Any]:
        """Poll a task until it reaches a terminal state."""
        import time

        terminal = {
            "TASK_STATE_COMPLETED",
            "TASK_STATE_FAILED",
            "TASK_STATE_CANCELED",
            "TASK_STATE_REJECTED",
            # Legacy internal spellings, for older servers.
            "SUCCEEDED",
            "FAILED",
            "CANCELLED",
        }
        deadline = time.monotonic() + max(1.0, self.timeout_sec)
        while True:
            task = self.get_task(task_id)
            # Pre-upgrade servers wrap the task in a {"task": ...}
            # envelope whose status is a plain legacy string; unwrap
            # it before reading the status, as
            # RemoteAgentRuntime.wait() does.
            raw = task.get("task") or task
            status = raw.get("status") if isinstance(raw, dict) else None
            state = (
                str(status.get("state") or "").upper()
                if isinstance(status, dict)
                else str(status or "").upper()
            )
            if state in terminal:
                return task
            if time.monotonic() >= deadline:
                raise TimeoutError(f"A2A task polling timed out: {task_id}")
            time.sleep(max(0.05, interval_ms / 1000.0))

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        r = self._client.post(f"/tasks/{task_id}:cancel", headers=self._auth_headers())
        r.raise_for_status()
        return r.json()

    def get_checkpoint(self, task_id: str) -> dict[str, Any]:
        r = self._client.get(
            f"/tasks/{task_id}/checkpoint", headers=self._auth_headers()
        )
        r.raise_for_status()
        return r.json()

    def save_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any]
    ) -> dict[str, Any]:
        r = self._client.post(
            f"/tasks/{task_id}/checkpoint",
            json={"checkpoint": checkpoint},
            headers=self._auth_headers(),
        )
        r.raise_for_status()
        return r.json()

    def subscribe_task(self, task_id: str):
        """Yield task events from the remote SSE subscription endpoint."""
        import json

        with self._client.stream(
            "POST", f"/tasks/{task_id}:subscribe", headers=self._auth_headers()
        ) as response:
            response.raise_for_status()
            data: list[str] = []
            for line in response.iter_lines():
                if line.startswith("data: "):
                    data.append(line[6:])
                elif not line and data:
                    payload = "\n".join(data)
                    data.clear()
                    try:
                        yield json.loads(payload)
                    except json.JSONDecodeError:
                        continue
