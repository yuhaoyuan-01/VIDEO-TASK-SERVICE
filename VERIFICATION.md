# 验证记录（FFmpeg + faster-whisper + Postgres）

验证时间：2026-12-28（UTC；本地时间为 2026-12-29 凌晨）。以下均为实际运行输出，不是示例数据。

测试媒体为本地 `media/test-4min.mp4`：248.336 秒、H.264/AAC、16 kHz 单声道、合成英文语音，
开头加入约 1 秒静音。验证完成后测试媒体已清理；复跑时替换为任意 3 分钟以上的视频即可。

## 1. 完整链路

提交请求：

```bash
cat request.json
# {"video_url":"test-4min.mp4","metadata":{"purpose":"step2-final-acceptance"}}
curl -sS -X POST http://127.0.0.1:8000/tasks \
  -H 'Content-Type: application/json' --data-binary '@request.json'
```

实际响应：

```text
HTTP/1.1 202 Accepted
{"task_id":"c3591e3986994cbbbd2a197c0024a1ba","status":"queued","message_id":"0162DA431EBC2300010B443BF200000000"}
```

API 日志：

```text
api-1  | 2026-12-28T17:52:50+0000 INFO [app.api] Task accepted: task_id=c3591e3986994cbbbd2a197c0024a1ba
api-1  | 2026-12-28T17:52:50+0000 INFO [app.api] RocketMQ send succeeded: task_id=c3591e3986994cbbbd2a197c0024a1ba topic=video-task-request proxy=broker:8081 message_id=0162DA431EBC2300010B443BF200000000
```

SSE 输出（`curl -N .../tasks/<task_id>/events`）：

```text
event: status
data: {"task_id":"c3591e3986994cbbbd2a197c0024a1ba","status":"queued","timestamp":"2026-12-28T17:52:50.249+00:00","detail":"Task accepted and queued"}

event: status
data: {"task_id":"c3591e3986994cbbbd2a197c0024a1ba","status":"processing","timestamp":"2026-12-28T17:52:50.265+00:00","detail":"Worker started processing"}

: keep-alive

: keep-alive

event: status
data: {"task_id":"c3591e3986994cbbbd2a197c0024a1ba","status":"done","timestamp":"2026-12-28T17:53:31.027+00:00","detail":"Transcribed 30 segments (video_id=local-ff485c9d64081266, model=small, language=en)"}
```

Worker 日志：

```text
worker-1  | 2026-12-28T17:52:50+0000 INFO [app.worker] Task processing started: task_id=c3591e3986994cbbbd2a197c0024a1ba message_id=0162DA431EBC2300010B443BF200000000 delivery_attempt=1
worker-1  | 2026-12-28T17:52:50+0000 INFO [worker.ai.pipeline] Media resolved: task_id=c3591e3986994cbbbd2a197c0024a1ba video_id=local-ff485c9d64081266 source=local
worker-1  | 2026-12-28T17:53:31+0000 INFO [worker.ai.pipeline] Segments stored: task_id=c3591e3986994cbbbd2a197c0024a1ba video_id=local-ff485c9d64081266 count=30
worker-1  | 2026-12-28T17:53:31+0000 INFO [app.worker] Task completed: task_id=c3591e3986994cbbbd2a197c0024a1ba segments=30 language=en
```

模型与 SimpleConsumer 启动日志：

```text
worker-1  | 2026-12-28T17:52:25+0000 INFO [app.worker] Worker subscribed with SimpleConsumer: group=GID_VIDEO_WORKER topic=video-task-request proxy=broker:8081 invisible_duration=1800s await_duration=5s retry_delay=15s
worker-1  | 2026-12-28T17:52:50+0000 INFO [worker.ai.transcription] Loading faster-whisper model=small device=cpu compute_type=int8 download_root=/models
worker-1  | 2026-12-28T17:52:52+0000 INFO [worker.ai.transcription] faster-whisper model loaded
```

数据库查询：

```bash
docker compose exec -T postgres psql -U video -d video_tasks -P pager=off \
  -c "SELECT count(*) AS segments FROM segments WHERE task_id = 'c3591e3986994cbbbd2a197c0024a1ba';" \
  -c "SELECT id, video_id, task_id, chunk_index, start_sec, end_sec, language, model_name, transcript FROM segments WHERE task_id = 'c3591e3986994cbbbd2a197c0024a1ba' ORDER BY start_sec LIMIT 3;"
```

实际结果：

