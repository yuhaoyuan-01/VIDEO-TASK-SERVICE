import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

REFUSAL_ANSWER = "根据当前视频内容，无法回答该问题。"
_TIMESTAMP_MARKER_RE = re.compile(r"\[(\d{1,3}):([0-5]\d)\]")


class Citation(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    start_sec: float = Field(ge=0)
    end_sec: float = Field(ge=0)

    @model_validator(mode="after")
    def _time_order(self) -> "Citation":
        if self.end_sec < self.start_sec:
            raise ValueError("end_sec must be greater than or equal to start_sec")
        return self


class QAAnswer(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    severity: Literal["INFO", "REFUSAL"]
    answer: str
    citations: list[Citation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _enforce_contract(self) -> "QAAnswer":
        if self.severity == "REFUSAL":
            # Refusals always use the fixed template, regardless of model output.
            self.answer = REFUSAL_ANSWER
            self.citations = []
        else:
            if not self.answer.strip():
                raise ValueError("INFO answers must not be empty")
            if not self.citations:
                raise ValueError("INFO answers require at least one citation")
        return self


class QARequest(BaseModel):
    video_id: str = Field(min_length=1, max_length=255)
    question: str = Field(min_length=1, max_length=2000)

    @field_validator("video_id", "question")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


def refusal_answer() -> QAAnswer:
    return QAAnswer(severity="REFUSAL", answer=REFUSAL_ANSWER, citations=[])


@dataclass(frozen=True, slots=True)
class RetrievedSegment:
    id: int
    video_id: str
    task_id: str
    chunk_index: int
    start_sec: float
    end_sec: float
    transcript: str
    vector_similarity: float | None = None
    keyword_score: float | None = None
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float = 0.0

    @property
    def content_key(self) -> tuple[float, float, str]:
        """Identity used to collapse duplicate segments from repeated tasks."""
        return (round(self.start_sec, 6), round(self.end_sec, 6), self.transcript)


def extract_timestamp_markers(text: str) -> list[float]:
    """Return all [mm:ss] markers in *text* as seconds."""
    return [
        int(match.group(1)) * 60 + int(match.group(2))
        for match in _TIMESTAMP_MARKER_RE.finditer(text)
    ]
