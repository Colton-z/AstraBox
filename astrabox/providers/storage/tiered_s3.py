"""Built-in tiered workspace storage provider: hot volume root + cold S3 archive."""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from astrabox.common.utils.settings import load_astrabox_settings
from astrabox.config.settings import get_settings
from astrabox.providers.storage._archive import (
    manifest_from_json,
    manifest_to_json,
    pack_workspace,
    scan_workspace_manifest,
    unpack_workspace,
)
from astrabox.providers.storage._s3_client import S3Client, S3Config
from astrabox.providers.storage.mounted_volume import MountedVolumeStorage
from astrabox.seams.storage import (
    WorkspaceColdArchive,
    WorkspaceManifest,
    register_storage,
)


def _archive_extension(compression: str) -> str:
    return "tar.zst" if compression == "zstd" else "tar.gz"


class TieredS3Storage(MountedVolumeStorage):
    """Archive idle workspaces from a mounted hot root to S3-compatible cold storage."""

    name = "tiered_s3"
    supports_tiering = True

    def __init__(
        self,
        *,
        hot_root: str | None = None,
        s3_client: S3Client | None = None,
        prefix: str | None = None,
    ) -> None:
        self._hot_root_override = hot_root
        self._s3_client_override = s3_client
        self._prefix_override = prefix

    def _hot_root(self) -> Path:
        raw = (
            self._hot_root_override
            if self._hot_root_override is not None
            else str(get_settings().workspace_hot_root or "")
        ).strip()
        if not raw:
            raise ValueError("tiered_s3 requires ASTRABOX_WORKSPACE_HOT_ROOT")
        path = Path(raw)
        if not path.is_absolute():
            raise ValueError(f"ASTRABOX_WORKSPACE_HOT_ROOT must be absolute: {raw!r}")
        return path.resolve()

    def _prefix(self) -> str:
        raw = (
            self._prefix_override
            if self._prefix_override is not None
            else str(get_settings().cold_s3_prefix or "astrabox-cold")
        ).strip("/")
        return raw or "astrabox-cold"

    def _s3_client(self) -> S3Client:
        if self._s3_client_override is not None:
            return self._s3_client_override
        settings = get_settings()
        bucket = str(settings.cold_s3_bucket or "").strip()
        access_key = str(settings.cold_s3_access_key_id or "").strip()
        secret_key = str(settings.cold_s3_secret_access_key or "").strip()
        if not bucket or not access_key or not secret_key:
            raise ValueError(
                "tiered_s3 requires ASTRABOX_COLD_S3_BUCKET, "
                "ASTRABOX_COLD_S3_ACCESS_KEY_ID, and ASTRABOX_COLD_S3_SECRET_ACCESS_KEY"
            )
        return S3Client(
            S3Config(
                bucket=bucket,
                region=str(settings.cold_s3_region or "us-east-1").strip() or "us-east-1",
                access_key_id=access_key,
                secret_access_key=secret_key,
                endpoint=str(settings.cold_s3_endpoint or "").strip(),
                prefix=self._prefix(),
                path_style=bool(settings.cold_s3_path_style),
            )
        )

    def validate_configuration(self) -> None:
        runtime = load_astrabox_settings()
        if not str(runtime.sandbox_workspace_volume or "").strip():
            raise ValueError("tiered_s3 requires ASTRABOX_SANDBOX_WORKSPACE_VOLUME")
        hot_root = self._hot_root()
        if not hot_root.exists() or not hot_root.is_dir():
            raise ValueError(
                f"ASTRABOX_WORKSPACE_HOT_ROOT directory does not exist: {hot_root}"
            )
        self._s3_client()

    def resolve_hot_workspace_path(self, storage_subpath: str) -> Path:
        hot_root = self._hot_root()
        cleaned = str(storage_subpath or "").strip().lstrip("/")
        parts = PurePosixPath(cleaned)
        if not cleaned or parts.is_absolute() or ".." in parts.parts or not parts.parts:
            raise ValueError(f"invalid hot workspace subpath: {storage_subpath!r}")
        candidate = (hot_root / Path(*parts.parts)).resolve()
        if candidate == hot_root or not candidate.is_relative_to(hot_root):
            raise ValueError(f"hot workspace subpath escapes hot root: {storage_subpath!r}")
        return candidate

    def _keys(self, workspace_id: str, generation: int, compression: str) -> tuple[str, str]:
        prefix = self._prefix()
        ext = _archive_extension(compression)
        base = f"{prefix}/workspaces/{workspace_id}/gen-{int(generation)}"
        return f"{base}/workspace.{ext}", f"{base}/manifest.json"

    async def cool_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
        generation: int,
        max_bytes: int,
    ) -> WorkspaceColdArchive:
        workspace_dir = self.resolve_hot_workspace_path(storage_subpath)
        manifest = await asyncio.to_thread(
            scan_workspace_manifest,
            workspace_dir,
            workspace_id=workspace_id,
            generation=generation,
            max_bytes=max_bytes,
        )
        client = self._s3_client()
        with tempfile.TemporaryDirectory(prefix="astrabox-cool-") as tmp_dir:
            temp_archive = Path(tmp_dir) / "workspace.archive"
            compression, sha256, archive_bytes = await asyncio.to_thread(
                pack_workspace,
                workspace_dir,
                temp_archive,
            )
            archive_key, manifest_key = self._keys(workspace_id, generation, compression)
            final_manifest = dataclasses.replace(
                manifest,
                compression=compression,
                archive_key=archive_key,
                archive_sha256=sha256,
                archive_bytes=archive_bytes,
            )
            await client.put_file(
                archive_key,
                temp_archive,
                content_type="application/zstd" if compression == "zstd" else "application/gzip",
            )
            await client.put_bytes(
                manifest_key,
                manifest_to_json(final_manifest),
                content_type="application/json",
            )
        return WorkspaceColdArchive(
            archive_key=archive_key,
            manifest_key=manifest_key,
            archive_sha256=sha256,
            archive_bytes=archive_bytes,
            total_bytes=final_manifest.total_bytes,
            file_count=final_manifest.file_count,
            compression=compression,
        )

    async def remove_hot_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
    ) -> None:
        _ = workspace_id
        workspace_dir = self.resolve_hot_workspace_path(storage_subpath)
        if not workspace_dir.exists():
            return
        await asyncio.to_thread(shutil.rmtree, workspace_dir)

    async def hydrate_workspace(
        self,
        workspace_id: str,
        *,
        storage_subpath: str,
        archive_key: str,
        archive_sha256: str,
        compression: str = "zstd",
    ) -> None:
        _ = workspace_id
        target_dir = self.resolve_hot_workspace_path(storage_subpath)
        client = self._s3_client()
        with tempfile.TemporaryDirectory(prefix="astrabox-hydrate-") as tmp_dir:
            temp_archive = Path(tmp_dir) / "workspace.archive"
            await client.get_file(archive_key, temp_archive)
            await asyncio.to_thread(
                unpack_workspace,
                temp_archive,
                target_dir,
                compression=compression,
                expected_sha256=archive_sha256,
            )

    async def read_cold_manifest(
        self,
        workspace_id: str,
        *,
        manifest_key: str,
    ) -> WorkspaceManifest:
        _ = workspace_id
        raw = await self._s3_client().get_bytes(manifest_key)
        return manifest_from_json(raw)

    async def delete_cold_archive(
        self,
        workspace_id: str,
        *,
        archive_key: str | None,
        manifest_key: str | None,
    ) -> None:
        _ = workspace_id
        client = self._s3_client()
        for key in (archive_key, manifest_key):
            if key:
                await client.delete_object(key)


register_storage(TieredS3Storage.name, TieredS3Storage())
