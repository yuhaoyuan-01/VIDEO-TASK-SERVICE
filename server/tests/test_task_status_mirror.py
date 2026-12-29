import os
import unittest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from redis import Redis as SyncRedis
from redis.asyncio import Redis as AsyncRedis

from app.models import TaskRecord, TaskStatus, utc_now
from app.store import (
    _FAIL_IF_QUEUED_SCRIPT,
    AsyncTaskStore,
    SyncTaskStore,
    task_key,
    task_status_key,
)


def make_task(
    task_id: str, status: TaskStatus = TaskStatus.QUEUED
) -> TaskRecord:
    now = utc_now()
    return TaskRecord(
        task_id=task_id,
        status=status,
        created_at=now,
        updated_at=now,
        request={"video_url": f"/media/{task_id}.mp4"},
    )


class TaskStatusKeyTests(unittest.TestCase):
    def test_status_key_uses_the_external_contract(self) -> None:
        self.assertEqual(task_status_key("abc123"), "task:abc123:status")


class RedisMirrorTransactionTests(unittest.IsolatedAsyncioTestCase):
    def test_sync_save_queues_hash_and_status_mirror_together(self) -> None:
        redis = MagicMock()
        pipe = MagicMock()
        redis.pipeline.return_value = pipe
        task = make_task("task-sync", TaskStatus.DONE)

        SyncTaskStore(redis).save(task, 120)

        redis.pipeline.assert_called_once_with(transaction=True)
        pipe.hset.assert_called_once()
        pipe.expire.assert_called_once_with("video-task:task-sync", 120)
        pipe.set.assert_called_once_with("task:task-sync:status", "done", ex=120)
        pipe.execute.assert_called_once_with()

    async def test_async_create_queues_hash_and_status_mirror_together(self) -> None:
        redis = MagicMock()
        pipe = MagicMock()
        pipe.execute = AsyncMock(return_value=[1, 1, 1])
        redis.pipeline = MagicMock(return_value=pipe)
        task = make_task("task-async")

        await AsyncTaskStore(redis).create(task, 120)

        redis.pipeline.assert_called_once_with(transaction=True)
        pipe.hset.assert_called_once()
        pipe.expire.assert_called_once_with("video-task:task-async", 120)
        pipe.set.assert_called_once_with("task:task-async:status", "queued", ex=120)
        pipe.execute.assert_awaited_once_with()

    async def test_fail_if_queued_passes_status_mirror_key_to_lua(self) -> None:
        redis = MagicMock()
        redis.eval = AsyncMock(return_value=1)
        store = AsyncTaskStore(redis)

        changed = await store.fail_if_queued("task-lua", "broker unavailable", 120)

        self.assertTrue(changed)
        call_args = redis.eval.await_args.args
        self.assertEqual(call_args[0], _FAIL_IF_QUEUED_SCRIPT)
        self.assertEqual(
            call_args[1:4],
            (2, "video-task:task-lua", "task:task-lua:status"),
        )


REDIS_URL = os.getenv("REDIS_URL")


@unittest.skipUnless(REDIS_URL, "REDIS_URL is required for Redis integration tests")
class SyncTaskStoreRedisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.redis = SyncRedis.from_url(REDIS_URL, decode_responses=True)
        try:
            self.redis.ping()
        except Exception as error:  # noqa: BLE001 - skip when Redis is unavailable
            self.redis.close()
            self.skipTest(f"Redis unavailable: {error}")
        self.task_id = f"test-status-mirror-{uuid4().hex}"

    def tearDown(self) -> None:
        self.redis.delete(task_key(self.task_id), task_status_key(self.task_id))
        self.redis.close()

    def test_worker_save_keeps_hash_and_status_mirror_in_sync(self) -> None:
        store = SyncTaskStore(self.redis)
        task = make_task(self.task_id, TaskStatus.PROCESSING)

        store.save(task, 60)
        self.assertEqual(
            self.redis.hget(task_key(self.task_id), "status"), "processing"
        )
        self.assertEqual(self.redis.get(task_status_key(self.task_id)), "processing")

        task.status = TaskStatus.DONE
        task.result = "Transcribed 42 segments"
        task.completed_at = utc_now()
        task.updated_at = utc_now()
        store.save(task, 60)

        self.assertEqual(self.redis.hget(task_key(self.task_id), "status"), "done")
        self.assertEqual(self.redis.get(task_status_key(self.task_id)), "done")
        self.assertGreater(self.redis.ttl(task_status_key(self.task_id)), 0)


@unittest.skipUnless(REDIS_URL, "REDIS_URL is required for Redis integration tests")
class AsyncTaskStoreRedisTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.redis = AsyncRedis.from_url(REDIS_URL, decode_responses=True)
        try:
            await self.redis.ping()
        except Exception as error:  # noqa: BLE001 - skip when Redis is unavailable
            await self.redis.aclose()
            self.skipTest(f"Redis unavailable: {error}")
        self.task_id = f"test-status-mirror-{uuid4().hex}"

    async def asyncTearDown(self) -> None:
        await self.redis.delete(
            task_key(self.task_id), task_status_key(self.task_id)
        )
        await self.redis.aclose()

    async def test_create_writes_queued_hash_and_status_mirror(self) -> None:
        store = AsyncTaskStore(self.redis)
        await store.create(make_task(self.task_id), 60)

        self.assertEqual(
            await self.redis.hget(task_key(self.task_id), "status"), "queued"
        )
        self.assertEqual(await self.redis.get(task_status_key(self.task_id)), "queued")

    async def test_set_message_id_refreshes_status_mirror_ttl(self) -> None:
        store = AsyncTaskStore(self.redis)
        await store.create(make_task(self.task_id), 60)
        await store.set_message_id(self.task_id, "message-1", 120)

        self.assertEqual(
            await self.redis.hget(task_key(self.task_id), "message_id"),
            "message-1",
        )
        self.assertGreater(await self.redis.ttl(task_status_key(self.task_id)), 0)

    async def test_fail_if_queued_updates_hash_and_status_mirror(self) -> None:
        store = AsyncTaskStore(self.redis)
        await store.create(make_task(self.task_id), 60)

        changed = await store.fail_if_queued(self.task_id, "broker unavailable", 60)
        again = await store.fail_if_queued(self.task_id, "late failure", 60)

        self.assertTrue(changed)
        self.assertFalse(again)
        self.assertEqual(
            await self.redis.hget(task_key(self.task_id), "status"), "failed"
        )
        self.assertEqual(await self.redis.get(task_status_key(self.task_id)), "failed")


if __name__ == "__main__":
    unittest.main()
