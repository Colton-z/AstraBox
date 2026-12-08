"""Unit tests for multimodal turn input parsing, limits, UI projection, and all 5 engine runtime clients."""

from __future__ import annotations

import base64
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from astrabox.common.utils.errors import APIError
from astrabox.core.service.orchestrator.engine.base import (
    EngineCapabilityManifest,
    validate_manifest_vocabulary,
)
from astrabox.core.service.orchestrator.engine.claude_runtime_client import (
    ClaudeRuntimeClient,
)
from astrabox.core.service.orchestrator.engine.codex_runtime_client import (
    CodexRuntimeClient,
)
from astrabox.core.service.orchestrator.engine.deepseek_harness_link import DshApiLink
from astrabox.core.service.orchestrator.engine.deepseek_harness_runtime_client import (
    DeepSeekHarnessRuntimeClient,
)
from astrabox.core.service.orchestrator.engine.hermes_runtime_client import (
    HermesRuntimeClient,
)
from astrabox.core.service.orchestrator.engine.input_content import (
    enforce_turn_input_limits,
    read_turn_input_content,
    validate_input_content_limits,
)
from astrabox.core.service.orchestrator.engine.pi_runtime_client import PiRuntimeClient
from astrabox.core.service.orchestrator.engine.runtime import RuntimeInput
from astrabox.core.service.orchestrator.session_runtime.ui_message import input_message
from astrabox.seams.sandbox_data import SandboxEndpoint


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def test_read_turn_input_content_preserves_exact_image_shape() -> None:
    data = _b64(b"pngbytes")
    text, blocks = read_turn_input_content(
        [
            {"type": "text", "text": "describe"},
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": data},
            },
        ]
    )
    assert text == "describe"
    assert blocks == [
        {"type": "text", "text": "describe"},
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": data},
        },
    ]


def test_read_turn_input_content_parses_document_and_zero_byte_file() -> None:
    pdf_data = _b64(b"%PDF-1.4")
    text, blocks = read_turn_input_content(
        [
            {
                "type": "document",
                "filename": "report.pdf",
                "source": {
                    "type": "base64",
                    "media_type": "application/pdf",
                    "data": pdf_data,
                },
            },
            {
                "type": "file",
                "filename": "empty.txt",
                "source": {
                    "type": "base64",
                    "media_type": "text/plain",
                    "data": "",
                },
            },
        ]
    )
    assert text == ""
    assert blocks == [
        {
            "type": "document",
            "filename": "report.pdf",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": pdf_data,
            },
        },
        {
            "type": "file",
            "filename": "empty.txt",
            "source": {
                "type": "base64",
                "media_type": "text/plain",
                "data": "",
            },
        },
    ]


@pytest.mark.parametrize(
    "block",
    [
        {
            "type": "file",
            "filename": "../escape.txt",
            "source": {"type": "base64", "media_type": "text/plain", "data": ""},
        },
        {
            "type": "file",
            "filename": "",
            "source": {"type": "base64", "media_type": "text/plain", "data": ""},
        },
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": "!!!"},
        },
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/msword", "data": _b64(b"x")},
        },
        {
            "type": "document",
            "source": {"type": "base64", "media_type": "application/octet-stream", "data": _b64(b"x")},
        },
    ],
)
def test_read_turn_input_content_rejects_malformed_document_or_file(
    block: dict[str, object],
) -> None:
    with pytest.raises(APIError) as excinfo:
        read_turn_input_content([block])
    assert excinfo.value.code == "INVALID_REQUEST"


@pytest.mark.parametrize(
    ("raw_media_type", "filename"),
    [
        ("text/markdown", "notes.md"),
        ("text/csv", "table.csv"),
        ("application/json", "config.json"),
        ("text/plain; charset=utf-8", "readme.txt"),
    ],
)
def test_read_turn_input_content_normalizes_plain_text_document_mime(
    raw_media_type: str,
    filename: str,
) -> None:
    payload = _b64(b"# hello\n")
    text, blocks = read_turn_input_content(
        [
            {
                "type": "document",
                "filename": filename,
                "source": {
                    "type": "base64",
                    "media_type": raw_media_type,
                    "data": payload,
                },
            }
        ]
    )
    assert text == ""
    assert blocks == [
        {
            "type": "document",
            "filename": filename,
            "source": {
                "type": "base64",
                "media_type": "text/plain",
                "data": payload,
            },
        }
    ]


