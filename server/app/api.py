import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse, StreamingResponse
from redis.asyncio import Redis
from rocketmq import Message, Producer

from app.config import Settings
from app.events import build_status_events, format_sse
from app.logging_config import configure_logging
from app.models import (
    TERMINAL_STATUSES,
    TaskAccepted,
    TaskCreate,
    TaskRecord,
    TaskStatus,
    utc_now,
)
from app.rmq import build_client_configuration
from app.store import AsyncTaskStore
from app.uploads import save_uploaded_video
from qa.embeddings import EmbeddingService
from qa.errors import QAConfigurationError, QAError, SegmentsNotReadyError
from qa.generation import DeepSeekAnswerGenerator
from qa.models import QAAnswer, QARequest
from qa.retrieval import HybridRetriever
from qa.service import QAService

configure_logging()
logger = logging.getLogger("app.api")


class SubscriberRegistry:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[str]] = {}

    def add(self, task_id: str, subscriber_id: str) -> None:
        self._subscribers.setdefault(task_id, set()).add(subscriber_id)

    def remove(self, task_id: str, subscriber_id: str) -> None:
        subscribers = self._subscribers.get(task_id)
        if subscribers is None:
            return
        subscribers.discard(subscriber_id)
        if not subscribers:
            self._subscribers.pop(task_id, None)

    @property
    def active_count(self) -> int:
        return sum(len(subscribers) for subscribers in self._subscribers.values())


async def _wait_for_redis(redis: Redis) -> None:
    last_error: Exception | None = None
    for attempt in range(1, 31):
        try:
            await redis.ping()
            logger.info("Redis connection ready")
            return
        except Exception as exc:  # noqa: BLE001 - startup diagnostics
            last_error = exc
            logger.warning("Waiting for Redis (%d/30): %s", attempt, exc)
            await asyncio.sleep(1)
    raise RuntimeError("Redis is not reachable") from last_error


async def _start_producer(settings: Settings) -> Producer:
    last_error: Exception | None = None
    for attempt in range(1, 31):
        producer = Producer(
            build_client_configuration(settings),
            topics=[settings.rocketmq_topic],
        )
        try:
            await asyncio.to_thread(producer.startup)
            if not producer.is_running:
                raise RuntimeError("RocketMQ producer is not running after startup")
            logger.info(
                "RocketMQ producer started: proxy=%s topic=%s",
                settings.rocketmq_proxy_addr,
                settings.rocketmq_topic,
            )
            return producer
        except Exception as exc:  # noqa: BLE001 - startup diagnostics
            last_error = exc
            logger.warning(
                "RocketMQ producer startup failed (%d/30): %s", attempt, exc
            )
            if producer.is_running:
                try:
                    await asyncio.to_thread(producer.shutdown)
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    logger.exception("Failed to clean up RocketMQ producer")
            await asyncio.sleep(1)
    raise RuntimeError("RocketMQ producer could not start") from last_error


def _build_qa_service(settings: Settings) -> QAService:
    retriever = HybridRetriever(settings.database_url)
    embedder = EmbeddingService(
        settings.embedding_model,
        device=settings.embedding_device,
        cache_dir=settings.embedding_cache_dir,
    )
    generator = DeepSeekAnswerGenerator(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        model=settings.deepseek_model,
        timeout_seconds=settings.deepseek_timeout_seconds,
        max_tokens=settings.deepseek_max_tokens,
    )
    return QAService(
        retriever,
        embedder,
        generator,
        candidate_k=settings.qa_candidate_k,
        recall_k=settings.qa_recall_k,
        rrf_k=settings.qa_rrf_k,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings.from_env()
    redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
    )
    producer: Producer | None = None
    try:
        await _wait_for_redis(redis)
        producer = await _start_producer(settings)
    except Exception:
        await redis.aclose()
        raise

    app.state.settings = settings
    app.state.redis = redis
    app.state.producer = producer
    app.state.send_lock = asyncio.Lock()
    app.state.task_store = AsyncTaskStore(redis)
    app.state.subscribers = SubscriberRegistry()
    app.state.qa = _build_qa_service(settings)
    logger.info(
        "QA service ready: embedding_model=%s deepseek_model=%s configured=%s",
        settings.embedding_model,
        settings.deepseek_model,
        bool(settings.deepseek_api_key),
    )
    logger.info(
        "API startup complete: rocketmq_proxy=%s topic=%s group=%s redis=%s",
        settings.rocketmq_proxy_addr,
        settings.rocketmq_topic,
        settings.consumer_group,
        settings.redis_url,
    )
    try:
        yield
    finally:
        logger.info("Shutting down API")
        if app.state.producer.is_running:
            await asyncio.to_thread(app.state.producer.shutdown)
        await app.state.redis.aclose()


