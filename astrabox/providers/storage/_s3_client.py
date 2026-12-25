"""Minimal async S3-compatible client using stdlib AWS SigV4 and httpx."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from astrabox.common.http_pool import managed_async_client

_STREAM_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class S3Config:
    bucket: str
    region: str
    access_key_id: str
    secret_access_key: str
    endpoint: str = ""
    prefix: str = ""
    path_style: bool = False


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _hmac_sha256(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def sign_s3_request(
    *,
    method: str,
    url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    payload_sha256: str,
    extra_headers: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, str]:
    """Compute AWS Signature Version 4 headers for an S3-compatible request."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    amz_date = moment.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = moment.strftime("%Y%m%d")
    parsed = urlsplit(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")
    query_pairs: list[tuple[str, str]] = []
    if parsed.query:
        for item in parsed.query.split("&"):
            if not item:
                continue
            key, _, val = item.partition("=")
            query_pairs.append((quote(key, safe="-_.~"), quote(val, safe="-_.~")))
    query_pairs.sort()
    canonical_query = "&".join(f"{k}={v}" for k, v in query_pairs)

    headers: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_sha256,
        "x-amz-date": amz_date,
    }
    if extra_headers:
        for key, value in extra_headers.items():
            headers[key.lower()] = str(value).strip()

    signed_keys = sorted(headers)
    canonical_headers = "".join(f"{key}:{headers[key]}\n" for key in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_sha256,
        ]
    )
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signature = hmac.new(
        _signing_key(secret_access_key, date_stamp, region),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    out = dict(headers)
    out["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out


class S3Client:
    """Lightweight async S3-compatible object client."""

    def __init__(
        self,
        config: S3Config,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 120.0,
    ) -> None:
        self._config = config
        self._transport = transport
        self._timeout = timeout

    def object_url(self, key: str) -> str:
        clean_key = key.lstrip("/")
        encoded_key = quote(clean_key, safe="/-_.~")
        if self._config.endpoint:
            base = self._config.endpoint.rstrip("/")
            parsed = urlsplit(base)
            scheme = parsed.scheme or "https"
            netloc = parsed.netloc or parsed.path
            base_path = parsed.path.rstrip("/") if parsed.netloc else ""
            if self._config.path_style:
                return f"{scheme}://{netloc}{base_path}/{self._config.bucket}/{encoded_key}"
            return f"{scheme}://{self._config.bucket}.{netloc}{base_path}/{encoded_key}"
        if self._config.path_style:
            return f"https://s3.{self._config.region}.amazonaws.com/{self._config.bucket}/{encoded_key}"
        return f"https://{self._config.bucket}.s3.{self._config.region}.amazonaws.com/{encoded_key}"

    def _client(self) -> Any:
        return managed_async_client(
            name="tiered_s3",
            timeout=self._timeout,
            transport=self._transport,
        )

    def _headers(
        self,
        method: str,
        url: str,
        payload_sha256: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        return sign_s3_request(
            method=method,
            url=url,
            access_key_id=self._config.access_key_id,
            secret_access_key=self._config.secret_access_key,
            region=self._config.region,
            payload_sha256=payload_sha256,
            extra_headers=extra_headers,
        )

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> None:
        url = self.object_url(key)
        payload_hash = hashlib.sha256(data).hexdigest()
        headers = self._headers(
            "PUT",
            url,
            payload_hash,
            extra_headers={
                "content-type": content_type,
                "content-length": str(len(data)),
            },
        )
        async with self._client() as client:
            response = await client.put(url, content=data, headers=headers)
            response.raise_for_status()

    async def put_file(
        self,
        key: str,
        file_path: Path,
        *,
        content_type: str = "application/octet-stream",
    ) -> None:
        url = self.object_url(key)
        size = int(file_path.stat().st_size)
        headers = self._headers(
            "PUT",
            url,
            "UNSIGNED-PAYLOAD",
            extra_headers={
                "content-type": content_type,
                "content-length": str(size),
            },
        )

        async def _chunks() -> AsyncIterator[bytes]:
            with file_path.open("rb") as handle:
                while True:
                    chunk = handle.read(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    yield chunk

        async with self._client() as client:
            response = await client.put(url, content=_chunks(), headers=headers)
            response.raise_for_status()

    async def get_bytes(self, key: str) -> bytes:
        url = self.object_url(key)
        headers = self._headers("GET", url, hashlib.sha256(b"").hexdigest())
        async with self._client() as client:
            response = await client.get(url, headers=headers)
            response.raise_for_status()
            return response.content

    async def get_file(self, key: str, dest_path: Path) -> None:
        url = self.object_url(key)
        headers = self._headers("GET", url, hashlib.sha256(b"").hexdigest())
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        async with self._client() as client:
            async with client.stream("GET", url, headers=headers) as response:
                response.raise_for_status()
                with dest_path.open("wb") as handle:
                    async for chunk in response.aiter_bytes(_STREAM_CHUNK_BYTES):
                        handle.write(chunk)

    async def delete_object(self, key: str) -> None:
        url = self.object_url(key)
        headers = self._headers("DELETE", url, hashlib.sha256(b"").hexdigest())
        async with self._client() as client:
            response = await client.delete(url, headers=headers)
            if response.status_code in {200, 204, 404}:
                return
            response.raise_for_status()
