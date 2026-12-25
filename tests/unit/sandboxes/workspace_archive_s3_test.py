"""Unit tests for workspace archiving, SigV4 S3 client, and TieredS3Storage."""

from __future__ import annotations

import hashlib
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from astrabox.providers.storage import _archive
from astrabox.providers.storage._s3_client import S3Client, S3Config, sign_s3_request
from astrabox.providers.storage.tiered_s3 import TieredS3Storage
from astrabox.seams.storage import WorkspaceArchiveTooLargeError


def _populate_workspace(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.txt").write_text("hello world\n", encoding="utf-8")
    nested = root / "src" / "sub"
    nested.mkdir(parents=True)
    (nested / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "empty_dir").mkdir()
    os.symlink("hello.txt", root / "link.txt")


@pytest.mark.parametrize("prefer_zstd", [True, False])
def test_archive_scan_pack_and_unpack_roundtrip(tmp_path: Path, prefer_zstd: bool) -> None:
    src = tmp_path / "src_ws"
    dst = tmp_path / "dst_ws"
    archive = tmp_path / "ws.archive"
    _populate_workspace(src)

    manifest = _archive.scan_workspace_manifest(
        src, workspace_id="ws-1", generation=2, max_bytes=1024 * 1024
    )
    assert manifest.file_count == 2
    assert manifest.total_bytes == len("hello world\n") + len("print('ok')\n")
    kinds = {entry.path: entry.kind for entry in manifest.entries}
    assert kinds["hello.txt"] == "file"
    assert kinds["src/sub/app.py"] == "file"
    assert kinds["empty_dir"] == "directory"
    assert kinds["link.txt"] == "symlink"

    encoded = _archive.manifest_to_json(manifest)
    decoded = _archive.manifest_from_json(encoded)
    assert decoded == manifest

    compression, sha256, size = _archive.pack_workspace(src, archive, prefer_zstd=prefer_zstd)
    assert size > 0
    assert len(sha256) == 64
    if not prefer_zstd:
        assert compression == "gzip"

    _archive.unpack_workspace(archive, dst, compression=compression, expected_sha256=sha256)
    assert (dst / "hello.txt").read_text(encoding="utf-8") == "hello world\n"
    assert (dst / "src" / "sub" / "app.py").read_text(encoding="utf-8") == "print('ok')\n"
    assert (dst / "empty_dir").is_dir()
    assert (dst / "link.txt").is_symlink()
    assert os.readlink(dst / "link.txt") == "hello.txt"


def test_scan_raises_when_over_max_bytes(tmp_path: Path) -> None:
    src = tmp_path / "big_ws"
    src.mkdir()
    (src / "blob.bin").write_bytes(b"x" * 200)
    with pytest.raises(WorkspaceArchiveTooLargeError) as exc_info:
        _archive.scan_workspace_manifest(src, workspace_id="ws-big", generation=1, max_bytes=100)
    assert exc_info.value.workspace_id == "ws-big"
    assert exc_info.value.total_bytes == 200
    assert exc_info.value.max_bytes == 100


def test_unpack_rejects_checksum_mismatch_traversal_and_nonempty_target(tmp_path: Path) -> None:
    src = tmp_path / "ws"
    src.mkdir()
    (src / "a.txt").write_text("ok", encoding="utf-8")
    good = tmp_path / "good.tar.gz"
    compression, sha256, _ = _archive.pack_workspace(src, good, prefer_zstd=False)

    with pytest.raises(RuntimeError, match="checksum mismatch"):
        _archive.unpack_workspace(
            good, tmp_path / "bad_chk", compression=compression, expected_sha256="0" * 64
        )

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match="non-empty"):
        _archive.unpack_workspace(
            good, nonempty, compression=compression, expected_sha256=sha256
        )
    assert (nonempty / "keep.txt").read_text(encoding="utf-8") == "keep"

    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tf:
        payload = tmp_path / "p"
        payload.write_bytes(b"boom")
        info = tarfile.TarInfo(name="../escape.txt")
        info.size = 4
        with payload.open("rb") as fh:
            tf.addfile(info, fh)
    evil_sha = hashlib.sha256(evil.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="unsafe archive member"):
        _archive.unpack_workspace(
            evil, tmp_path / "evil_out", compression="gzip", expected_sha256=evil_sha
        )


