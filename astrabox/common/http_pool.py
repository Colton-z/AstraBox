"""Shared event-loop-scoped ``httpx.AsyncClient`` pool helper.

Keeps TCP/TLS keep-alive pools alive per running ``asyncio`` event loop while
transparently honoring injected transports or monkeypatched ``httpx.AsyncClient``
classes in tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import AsyncIterator
from typing import Any

import httpx

_DEFAULT_ASYNC_CLIENT = httpx.AsyncClient
_CLIENTS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[Any, ...], httpx.AsyncClient]
] = weakref.WeakKeyDictionary()


def pooled_async_client(
    *,
    name: str = "default",
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = False,
    max_connections: int = 64,
    max_keepalive_connections: int = 24,
    keepalive_expiry: float = 30.0,
) -> httpx.AsyncClient:
    """Return a cached loop-scoped ``httpx.AsyncClient`` for ``name``."""
    loop = asyncio.get_running_loop()
    bucket = _CLIENTS.get(loop)
    if bucket is None:
        bucket = {}
        _CLIENTS[loop] = bucket
    key = (name, bool(follow_redirects))
    client = bucket.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=follow_redirects,
            limits=httpx.Limits(
                max_connections=max_connections,
                max_keepalive_connections=max_keepalive_connections,
                keepalive_expiry=keepalive_expiry,
            ),
        )
        bucket[key] = client
    return client


@contextlib.asynccontextmanager
async def managed_async_client(
    *,
    httpx_module: Any = httpx,
    transport: httpx.AsyncBaseTransport | None = None,
    name: str = "default",
    timeout: float | httpx.Timeout = 30.0,
    follow_redirects: bool = False,
    max_connections: int = 64,
    max_keepalive_connections: int = 24,
    keepalive_expiry: float = 30.0,
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield a pooled client in production or a scoped client for test doubles."""
    if (
        transport is not None
        or getattr(httpx_module, "AsyncClient", None) is not _DEFAULT_ASYNC_CLIENT
    ):
        kwargs: dict[str, Any] = {
            "timeout": timeout,
            "follow_redirects": follow_redirects,
        }
        if transport is not None:
            kwargs["transport"] = transport
        async with httpx_module.AsyncClient(**kwargs) as client:
            yield client
        return
    yield pooled_async_client(
        name=name,
        timeout=timeout,
        follow_redirects=follow_redirects,
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
        keepalive_expiry=keepalive_expiry,
    )


__all__ = ["managed_async_client", "pooled_async_client"]
