import json
import logging
import signal
import threading
import time
from enum import Enum
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from redis import Redis
from rocketmq import FilterExpression, Message, SimpleConsumer

from app.config import Settings
from app.logging_config import configure_logging
from app.models import TaskRecord, TaskStatus, utc_now
from app.rmq import build_client_configuration
from app.store import SyncTaskStore
from worker.ai.errors import PermanentTaskError
from worker.ai.pipeline import TranscriptionPipeline
from worker.ai.repository import SegmentRepository
from worker.ai.transcription import TranscriptionModelProvider

configure_logging()
logger = logging.getLogger("app.worker")


class MessageDisposition(Enum):
    ACK = "ack"
    RETRY = "retry"


def _error_text(error: str) -> str:
    text = error.strip() or "Unknown processing error"
    return text[:2000]


def _log_excerpt(error: str) -> str:
    return _error_text(error)[:400]


class TaskProcessor:
    def __init__(
        self,
        store: SyncTaskStore,
        settings: Settings,
        repository: SegmentRepository,
        pipeline: TranscriptionPipeline,
    ) -> None:
        self._store = store
        self._settings = settings
        self._repository = repository
        self._pipeline = pipeline

    def _save(self, task: TaskRecord) -> None:
        self._store.save(task, self._settings.task_ttl_seconds)

    def _record_failure(self, task: TaskRecord, error: str) -> bool:
        now = utc_now()
        task.status = TaskStatus.FAILED
        task.error = _error_text(error)
        task.completed_at = now
        task.updated_at = now
        try:
            self._save(task)
        except Exception:  # noqa: BLE001 - retry through RocketMQ
            logger.exception(
                "Failed to persist failure state for task %s", task.task_id
            )
            return False
        logger.info(
            "Task marked failed: task_id=%s reason=%s",
            task.task_id,
            _log_excerpt(error),
        )
        return True

    def _complete_existing(
        self,
        task: TaskRecord,
        message_id: str | None,
    ) -> MessageDisposition:
        now = utc_now()
        task.status = TaskStatus.DONE
        task.result = "Segments already exist; transcription skipped"
        task.error = None
        task.completed_at = now
        task.updated_at = now
        try:
            self._save(task)
        except Exception:  # noqa: BLE001 - retry through RocketMQ
            logger.exception(
                "Failed to persist completion state for task %s", task.task_id
            )
            return MessageDisposition.RETRY
        logger.info(
            "Task %s already has Postgres segments; skipped duplicate transcription "
            "(message_id=%s)",
            task.task_id,
            message_id,
        )
        return MessageDisposition.ACK

    def process(self, message: Message) -> MessageDisposition:
        task_id: str | None = None
        try:
            payload = json.loads(message.body.decode("utf-8"))
            task_id = str(payload["task_id"])
        except Exception:  # noqa: BLE001 - malformed messages cannot be retried usefully
            logger.exception(
                "Invalid task message; acknowledging message_id=%s",
                message.message_id,
            )
            return MessageDisposition.ACK

        try:
            task = self._store.get(task_id)
        except Exception:  # noqa: BLE001 - retry through RocketMQ
            logger.exception("Failed to read task %s from Redis", task_id)
            return MessageDisposition.RETRY

        if task is None:
            logger.warning(
                "Task %s not found in Redis, acknowledging message_id=%s",
                task_id,
                message.message_id,
            )
            return MessageDisposition.ACK
        if task.status == TaskStatus.DONE:
            logger.info(
                "Task %s is already done; skipping duplicate delivery (message_id=%s)",
                task_id,
                message.message_id,
            )
            return MessageDisposition.ACK

        video_url = task.request.get("video_url")
        if not isinstance(video_url, str) or not video_url.strip():
            error = "Task request is missing a non-empty video_url"
            logger.warning("%s: task_id=%s", error, task_id)
            return (
                MessageDisposition.ACK
                if self._record_failure(task, error)
                else MessageDisposition.RETRY
            )

        try:
            already_stored = self._repository.has_segments(task_id)
        except Exception as exc:  # noqa: BLE001 - retry through RocketMQ
            logger.exception("Failed to check existing segments for task %s", task_id)
            self._record_failure(task, f"Failed to check existing segments: {exc}")
            return MessageDisposition.RETRY
        if already_stored:
            return self._complete_existing(task, message.message_id)

        now = utc_now()
        task.status = TaskStatus.PROCESSING
        task.processing_started_at = now
        task.completed_at = None
        task.error = None
        task.result = None
        task.updated_at = now
        try:
            self._save(task)
        except Exception:  # noqa: BLE001 - retry through RocketMQ
            logger.exception(
                "Failed to persist processing state for task %s", task_id
            )
            return MessageDisposition.RETRY

        logger.info(
            "Task processing started: task_id=%s message_id=%s delivery_attempt=%s",
            task_id,
            message.message_id,
            getattr(message, "delivery_attempt", None),
        )
        try:
            outcome = self._pipeline.process(task_id, video_url)
        except PermanentTaskError as exc:
            logger.warning(
                "Permanent task failure: task_id=%s reason=%s",
                task_id,
                _log_excerpt(str(exc)),
            )
            return (
                MessageDisposition.ACK
                if self._record_failure(task, str(exc))
                else MessageDisposition.RETRY
            )
        except Exception as exc:  # noqa: BLE001 - update state, then retry
            logger.exception("Task processing failed: task_id=%s", task_id)
            self._record_failure(task, str(exc))
            return MessageDisposition.RETRY

        now = utc_now()
        task.status = TaskStatus.DONE
        task.completed_at = now
        task.updated_at = now
        task.error = None
        task.result = (
            f"Transcribed {outcome.segment_count} segments "
            f"(video_id={outcome.video_id}, model={outcome.model_name}, "
            f"language={outcome.language or 'unknown'})"
        )
        try:
            self._save(task)
        except Exception:  # noqa: BLE001 - segments exist; let a retry reconcile state
            logger.exception(
                "Failed to persist completion state for task %s", task_id
            )
            return MessageDisposition.RETRY

        logger.info(
            "Task completed: task_id=%s segments=%d language=%s",
            task_id,
            outcome.segment_count,
            outcome.language,
        )
        return MessageDisposition.ACK