app = FastAPI(title="Video Task Service", version="0.1.0", lifespan=lifespan)


async def _task_event_stream(
    task_id: str,
    request: Request,
) -> AsyncIterator[str]:
    settings: Settings = request.app.state.settings
    store: AsyncTaskStore = request.app.state.task_store
    registry: SubscriberRegistry = request.app.state.subscribers

    subscriber_id = uuid.uuid4().hex
    registry.add(task_id, subscriber_id)
    logger.info(
        "SSE connected: task_id=%s subscribers=%d",
        task_id,
        registry.active_count,
    )
    reason = "finished"
    try:
        emitted: set[str] = set()
        last_write = time.monotonic()
        while True:
            task = await store.get(task_id)
            if task is None:
                reason = "task_expired"
                yield format_sse(
                    "status",
                    {
                        "task_id": task_id,
                        "status": TaskStatus.FAILED.value,
                        "timestamp": utc_now(),
                        "error": "Task not found or expired",
                    },
                )
                return

            for event in build_status_events(task):
                event_status = event["status"]
                if event_status in emitted:
                    continue
                emitted.add(event_status)
                yield format_sse("status", event)
                last_write = time.monotonic()

            if task.status in TERMINAL_STATUSES:
                reason = "terminal"
                return

            if time.monotonic() - last_write >= settings.sse_heartbeat_seconds:
                yield ": keep-alive\n\n"
                last_write = time.monotonic()

            await asyncio.sleep(settings.sse_poll_seconds)
    except asyncio.CancelledError:
        reason = "client_disconnected"
        raise
    finally:
        registry.remove(task_id, subscriber_id)
        logger.info(
            "SSE cleanup: task_id=%s reason=%s subscribers=%d",
            task_id,
            reason,
            registry.active_count,
        )


