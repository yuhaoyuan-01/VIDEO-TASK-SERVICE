from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TaskStatus(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


TERMINAL_STATUSES = {TaskStatus.DONE, TaskStatus.FAILED}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class TaskCreate(BaseModel):
    """Optional request body; unknown fields are preserved in the task record."""

    model_config = ConfigDict(extra="allow")

    filename: str | None = Field(default=None, max_length=255)
    video_url: str | None = Field(default=None, max_length=2048)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _accept_url_alias(cls, data: object) -> object:
        if (
            isinstance(data, dict)
            and not data.get("video_url")
            and data.get("url")
        ):
            return {**data, "video_url": data["url"]}
        return data


class TaskRecord(BaseModel):
    task_id: str
    status: TaskStatus
    created_at: str
    updated_at: str
    processing_started_at: str | None = None
    completed_at: str | None = None
    message_id: str | None = None
    error: str | None = None
    result: str | None = None
    request: dict[str, Any] = Field(default_factory=dict)


class TaskAccepted(BaseModel):
    task_id: str
    status: TaskStatus
    message_id: str
