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
from .discovery import A2A_PROTOCOL_VERSION


def _norm(v: str) -> str:
    return (v or "").strip()


def classify_a2a_error(exc: BaseException) -> tuple[str, str]:
    """Bucket a client failure into a short kind plus a raw detail.

    The kind is the part a user (or a later diagnostic view) reads at
    a glance -- unreachable / auth / timeout / server_error and so
    on -- while the detail keeps the original exception text for
    whoever digs further. Shared by the send and poll tools so both
    record the same vocabulary.
    """
    # Some callers wrap the failure before it reaches here:
    # verify_first_use() raises a plain RuntimeError ``from`` the
    # httpx error, so classifying only the wrapper would record
    # kind="RuntimeError" and lose the HTTP status / connection /
    # timeout category the wrapped error carries. Walk the explicit
    # cause chain until a classifiable failure turns up.
    seen: set[int] = set()
    while id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            if code in (401, 403):
                return "auth", f"HTTP {code}"
            if code == 404:
                return "not_found", f"HTTP {code}"
            if code >= 500:
                return "server_error", f"HTTP {code}"
            return f"http_{code}", f"HTTP {code}"
        if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
            return "unreachable", str(exc)
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            # TimeoutError is the built-in poll_task() raises when its
            # polling deadline passes; it is not an httpx exception.
            return "timeout", str(exc)
        if exc.__cause__ is None:
            break
        exc = exc.__cause__
    return type(exc).__name__, str(exc)


# A2A 1.0 interrupted states: the task stopped and waits for the client
# (a blocking send returns there too, §3.2.2), so a poll stops on them.
INTERRUPTED_STATES = frozenset(
    {"TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED"}
)


def task_state(task: Any) -> str:
    """The state of a task response (standard, enveloped or legacy shape)."""
    raw = task.get("task") or task if isinstance(task, dict) else None
    status = raw.get("status") if isinstance(raw, dict) else None
    if isinstance(status, dict):
        return str(status.get("state") or "").upper()
    return str(status or "").upper()


def input_request(task: Any) -> Optional[dict[str, str]]:
    """``{"task_id", "question"}`` when the task waits for the client's input.

    The question is the text of the task's status message (A2A §6.3).
    The client answers by sending a message that names ``task_id``.
    """
    if task_state(task) != "TASK_STATE_INPUT_REQUIRED":
        return None
    raw = task.get("task") or task if isinstance(task, dict) else {}
    status = raw.get("status") if isinstance(raw, dict) else None
    message = status.get("message") if isinstance(status, dict) else None
    parts = message.get("parts") if isinstance(message, dict) else None
    question = "\n".join(
        str(part.get("text"))
        for part in (parts or [])
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    )
    return {"task_id": str(raw.get("id") or ""), "question": question}


def _is_terminal_subscribe(response: Any) -> bool:
    """Whether a 400 is the UnsupportedOperationError for a terminal task."""
    try:
        response.read()
        body = response.json()
    except Exception:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    return any(
        isinstance(item, dict)
        and item.get("reason") == "UNSUPPORTED_OPERATION"
        and item.get("domain") == "a2a-protocol.org"
        for item in (details or ())
    )