def test_hermes_rejects_normalized_text_document_and_accepts_as_file() -> None:
    doc_payload = {
        "type": "document",
        "filename": "notes.md",
        "source": {"type": "base64", "media_type": "text/markdown", "data": _b64(b"# notes")},
    }
    _, doc_blocks = read_turn_input_content([doc_payload])
    assert doc_blocks is not None
    with pytest.raises(APIError, match="does not accept document media_type"):
        enforce_turn_input_limits(
            doc_blocks,
            engine_kind="hermes",
            declared_types=["text", "image", "document", "file"],
            input_content_limits={
                "document": {"media_types": ["application/pdf"]},
                "file": {"media_types": ["*/*"]},
            },
        )
    enforce_turn_input_limits(
        [
            {
                "type": "file",
                "filename": "notes.md",
                "source": {"type": "base64", "media_type": "text/markdown", "data": _b64(b"# notes")},
            }
        ],
        engine_kind="hermes",
        declared_types=["text", "image", "document", "file"],
        input_content_limits={
            "document": {"media_types": ["application/pdf"]},
            "file": {"media_types": ["*/*"]},
        },
    )


def test_enforce_turn_input_limits_checks_total_bytes_count_and_wildcards() -> None:
    block = {
        "type": "file",
        "filename": "a.bin",
        "source": {"type": "base64", "media_type": "application/octet-stream", "data": _b64(b"abcd")},
    }
    with pytest.raises(APIError, match="max_total_bytes"):
        enforce_turn_input_limits(
            [block, block],
            engine_kind="deepseek_harness",
            declared_types=["text", "file"],
            input_content_limits={
                "file": {
                    "media_types": ["*/*"],
                    "max_bytes": 4,
                    "max_count": 5,
                    "max_total_bytes": 6,
                }
            },
        )
    enforce_turn_input_limits(
        [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"ok")},
            }
        ],
        engine_kind="custom",
        declared_types=["text", "image"],
        input_content_limits={"image": {"media_types": ["image/*"], "max_bytes": 10}},
    )


def test_validate_input_content_limits_and_manifest_vocabulary() -> None:
    from astrabox.providers import register_builtin_providers

    register_builtin_providers()
    with pytest.raises(TypeError, match="undeclared block type"):
        validate_input_content_limits(
            {"document": {"max_bytes": 100}},
            engine_kind="pi",
            input_content_types=["text", "image"],
        )
    manifest = EngineCapabilityManifest(
        engine_kind="claude_code",
        input_content_types=["text", "image", "document"],
        input_content_limits={"image": {"media_types": ["image/png"], "max_bytes": 1024}},
    )
    validate_manifest_vocabulary(manifest)


def test_ui_input_message_projects_document_and_file_without_bytes() -> None:
    msg = input_message(
        {
            "input_id": "in-1",
            "client_message_id": "cm-1",
            "created_at": "2026-12-08T00:00:00Z",
            "state": "delivered",
            "content": "please inspect",
            "content_blocks": [
                {"type": "text", "text": "please inspect"},
                {
                    "type": "document",
                    "filename": "spec.pdf",
                    "source": {"type": "base64", "media_type": "application/pdf", "data": _b64(b"%PDF-1.4")},
                },
                {
                    "type": "file",
                    "filename": "data.csv",
                    "source": {"type": "base64", "media_type": "text/csv", "data": _b64(b"a,b\n")},
                },
            ],
        }
    )
    assert msg["parts"] == [
        {"type": "text", "text": "please inspect"},
        {"type": "file", "mediaType": "application/pdf", "url": "", "filename": "spec.pdf"},
        {"type": "file", "mediaType": "text/csv", "url": "", "filename": "data.csv"},
    ]


@pytest.mark.asyncio
async def test_claude_runtime_client_capabilities_and_document_blocks() -> None:
    delivered: list[Any] = []

    class FakeLink:
        is_live = True

        async def state(self) -> dict[str, Any]:
            return {"last_delivery_sequence": 0}

        async def deliver(self, command: Any) -> None:
            delivered.append(command)

    client = ClaudeRuntimeClient(
        FakeLink(),  # type: ignore[arg-type]
        session_id="sess-1",
        hello={"boot_id": "boot-1", "last_delivery_sequence": 0},
        resume_session_key=None,
    )
    caps = await client.capabilities()
    assert caps.input_content_types == ["text", "image", "document"]
    assert caps.input_content_limits["document"]["max_bytes"] == 24 * 1024 * 1024

    await client.submit(
        RuntimeInput(
            input_id="11111111-1111-1111-1111-111111111111",
            content="check docs",
            content_blocks=(
                {"type": "text", "text": "check docs"},
                {
                    "type": "image",
                    "filename": "shot.png",
                    "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"png")},
                },
                {
                    "type": "document",
                    "filename": "notes.txt",
                    "source": {"type": "base64", "media_type": "text/plain", "data": _b64(b"hello world")},
                },
                {
                    "type": "document",
                    "filename": "notes.md",
                    "source": {"type": "base64", "media_type": "text/plain", "data": _b64(b"# Markdown Title")},
                },
                {
                    "type": "document",
                    "filename": "spec.pdf",
                    "source": {"type": "base64", "media_type": "application/pdf", "data": _b64(b"%PDF")},
                },
            ),
        )
    )
    assert len(delivered) == 1
    sent_blocks = delivered[0].sdk_input["message"]["content"]
    assert sent_blocks == [
        {"type": "text", "text": "check docs"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"png")}},
        {
            "type": "document",
            "title": "notes.txt",
            "source": {"type": "text", "media_type": "text/plain", "data": "hello world"},
        },
        {
            "type": "document",
            "title": "notes.md",
            "source": {"type": "text", "media_type": "text/plain", "data": "# Markdown Title"},
        },
        {
            "type": "document",
            "title": "spec.pdf",
            "source": {"type": "base64", "media_type": "application/pdf", "data": _b64(b"%PDF")},
        },
    ]


