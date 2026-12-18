"""What a turn input may carry, and which files an engine reads natively.

A message's words come through the turn-input API as a string, or as text
blocks the API joins into one. Files never ride in the request: a caller
uploads them first and names them in the message (``session_runtime/
attachments.py``), and the reader decides, per file, whether the engine also
reads it inside the message. Each engine adapter declares the content types
and per-type limits its vendor input protocol consumes
(:func:`validate_input_content_limits`); :func:`attachment_block_type` picks
the native block a file would be sent as.
"""

from __future__ import annotations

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

#: The closed vocabulary of native blocks. A live engine manifest declares a
#: subset; the reader builds no other block.
TURN_INPUT_CONTENT_TYPES = frozenset({"text", "image", "document", "file"})

_LIMIT_RULE_KEYS = frozenset({"media_types", "max_bytes", "max_count", "max_total_bytes"})


def _is_plain_text_document_media_type(media_type: str) -> bool:
    return media_type.startswith("text/") or media_type in _TEXT_DOCUMENT_APPLICATION_TYPES


def _invalid(message: str) -> APIError:
    return APIError(code="INVALID_REQUEST", message=message, status_code=400)


def read_turn_input_text(content: Any) -> str:
    """The words of one turn input: a string, or text blocks joined by newlines."""

    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        raise _invalid("content must be a string or a non-empty list of text blocks")
    texts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            raise _invalid("each content block must be an object")
        if str(block.get("type") or "").strip() != "text":
            raise _invalid(
                "content carries text only; upload a file with POST "
                "/api/v1/sessions/{session_id}/attachments and name it in attachments"
            )
        text = block.get("text")
        if not isinstance(text, str):
            raise _invalid("a text content block needs a string text")
        texts.append(text)
    return "\n".join(part for part in texts if part.strip())


def _media_type_allowed(media_type: str, allowed_media_types: list[str]) -> bool:
    major = media_type.split("/", 1)[0] if "/" in media_type else ""
    for pattern in allowed_media_types:
        if pattern == "*/*" or pattern == media_type:
            return True
        if major and pattern == f"{major}/*":
            return True
    return False


def attachment_block_type(media_type: str, *, capabilities: dict[str, Any]) -> tuple[str, str]:
    """Choose a native block when the Session accepts it, then a named file."""
    declared = capabilities.get("input_content_types")
    limits = capabilities.get("input_content_limits") or {}
    document_type = "text/plain" if _is_plain_text_document_media_type(media_type) else media_type
    for kind, mime in (("image", media_type), ("document", document_type), ("file", media_type)):
        if kind == "image" and mime not in _SUPPORTED_IMAGE_MEDIA_TYPES:
            continue
        if kind == "document" and mime not in _SUPPORTED_DOCUMENT_MEDIA_TYPES:
            continue
        if declared is not None and kind not in declared:
            continue
        allowed = (limits.get(kind) or {}).get("media_types")
        if allowed is None or _media_type_allowed(mime, allowed):
            return kind, mime
    raise ValueError(f"this Session does not accept {media_type} natively")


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
