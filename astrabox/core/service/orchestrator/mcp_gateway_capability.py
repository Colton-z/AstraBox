"""Signed capability tokens for sandboxes calling remote MCP via AgentGateway.

Each token binds exactly one ``(session_id, server_name)`` pair using a
domain-separated HMAC derived from the deployment signing key. AgentGateway
sends the token to AstraBox's ``/api/v1/mcp-gateway/ext-authz`` endpoint and
strips the header before forwarding to upstream MCP servers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

from astrabox.core.service.orchestrator.transcript_capability import _signing_key

CAPABILITY_PREFIX = "abx_mcpcap_"
_DOMAIN = b"astrabox-mcp-gateway-capability-v1\x00"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(encoded: str) -> bytes:
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def _sign(payload_b64: str) -> str:
    return hmac.new(
        _signing_key(),
        _DOMAIN + payload_b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def mint_mcp_gateway_capability(session_id: str, server_name: str) -> str:
    """Mint a signed capability token scoped to ``(session_id, server_name)``."""
    sid = str(session_id or "").strip()
    srv = str(server_name or "").strip()
    if not sid or not srv or "\x00" in sid or "\x00" in srv:
        raise ValueError("MCP gateway capability requires non-empty session_id and server_name")
    raw = json.dumps({"s": sid, "m": srv}, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64encode(raw)
    sig = _sign(payload_b64)
    return f"{CAPABILITY_PREFIX}{payload_b64}.{sig}"


def verify_mcp_gateway_capability(token: str) -> tuple[str, str] | None:
    """Verify and decode a capability token, returning ``(session_id, server_name)``."""
    raw_token = str(token or "").strip()
    if not raw_token.startswith(CAPABILITY_PREFIX):
        return None
    body = raw_token.removeprefix(CAPABILITY_PREFIX)
    if "." not in body:
        return None
    payload_b64, sig = body.rsplit(".", 1)
    if not payload_b64 or not sig:
        return None
    try:
        expected = _sign(payload_b64)
    except RuntimeError:
        return None
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        decoded = json.loads(_b64decode(payload_b64).decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    if not isinstance(decoded, dict):
        return None
    sid = decoded.get("s")
    srv = decoded.get("m")
    if not isinstance(sid, str) or not isinstance(srv, str) or not sid.strip() or not srv.strip():
        return None
    return sid.strip(), srv.strip()


__all__ = [
    "CAPABILITY_PREFIX",
    "mint_mcp_gateway_capability",
    "verify_mcp_gateway_capability",
]
