"""Authenticated Remote RPC and streams for the supplier's Web runtime.

The vendor owns launch tokens, browser cookies, Remote descriptors and stream
lifetimes. This adapter carries its HTTP envelopes and one remote.mux socket;
platform lifecycle and transcript storage remain outside this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import websockets

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.engine.base import EngineStreamDetached
from astrabox.core.service.orchestrator.runtime.pty_terminal import (
    resolve_sandbox_endpoint,
    websocket_header_kwargs,
)
from astrabox.seams.sandbox_data import SandboxEndpoint

DSH_API_PORT = 44780
_REQUEST_TIMEOUT_SECONDS = 30.0
_CONNECT_TIMEOUT_SECONDS = 20.0


class DshApiError(RuntimeError):
    """Native gateway refusal with its machine-readable code retained."""

    def __init__(self, method: str, code: str, message: str) -> None:
        super().__init__(f"{method}: {code}: {message}")
        self.method = method
        self.code = code
        self.api_message = message


class DshApiLink:
    """One authenticated connection to the supplier's already-running service."""

    def __init__(
        self, *, endpoint: SandboxEndpoint, sandbox: Any = None,
        http_transport: Any = None,
    ) -> None:
        self.endpoint = endpoint
        self._sandbox = sandbox
        self._http_transport = http_transport
        self._headers = dict(endpoint.headers)
        self._frames: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._socket: Any = None
        self._pump: asyncio.Task[None] | None = None
        self._client: httpx.AsyncClient | None = None
        self._closed = False
        self._detached: str | None = None
        self._streams: dict[str, tuple[str, dict[str, Any]]] = {}
        self._openings: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._event_client_id: str | None = None
        self._process_identity: str | None = None

    @classmethod
    async def connect(
        cls, sandbox: Any, *, port: int = DSH_API_PORT,
        launch_url_path: str = "/home/agent/.deepseek-harness/web-url",
    ) -> "DshApiLink":
        endpoint, raw_launch_url = await asyncio.gather(
            resolve_sandbox_endpoint(sandbox, port),
            sandbox.files.read_bytes(launch_url_path),
        )
        link = cls(endpoint=endpoint, sandbox=sandbox)
        try:
            launch_url = raw_launch_url.decode("utf-8").strip()
            await link._authenticate(launch_url)
            await link._attach_downlinks()
        except BaseException:
            await link.close()
            raise
        return link

    @property
    def is_live(self) -> bool:
        return not self._closed and self._pump is not None and not self._pump.done()

    @property
    def process_identity(self) -> str:
        """The harness process this link reached, as a digest of its launch token.

        The vendor mints one random launch token per harness process
        (``@deepseek-ai/dsh-client-connection``), so a restarted harness
        answers under a different identity. The token itself is a credential
        and is never kept beyond the cookie exchange.
        """
        if self._process_identity is None:
            raise EngineStreamDetached("deepseek_harness link has not authenticated")
        return self._process_identity

    async def _authenticate(self, launch_url: str) -> None:
        tokens = parse_qs(urlparse(launch_url).query).get("token", [])
        if len(tokens) != 1 or not tokens[0]:
            raise EngineStreamDetached("deepseek_harness launch URL has no unique vendor token")
        try:
            response = await self._http_client().get(
                f"{self.endpoint.url}/?{urlencode({'token': tokens[0]})}",
                headers=self._headers,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            raise EngineStreamDetached("deepseek_harness token exchange transport failed") from None
        cookies = response.headers.get_list("set-cookie")
        if response.status_code != 303 or not cookies:
            raise EngineStreamDetached(
                f"deepseek_harness vendor token exchange failed (HTTP {response.status_code})"
            )
        self._headers["Cookie"] = "; ".join(value.split(";", 1)[0] for value in cookies)
        self._process_identity = hashlib.sha256(tokens[0].encode("utf-8")).hexdigest()[:16]

    async def call(
        self, method: str, payload: dict[str, Any], *, rpc_id: str | None = None,
    ) -> Any:
        """Send native named arguments; never invent parameter defaults."""
        if method == "session/follow":
            return await self.follow_session(payload["args"]["request"]["address"])
        body = {
            "type": "client-request", "rpcId": str(rpc_id or uuid.uuid4().hex),
            "method": method, "payload": dict(payload),
        }
        try:
            response = await self._http_client().post(
                f"{self.endpoint.url}/api/{method}",
                headers=self._headers,
                json=body,
            )
        except httpx.HTTPError as exc:
            raise EngineStreamDetached(f"deepseek_harness RPC {method!r} transport failed") from exc
        if response.status_code != 200:
            raise EngineStreamDetached(
                f"deepseek_harness RPC {method!r} returned HTTP {response.status_code}"
            )
        return _unwrap_result(method, response.json())

    async def upload_file(
        self,
        session_id: str,
        *,
        data: bytes,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Upload raw file bytes through DSH's native binary upload route."""

        query: dict[str, str] = {"sessionId": session_id}
        if name:
            query["name"] = name
        url = f"{self.endpoint.url}/api/session/uploadFileBinary?{urlencode(query)}"
        headers = {**self._headers, "Content-Type": "application/octet-stream"}
        try:
            response = await self._http_client().post(url, content=data, headers=headers)
        except httpx.HTTPError as exc:
            raise EngineStreamDetached(
                "deepseek_harness file upload transport failed"
            ) from exc
        if response.status_code != 200:
            raise EngineStreamDetached(
                f"deepseek_harness file upload returned HTTP {response.status_code}"
            )
        body = response.json()
        if isinstance(body, dict) and body.get("type") == "server-response":
            value = _unwrap_result("fileUploads/upload", body)
        elif isinstance(body, dict) and body.get("ok") is True:
            value = body.get("value")
        elif isinstance(body, dict) and body.get("ok") is False:
            error = body.get("error") if isinstance(body.get("error"), dict) else {}
            raise DshApiError(
                "fileUploads/upload",
                str(error.get("code") or "unknown"),
                str(error.get("message") or "no message"),
            )
        else:
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message="deepseek_harness file upload returned an unexpected envelope",
                status_code=502,
            )
        if not isinstance(value, dict) or not str(value.get("receiptId") or "").strip():
            raise APIError(
                code="AGENT_RUNTIME_ERROR",
                message="deepseek_harness file upload returned no receiptId",
                status_code=502,
            )
        return value

    async def restore_attachments(self) -> None:
        """Await the image's native attachment restore before opening a Session."""
        response = await self._http_client().post(
            f"{self.endpoint.url}/api/astrabox.attachments.restore",
            headers=self._headers,
        )
        if response.status_code != 200 or response.json().get("restored") is not True:
            raise EngineStreamDetached(
                f"deepseek_harness attachment restore failed (HTTP {response.status_code})"
            )

    async def respond(self, rpc_id: str, result: dict[str, Any]) -> bool:
        if self._event_client_id is None:
            raise EngineStreamDetached("deepseek_harness Remote event stream is not ready")
        if result.get("ok") is True:
            outcome = {"kind": "result", "value": result.get("value")}
        else:
            outcome = {"kind": "rejected", "error": result.get("error")}
        await self.call("$events/result", {"args": {
            "clientId": self._event_client_id, "eventId": rpc_id, "outcome": outcome,
        }})
        return True

    async def follow_session(self, address: dict[str, Any]) -> dict[str, Any]:
        """Follow one Session address once per link and return its opening snapshot.

        The snapshot's ``cursor`` is the last durable event it covers; every
        event after it arrives on :meth:`iter_frames` in order, preceded by the
        process-local assistant baseline taken at the same cut.

        ``activate`` asks the harness to resume a cold ordinary Agent, as its
        own Web client does; without it the follow only reads. The harness
        never activates a subagent Session through a follow.
        """
        key = json.dumps(address, sort_keys=True)
        if key not in self._snapshots:
            snapshot = await self._open_stream("session/follow", {"args": {"request": {
                "address": address, "maxMessages": 1, "assistantStream": True,
                "activate": True,
            }}})
            if snapshot.get("type") != "snapshot":
                raise EngineStreamDetached("deepseek_harness follow did not open with a snapshot")
            self._snapshots[key] = snapshot
        return self._snapshots[key]

    async def iter_frames(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            if self._detached is not None and self._frames.empty():
                raise EngineStreamDetached(self._detached)
            frame = await self._frames.get()
            if frame is None:
                raise EngineStreamDetached(self._detached or "deepseek_harness stream closed")
            yield frame

    async def _attach_downlinks(self) -> None:
        # The image's output carrier serves one collector; taking it over
        # closes any earlier one, so the session's reader is the only reader.
        self._socket = await websockets.connect(
            f"{self._ws_origin()}/astrabox/output?takeover=1",
            open_timeout=_CONNECT_TIMEOUT_SECONDS,
            **websocket_header_kwargs(self._headers),
        )
        self._pump = asyncio.create_task(self._pump_frames())
        ready = await self._open_stream("$events", {"args": {}})
        if ready.get("type") != "ready" or not ready.get("clientId"):
            raise EngineStreamDetached("deepseek_harness Remote events missing ready identity")
        self._event_client_id = str(ready["clientId"])

    async def _open_stream(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        stream_id = uuid.uuid4().hex
        opening: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._streams[stream_id] = (endpoint, payload)
        self._openings[stream_id] = opening
        await self._socket.send(json.dumps({
            "type": "open", "streamId": stream_id, "endpoint": endpoint, "payload": payload,
        }))
        try:
            return await asyncio.wait_for(opening, timeout=_REQUEST_TIMEOUT_SECONDS)
        except BaseException:
            self._streams.pop(stream_id, None)
            self._openings.pop(stream_id, None)
            await self._socket.send(json.dumps({"type": "cancel", "streamId": stream_id}))
            raise

    async def _pump_frames(self) -> None:
        try:
            async for raw in self._socket:
                message = json.loads(raw)
                if not isinstance(message, dict):
                    raise EngineStreamDetached("deepseek_harness Remote mux emitted a non-object")
                stream_id = str(message.get("streamId") or "")
                if stream_id not in self._streams:
                    continue
                kind = message.get("type")
                if kind != "item":
                    raise EngineStreamDetached(
                        f"deepseek_harness Remote stream {kind}: {message.get('error', {})}"
                    )
                value = message.get("value")
                if not isinstance(value, dict):
                    raise EngineStreamDetached("deepseek_harness Remote stream item is not an object")
                opening = self._openings.get(stream_id)
                if opening is not None:
                    endpoint, payload = self._streams[stream_id]
                    if endpoint == "session/follow" and value.get("type") == "snapshot":
                        address = payload["args"]["request"]["address"]
                        session_id = address.get("sessionId") or address["childSessionId"]
                        baseline = value.get("assistantStream")
                        if not isinstance(baseline, dict):
                            raise EngineStreamDetached("deepseek_harness follow omitted assistant baseline")
                        await self._frames.put({
                            "type": "session/assistant-stream-snapshot",
                            "payload": {"sessionId": session_id, "cursor": value["cursor"], "baseline": baseline},
                        })
                    opening.set_result(value)
                    self._openings.pop(stream_id, None)
                    continue
                endpoint, payload = self._streams[stream_id]
                if endpoint == "session/follow":
                    address = payload["args"]["request"]["address"]
                    session_id = address.get("sessionId") or address["childSessionId"]
                    if value.get("type") == "event":
                        await self._frames.put({
                            "type": "session/event",
                            "payload": {"sessionId": session_id, "event": value["event"]},
                        })
                    elif value.get("type") == "assistant-stream":
                        await self._frames.put({
                            "type": "session/assistant-stream",
                            "payload": {"sessionId": session_id, "frame": value["frame"]},
                        })
                    else:
                        raise EngineStreamDetached("deepseek_harness follow emitted an unknown frame")
                elif endpoint == "$events":
                    await self._frames.put(value)
            raise EngineStreamDetached("deepseek_harness Remote mux closed")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._detached = f"deepseek_harness Remote stream failed: {type(exc).__name__}: {exc}"
        finally:
            self._detached = self._detached or "deepseek_harness Remote stream closed"
            for future in self._openings.values():
                if not future.done():
                    future.set_exception(EngineStreamDetached(self._detached))
            self._openings.clear()
            await self._frames.put(None)

    async def close(self) -> None:
        self._closed = True
        self._detached = self._detached or "deepseek_harness link closed"
        if self._socket is not None:
            with contextlib.suppress(Exception):
                await self._socket.close()
        if self._pump is not None:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
        if self._client is not None and not self._client.is_closed and self._http_transport is None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
        await self._frames.put(None)

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                transport=self._http_transport,
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        return self._client

    def _ws_origin(self) -> str:
        return self.endpoint.url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)

def _unwrap_result(method: str, body: Any) -> Any:
    """The value of a server-response, or the gateway's error raised."""

    if not isinstance(body, dict) or body.get("type") != "server-response":
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=(
                f"deepseek_harness gateway call {method!r} did not answer with "
                "a server-response envelope"
            ),
            status_code=502,
        )
    result = body.get("result")
    if not isinstance(result, dict):
        raise APIError(
            code="AGENT_RUNTIME_ERROR",
            message=f"deepseek_harness gateway call {method!r} carries no result",
            status_code=502,
        )
    if result.get("ok") is True:
        return result.get("value")
    error = result.get("error")
    code = message = ""
    if isinstance(error, dict):
        code = str(error.get("code") or "")
        message = str(error.get("message") or "")
    raise DshApiError(method, code or "unknown", message or "no message")