class WorkerState:
    def __init__(
        self,
        redis: Redis,
        consumer: SimpleConsumer,
        repository: SegmentRepository,
    ) -> None:
        self.redis = redis
        self.consumer = consumer
        self.repository = repository

    def snapshot(self) -> tuple[bool, dict[str, Any]]:
        checks: dict[str, str] = {}
        try:
            checks["redis"] = "ok" if self.redis.ping() else "failed"
        except Exception as exc:  # noqa: BLE001 - health diagnostics
            checks["redis"] = f"failed: {exc}"

        try:
            self.repository.ping()
            checks["postgres"] = "ok"
        except Exception as exc:  # noqa: BLE001 - health diagnostics
            checks["postgres"] = f"failed: {exc}"

        running = self.consumer.is_running
        checks["rocketmq_consumer"] = "ok" if running else "failed"
        healthy = all(value == "ok" for value in checks.values())
        return healthy, {
            "status": "ok" if healthy else "degraded",
            "checks": checks,
        }


class HealthHandler(BaseHTTPRequestHandler):
    state: WorkerState

    def do_GET(self) -> None:  # noqa: N802 - stdlib method name
        if self.path.split("?", 1)[0] != "/health":
            self.send_error(HTTPStatus.NOT_FOUND)
            return

        healthy, payload = self.state.snapshot()
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(
            HTTPStatus.OK if healthy else HTTPStatus.SERVICE_UNAVAILABLE
        )
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("worker health: " + format, *args)


