from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SegmentDraft:
    chunk_index: int
    start_sec: float
    end_sec: float
    transcript: str


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    video_id: str
    segments: tuple[SegmentDraft, ...]
    model_name: str
    language: str | None


@dataclass(frozen=True, slots=True)
class ProcessOutcome:
    video_id: str
    segment_count: int
    model_name: str
    language: str | None
