"""Streaming workspace archiving and manifest generation with zero ignore rules."""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import shutil
import stat
import subprocess
import tarfile
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from astrabox.seams.storage import (
    WorkspaceArchiveTooLargeError,
    WorkspaceManifest,
    WorkspaceManifestEntry,
)

_HASH_CHUNK_BYTES = 1024 * 1024


def _iso_mtime(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def scan_workspace_manifest(
    workspace_dir: Path,
    *,
    workspace_id: str,
    generation: int,
    max_bytes: int,
) -> WorkspaceManifest:
    """Walk ``workspace_dir`` faithfully without dereferencing symlinks or dropping files."""
    if not workspace_dir.exists() or not workspace_dir.is_dir():
        raise FileNotFoundError(f"workspace directory does not exist: {workspace_dir}")
    entries: list[WorkspaceManifestEntry] = []
    total_bytes = 0
    file_count = 0

    for current_root, dirnames, filenames in os.walk(workspace_dir, followlinks=False):
        dirnames.sort()
        filenames.sort()
        root_path = Path(current_root)
        rel_root = root_path.relative_to(workspace_dir)

        for name in dirnames:
            full = root_path / name
            st = os.lstat(full)
            rel_posix = (rel_root / name).as_posix()
            kind: Literal["file", "directory", "symlink"] = (
                "symlink" if stat.S_ISLNK(st.st_mode) else "directory"
            )
            entries.append(
                WorkspaceManifestEntry(
                    path=rel_posix,
                    name=name,
                    kind=kind,
                    size=0,
                    modified_at=_iso_mtime(st.st_mtime),
                )
            )

        for name in filenames:
            full = root_path / name
            st = os.lstat(full)
            rel_posix = (rel_root / name).as_posix()
            if stat.S_ISLNK(st.st_mode):
                entries.append(
                    WorkspaceManifestEntry(
                        path=rel_posix,
                        name=name,
                        kind="symlink",
                        size=0,
                        modified_at=_iso_mtime(st.st_mtime),
                    )
                )
                continue
            size = int(st.st_size) if stat.S_ISREG(st.st_mode) else 0
            total_bytes += size
            if total_bytes > max_bytes:
                raise WorkspaceArchiveTooLargeError(workspace_id, total_bytes, max_bytes)
            file_count += 1
            entries.append(
                WorkspaceManifestEntry(
                    path=rel_posix,
                    name=name,
                    kind="file",
                    size=size,
                    modified_at=_iso_mtime(st.st_mtime),
                )
            )

    entries.sort(key=lambda item: item.path)
    return WorkspaceManifest(
        workspace_id=workspace_id,
        generation=generation,
        total_bytes=total_bytes,
        file_count=file_count,
        created_at=datetime.now(timezone.utc).isoformat(),
        entries=tuple(entries),
    )


def pack_workspace(
    workspace_dir: Path,
    archive_path: Path,
    *,
    prefer_zstd: bool = True,
) -> tuple[str, str, int]:
    """Stream ``workspace_dir`` into ``archive_path`` and return ``(compression, sha256, bytes)``."""
    if not workspace_dir.exists() or not workspace_dir.is_dir():
        raise FileNotFoundError(f"workspace directory does not exist: {workspace_dir}")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    use_zstd = prefer_zstd and bool(shutil.which("zstd")) and bool(shutil.which("tar"))
    if use_zstd:
        tar_proc = subprocess.Popen(
            ["tar", "-C", str(workspace_dir), "-cf", "-", "."],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert tar_proc.stdout is not None
        try:
            zstd_proc = subprocess.Popen(
                ["zstd", "-q", "-T0", "-3", "-f", "-o", str(archive_path)],
                stdin=tar_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            tar_proc.stdout.close()
            _, zstd_err = zstd_proc.communicate()
            tar_err = tar_proc.stderr.read() if tar_proc.stderr is not None else b""
            tar_rc = tar_proc.wait()
            if tar_rc != 0 or zstd_proc.returncode != 0:
                detail = (zstd_err + b" " + tar_err).decode("utf-8", errors="replace").strip()
                raise RuntimeError(
                    f"workspace zstd pack failed (tar={tar_rc}, zstd={zstd_proc.returncode}): {detail}"
                )
            compression = "zstd"
        except BaseException:
            if tar_proc.poll() is None:
                tar_proc.kill()
                tar_proc.wait()
            raise
    else:
        with tarfile.open(archive_path, mode="w:gz", dereference=False) as tf:
            for item in sorted(workspace_dir.iterdir(), key=lambda p: p.name):
                tf.add(item, arcname=item.name, recursive=True)
        compression = "gzip"

    sha256 = _sha256_file(archive_path)
    return compression, sha256, int(archive_path.stat().st_size)


def _validate_tar_member(member: tarfile.TarInfo) -> str | None:
    raw = member.name
    if not raw or raw in {".", "./"}:
        return None
    normalized = posixpath.normpath(raw.lstrip("./") if raw.startswith("./") else raw)
    if normalized == ".":
        return None
    parts = PurePosixPath(normalized)
    if (
        parts.is_absolute()
        or raw.startswith("/")
        or ".." in parts.parts
        or member.isdev()
        or member.isfifo()
    ):
        raise ValueError(f"unsafe archive member rejected: {raw!r}")
    if member.islnk():
        link = member.linkname
        if link.startswith("/") or ".." in PurePosixPath(link).parts:
            raise ValueError(f"unsafe archive hardlink rejected: {raw!r} -> {link!r}")
    return normalized


def _extract_members(tf: tarfile.TarFile, staging_dir: Path) -> None:
    for member in tf:
        safe_name = _validate_tar_member(member)
        if safe_name is None:
            continue
        member.name = safe_name
        tf.extract(member, path=staging_dir, set_attrs=True, filter="fully_trusted")


def unpack_workspace(
    archive_path: Path,
    target_dir: Path,
    *,
    compression: str,
    expected_sha256: str,
) -> None:
    """Verify checksum, extract safely into staging, and atomically replace empty/absent target."""
    actual_sha256 = _sha256_file(archive_path)
    if expected_sha256 and actual_sha256 != expected_sha256:
        raise RuntimeError(
            f"cold archive checksum mismatch: expected {expected_sha256}, got {actual_sha256}"
        )
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = target_dir.parent / f".{target_dir.name}.hydrating-{uuid.uuid4().hex}"
    staging_dir.mkdir(mode=0o700)
    try:
        if compression == "zstd":
            if not shutil.which("zstd"):
                raise RuntimeError("zstd binary is required to hydrate a zstd workspace archive")
            proc = subprocess.Popen(
                ["zstd", "-dc", str(archive_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdout is not None
            try:
                with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
                    _extract_members(tf, staging_dir)
                stderr = proc.stderr.read() if proc.stderr is not None else b""
                rc = proc.wait()
                if rc != 0:
                    raise RuntimeError(
                        f"zstd decompression failed ({rc}): "
                        f"{stderr.decode('utf-8', errors='replace').strip()}"
                    )
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                raise
        elif compression in {"gzip", "gz"}:
            with tarfile.open(archive_path, mode="r:gz") as tf:
                _extract_members(tf, staging_dir)
        else:
            raise ValueError(f"unsupported workspace archive compression: {compression!r}")

        if target_dir.exists():
            if not target_dir.is_dir() or any(target_dir.iterdir()):
                raise RuntimeError(
                    f"refusing to overwrite non-empty hot workspace directory: {target_dir}"
                )
            target_dir.rmdir()
        os.replace(staging_dir, target_dir)
    except BaseException:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def manifest_to_json(manifest: WorkspaceManifest) -> bytes:
    payload: dict[str, Any] = {
        "workspace_id": manifest.workspace_id,
        "generation": manifest.generation,
        "total_bytes": manifest.total_bytes,
        "file_count": manifest.file_count,
        "created_at": manifest.created_at,
        "compression": manifest.compression,
        "archive_key": manifest.archive_key,
        "archive_sha256": manifest.archive_sha256,
        "archive_bytes": manifest.archive_bytes,
        "entries": [
            {
                "path": entry.path,
                "name": entry.name,
                "kind": entry.kind,
                "size": entry.size,
                "modified_at": entry.modified_at,
            }
            for entry in manifest.entries
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def manifest_from_json(raw: bytes) -> WorkspaceManifest:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("cold workspace manifest must be a JSON object")
    raw_entries = data.get("entries")
    if not isinstance(raw_entries, list):
        raise ValueError("cold workspace manifest entries must be a list")
    entries: list[WorkspaceManifestEntry] = []
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        kind_raw = str(item.get("kind") or "file")
        kind: Literal["file", "directory", "symlink"] = (
            "directory" if kind_raw == "directory" else ("symlink" if kind_raw == "symlink" else "file")
        )
        entries.append(
            WorkspaceManifestEntry(
                path=str(item.get("path") or ""),
                name=str(item.get("name") or ""),
                kind=kind,
                size=int(item.get("size") or 0),
                modified_at=(str(item["modified_at"]) if item.get("modified_at") else None),
            )
        )
    return WorkspaceManifest(
        workspace_id=str(data.get("workspace_id") or ""),
        generation=int(data.get("generation") or 0),
        total_bytes=int(data.get("total_bytes") or 0),
        file_count=int(data.get("file_count") or 0),
        created_at=str(data.get("created_at") or ""),
        entries=tuple(entries),
        compression=str(data.get("compression") or "zstd"),
        archive_key=str(data.get("archive_key") or ""),
        archive_sha256=str(data.get("archive_sha256") or ""),
        archive_bytes=int(data.get("archive_bytes") or 0),
    )
