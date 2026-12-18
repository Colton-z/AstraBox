"""HTTPS delivery to operator-approved A2A destinations, pinned to checked DNS results."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl

import httpx
from a2a.types import a2a_pb2 as a2a
from a2a.utils.constants import A2A_JSON_MEDIA_TYPE
from a2a.utils.errors import InvalidParamsError

from astrabox.common.http_pool import managed_async_client
from astrabox.config.settings import get_settings


def headers_for(config: a2a.TaskPushNotificationConfig) -> dict[str, str]:
    """Authenticate using only the two headers defined by the protocol and SDK."""
    headers = {"Content-Type": A2A_JSON_MEDIA_TYPE}
    if config.token:
        if not re.fullmatch("[!-~]{1,4096}", config.token):
            raise InvalidParamsError(message="Invalid notification token")
        headers["X-A2A-Notification-Token"] = config.token
    if config.HasField("authentication"):
        auth = config.authentication
        if not re.fullmatch("[A-Za-z][A-Za-z0-9.+-]{0,31}", auth.scheme) or not re.fullmatch(
            "[!-~][ -~]{0,4095}", auth.credentials
        ) or auth.credentials.endswith(" "):
            raise InvalidParamsError(message="Expected an HTTP authentication scheme and credentials")
        headers["Authorization"] = f"{auth.scheme} {auth.credentials}"
    return headers


def destination(config: a2a.TaskPushNotificationConfig) -> httpx.URL:
    """Check the exact destination against the deployment policy at registration and delivery."""
    if not config.url or config.url not in get_settings().a2a_push_urls.split(","):
        raise InvalidParamsError(message="A2A notification URL is not enabled on this deployment")
    return httpx.URL(config.url)


async def _resolve(url: httpx.URL) -> str:
    answers = await asyncio.get_running_loop().getaddrinfo(
        url.host, url.port or 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
    )
    addresses = [ipaddress.ip_address(str(entry[4][0])) for entry in answers]
    if not addresses or any(
        not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
        or (isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped is not None or ip.is_site_local))
        for ip in addresses
    ):
        raise InvalidParamsError(message="A2A notification URLs require public addresses")
    return str(addresses[0])


async def post_update(config: a2a.TaskPushNotificationConfig, body: bytes) -> bool:
    """Use the validated IP for TCP and the configured DNS name for TLS verification."""
    url = destination(config)
    headers = headers_for(config)
    async with asyncio.timeout(15):
        ip = await _resolve(url)
        headers["Host"] = url.netloc.decode("ascii")
        # A pool keyed by the pinned IP could reuse a TLS session for a different
        # hostname, or resend cookies across tasks. Scope the transport to this POST.
        transport = httpx.AsyncHTTPTransport(verify=ssl.create_default_context(), trust_env=False)
        async with managed_async_client(transport=transport, timeout=10, follow_redirects=False) as client:
            # No implicit second DNS resolution, redirects, proxy or response-body buffering.
            async with client.stream(
                "POST", url.copy_with(host=ip), content=body, headers=headers,
                extensions={"sni_hostname": url.host},
            ) as response:
                return response.is_success
