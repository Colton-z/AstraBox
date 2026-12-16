"""Read and validate multimodal turn inputs (text, images, documents, and files).

A user message can carry more than prose: pasting a slide or dropping an image,
document, or file into the composer sends structured blocks into the engine's
native input protocol. The platform validates one small content-block
vocabulary; each engine adapter declares which block types and per-type limits
its vendor input protocol consumes and owns the conversion into that protocol.

Everything between the API and the engine that only needs to *identify* an
input — the durable command row, the FIFO consumption boundary, titles,
logs — keeps using a string. :func:`read_turn_input_content` returns both:
the blocks the engine gets, and the text projection those layers read. The
blocks are returned only when they say something a string cannot, so a
plain text turn stays exactly the row it has always been.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any

from astrabox.common.utils.errors import APIError

#: The image encodings supported across connected engines. Each engine narrows
#: this further via ``input_content_limits["image"]["media_types"]``.
_SUPPORTED_IMAGE_MEDIA_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}
)

#: Document encodings supported by engines with native document blocks.
_SUPPORTED_DOCUMENT_MEDIA_TYPES = frozenset({"application/pdf", "text/plain"})

#: Application MIME types that represent UTF-8 plain-text documents and normalize
#: cleanly to ``text/plain`` for engines with native text document blocks.
_TEXT_DOCUMENT_APPLICATION_TYPES = frozenset(
    {
        "application/json",
        "application/ld+json",
        "application/xml",
        "application/yaml",
        "application/x-yaml",
        "application/toml",
        "application/javascript",
        "application/x-javascript",
        "application/typescript",
        "application/x-sh",
        "application/sql",
        "application/graphql",
        "application/x-ndjson",
    }
)

#: The closed vocabulary accepted by the turn-input API. A live engine
#: manifest may declare a subset, but never a type this boundary cannot parse.
TURN_INPUT_CONTENT_TYPES = frozenset({"text", "image", "document", "file"})

_LIMIT_RULE_KEYS = frozenset({"media_types", "max_bytes", "max_count", "max_total_bytes"})


def _normalize_media_type(value: str) -> str:
    return value.split(";", 1)[0].strip().lower()


def _is_plain_text_document_media_type(media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in _TEXT_DOCUMENT_APPLICATION_TYPES


def _invalid(message: str) -> APIError:
    return APIError(code="INVALID_REQUEST", message=message, status_code=400)


def decoded_base64_byte_length(data: Any, *, allow_empty: bool = False) -> int:
    """Validate canonical base64 payload and return its decoded byte length."""

    if not isinstance(data, str):
        raise _invalid("content block data must be a base64 string")
    if not data:
        if allow_empty:
            return 0
        raise _invalid("content block needs non-empty base64 data")
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise _invalid("content block data must be valid base64") from exc
    return len(raw)


def _sanitize_filename(value: Any, *, required: bool) -> str | None:
    if value is None:
        if required:
            raise _invalid("a file content block needs a filename")
        return None
    if not isinstance(value, str):
        raise _invalid("content block filename must be a string")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise _invalid("a file content block needs a non-empty filename")
        return None
    if "/" in cleaned or "\\" in cleaned or "\x00" in cleaned or cleaned in {".", ".."}:
        raise _invalid("content block filename must be a leaf name without path separators")
    return cleaned


def _read_text_block(block: dict[str, Any]) -> dict[str, Any]:
    text = block.get("text")
    if not isinstance(text, str):
        raise _invalid("a text content block needs a string text")
    return {"type": "text", "text": text}


def _read_base64_source(block: dict[str, Any], block_label: str) -> dict[str, Any]:
    source = block.get("source")
    if not isinstance(source, dict):
        raise _invalid(f"a {block_label} content block needs a source object")
    if str(source.get("type") or "") != "base64":
        raise _invalid(f"a {block_label} content block source must be base64")
    return source


def _read_image_block(block: dict[str, Any]) -> dict[str, Any]:
    source = _read_base64_source(block, "image")
    raw_media_type = source.get("media_type")
    data = source.get("data")
    media_type = _normalize_media_type(raw_media_type) if isinstance(raw_media_type, str) else ""
    if media_type not in _SUPPORTED_IMAGE_MEDIA_TYPES:
        supported = ", ".join(sorted(_SUPPORTED_IMAGE_MEDIA_TYPES))
        raise _invalid(f"unsupported image media_type; expected one of {supported}")
    decoded_base64_byte_length(data, allow_empty=False)
    result: dict[str, Any] = {
        "type": "image",
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }
    filename = _sanitize_filename(block.get("filename"), required=False)
    if filename is not None:
        result["filename"] = filename
    return result


def _read_document_block(block: dict[str, Any]) -> dict[str, Any]:
    source = _read_base64_source(block, "document")
    raw_media_type = source.get("media_type")
    data = source.get("data")
    normalized = _normalize_media_type(raw_media_type) if isinstance(raw_media_type, str) else ""
    if normalized and _is_plain_text_document_media_type(normalized):
        normalized = "text/plain"
    if normalized not in _SUPPORTED_DOCUMENT_MEDIA_TYPES:
        supported = ", ".join(sorted(_SUPPORTED_DOCUMENT_MEDIA_TYPES))
        raise _invalid(f"unsupported document media_type; expected one of {supported}")
    decoded_base64_byte_length(data, allow_empty=False)
    result: dict[str, Any] = {
        "type": "document",
        "source": {"type": "base64", "media_type": normalized, "data": data},
    }
    filename = _sanitize_filename(block.get("filename"), required=False)
    if filename is not None:
        result["filename"] = filename
    return result


def _read_file_block(block: dict[str, Any]) -> dict[str, Any]:
    source = _read_base64_source(block, "file")
    raw_media_type = source.get("media_type")
    if raw_media_type is not None and not isinstance(raw_media_type, str):
        raise _invalid("a file content block media_type must be a string")
    media_type = str(raw_media_type or "").strip() or "application/octet-stream"
    data = source.get("data")
    decoded_base64_byte_length(data, allow_empty=True)
    filename = _sanitize_filename(block.get("filename"), required=True)
    return {
        "type": "file",
        "filename": filename,
        "source": {"type": "base64", "media_type": media_type, "data": data},
    }


def read_turn_input_content(
    content: Any,
) -> tuple[str, list[dict[str, Any]] | None]:
    """Return ``(text, blocks)`` for one turn input.

    ``blocks`` is ``None`` for input a string already describes completely.
    ``text`` is always the input's prose, so a caller that needs a name for
    the turn never has to know whether attachments came with it.
    """

    if isinstance(content, str):
        return content, None
    if not isinstance(content, list) or not content:
        raise _invalid("content must be a string or a non-empty content block list")

    blocks: list[dict[str, Any]] = []
    texts: list[str] = []
    has_non_text = False
    for block in content:
        if not isinstance(block, dict):
            raise _invalid("each content block must be an object")
        block_type = str(block.get("type") or "").strip()
        if block_type == "text":
            read = _read_text_block(block)
            texts.append(read["text"])
        elif block_type == "image":
            read = _read_image_block(block)
            has_non_text = True
        elif block_type == "document":
            read = _read_document_block(block)
            has_non_text = True
        elif block_type == "file":
            read = _read_file_block(block)
            has_non_text = True
        else:
            raise _invalid(
                f"unsupported content block type {block_type!r}; "
                "expected text, image, document, or file"
            )
        blocks.append(read)

    text = "\n".join(part for part in texts if part.strip())
    if not has_non_text:
        # Nothing here outlives the string projection, so do not carry a
        # second representation of the same words.
        return text, None
    return text, blocks


def _media_type_allowed(media_type: str, allowed_media_types: list[str]) -> bool:
    major = media_type.split("/", 1)[0] if "/" in media_type else ""
    for pattern in allowed_media_types:
        if pattern == "*/*" or pattern == media_type:
            return True
        if major and pattern == f"{major}/*":
            return True
    return False


def attachment_block_type(
    media_type: str, *, capabilities: dict[str, Any], requested: str | None = None,
) -> tuple[str, str]:
    """Choose a native block when the Session accepts it, then a named file."""
    declared = capabilities.get("input_content_types")
    limits = capabilities.get("input_content_limits") or {}
    document_type = "text/plain" if _is_plain_text_document_media_type(media_type) else media_type
    for kind, mime in (("image", media_type), ("document", document_type), ("file", media_type)):
        if requested and kind != requested:
            continue
        if kind == "image" and mime not in _SUPPORTED_IMAGE_MEDIA_TYPES:
            continue
        if kind == "document" and mime not in _SUPPORTED_DOCUMENT_MEDIA_TYPES:
            continue
        if declared is not None and kind not in declared:
            continue
        allowed = (limits.get(kind) or {}).get("media_types")
        if allowed is None or _media_type_allowed(mime, allowed):
            return kind, mime
    raise ValueError(f"this Session does not accept {media_type} as {requested or 'an attachment'}")


def validate_input_content_limits(
    limits: Any,
    *,
    engine_kind: str,
    input_content_types: list[str],
) -> None:
    """Validate ``EngineCapabilityManifest.input_content_limits`` at handshake."""

    if not isinstance(limits, dict):
        raise TypeError(
            f"engine_kind={engine_kind!r} input_content_limits must be a dict"
        )
    allowed_types = set(input_content_types) - {"text"}
    for block_type, rule in limits.items():
        if not isinstance(block_type, str) or block_type not in allowed_types:
            raise TypeError(
                f"engine_kind={engine_kind!r} input_content_limits declares rules "
                f"for undeclared block type {block_type!r}"
            )
        if not isinstance(rule, dict):
            raise TypeError(
                f"engine_kind={engine_kind!r} input_content_limits[{block_type!r}] "
                "must be a dict"
            )
        unknown_keys = sorted(set(rule) - _LIMIT_RULE_KEYS)
        if unknown_keys:
            raise TypeError(
                f"engine_kind={engine_kind!r} input_content_limits[{block_type!r}] "
                f"has unknown keys: {unknown_keys!r}"
            )
        if "media_types" in rule:
            media_types = rule["media_types"]
            if (
                not isinstance(media_types, list)
                or not media_types
                or any(not isinstance(m, str) or not m.strip() for m in media_types)
                or len(set(media_types)) != len(media_types)
            ):
                raise TypeError(
                    f"engine_kind={engine_kind!r} input_content_limits[{block_type!r}]"
                    ".media_types must be a non-empty list of unique strings"
                )
        for int_key in ("max_bytes", "max_count", "max_total_bytes"):
            if int_key in rule:
                value = rule[int_key]
                if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                    raise TypeError(
                        f"engine_kind={engine_kind!r} input_content_limits[{block_type!r}]"
                        f".{int_key} must be a positive integer"
                    )


def enforce_turn_input_limits(
    content_blocks: list[dict[str, Any]],
    *,
    engine_kind: str,
    declared_types: list[str],
    input_content_limits: dict[str, Any] | None,
) -> None:
    """Enforce engine-declared input content types and per-type limits."""

    requested_types = {
        str(block.get("type") or "").strip()
        for block in content_blocks
        if isinstance(block, dict)
    }
    unsupported_types = sorted(requested_types - set(declared_types))
    if unsupported_types:
        raise APIError(
            code="ENGINE_CAPABILITY_UNAVAILABLE",
            message=(
                f"engine {engine_kind!r} does not accept turn content "
                f"types {unsupported_types!r}"
            ),
            status_code=409,
        )
    if not isinstance(input_content_limits, dict) or not input_content_limits:
        return

    grouped: dict[str, list[dict[str, Any]]] = {}
    for block in content_blocks:
        if not isinstance(block, dict):
            continue
        block_type = str(block.get("type") or "").strip()
        if block_type and block_type != "text":
            grouped.setdefault(block_type, []).append(block)

    for block_type, items in grouped.items():
        rule = input_content_limits.get(block_type)
        if not isinstance(rule, dict):
            continue
        max_count = rule.get("max_count")
        if isinstance(max_count, int) and len(items) > max_count:
            raise _invalid(
                f"too many {block_type} attachments for {engine_kind}: "
                f"got {len(items)}, max {max_count}"
            )
        allowed_media_types = rule.get("media_types")
        max_bytes = rule.get("max_bytes")
        max_total_bytes = rule.get("max_total_bytes")
        total_bytes = 0
        for item in items:
            source = item.get("source") if isinstance(item.get("source"), dict) else {}
            media_type = str(source.get("media_type") or "").strip()
            if isinstance(allowed_media_types, list) and not _media_type_allowed(
                media_type, allowed_media_types
            ):
                raise _invalid(
                    f"engine {engine_kind!r} does not accept {block_type} media_type "
                    f"{media_type!r}"
                )
            byte_len = decoded_base64_byte_length(
                source.get("data"),
                allow_empty=(block_type == "file"),
            )
            if isinstance(max_bytes, int) and byte_len > max_bytes:
                raise _invalid(
                    f"{block_type} attachment exceeds max_bytes limit for "
                    f"{engine_kind}: {byte_len} > {max_bytes}"
                )
            total_bytes += byte_len
        if isinstance(max_total_bytes, int) and total_bytes > max_total_bytes:
            raise _invalid(
                f"{block_type} attachments exceed max_total_bytes limit for "
                f"{engine_kind}: {total_bytes} > {max_total_bytes}"
            )


def turn_input_is_empty(text: str, blocks: list[dict[str, Any]] | None) -> bool:
    """True when an input would reach the engine carrying nothing at all."""

    if blocks:
        return False
    return not text.strip()
