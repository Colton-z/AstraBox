"""Shared input-loading, validation, and formatting helpers for client subcommands."""

from __future__ import annotations

import base64
import json
import mimetypes
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from astrabox.cli.output import EXIT_USAGE, CliError


def add_attachment_flag(parser: Any) -> None:
    parser.add_argument(
        "--attach", metavar="PATH", action="append", default=[],
        help="Attach a local file. Repeat in order. Prefix a path with image:, document: or file: to choose its type.",
    )


def input_files(text: str, paths: Sequence[str]) -> list[tuple[Path, str | None]]:
    """Check paths before opening a new conversation."""
    if not text.strip() and not paths:
        raise CliError("provide message text or --attach PATH", exit_code=EXIT_USAGE)
    files = []
    for raw in paths:
        prefix, separator, rest = raw.partition(":")
        kind = prefix if separator and prefix in ("image", "document", "file") else None
        path = Path(rest if kind else raw)
        if not path.is_file():
            raise CliError(f"attachment file not found: {path}", exit_code=EXIT_USAGE)
        files.append((path, kind))
    return files


def input_content(
    text: str, files: Sequence[tuple[Path, str | None]], session: Mapping[str, Any],
) -> str | list[dict[str, Any]]:
    """Send the console's ordered blocks. Only base names leave the machine."""
    if not files:
        return text
    from astrabox.core.service.orchestrator.engine.input_content import attachment_block_type

    caps = session.get("engine_capabilities") or {}
    limits = caps.get("input_content_limits") or {}
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}] if text.strip() else []
    totals: dict[str, int] = {}
    counts: dict[str, int] = {}
    for path, requested in files:
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        try:
            kind, mime = attachment_block_type(media_type, capabilities=caps, requested=requested)
            size = path.stat().st_size
            totals[kind] = totals.get(kind, 0) + size
            counts[kind] = counts.get(kind, 0) + 1
            rule = limits.get(kind) or {}
            for key, value in (("max_bytes", size), ("max_total_bytes", totals[kind]), ("max_count", counts[kind])):
                maximum = rule.get(key)
                if isinstance(maximum, int) and value > maximum:
                    raise ValueError(f"exceeds {kind} {key} ({value} > {maximum})")
            data = path.read_bytes()
            if not data and kind != "file":
                raise ValueError(f"empty {kind}")
        except (OSError, ValueError) as exc:
            raise CliError(f"attachment {path.name}: {exc}", exit_code=EXIT_USAGE) from exc
        blocks.append({
            "type": kind, "filename": path.name,
            "source": {"type": "base64", "media_type": mime, "data": base64.b64encode(data).decode("ascii")},
        })
    return blocks


def read_text_source(source: str, *, label: str, allow_empty: bool = False) -> str:
    """Read UTF-8 text from a file path or ``-`` (stdin); never logs the contents."""
    raw_source = str(source or "")
    if raw_source == "-":
        text = sys.stdin.read()
    else:
        path = Path(raw_source)
        if not path.is_file():
            raise CliError(
                f"{label} file not found: {raw_source}",
                exit_code=EXIT_USAGE,
            )
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise CliError(
                f"unable to read {label} file {raw_source}: {exc}",
                exit_code=EXIT_USAGE,
            ) from exc
    if not allow_empty and not text.strip():
        raise CliError(f"{label} is empty", exit_code=EXIT_USAGE)
    return text


def read_bytes_source(source: str, *, label: str) -> bytes:
    """Read raw bytes from a file path or ``-`` (stdin)."""
    raw_source = str(source or "")
    if raw_source == "-":
        return sys.stdin.buffer.read()
    path = Path(raw_source)
    if not path.is_file():
        raise CliError(
            f"{label} file not found: {raw_source}",
            exit_code=EXIT_USAGE,
        )
    try:
        return path.read_bytes()
    except OSError as exc:
        raise CliError(
            f"unable to read {label} file {raw_source}: {exc}",
            exit_code=EXIT_USAGE,
        ) from exc


def read_secret_source(source: str, *, label: str) -> str:
    """Read a trimmed secret from a file path or ``-`` (stdin)."""
    return read_text_source(source, label=label, allow_empty=False).strip()


def read_json_object_source(source: str, *, label: str) -> dict[str, Any]:
    """Read a JSON object from a file path or ``-`` (stdin)."""
    text = read_text_source(source, label=label, allow_empty=False)
    return parse_json_object(text, label=label)


def read_json_value_source(source: str, *, label: str) -> Any:
    """Read any JSON value from a file path or ``-`` (stdin)."""
    text = read_text_source(source, label=label, allow_empty=False)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliError(f"{label} is not valid JSON: {exc}", exit_code=EXIT_USAGE) from exc


def parse_json_object(raw: str, *, label: str) -> dict[str, Any]:
    """Parse an inline JSON string and require a JSON object."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CliError(f"{label} is not valid JSON: {exc}", exit_code=EXIT_USAGE) from exc
    if not isinstance(parsed, dict):
        raise CliError(f"{label} must be a JSON object", exit_code=EXIT_USAGE)
    return parsed


def parse_kv_pairs(pairs: Sequence[str] | None, *, flag: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` repeatable flags into an ordered dict."""
    result: dict[str, str] = {}
    for item in pairs or ():
        if "=" not in item:
            raise CliError(
                f"{flag} expects KEY=VALUE, got {item!r}",
                exit_code=EXIT_USAGE,
            )
        key, value = item.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            raise CliError(
                f"{flag} key cannot be empty in {item!r}",
                exit_code=EXIT_USAGE,
            )
        result[clean_key] = value
    return result


def build_params(values: Mapping[str, Any]) -> dict[str, Any]:
    """Drop ``None`` entries from optional query parameter dicts."""
    return {key: value for key, value in values.items() if value is not None}


def require_confirmation(confirmed: bool, *, action: str) -> None:
    """Require an explicit ``--yes`` flag before irreversible mutations."""
    if not confirmed:
        raise CliError(
            f"refusing to {action} without --yes",
            exit_code=EXIT_USAGE,
        )


def ensure_mapping_list(payload: Any, *, key: str = "items") -> list[Mapping[str, Any]]:
    """Extract a list of mappings from a direct list or enveloped wrapper."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        inner = payload.get(key)
        if isinstance(inner, list):
            return [item for item in inner if isinstance(item, Mapping)]
        for value in payload.values():
            if isinstance(value, list):
                return [item for item in value if isinstance(item, Mapping)]
        return [payload] if payload else []
    raise CliError(f"unexpected response shape: {type(payload).__name__}")


def add_pagination_flags(parser: Any, *, include_cursor: bool = True, include_page_size: bool = False) -> None:
    """Attach standard pagination options to a list parser."""
    parser.add_argument("--page", type=int, help="1-based page number.")
    if include_page_size:
        parser.add_argument("--page-size", type=int, help="Items per page.")
    else:
        parser.add_argument("--limit", type=int, help="Maximum items to return.")
    if include_cursor:
        parser.add_argument("--cursor", help="Pagination cursor returned by a previous page.")


def summarize_mapping_rows(items: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Convert iterable of mappings to concrete list for table rendering."""
    return list(items)


__all__ = [
    "add_attachment_flag",
    "add_pagination_flags",
    "build_params",
    "ensure_mapping_list",
    "input_content",
    "input_files",
    "parse_json_object",
    "parse_kv_pairs",
    "read_bytes_source",
    "read_json_object_source",
    "read_json_value_source",
    "read_secret_source",
    "read_text_source",
    "require_confirmation",
    "summarize_mapping_rows",
]