@pytest.mark.asyncio
async def test_codex_runtime_client_capabilities_and_turn_input() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class FakeCodexLink:
        server_info = {"userAgent": "codex-test"}

        async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            calls.append((method, params))
            return {"turn": {"id": "turn-1"}}

    client = CodexRuntimeClient(link=FakeCodexLink())  # type: ignore[arg-type]
    client._thread_id = "thr-1"
    client._ready.set()
    client._stream = type("S", (), {"admitted": set(), "busy": lambda self: False, "submitted_turns": set()})()  # type: ignore[assignment]

    caps = await client.capabilities()
    assert caps.input_content_types == ["text", "image"]
    assert caps.input_content_limits["image"]["max_bytes"] == 20 * 1024 * 1024

    await client.submit(
        RuntimeInput(
            input_id="in-codex-1",
            content="look",
            content_blocks=(
                {"type": "text", "text": "look"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"img")}},
            ),
        )
    )
    assert calls == [
        (
            "turn/start",
            {
                "threadId": "thr-1",
                "clientUserMessageId": "in-codex-1",
                "input": [
                    {"type": "text", "text": "look", "text_elements": []},
                    {"type": "image", "url": f"data:image/png;base64,{_b64(b'img')}"},
                ],
            },
        )
    ]


@pytest.mark.asyncio
async def test_pi_runtime_client_capabilities_and_images() -> None:
    sent: list[dict[str, Any]] = []

    class FakeProcess:
        async def request(self, input_id: str, command: dict[str, Any]) -> Any:
            sent.append(command)
            fut: Any = __import__("asyncio").get_running_loop().create_future()
            fut.set_result({"ok": True})
            return fut

        def release(self, input_id: str) -> None:
            _ = input_id

    client = PiRuntimeClient(
        processes=object(),  # type: ignore[arg-type]
        files=object(),  # type: ignore[arg-type]
        pipe_id="pipe-1",
        origin=0,
        cwd="/workspace",
        command="pi",
        engine_session_key="pi-1",
        pointer_path="/tmp/ptr",
        session_root="/tmp/sess",
        subagent_temp_root="/tmp/sub",
    )
    client._connected = AsyncMock(return_value=FakeProcess())  # type: ignore[method-assign]
    client._is_extension_command = AsyncMock(return_value=False)  # type: ignore[method-assign]

    caps = await client.capabilities()
    assert caps.input_content_types == ["text", "image"]
    assert caps.input_content_limits["image"]["max_bytes"] == 20 * 1024 * 1024

    await client.submit(
        RuntimeInput(
            input_id="in-pi-1",
            content="inspect",
            content_blocks=(
                {"type": "text", "text": "inspect"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/webp", "data": _b64(b"webp")}},
            ),
        )
    )
    assert sent == [
        {
            "type": "prompt",
            "message": "inspect",
            "streamingBehavior": "followUp",
            "images": [{"type": "image", "data": _b64(b"webp"), "mimeType": "image/webp"}],
        }
    ]


@pytest.mark.asyncio
async def test_deepseek_harness_file_upload_and_submit() -> None:
    uploads: list[tuple[str, bytes, str | None]] = []
    calls: list[tuple[str, dict[str, Any], str | None]] = []

    class FakeDshLink:
        async def upload_file(self, session_id: str, *, data: bytes, name: str | None = None) -> dict[str, Any]:
            uploads.append((session_id, data, name))
            return {"receiptId": "rcpt-123"}

        async def call(self, method: str, payload: dict[str, Any], *, rpc_id: str | None = None) -> dict[str, Any]:
            calls.append((method, payload, rpc_id))
            if method == "permissionPresets/catalog":
                return {"options": [{"value": "default"}]}
            return {"accepted": True}

    client = DeepSeekHarnessRuntimeClient(
        link=FakeDshLink(),  # type: ignore[arg-type]
        native_session_id="dsh-sess-1",
    )
    caps = await client.capabilities()
    assert caps.input_content_types == ["text", "image", "file"]
    assert caps.input_content_limits["file"]["max_bytes"] == 50 * 1024 * 1024

    await client.submit(
        RuntimeInput(
            input_id="in-dsh-1",
            content="read csv",
            content_blocks=(
                {"type": "text", "text": "read csv"},
                {"type": "image", "filename": "a.png", "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"png")}},
                {"type": "file", "filename": "data.csv", "source": {"type": "base64", "media_type": "text/csv", "data": _b64(b"x,y")}},
            ),
        )
    )
    assert uploads == [("dsh-sess-1", b"x,y", "data.csv")]
    assert calls[-1][0] == "session/prompt"
    assert calls[-1][1]["args"]["request"]["content"] == [
        {"type": "text", "text": "read csv"},
        {"type": "image", "mediaType": "image/png", "data": _b64(b"png"), "name": "a.png"},
        {"type": "file", "receiptId": "rcpt-123"},
    ]

    # Verify DshApiLink.upload_file wire HTTP request
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"ok": True, "value": {"receiptId": "rcpt-http"}})

    link = DshApiLink(
        endpoint=SandboxEndpoint(url="http://127.0.0.1:44780", headers={}),
        http_transport=httpx.MockTransport(handler),
    )
    try:
        res = await link.upload_file("dsh-sess-1", data=b"hello", name="doc.txt")
        assert res == {"receiptId": "rcpt-http"}
        assert len(captured) == 1
        assert captured[0].url.path == "/api/session/uploadFileBinary"
        assert "sessionId=dsh-sess-1" in str(captured[0].url)
        assert "name=doc.txt" in str(captured[0].url)
        assert captured[0].content == b"hello"
    finally:
        await link.close()