```text
 segments
----------
       30
(1 row)

 id |        video_id        |             task_id              | chunk_index | start_sec | end_sec | language | model_name |                                            transcript
----+------------------------+----------------------------------+-------------+-----------+---------+----------+------------+--------------------------------------------------------------------------------------------------
 61 | local-ff485c9d64081266 | c3591e3986994cbbbd2a197c0024a1ba |           0 |         0 |       7 | en       | small      | Good morning. This is a short recording made to test speech recognition and timestamp alignment.
 62 | local-ff485c9d64081266 | c3591e3986994cbbbd2a197c0024a1ba |           0 |        15 |      18 | en       | small      | The archive began in a narrow room above a bakery.
 63 | local-ff485c9d64081266 | c3591e3986994cbbbd2a197c0024a1ba |           0 |        25 |      27 | en       | small      | The shelves filled quickly.
```

以上 Segment 为合成语音，不含真实个人信息。

## 2. 全局时间戳核对

Segment 61 的 `start_sec = 0.0`。用 FFmpeg 检测测试媒体中的首个非静音区间：

```text
codec_name=aac
sample_rate=16000
channels=1
duration=248.336000
[silencedetect @ 0x7d78a00047c0] silence_start: 0
[silencedetect @ 0x7d78a00047c0] silence_end: 1.110812 | silence_duration: 1.110812
```

即语音实际起点约 1.110812 秒，与第一条 Segment 的 `start_sec = 0.0` 偏差为
**1.110812 秒**，小于 2 秒的验收上限。

## 3. 幂等性（同一 task_id 重复消费）

使用当前镜像，对已完成的任务 `c3591e3986994cbbbd2a197c0024a1ba` 连续两次投递重复消息：
第一次在 Redis 状态为 `done` 时投递；第二次把 Redis 重置为 `queued` 并删除 `result/error/completed_at`
（模拟“Segment 已写入但 Redis 未标记完成”），再投递同一 `task_id`。

```text
2026-12-28T17:53:44.378+00:00 initial status=done segments=30
2026-12-28T17:53:44.384+00:00 phase1 duplicate sent message_id=016E0EB22B9DAA01690B443C2800000000
2026-12-28T17:53:46.394+00:00 phase1 after status=done segments=30
2026-12-28T17:53:46.400+00:00 phase2 redis reset to queued; segments=30
2026-12-28T17:53:46.406+00:00 phase2 duplicate sent message_id=016E0EB22B9DAA01690B443C2A00000001
2026-12-28T17:53:46.912+00:00 phase2 after status=done segments=30 result=Segments already exist; transcription skipped
```

Worker 日志：

```text
worker-1  | 2026-12-28T17:53:44+0000 INFO [app.worker] Task c3591e3986994cbbbd2a197c0024a1ba is already done; skipping duplicate delivery (message_id=016E0EB22B9DAA01690B443C2800000000)
worker-1  | 2026-12-28T17:53:46+0000 INFO [app.worker] Task c3591e3986994cbbbd2a197c0024a1ba already has Postgres segments; skipped duplicate transcription (message_id=016E0EB22B9DAA01690B443C2A00000001)
```

两次重复投递后，该 `task_id` 对应的 Segment 数量始终为 30。

## 4. 失败路径（无效链接）

输入 `{"video_url":"https://www.youtube.com/watch?v=AAAAAAAAAAA"}`：

```text
POST /tasks
{"task_id":"d148cfe5a8cb43faafa4ee3682944eff","status":"queued","message_id":"0162DA431EBC2300010B443C2E00000001"}

GET /tasks/d148cfe5a8cb43faafa4ee3682944eff
{"task_id":"d148cfe5a8cb43faafa4ee3682944eff","status":"failed","created_at":"2026-12-28T17:53:50.131+00:00","updated_at":"2026-12-28T17:53:51.294+00:00","processing_started_at":"2026-12-28T17:53:50.154+00:00","completed_at":"2026-12-28T17:53:51.294+00:00","message_id":"0162DA431EBC2300010B443C2E00000001","error":"Failed to resolve video link: ERROR: [youtube] AAAAAAAAAAA: This video is unavailable","result":null,"request":{"video_url":"https://www.youtube.com/watch?v=AAAAAAAAAAA","metadata":{}}}
```

Worker 日志：

```text
worker-1  | 2026-12-28T17:53:51+0000 WARNING [app.worker] Permanent task failure: task_id=d148cfe5a8cb43faafa4ee3682944eff reason=Failed to resolve video link: ERROR: [youtube] AAAAAAAAAAA: This video is unavailable
worker-1  | 2026-12-28T17:53:51+0000 INFO [app.worker] Task marked failed: task_id=d148cfe5a8cb43faafa4ee3682944eff reason=Failed to resolve video link: ERROR: [youtube] AAAAAAAAAAA: This video is unavailable
```