def start_health_server(port: int, state: WorkerState) -> ThreadingHTTPServer:
    health_handler = type(
        "BoundHealthHandler", (HealthHandler,), {"state": state}
    )
    server = ThreadingHTTPServer(("0.0.0.0", port), health_handler)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.5},
        daemon=True,
        name="worker-health",
    )
    thread.start()
    logger.info("Worker health server listening on port %d", port)
    return server


def _wait_for_redis(redis: Redis) -> None:
    for attempt in range(1, 31):
        try:
            redis.ping()
            logger.info("Redis connection ready")
            return
        except Exception as exc:  # noqa: BLE001 - startup diagnostics
            logger.warning("Waiting for Redis (%d/30): %s", attempt, exc)
            time.sleep(1)
    raise RuntimeError("Redis is not reachable")


def _wait_for_postgres(repository: SegmentRepository) -> None:
    for attempt in range(1, 31):
        try:
            repository.ping()
            logger.info("Postgres connection ready")
            return
        except Exception as exc:  # noqa: BLE001 - startup diagnostics
            logger.warning("Waiting for Postgres (%d/30): %s", attempt, exc)
            time.sleep(1)
    raise RuntimeError("Postgres is not reachable")


def main() -> None:
    settings = Settings.from_env()
    stop_event = threading.Event()

    def handle_signal(signum: int, frame: Any) -> None:  # noqa: ARG001
        logger.info("Received signal %s, shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
    )
    _wait_for_redis(redis)
    repository = SegmentRepository(settings.database_url)
    _wait_for_postgres(repository)
    store = SyncTaskStore(redis)
    pipeline = TranscriptionPipeline(
        settings,
        repository,
        TranscriptionModelProvider(settings),
    )
    processor = TaskProcessor(store, settings, repository, pipeline)
    subscription = {settings.rocketmq_topic: FilterExpression()}
    consumer = SimpleConsumer(
        build_client_configuration(settings),
        settings.consumer_group,
        subscription=subscription,
        await_duration=settings.consumer_await_seconds,
    )
    state = WorkerState(redis, consumer, repository)
    health_server = start_health_server(settings.worker_health_port, state)

    try:
        consumer.startup()
        logger.info(
            "Worker subscribed with SimpleConsumer: group=%s topic=%s proxy=%s "
            "invisible_duration=%ss await_duration=%ss retry_delay=%ss",
            settings.consumer_group,
            settings.rocketmq_topic,
            settings.rocketmq_proxy_addr,
            settings.consumer_invisible_seconds,
            settings.consumer_await_seconds,
            settings.consumer_retry_seconds,
        )
        while not stop_event.is_set():
            try:
                messages = consumer.receive(
                    max_message_num=1,
                    invisible_duration=settings.consumer_invisible_seconds,
                )
            except Exception:  # noqa: BLE001 - keep the worker alive
                logger.exception("Failed to receive messages from RocketMQ")
                stop_event.wait(1.0)
                continue

            for message in messages or []:
                disposition = processor.process(message)
                if disposition is MessageDisposition.RETRY:
                    try:
                        consumer.change_invisible_duration(
                            message, settings.consumer_retry_seconds
                        )
                        logger.info(
                            "Message scheduled for retry: message_id=%s delay=%ss",
                            message.message_id,
                            settings.consumer_retry_seconds,
                        )
                    except Exception:  # noqa: BLE001 - full invisible time remains
                        logger.exception(
                            "Failed to shorten retry delay for message %s; "
                            "it will be retried after %ss",
                            message.message_id,
                            settings.consumer_invisible_seconds,
                        )
                else:
                    try:
                        consumer.ack(message)
                    except Exception:  # noqa: BLE001 - engine redelivers eventually
                        logger.exception(
                            "Failed to ack message %s", message.message_id
                        )
    finally:
        health_server.shutdown()
        health_server.server_close()
        if consumer.is_running:
            consumer.shutdown()
        redis.close()
        logger.info("Worker stopped")


if __name__ == "__main__":
    main()
