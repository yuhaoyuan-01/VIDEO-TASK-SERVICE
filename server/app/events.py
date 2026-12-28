import json
from typing import Any

from app.models import TaskRecord, TaskStatus


def format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


def _status_event(
    task: TaskRecord,
    status: TaskStatus,
    timestamp: str,
    detail: str,
    error: str | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {
        "task_id": task.task_id,
        "status": status.value,
        "timestamp": timestamp,
        "detail": detail,
    }
    if status is TaskStatus.DONE and task.result:
        event["detail"] = task.result
    if status is TaskStatus.FAILED:
        event["error"] = error or task.error or "Task failed"
    return event


def build_status_events(task: TaskRecord) -> list[dict[str, Any]]:
    """Rebuild the task's full state history from timestamps stored in Redis.

    Replaying stored transitions makes SSE clients see queued -> processing ->
    done even when they connect after the worker has already finished.
    """
    events = [
        _status_event(
            task,
            TaskStatus.QUEUED,
            task.created_at,
            "Task accepted and queued",
        )
    ]
    if task.processing_started_at:
        events.append(
            _status_event(
                task,
                TaskStatus.PROCESSING,
                task.processing_started_at,
                "Worker started processing",
            )
        )
    if task.status is TaskStatus.FAILED:
        events.append(
            _status_event(
                task,
                TaskStatus.FAILED,
                task.completed_at or task.updated_at,
                "Task failed",
                task.error,
            )
        )
    elif task.status is TaskStatus.DONE:
        events.append(
            _status_event(
                task,
                TaskStatus.DONE,
                task.completed_at or task.updated_at,
                "Task completed",
            )
        )
    return events
