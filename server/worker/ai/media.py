from __future__ import annotations

import hashlib
import json
import logging
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import yt_dlp

from .errors import PermanentTaskError

logger = logging.getLogger("worker.ai.media")

CHUNK_SECONDS = 60.0
CHUNK_OVERLAP_SECONDS = 5.0
CHUNK_STEP_SECONDS = CHUNK_SECONDS - CHUNK_OVERLAP_SECONDS
SAMPLE_RATE = 16000
ALLOWED_VIDEO_HOSTS = (
    "youtube.com",
    "youtu.be",
    "bilibili.com",
    "b23.tv",
)


@dataclass(frozen=True, slots=True)
class ResolvedMedia:
    video_id: str
    path: Path
    source: str


@dataclass(frozen=True, slots=True)
class AudioChunk:
    index: int
    offset_sec: float
    duration_sec: float
    path: Path


def _detail(text: str | None, limit: int = 800) -> str:
    value = (text or "").strip()
    if not value:
        return "no diagnostic output"
    return value[-limit:]


def _run_command(
    args: list[str],
    description: str,
    *,
    timeout: int | None = None,
) -> str:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise PermanentTaskError(
            f"{args[0]} is not installed in the worker image"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise PermanentTaskError(
            f"{description} timed out after {timeout} seconds"
        ) from exc
    if completed.returncode != 0:
        raise PermanentTaskError(
            f"{description} failed: {_detail(completed.stderr or completed.stdout)}"
        )
    return completed.stdout


def _is_supported_public_host(host: str) -> bool:
    return any(
        host == allowed or host.endswith(f".{allowed}")
        for allowed in ALLOWED_VIDEO_HOSTS
    )


def _resolve_local(
    raw: str,
    local_media_dir: str | None,
    upload_dir: str | None = None,
) -> ResolvedMedia:
    roots = [
        Path(configured).expanduser().resolve()
        for configured in (local_media_dir, upload_dir)
        if configured
    ]
    if not roots:
        raise PermanentTaskError(
            "Local media is not available; provide a public YouTube or Bilibili link"
        )

    parsed = urlparse(raw)
    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            raise PermanentTaskError(
                f"Unsupported local file URL host: {parsed.netloc}"
            )
        raw_path = Path(unquote(parsed.path))
    else:
        raw_path = Path(raw)

    resolved_paths: list[Path] = []
    for root in roots:
        candidate = raw_path if raw_path.is_absolute() else root / raw_path
        resolved = candidate.resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        resolved_paths.append(resolved)

    if not resolved_paths:
        locations = " or ".join(str(root) for root in roots)
        raise PermanentTaskError(f"Local media path must be inside {locations}")

    for resolved in resolved_paths:
        if resolved.is_file():
            digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
            return ResolvedMedia(
                video_id=f"local-{digest}",
                path=resolved,
                source="local",
            )

    raise PermanentTaskError(f"Local media file not found: {raw}")


def _downloaded_file(info: dict[str, Any], download_dir: Path) -> Path:
    candidates: list[str] = []
    for item in info.get("requested_downloads") or []:
        if isinstance(item, dict):
            filepath = item.get("filepath")
            if isinstance(filepath, str):
                candidates.append(filepath)
    for key in ("filepath", "_filename"):
        filepath = info.get(key)
        if isinstance(filepath, str):
            candidates.append(filepath)

    for raw in candidates:
        candidate = Path(raw)
        if candidate.is_file():
            return candidate

    files = [
        path
        for path in download_dir.iterdir()
        if path.is_file() and path.suffix.lower() not in {".part", ".ytdl"}
    ]
    if not files:
        raise PermanentTaskError(
            "Video download completed but no media file was produced"
        )
    return max(files, key=lambda path: path.stat().st_size)


def _download_public_video(video_url: str, download_dir: Path) -> ResolvedMedia:
    download_dir.mkdir(parents=True, exist_ok=True)
    options = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": str(download_dir / "%(id)s.%(ext)s"),
        "socket_timeout": 30,
        "retries": 2,
        "extractor_retries": 2,
        "cachedir": False,
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(video_url, download=True)
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises many error types
        raise PermanentTaskError(
            f"Failed to resolve video link: {_detail(str(exc))}"
        ) from exc

    if not isinstance(info, dict):
        raise PermanentTaskError("Failed to resolve video link: no metadata returned")
    if info.get("_type") in {"playlist", "multi_video"}:
        raise PermanentTaskError(
            "Playlist links are not supported; provide a single public video link"
        )

    raw_id = info.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        video_id = raw_id.strip()
    else:
        video_id = f"remote-{hashlib.sha256(video_url.encode('utf-8')).hexdigest()[:16]}"
    path = _downloaded_file(info, download_dir)
    logger.info(
        "Downloaded public media: video_id=%s file_size=%d",
        video_id,
        path.stat().st_size,
    )
    return ResolvedMedia(video_id=video_id, path=path, source="url")


def resolve_media(
    video_url: str,
    *,
    work_dir: Path,
    local_media_dir: str | None,
    upload_dir: str | None = None,
) -> ResolvedMedia:
    raw = video_url.strip()
    if not raw:
        raise PermanentTaskError("Task request contains an empty video_url")
    try:
        parsed = urlparse(raw)
    except ValueError as exc:
        raise PermanentTaskError(f"Invalid video URL: {exc}") from exc

    if parsed.scheme in {"http", "https"}:
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            raise PermanentTaskError("Invalid video URL: missing host")
        if not _is_supported_public_host(host):
            raise PermanentTaskError(
                f"Unsupported video host '{host}'; only public YouTube and Bilibili links are supported"
            )
        return _download_public_video(raw, work_dir / "download")

    if parsed.scheme in {"", "file"}:
        return _resolve_local(raw, local_media_dir, upload_dir)

    raise PermanentTaskError(f"Unsupported video URL scheme: {parsed.scheme}")


def _parse_duration(value: Any) -> float | None:
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(duration) or duration <= 0:
        return None
    return duration


def probe_duration(source_path: Path) -> float:
    output = _run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,duration",
            "-of",
            "json",
            str(source_path),
        ],
        "ffprobe metadata read",
        timeout=120,
    )
    try:
        payload = json.loads(output)
    except json.JSONDecodeError as exc:
        raise PermanentTaskError("ffprobe returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise PermanentTaskError("ffprobe returned an unexpected metadata payload")

    streams = payload.get("streams")
    if not isinstance(streams, list):
        streams = []
    audio_streams = [
        stream
        for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "audio"
    ]
    if not audio_streams:
        raise PermanentTaskError("Media has no audio track to transcribe")

    fmt = payload.get("format")
    duration = _parse_duration(fmt.get("duration") if isinstance(fmt, dict) else None)
    if duration is None:
        for stream in audio_streams:
            duration = _parse_duration(stream.get("duration"))
            if duration is not None:
                break
    if duration is None:
        raise PermanentTaskError("Unable to determine media duration")
    return duration


def extract_audio_chunks(
    source_path: Path,
    *,
    work_dir: Path,
    duration: float,
) -> list[AudioChunk]:
    chunks_dir = work_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    full_wav = work_dir / "audio-16k-mono.wav"

    _run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source_path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(full_wav),
        ],
        "FFmpeg audio extraction",
    )
    if not full_wav.is_file():
        raise PermanentTaskError("FFmpeg did not produce the extracted audio file")

    chunks: list[AudioChunk] = []
    offset = 0.0
    index = 0
    while offset < duration:
        chunk_duration = min(CHUNK_SECONDS, duration - offset)
        chunk_path = chunks_dir / f"chunk-{index:04d}.wav"
        _run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{offset:.3f}",
                "-t",
                f"{chunk_duration:.3f}",
                "-i",
                str(full_wav),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-c:a",
                "pcm_s16le",
                str(chunk_path),
            ],
            f"FFmpeg chunk {index} creation",
        )
        if not chunk_path.is_file() or chunk_path.stat().st_size <= 44:
            raise PermanentTaskError(
                f"FFmpeg produced an empty audio chunk at {offset:.3f}s"
            )
        chunks.append(
            AudioChunk(
                index=index,
                offset_sec=offset,
                duration_sec=chunk_duration,
                path=chunk_path,
            )
        )
        offset += CHUNK_STEP_SECONDS
        index += 1

    logger.info(
        "Audio ready: duration=%.3fs chunks=%d chunk_seconds=%.1f overlap_seconds=%.1f",
        duration,
        len(chunks),
        CHUNK_SECONDS,
        CHUNK_OVERLAP_SECONDS,
    )
    return chunks