async def _accept_new_task(
    request: Request,
    request_payload: dict[str, Any],
) -> TaskAccepted:
    settings: Settings = request.app.state.settings
    store: AsyncTaskStore = request.app.state.task_store
    producer: Producer = request.app.state.producer
    send_lock: asyncio.Lock = request.app.state.send_lock

    now = utc_now()
    task = TaskRecord(
        task_id=uuid.uuid4().hex,
        status=TaskStatus.QUEUED,
        created_at=now,
        updated_at=now,
        request=request_payload,
    )

    try:
        await store.create(task, settings.task_ttl_seconds)
    except Exception as exc:
        logger.exception("Failed to store task %s in Redis", task.task_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to persist task: {exc}",
        ) from exc

    logger.info("Task accepted: task_id=%s", task.task_id)

    message = Message()
    message.topic = settings.rocketmq_topic
    message.tag = "video-task"
    message.keys = task.task_id
    message.body = json.dumps(
        {"task_id": task.task_id}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")

    try:
        if not producer.is_running:
            raise RuntimeError("RocketMQ producer is not running")
        async with send_lock:
            receipt = await asyncio.to_thread(producer.send, message)
    except Exception as exc:
        logger.exception(
            "RocketMQ send failed: task_id=%s topic=%s proxy=%s",
            task.task_id,
            settings.rocketmq_topic,
            settings.rocketmq_proxy_addr,
        )
        try:
            await store.fail_if_queued(
                task.task_id,
                f"Failed to publish task: {exc}",
                settings.task_ttl_seconds,
            )
        except Exception:  # noqa: BLE001 - preserve original publish error
            logger.exception("Failed to mark task %s as failed", task.task_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to enqueue task: {exc}",
        ) from exc

    try:
        await store.set_message_id(
            task.task_id, receipt.message_id, settings.task_ttl_seconds
        )
    except Exception:  # noqa: BLE001 - the task is already published
        logger.exception(
            "Failed to save message_id for task %s", task.task_id
        )

    logger.info(
        "RocketMQ send succeeded: task_id=%s topic=%s proxy=%s message_id=%s",
        task.task_id,
        settings.rocketmq_topic,
        settings.rocketmq_proxy_addr,
        receipt.message_id,
    )
    return TaskAccepted(
        task_id=task.task_id,
        status=TaskStatus.QUEUED,
        message_id=receipt.message_id,
    )


@app.post(
    "/tasks",
    response_model=TaskAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_task(
    request: Request,
    payload: TaskCreate | None = Body(default=None),
) -> TaskAccepted:
    request_payload: dict[str, Any] = (
        payload.model_dump(mode="json", exclude_none=True) if payload else {}
    )
    return await _accept_new_task(request, request_payload)


@app.post(
    "/tasks/upload",
    response_model=TaskAccepted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_upload_task(
    request: Request,
    file: UploadFile = File(...),
) -> TaskAccepted:
    settings: Settings = request.app.state.settings
    stored = await save_uploaded_video(
        file,
        upload_dir=settings.upload_dir,
        max_bytes=settings.upload_max_bytes,
    )
    logger.info(
        "Upload stored for task submission: filename=%s bytes=%d path=%s",
        stored.filename,
        stored.size_bytes,
        stored.path,
    )
    payload = TaskCreate(filename=stored.filename, video_url=str(stored.path))
    return await _accept_new_task(
        request,
        payload.model_dump(mode="json", exclude_none=True),
    )


@app.get("/tasks/{task_id}", response_model=TaskRecord)
async def get_task(task_id: str, request: Request) -> TaskRecord:
    store: AsyncTaskStore = request.app.state.task_store
    try:
        task = await store.get(task_id)
    except Exception as exc:
        logger.exception("Failed to read task %s", task_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to read task: {exc}",
        ) from exc
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Task not found"
        )
    return task


@app.get("/tasks/{task_id}/events")
@app.get("/stream/{task_id}")
async def task_events(task_id: str, request: Request) -> StreamingResponse:
    store: AsyncTaskStore = request.app.state.task_store
    try:
        task = await store.get(task_id)
    except Exception as exc:
        logger.exception("Failed to read task %s for SSE", task_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Failed to read task: {exc}",
        ) from exc
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Task not found"
        )

    return StreamingResponse(
        _task_event_stream(task_id, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/qa/ask", response_model=QAAnswer)
def ask_question(payload: QARequest, request: Request) -> QAAnswer:
    """Answer a question with hybrid segment retrieval and grounded citations."""
    service: QAService = request.app.state.qa
    try:
        return service.ask(payload.video_id, payload.question)
    except SegmentsNotReadyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except QAConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except QAError as exc:
        logger.warning(
            "QA request failed: video_id=%s error=%s",
            payload.video_id,
            exc,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except Exception:
        logger.exception(
            "Unexpected QA request failure: video_id=%s", payload.video_id
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Question answering is temporarily unavailable",
        )


@app.get("/health")
async def health(request: Request) -> JSONResponse:
    redis: Redis = request.app.state.redis
    producer: Producer = request.app.state.producer
    registry: SubscriberRegistry = request.app.state.subscribers

    checks: dict[str, str] = {}
    try:
        pong = await asyncio.wait_for(redis.ping(), timeout=2)
        checks["redis"] = "ok" if pong else "failed"
    except Exception as exc:  # noqa: BLE001 - health diagnostics
        checks["redis"] = f"failed: {exc}"

    checks["rocketmq_producer"] = "ok" if producer.is_running else "failed"

    overall = "ok" if all(value == "ok" for value in checks.values()) else "degraded"
    body = {
        "status": overall,
        "checks": checks,
        "sse_subscribers": registry.active_count,
    }
    return JSONResponse(
        status_code=200 if overall == "ok" else 503,
        content=body,
    )