@pytest.mark.asyncio
async def test_hermes_runtime_client_attachments_and_detach_rollback() -> None:
    class FakeGateway:
        instance_id = "gw-1"

        def __init__(self, fail_submit: bool = False) -> None:
            self.requests: list[tuple[str, dict[str, Any]]] = []
            self.fail_submit = fail_submit

        async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            self.requests.append((method, params))
            if method == "image.attach_bytes":
                return {"path": "/tmp/img1.png", "text": "[img]"}
            if method == "pdf.attach":
                return {"pages": [{"path": "/tmp/page1.png"}], "text": "[pdf]"}
            if method == "file.attach":
                return {"ref_text": "@file:/workspace/a.csv"}
            if method == "prompt.submit":
                if self.fail_submit:
                    raise RuntimeError("submit failed")
                return {"status": "started", "admission_id": "adm-1"}
            return {}

    gw = FakeGateway()
    client = HermesRuntimeClient(
        gateway=gw,  # type: ignore[arg-type]
        platform_session_id="plat-1",
        snapshot={"session_id": "hermes-1", "replay_epoch": "e1"},
        subscription=None,
    )
    caps = await client.capabilities()
    assert caps.input_content_types == ["text", "image", "document", "file"]
    assert caps.input_content_limits["image"]["media_types"][-1] == "image/bmp"
    assert caps.input_content_limits["document"]["max_bytes"] == 50 * 1024 * 1024

    await client.submit(
        RuntimeInput(
            input_id="in-h-1",
            content="analyze",
            content_blocks=(
                {"type": "text", "text": "analyze"},
                {"type": "image", "filename": "p.bmp", "source": {"type": "base64", "media_type": "image/bmp", "data": _b64(b"bmp")}},
                {"type": "document", "filename": "r.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": _b64(b"pdf")}},
                {"type": "file", "filename": "a.csv", "source": {"type": "base64", "media_type": "text/csv", "data": _b64(b"csv")}},
            ),
        )
    )
    methods = [m for m, _ in gw.requests]
    assert methods == ["image.attach_bytes", "pdf.attach", "file.attach", "prompt.submit"]
    submit_params = gw.requests[-1][1]
    assert submit_params["text"] == "@file:/workspace/a.csv\nanalyze"

    # Rollback via image.detach if prompt.submit raises
    gw_fail = FakeGateway(fail_submit=True)
    client_fail = HermesRuntimeClient(
        gateway=gw_fail,  # type: ignore[arg-type]
        platform_session_id="plat-1",
        snapshot={"session_id": "hermes-2", "replay_epoch": "e1"},
        subscription=None,
    )
    with pytest.raises(RuntimeError, match="submit failed"):
        await client_fail.submit(
            RuntimeInput(
                input_id="in-h-2",
                content="go",
                content_blocks=(
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": _b64(b"png")}},
                    {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": _b64(b"pdf")}},
                ),
            )
        )
    detach_calls = [p for m, p in gw_fail.requests if m == "image.detach"]
    assert detach_calls == [
        {"session_id": "hermes-2", "path": "/tmp/img1.png"},
        {"session_id": "hermes-2", "path": "/tmp/page1.png"},
    ]