def _requires_legacy_message_content(response: Any) -> bool:
    """Whether a 422 is the pre-upgrade server requiring message.content.

    The legacy request model reports the missing field in the
    FastAPI validation detail as a ``missing`` entry whose location
    ends in ``message.content``; the standard model has no such
    field and can never produce that entry.
    """
    try:
        body = response.json()
    except Exception:
        return False
    detail = body.get("detail") if isinstance(body, dict) else None
    if not isinstance(detail, list):
        return False
    for entry in detail:
        if not isinstance(entry, dict):
            continue
        loc = entry.get("loc") or []
        if (
            len(loc) >= 2
            and loc[-2] == "message"
            and loc[-1] == "content"
            and (
                entry.get("type") == "missing"
                or "field required" in str(entry.get("msg") or "").lower()
            )
        ):
            return True
    return False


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

    def _standard_headers(self) -> dict[str, str]:
        # The A2A versioning contract requires the client to name
        # the protocol version it speaks; a server that does not
        # see the header must treat the request as version 0.3 and
        # can reject or misread the 1.0 payloads sent below. The
        # explicit legacy fallback requests keep the plain auth
        # headers, so pre-upgrade servers see exactly the requests
        # the old client sent.
        headers = self._auth_headers()
        headers["A2A-Version"] = A2A_PROTOCOL_VERSION
        return headers

    def get_agent_card(self) -> dict[str, Any]:
        r = self._client.get("/.well-known/agent-card.json")
        r.raise_for_status()
        return r.json()

    def get_extended_agent_card(self) -> dict[str, Any]:
        r = self._client.get("/extendedAgentCard", headers=self._standard_headers())
        r.raise_for_status()
        return r.json()

    def claim_pairing_token(self, code: str) -> str:
        """Exchange a one-time pairing code for the server's bearer token.

        UPnP discovery extension, Section 8. The request carries no
        authorization header: the code -- read by the operator on the
        server console and typed into the register call -- is itself
        the credential, and the server accepts it exactly once.
        """
        r = self._client.post("/pairing/claim", json={"code": str(code)})
        r.raise_for_status()
        token = r.json().get("token")
        if not token:
            raise ValueError("pairing claim returned no token")
        return str(token)

    def send_message(
        self,
        *,
        text: str,
        return_immediately: bool = False,
        context_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        from uuid import uuid4

        message: dict[str, Any] = {
            "messageId": str(uuid4()),
            "role": "ROLE_USER",
            "parts": [{"text": text}],
        }
        if task_id:
            # Answer a task that waits for input (A2A §3.4): the
            # message continues that task; the server supplies the
            # task's contextId when none is sent.
            message["taskId"] = str(task_id)
        if context_id:
            # Continue an existing conversation: the server replays
            # the earlier completed turns of this context ahead of the
            # new message. Without a contextId the server starts a new
            # context and names it in the returned task.
            message["contextId"] = str(context_id)
        payload = {
            "message": message,
            "configuration": {"returnImmediately": bool(return_immediately)},
        }
        r = self._client.post(
            "/message:send", json=payload, headers=self._standard_headers()
        )
        if r.status_code == 422 and _requires_legacy_message_content(r):
            # Pre-upgrade UAG server: its request model requires the
            # flat message.content field and the top-level
            # returnImmediately flag, so the standard payload is
            # rejected with a 422 naming message.content as missing
            # before any task is created. Resend once in the legacy
            # shape — validation ran before the handler, so no task
            # exists yet and the retry cannot duplicate one. A 422
            # for any other field is a real request error and is
            # raised below, not retried.
            legacy_payload = {
                "message": {"role": "user", "content": text},
                "returnImmediately": bool(return_immediately),
            }
            r = self._client.post(
                "/message:send", json=legacy_payload, headers=self._auth_headers()
            )
        r.raise_for_status()
        return r.json()

    def get_task(self, task_id: str) -> dict[str, Any]:
        r = self._client.get(f"/tasks/{task_id}", headers=self._standard_headers())
        r.raise_for_status()
        return r.json()

    def list_tasks(self, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        limit = max(0, int(limit))
        offset = max(0, int(offset))
        # The standard ListTasks contract defines pageToken as an
        # opaque token returned by a previous call, not a numeric
        # offset: a server that validates tokens rejects a fabricated
        # "0". Send no token for the first page, follow the returned
        # nextPageToken values opaquely, and skip/take client-side so
        # the offset-based signature keeps working against servers
        # with opaque cursors.
        #
        # The offset must be applied exactly once. The upgraded UAG
        # server honors the legacy offset parameter whenever no
        # pageToken is present, so sending the requested offset along
        # with the standard fields would make it skip once on the
        # server and again here. The first request therefore carries
        # neutral legacy parameters (the whole offset+limit window
        # starting at 0): a standard server ignores them, the
        # upgraded server starts at 0, and a pre-standard server —
        # which applies limit/offset itself and reports no paging
        # fields back — is detected from that first response and
        # re-asked once with the exact limit/offset, whose response
        # is then returned as-is.
        collected: list[Any] = []
        skip = offset
        token = ""
        next_token = ""
        total_size: Optional[int] = None
        first = True
        while True:
            want = skip + (limit - len(collected))
            # The standard contract caps pageSize at 100: a server
            # that validates the limit rejects a larger request
            # outright (limit=100, offset=1 would otherwise ask for
            # 101). Cap each request and let the token-following loop
            # fetch the rest of the skip/take window on later pages.
            params: dict[str, Any] = {"pageSize": min(100, max(1, want))}
            if first:
                params["limit"] = offset + limit
                params["offset"] = 0
            if token:
                params["pageToken"] = token
            r = self._client.get(
                "/tasks", params=params, headers=self._standard_headers()
            )
            r.raise_for_status()
            body = r.json()
            tasks = body.get("tasks") or []
            next_token = str(body.get("nextPageToken") or "")
            if first and (
                not next_token
                and not body.get("pageSize")
                and not body.get("totalSize")
            ):
                # Pre-standard server: the probe above applied the
                # neutral window, not the requested slice. Ask again
                # with the exact legacy parameters and return that
                # response untouched, as the old client did.
                r = self._client.get(
                    "/tasks",
                    params={"limit": limit, "offset": offset},
                    headers=self._auth_headers(),
                )
                r.raise_for_status()
                return r.json()
            first = False
            if isinstance(body.get("totalSize"), int):
                total_size = body["totalSize"]
            usable = tasks[skip:]
            skip = max(0, skip - len(tasks))
            take = usable[: limit - len(collected)]
            collected.extend(take)
            if len(usable) > len(take):
                # The page held more than was asked for; no token can
                # be minted into the middle of it, so do not hand the
                # page's own next token out as a continuation.
                next_token = ""
            if (
                len(collected) >= limit
                or not next_token
                or next_token == token
                or not tasks
            ):
                break
            token = next_token
        return {
            "tasks": collected,
            "nextPageToken": next_token,
            "pageSize": limit,
            "totalSize": total_size if total_size is not None else len(collected),
        }

    def poll_task(self, *, task_id: str, interval_ms: int = 500) -> dict[str, Any]:
        """Poll a task until it reaches a terminal or interrupted state.

        An interrupted task (input-required, auth-required) waits for
        this client, so polling longer would only run into the timeout.
        """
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
            if state in terminal or state in INTERRUPTED_STATES:
                return task
            if time.monotonic() >= deadline:
                raise TimeoutError(f"A2A task polling timed out: {task_id}")
            time.sleep(max(0.05, interval_ms / 1000.0))

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        r = self._client.post(
            f"/tasks/{task_id}:cancel", headers=self._standard_headers()
        )
        r.raise_for_status()
        return r.json()

    def get_checkpoint(self, task_id: str) -> dict[str, Any]:
        r = self._client.get(
            f"/tasks/{task_id}/checkpoint", headers=self._standard_headers()
        )
        r.raise_for_status()
        return r.json()

    def save_checkpoint(
        self, task_id: str, checkpoint: dict[str, Any]
    ) -> dict[str, Any]:
        r = self._client.post(
            f"/tasks/{task_id}/checkpoint",
            json={"checkpoint": checkpoint},
            headers=self._standard_headers(),
        )
        r.raise_for_status()
        return r.json()

    def subscribe_task(self, task_id: str):
        """Yield task events from the remote SSE subscription endpoint."""
        import json

        with self._client.stream(
            "POST", f"/tasks/{task_id}:subscribe", headers=self._standard_headers()
        ) as response:
            if response.status_code == 400 and _is_terminal_subscribe(response):
                # A2A 1.0: a terminal task cannot be subscribed to; its
                # final state is the only event left, so yield it once.
                yield {"task": self.get_task(task_id)}
                return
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