def test_sigv4_signing_and_url_modes() -> None:
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    headers = sign_s3_request(
        method="PUT",
        url="https://my-bucket.s3.us-west-2.amazonaws.com/prefix/a.txt",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="secret",
        region="us-west-2",
        payload_sha256="UNSIGNED-PAYLOAD",
        extra_headers={"content-type": "text/plain"},
        now=now,
    )
    assert headers["x-amz-date"] == "20260102T030405Z"
    assert headers["x-amz-content-sha256"] == "UNSIGNED-PAYLOAD"
    assert headers["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20260102/us-west-2/s3/aws4_request, "
    )

    virtual_client = S3Client(
        S3Config(bucket="b", region="us-east-1", access_key_id="k", secret_access_key="s")
    )
    assert virtual_client.object_url("p/k") == "https://b.s3.us-east-1.amazonaws.com/p/k"

    path_client = S3Client(
        S3Config(
            bucket="b",
            region="us-east-1",
            access_key_id="k",
            secret_access_key="s",
            endpoint="http://minio:9000",
            path_style=True,
        )
    )
    assert path_client.object_url("p/k") == "http://minio:9000/b/p/k"


async def test_tiered_s3_full_roundtrip_with_mock_transport(tmp_path: Path) -> None:
    hot_root = tmp_path / "hot"
    ws_subpath = "astrabox/workspaces/ws-roundtrip/workspace"
    ws_dir = hot_root / ws_subpath
    _populate_workspace(ws_dir)

    store: dict[str, bytes] = {}

    async def _handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path.lstrip("/")
        if request.method == "PUT":
            store[key] = await request.aread()
            return httpx.Response(200)
        if request.method == "GET":
            if key not in store:
                return httpx.Response(404)
            return httpx.Response(200, content=store[key])
        if request.method == "DELETE":
            store.pop(key, None)
            return httpx.Response(204)
        return httpx.Response(405)

    client = S3Client(
        S3Config(
            bucket="cold-bucket",
            region="us-east-1",
            access_key_id="ak",
            secret_access_key="sk",
            endpoint="https://oss.example.local",
            path_style=True,
        ),
        transport=httpx.MockTransport(_handler),
    )
    storage = TieredS3Storage(hot_root=str(hot_root), s3_client=client, prefix="cold")

    archive = await storage.cool_workspace(
        "ws-roundtrip",
        storage_subpath=ws_subpath,
        generation=1,
        max_bytes=1024 * 1024,
    )
    assert archive.file_count == 2

    manifest = await storage.read_cold_manifest("ws-roundtrip", manifest_key=archive.manifest_key)
    assert manifest.workspace_id == "ws-roundtrip"
    assert any(entry.path == "src/sub/app.py" for entry in manifest.entries)

    await storage.remove_hot_workspace("ws-roundtrip", storage_subpath=ws_subpath)
    assert not ws_dir.exists()

    await storage.hydrate_workspace(
        "ws-roundtrip",
        storage_subpath=ws_subpath,
        archive_key=archive.archive_key,
        archive_sha256=archive.archive_sha256,
        compression=archive.compression,
    )
    assert (ws_dir / "hello.txt").read_text(encoding="utf-8") == "hello world\n"
    assert (ws_dir / "src" / "sub" / "app.py").read_text(encoding="utf-8") == "print('ok')\n"

    await storage.delete_cold_archive(
        "ws-roundtrip", archive_key=archive.archive_key, manifest_key=archive.manifest_key
    )
    assert store == {}
