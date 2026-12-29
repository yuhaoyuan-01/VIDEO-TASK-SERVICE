from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger("app.uploads")

UPLOAD_CHUNK_BYTES = 1024 * 1024
ALLOWED_VIDEO_EXTENSIONS = frozenset(
    {
        ".mp4",
        ".m4v",
        ".mov",
        ".webm",
        ".mkv",
        ".avi",
        ".mpeg",
        ".mpg",
        ".wmv",
        ".flv",
        ".ts",
    }
)


@dataclass(frozen=True, slots=True)
class StoredUpload:
    path: Path
    size_bytes: int
    filename: str


def _safe_original_name(name: str | None) -> str:
    label = Path(name or "").name.strip()
    return label[:255] or "upload"


def _upload_suffix(filename: str | None) -> str:
    suffix = Path(filename or "").suffix.lower()
    if suffix not in ALLOWED_VIDEO_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_VIDEO_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                f"Unsupported video file type '{suffix or 'unknown'}'; "
                f"allowed: {allowed}"
            ),
        )
    return suffix


async def save_uploaded_video(
    file: UploadFile,
    *,
    upload_dir: str,
    max_bytes: int,
) -> StoredUpload:
    """Stream a multipart upload into the shared volume atomically.

    The random target name prevents path traversal and name collisions. The
    function closes the upload even on failure and removes unfinished files.
    """
    original_name = _safe_original_name(file.filename)
    target: Path | None = None
    temp: Path | None = None
    total = 0
    committed = False
    try:
        suffix = _upload_suffix(file.filename)
        root = Path(upload_dir).expanduser().resolve()
        try:
            await run_in_threadpool(root.mkdir, parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Upload storage is not available: {exc}",
            ) from exc

        target = root / f"{uuid4().hex}{suffix}"
        temp = root / f".{target.name}.part"
        with temp.open("wb") as output:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Uploaded video exceeds the {max_bytes}-byte limit",
                    )
                await run_in_threadpool(output.write, chunk)
        if total == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Uploaded video is empty",
            )
        await run_in_threadpool(os.replace, temp, target)
        committed = True
    except HTTPException:
        raise
    except OSError as exc:
        logger.exception("Failed to store uploaded video")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to store uploaded video: {exc}",
        ) from exc
    finally:
        try:
            await file.close()
        except Exception:  # noqa: BLE001 - closing must not hide the outcome
            logger.warning("Failed to close uploaded file", exc_info=True)
        if not committed and temp is not None:
            try:
                await run_in_threadpool(temp.unlink)
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Failed to remove incomplete upload %s", temp)

    if target is None:
        raise RuntimeError("Upload target was not prepared")
    logger.info(
        "Uploaded video stored: path=%s bytes=%d content_type=%s",
        target,
        total,
        file.content_type,
    )
    return StoredUpload(path=target, size_bytes=total, filename=original_name)
