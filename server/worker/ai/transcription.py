from __future__ import annotations

import logging
from collections.abc import Sequence
from threading import Lock

from faster_whisper import WhisperModel

from app.config import Settings

from .errors import PermanentTaskError
from .media import AudioChunk
from .models import SegmentDraft, TranscriptResult

logger = logging.getLogger("worker.ai.transcription")


class TranscriptionModelProvider:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._model: WhisperModel | None = None
        self._model_lock = Lock()

    def _get_model(self) -> WhisperModel:
        with self._model_lock:
            if self._model is None:
                logger.info(
                    "Loading faster-whisper model=%s device=%s compute_type=%s download_root=%s",
                    self._settings.whisper_model,
                    self._settings.whisper_device,
                    self._settings.whisper_compute_type,
                    self._settings.whisper_download_root or "<default>",
                )
                try:
                    self._model = WhisperModel(
                        self._settings.whisper_model,
                        device=self._settings.whisper_device,
                        compute_type=self._settings.whisper_compute_type,
                        download_root=self._settings.whisper_download_root,
                    )
                except Exception as exc:  # noqa: BLE001 - retry through RocketMQ
                    raise RuntimeError(
                        f"Unable to load faster-whisper model "
                        f"'{self._settings.whisper_model}': {exc}"
                    ) from exc
                logger.info("faster-whisper model loaded")
            return self._model

    def transcribe_chunks(
        self,
        chunks: Sequence[AudioChunk],
        video_id: str,
    ) -> TranscriptResult:
        model = self._get_model()
        written: list[SegmentDraft] = []
        dropped = 0
        detected_language: str | None = self._settings.whisper_language

        for chunk in chunks:
            try:
                raw_segments, info = model.transcribe(
                    str(chunk.path),
                    language=self._settings.whisper_language,
                    vad_filter=False,
                )
                segments = list(raw_segments)
            except Exception as exc:  # noqa: BLE001 - retry through RocketMQ
                raise RuntimeError(
                    f"faster-whisper failed on chunk {chunk.index} "
                    f"at {chunk.offset_sec:.1f}s: {exc}"
                ) from exc

            chunk_language = getattr(info, "language", None)
            if detected_language is None and isinstance(chunk_language, str):
                detected_language = chunk_language

            chunk_written = 0
            chunk_dropped = 0
            for segment in segments:
                text = segment.text.strip()
                if not text:
                    continue
                start_sec = chunk.offset_sec + float(segment.start)
                end_sec = chunk.offset_sec + float(segment.end)
                if end_sec < start_sec:
                    raise PermanentTaskError(
                        f"Whisper returned an invalid timestamp range at "
                        f"{chunk.offset_sec:.1f}s: {start_sec:.3f} -> {end_sec:.3f}"
                    )
                if any(
                    existing.start_sec <= start_sec <= existing.end_sec
                    for existing in written
                ):
                    chunk_dropped += 1
                    continue
                written.append(
                    SegmentDraft(
                        chunk_index=chunk.index,
                        start_sec=start_sec,
                        end_sec=end_sec,
                        transcript=text,
                    )
                )
                chunk_written += 1

            dropped += chunk_dropped
            logger.info(
                "Chunk transcribed: index=%d offset=%.3fs segments=%d written=%d dropped_overlap=%d",
                chunk.index,
                chunk.offset_sec,
                len(segments),
                chunk_written,
                chunk_dropped,
            )

        written.sort(key=lambda segment: segment.start_sec)
        logger.info(
            "Transcription finished: video_id=%s segments=%d dropped_overlap=%d language=%s",
            video_id,
            len(written),
            dropped,
            detected_language,
        )
        return TranscriptResult(
            video_id=video_id,
            segments=tuple(written),
            model_name=self._settings.whisper_model,
            language=detected_language,
        )
