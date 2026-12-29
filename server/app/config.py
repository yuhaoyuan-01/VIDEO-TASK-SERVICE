import os
from dataclasses import dataclass


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _env_optional(name: str) -> str | None:
    value = os.getenv(name, "").strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    rocketmq_proxy_addr: str
    rocketmq_topic: str
    consumer_group: str
    redis_url: str
    task_ttl_seconds: int
    rocketmq_request_timeout_seconds: int
    sse_poll_seconds: float
    sse_heartbeat_seconds: float
    worker_health_port: int
    database_url: str
    consumer_invisible_seconds: int
    consumer_await_seconds: int
    consumer_retry_seconds: int
    whisper_model: str
    whisper_device: str
    whisper_compute_type: str
    whisper_language: str | None
    whisper_download_root: str | None
    local_media_dir: str | None
    deepseek_api_key: str | None
    deepseek_base_url: str
    deepseek_model: str
    deepseek_timeout_seconds: float
    deepseek_max_tokens: int
    embedding_model: str
    embedding_device: str
    embedding_cache_dir: str | None
    qa_candidate_k: int
    qa_recall_k: int
    qa_rrf_k: int
    upload_dir: str = "/uploads"
    upload_max_bytes: int = 2 * 1024**3

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            rocketmq_proxy_addr=os.getenv("ROCKETMQ_PROXY_ADDR", "127.0.0.1:8081"),
            rocketmq_topic=os.getenv("ROCKETMQ_TOPIC", "video-task-request"),
            consumer_group=os.getenv("ROCKETMQ_CONSUMER_GROUP", "GID_VIDEO_WORKER"),
            redis_url=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"),
            task_ttl_seconds=_env_int("TASK_TTL_SECONDS", 3600),
            rocketmq_request_timeout_seconds=_env_int(
                "ROCKETMQ_REQUEST_TIMEOUT_SECONDS", 10
            ),
            sse_poll_seconds=_env_float("SSE_POLL_SECONDS", 0.2),
            sse_heartbeat_seconds=_env_float("SSE_HEARTBEAT_SECONDS", 15.0),
            worker_health_port=_env_int("WORKER_HEALTH_PORT", 8001),
            database_url=os.getenv(
                "DATABASE_URL",
                "postgresql://video:video@127.0.0.1:5432/video_tasks",
            ),
            consumer_invisible_seconds=_env_int("CONSUMER_INVISIBLE_SECONDS", 1800),
            consumer_await_seconds=_env_int("CONSUMER_AWAIT_SECONDS", 5),
            consumer_retry_seconds=_env_int("CONSUMER_RETRY_SECONDS", 15),
            whisper_model=os.getenv("WHISPER_MODEL", "small"),
            whisper_device=os.getenv("WHISPER_DEVICE")
            or os.getenv("DEVICE", "cpu"),
            whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE")
            or os.getenv("COMPUTE_TYPE", "int8"),
            whisper_language=_env_optional("WHISPER_LANGUAGE"),
            whisper_download_root=_env_optional("WHISPER_DOWNLOAD_ROOT"),
            local_media_dir=_env_optional("LOCAL_MEDIA_DIR"),
            deepseek_api_key=_env_optional("DEEPSEEK_API_KEY"),
            deepseek_base_url=os.getenv(
                "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
            ),
            deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
            deepseek_timeout_seconds=_env_float("DEEPSEEK_TIMEOUT_SECONDS", 60.0),
            deepseek_max_tokens=_env_int("DEEPSEEK_MAX_TOKENS", 1024),
            embedding_model=os.getenv(
                "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
            ),
            embedding_device=os.getenv("EMBEDDING_DEVICE", "cpu"),
            embedding_cache_dir=_env_optional("EMBEDDING_CACHE_DIR"),
            qa_candidate_k=_env_int("QA_CANDIDATE_K", 20),
            qa_recall_k=_env_int("QA_RECALL_K", 10),
            qa_rrf_k=_env_int("QA_RRF_K", 60),
            upload_dir=os.getenv("UPLOAD_DIR", "/uploads"),
            upload_max_bytes=_env_int("UPLOAD_MAX_BYTES", 2 * 1024**3),
        )