## 5. 服务状态

```text
NAME                            IMAGE                       COMMAND                  SERVICE    CREATED         STATUS                    PORTS
video-task-service-api-1        video-task-service-api      "uvicorn app.api:app…"   api        2 minutes ago   Up 2 minutes (healthy)    0.0.0.0:8000->8000/tcp, [::]:8000->8000/tcp
video-task-service-broker-1     apache/rocketmq:5.3.2       "./docker-entrypoint…"   broker     4 hours ago     Up 52 minutes (healthy)   0.0.0.0:8080-8081->8080-8081/tcp, [::]:8080-8081->8080-8081/tcp
video-task-service-namesrv-1    apache/rocketmq:5.3.2       "./docker-entrypoint…"   namesrv    4 hours ago     Up 53 minutes (healthy)   0.0.0.0:9876->9876/tcp, [::]:9876->9876/tcp
video-task-service-postgres-1   postgres:16-alpine          "docker-entrypoint.s…"   postgres   8 minutes ago   Up 8 minutes (healthy)    5432/tcp
video-task-service-redis-1      redis:7-alpine              "docker-entrypoint.s…"   redis      4 hours ago     Up 53 minutes (healthy)   6379/tcp
video-task-service-worker-1     video-task-service-worker   "python -m app.worker"   worker     2 minutes ago   Up 2 minutes (healthy)    8000-8001/tcp
```

健康检查：

```text
GET /health -> {"status":"ok","checks":{"redis":"ok","rocketmq_producer":"ok"},"sse_subscribers":0}
worker 8001 /health -> {"status": "ok", "checks": {"redis": "ok", "postgres": "ok", "rocketmq_consumer": "ok"}}
```

## 6. 瞬时失败后的自动重试

为验证“失败自动重试 + 幂等跳过”，对已完成且已有 30 条 Segment 的任务
`c3591e3986994cbbbd2a197c0024a1ba` 做了一次故障注入：

1. 将 `segments` 表临时改名为 `segments_retry_probe`，制造一次可恢复的查询错误；
2. 把 Redis 中该任务重置为 `queued`，删除 `result/error/completed_at`；
3. 再次投递同一 `task_id` 的消息 `016E0EB22B9DAA02430B443CB000000000`。

Worker 实际日志：

```text
2026-12-28T17:56:00+0000 ERROR [app.worker] Failed to check existing segments for task c3591e3986994cbbbd2a197c0024a1ba
...
LINE 1: SELECT EXISTS (SELECT 1 FROM segments WHERE task_id = $1)
...
2026-12-28T17:56:00+0000 INFO [app.worker] Task marked failed: task_id=c3591e3986994cbbbd2a197c0024a1ba reason=Failed to check existing segments: relation "segments" does not exist
2026-12-28T17:56:00+0000 INFO [app.worker] Message scheduled for retry: message_id=016E0EB22B9DAA02430B443CB000000000 delay=15s
2026-12-28T17:56:20+0000 INFO [app.worker] Task c3591e3986994cbbbd2a197c0024a1ba already has Postgres segments; skipped duplicate transcription (message_id=016E0EB22B9DAA02430B443CB000000000)
```

表随后恢复为 `segments`。最终查询结果：

```text
final status=done
segment count=30
error field after retry: []
```

即：第一轮消费失败后任务状态先变为 `failed`，SimpleConsumer 通过 15 秒不可见时间触发 RocketMQ 重试；
重试消费发现已有 Segment 后跳过转写，最终状态回到 `done`，Segment 数量仍为 30，旧 `error` 字段也被清除。
故障注入结束时 `segments_retry_probe` 不存在，`segments` 表存在且该任务仍为 30 条记录。

## 7. 验证边界

- 公开视频链接的**正常下载链路**未能在本机验证：YouTube 返回 yt-dlp 人机验证
  （`Sign in to confirm you're not a bot`），Bilibili 返回 `HTTP Error 412: Precondition Failed`。
  代码只接受公开的 YouTube/Bilibili 链接，不读取 Cookie、不绕过 DRM；无效链接的失败路径已按第 4 节验证。
- 本机 `curl` 校验、本地文件转写、Segment 落库、重复投递幂等、瞬时失败自动重试、SSE 终态清理和无效链接失败路径均已验证。
