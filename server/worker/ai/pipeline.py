from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from app.config import Settings

from .media import extract_audio_chunks, probe_duration, resolve_media
from .models import ProcessOutcome
from .repository import SegmentRepository
from .transcription import TranscriptionModelProvider

logger = logging.getLogger("worker.ai.pipeline")


class TranscriptionPipeline:
    def __init__(
        self,
        settings: Settings,
        repository: SegmentRepository,
        model_provider: TranscriptionModelProvider,
    ) -> None:
        self._settings = settings
        self._repository = repository
        self._model_provider = model_provider

    def process(self, task_id: str, video_url: str) -> ProcessOutcome:
        with tempfile.TemporaryDirectory(prefix="video-task-") as temp_dir:
            work_dir = Path(temp_dir)
            media = resolve_media(
                video_url,
                work_dir=work_dir,
                local_media_dir=self._settings.local_media_dir,
                upload_dir=self._settings.upload_dir,
            )
            logger.info(
                "Media resolved: task_id=%s video_id=%s source=%s",
                task_id,
                media.video_id,
                media.source,
            )
            duration = probe_duration(media.path)
            chunks = extract_audio_chunks(
                media.path,
                work_dir=work_dir,
                duration=duration,
            )
            result = self._model_provider.transcribe_chunks(
                chunks,
                video_id=media.video_id,
            )
            inserted = self._repository.insert_segments(task_id, result)
            logger.info(
                "Segments stored: task_id=%s video_id=%s count=%d",
                task_id,
                media.video_id,
                inserted,
            )
            return ProcessOutcome(
                video_id=media.video_id,
                segment_count=inserted,
                model_name=result.model_name,
                language=result.language,
            )
