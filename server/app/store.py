import json

from redis import Redis as SyncRedis
from redis.asyncio import Redis as AsyncRedis

from app.models import TaskRecord, utc_now

TASK_KEY_PREFIX = "video-task:"

# Fail a task only if it is still queued. This prevents a late send-error handler
# from overwriting a state update made by the worker after the message was accepted.
# KEYS[1] is the task hash; KEYS[2] is the string status mirror.
_FAIL_IF_QUEUED_SCRIPT = """
local current = redis.call('HGET', KEYS[1], 'status')
if not current or current ~= 'queued' then
  return 0
end
redis.call('HSET', KEYS[1],
  'status', 'failed',
  'error', ARGV[1],
  'completed_at', ARGV[2],
  'updated_at', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
redis.call('SET', KEYS[2], 'failed')
redis.call('EXPIRE', KEYS[2], ARGV[3])
return 1
"""


def task_key(task_id: str) -> str:
    return f"{TASK_KEY_PREFIX}{task_id}"


def task_status_key(task_id: str) -> str:
    return f"task:{task_id}:status"


def task_to_mapping(task: TaskRecord) -> dict[str, str]:
    raw = task.model_dump(mode="json", exclude_none=True)
    mapping: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(value, (dict, list)):
            mapping[key] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            mapping[key] = str(value)
    return mapping


def task_from_mapping(data: dict[str, str]) -> TaskRecord:
    decoded = dict(data)
    for field in ("request",):
        value = decoded.get(field)
        if isinstance(value, str):
            try:
                decoded[field] = json.loads(value)
            except json.JSONDecodeError:
                pass
    return TaskRecord.model_validate(decoded)


class AsyncTaskStore:
    def __init__(self, redis: AsyncRedis) -> None:
        self._redis = redis

    async def create(self, task: TaskRecord, ttl_seconds: int) -> None:
        key = task_key(task.task_id)
        status_key = task_status_key(task.task_id)
        pipe = self._redis.pipeline(transaction=True)
        pipe.hset(key, mapping=task_to_mapping(task))
        pipe.expire(key, ttl_seconds)
        pipe.set(status_key, task.status.value, ex=ttl_seconds)
        await pipe.execute()

    async def get(self, task_id: str) -> TaskRecord | None:
        data = await self._redis.hgetall(task_key(task_id))
        if not data:
            return None
        return task_from_mapping(data)

    async def set_message_id(
        self, task_id: str, message_id: str, ttl_seconds: int
    ) -> None:
        key = task_key(task_id)
        status_key = task_status_key(task_id)
        pipe = self._redis.pipeline(transaction=True)
        pipe.hset(key, "message_id", message_id)
        pipe.expire(key, ttl_seconds)
        pipe.expire(status_key, ttl_seconds)
        await pipe.execute()

    async def fail_if_queued(
        self, task_id: str, error: str, ttl_seconds: int
    ) -> bool:
        result = await self._redis.eval(
            _FAIL_IF_QUEUED_SCRIPT,
            2,
            task_key(task_id),
            task_status_key(task_id),
            error,
            utc_now(),
            ttl_seconds,
        )
        return bool(result)


class SyncTaskStore:
    def __init__(self, redis: SyncRedis) -> None:
        self._redis = redis

    def get(self, task_id: str) -> TaskRecord | None:
        data = self._redis.hgetall(task_key(task_id))
        if not data:
            return None
        return task_from_mapping(data)

    def save(self, task: TaskRecord, ttl_seconds: int) -> None:
        key = task_key(task.task_id)
        omitted = [
            field
            for field, value in task.model_dump(mode="json").items()
            if value is None
        ]
        pipe = self._redis.pipeline(transaction=True)
        pipe.hset(key, mapping=task_to_mapping(task))
        if omitted:
            pipe.hdel(key, *omitted)
        pipe.expire(key, ttl_seconds)
        pipe.set(task_status_key(task.task_id), task.status.value, ex=ttl_seconds)
        pipe.execute()
