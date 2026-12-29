# Video Task Service

FastAPI + RocketMQ 5.x + Redis + PostgreSQL（pgvector）的最小视频转写与检索问答后端：

- `POST /tasks` 创建任务并发送到 RocketMQ Topic `video-task-request`。
- `POST /tasks/upload` 接收 multipart 视频文件，保存到 API/Worker 共享的 `/uploads` 卷并创建同结构任务；后续转写与问答链路完全复用链接任务。
- Worker 使用 RocketMQ **SimpleConsumer**（负载均衡组 `GID_VIDEO_WORKER`）消费任务，通过 yt-dlp、本地挂载或 `/uploads` 获取视频，用 FFmpeg 提取 16 kHz 单声道 WAV 并切片，再调用 faster-whisper 转写，最终将带全局时间戳的 Segment 写入 PostgreSQL。
- 任务状态保存在 Redis；`GET /tasks/{task_id}/events` 以 SSE 返回任务状态，客户端断开后清理订阅。
- `POST /qa/ask` 对已入库的 Segment 做 pgvector 向量检索 + PostgreSQL 全文检索的 RRF 混合召回，调用 DeepSeek JSON 输出，并对引用时间戳做程序级落域校验。
- `GET /health` 返回 API 依赖检查；Worker 内部 `8001` 端口也提供依赖检查。

## 快速开始

```bash
cd video-task-service
cp .env.example .env   # 首次启动前创建本地配置，设置 POSTGRES_PASSWORD、DEEPSEEK_API_KEY 等
docker compose up -d --build --wait
docker compose ps
```

`.env` 已被 `.gitignore` 忽略，不会提交到仓库；仓库中只保留 `.env.example` 模板（新环境必须设置 `POSTGRES_PASSWORD`，否则 Compose 会报错并提示）。`DEEPSEEK_API_KEY` 未设置时服务仍可启动，但 `POST /qa/ask` 会返回 503。`POSTGRES_*` 修改后，已有 `postgres_data` 数据卷中的密码不会自动更新，需同步调整或重建数据卷。

首次构建会通过 `server/Dockerfile` 的 `APT_MIRROR` 构建参数（默认 `mirrors.aliyun.com`）下载 ffmpeg，并安装 `requirements.txt` 中的运行时依赖；API 镜像还会以 `INSTALL_QA=true` 安装 `requirements-qa.txt` 中的 CPU torch、sentence-transformers、httpx，并挂载 QA 模型缓存卷。六个服务都应处于 `healthy`：

| 服务 | 说明 |
| --- | --- |
| `namesrv` | RocketMQ NameServer |
| `broker` | Broker + Proxy 同容器，通过 `mqbroker --enable-proxy` 启动；Proxy HTTP 8080、gRPC 8081 |
| `redis` | 任务状态存储，不用于消息队列 |
| `postgres` | `pgvector/pgvector:pg16`；Segment、embedding 与全文索引存储；`server/migrations/` 下的 SQL 仅在空数据卷上执行 |
| `api` | FastAPI，宿主机 `8000` |
| `worker` | RocketMQ 消费、FFmpeg 切片、faster-whisper 转写、写 Postgres |

Broker 启动后通过 `scripts/init-rocketmq.sh` 预创建：

- Topic：`video-task-request`
- Consumer Group：`GID_VIDEO_WORKER`

```bash
docker compose logs broker
docker compose exec broker bash mqadmin topicList -n namesrv:9876
```

## 提交任务

公开视频链接：

```bash
curl -sS -X POST http://127.0.0.1:8000/tasks \
  -H 'Content-Type: application/json' \
  -d '{"video_url":"https://www.youtube.com/watch?v=..."}'
```

本地测试视频（需放到 `./media`，容器内只读挂载为 `/media`；`video_url` 可填相对文件名，也可填容器内 `/media/...` 路径）：

```bash
curl -sS -X POST http://127.0.0.1:8000/tasks \
  -H 'Content-Type: application/json' \
  -d '{"video_url":"demo.mp4"}'
```

直接上传本地视频（multipart 字段名为 `file`；文件保存到共享 `uploads_data` 卷，默认上限 2 GiB）：

```bash
curl -sS -X POST http://127.0.0.1:8000/tasks/upload \
  -F "file=@C:/videos/demo.mp4"
```

返回 `202 Accepted`，例如：

```json
{"task_id":"<task_id>","status":"queued","message_id":"<message_id>"}
```

查询任务状态与订阅 SSE：

```bash
curl -sS http://127.0.0.1:8000/tasks/<task_id>
curl -N http://127.0.0.1:8000/tasks/<task_id>/events
```

SSE 会在 Redis 保存的阶段时间戳基础上重建 `queued → processing → done|failed`；即使客户端晚于 Worker 连接，也会收到完整历史，任务进入终态后流自动结束。

> Windows PowerShell 下建议使用 `curl.exe`，并把 JSON 写入文件后用 `--data-binary "@task.json"` 提交。

## 转写与时间戳

Worker 处理流程位于 `server/worker/ai/`：

1. 链接解析：仅接受公开的 YouTube/Bilibili 域名（`youtube.com`、`youtu.be`、`bilibili.com`、`b23.tv`）或本地挂载路径。yt-dlp 不读取浏览器 Cookie、不绕过 DRM；需要登录或人机验证的视频会明确失败。链接无效或解析失败时任务进入 `failed`，`error` 和 Worker 日志保留原因。
2. 音频切片：FFmpeg 转出 16 kHz、单声道、16-bit WAV，固定 60 秒窗口、5 秒重叠（步长 55 秒）。最后一块为剩余时长。所有中间文件在任务临时目录中，任务结束时清理。
3. 转写：`faster_whisper.WhisperModel` 默认 `small / cpu / int8`；不开内部 VAD（`vad_filter=False`），避免压缩时间基准。每个分块的 Segment 时间戳先用 `chunk_offset_sec` 叠加为全局秒数。
4. 重叠去重：若新 Segment 的 `start_sec` 落在已写入 Segment 的 `[start_sec, end_sec]` 内则丢弃，否则保留；结果按 `start_sec` 升序写入。
5. 存储：`segments` 表包含 `id, task_id, video_id, chunk_index, start_sec, end_sec, transcript, model_name, language, created_at`，时间使用秒（`DOUBLE PRECISION`）。

查询已写入的 Segment：

```bash
docker compose exec -T postgres psql -U video -d video_tasks \
  -c "SELECT id, video_id, start_sec, end_sec, transcript FROM segments WHERE task_id = '<task_id>' ORDER BY start_sec;"
```

## 检索问答（QA）

`POST /qa/ask` 是同步接口：API 在请求内完成检索与 DeepSeek 调用，不经过 RocketMQ；当前问答结果也不使用 Redis 缓存。

```bash
curl -sS -X POST http://127.0.0.1:8000/qa/ask \
  -H 'Content-Type: application/json' \
  -d '{"video_id":"<video_id>","question":"Where did the archive begin?"}'
```

成功响应示例：

```json
{"severity":"INFO","answer":"The archive began in a narrow room above a bakery. [00:15]","citations":[{"start_sec":15.0,"end_sec":18.0}]}
```

处理逻辑：

- 先按 `video_id` 检查是否有 Segment；没有时返回 `409`。缺失的 embedding 会在首次提问时按该视频的 Segment 自动补齐，重复文本只编码一次。
- 向量检索（pgvector HNSW，余弦）与全文检索（GIN，English `tsvector`）各自取 Top-K，再用 RRF（`k=60`）融合；默认每个列表取 20 条候选、最终召回 10 条。同一 `[start_sec, end_sec, transcript]` 的重复 Segment 在检索前去重。
- DeepSeek 以 `response_format={"type":"json_object"}` 返回 JSON；`QAAnswer`/`Citation` 由 Pydantic 校验。INFO 必须至少有一条 citation 且带 `[mm:ss]` 引用；citation 区间必须完全落在本次召回 Segment 时间范围的并集内，`[mm:ss]` 标记允许与并集边界相差 1 秒（标记只有整秒精度）。任何 citation 越界或标记超出容差都会把整条回答降级为固定模板的 REFUSAL。
- 输出解析失败、或 LLM 返回 REFUSAL 时，同样返回固定拒答模板；不向客户端透传未校验的模型文本。未配置 `DEEPSEEK_API_KEY` 或上游不可用时返回 `503`。
- 详细验收输出见 [QA_VERIFICATION.md](QA_VERIFICATION.md)。

已有数据卷升级到 QA schema 时手动应用 `server/migrations/002_add_qa_embeddings.sql`，并确保 `search_vector` 使用 `english` 配置（新数据卷会自动执行当前迁移）。单元测试：

```bash
docker compose exec -T api python -m unittest discover -s tests -v
```

## 消费可靠性

Worker 使用 SimpleConsumer，配置：

- `CONSUMER_INVISIBLE_SECONDS=1800`：消息不可见时间，需覆盖单次转写预期耗时。
- `CONSUMER_AWAIT_SECONDS=5`：拉取等待时间。
- `CONSUMER_RETRY_SECONDS=15`：瞬时失败后将消息不可见时间缩短到此值，由 RocketMQ 重新投递。

幂等性按两层保证：Redis 已是终态则直接跳过重复消息；若 Redis 仍是未完成状态但 Postgres 已有该 `task_id` 的 Segment，则跳过转写并把 Redis 标为 `done`。这覆盖了"写入 Segment 后、更新 Redis 前 Worker 崩溃"的情况。永久性错误（例如无效链接）标记任务 `failed` 并 ACK；其他异常更新 `failed` 后重试。

## 配置

运行配置集中在 `server/app/config.py`。Compose 通过项目根目录的 `.env` 插值以下变量，模板见 `.env.example`：

- PostgreSQL：`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`；Worker 与 QA 的 `DATABASE_URL` 都由 Compose 按这三项拼接为 `postgresql://<user>:<password>@postgres:5432/<db>`（宿主机直接运行对应进程时才需自行设置 `DATABASE_URL`）。
- 其余变量（Redis、RocketMQ、SSE、Worker 健康检查、faster-whisper、QA 检索与生成）见下表；`api` 与 `worker` 分别只接收各自需要的变量。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ROCKETMQ_PROXY_ADDR` | `127.0.0.1:8081` | Worker/API 只配置 Proxy gRPC 地址，不配置 NameServer |
| `ROCKETMQ_TOPIC` | `video-task-request` | 任务 Topic |
| `ROCKETMQ_CONSUMER_GROUP` | `GID_VIDEO_WORKER` | Worker 消费组 |
| `ROCKETMQ_REQUEST_TIMEOUT_SECONDS` | `10` | gRPC 请求超时 |
| `REDIS_URL` | `redis://127.0.0.1:6379/0` | 任务状态存储 |
| `TASK_TTL_SECONDS` | `3600` | Redis 任务记录过期时间 |
| `SSE_POLL_SECONDS` | `0.2` | SSE 轮询 Redis 间隔 |
| `SSE_HEARTBEAT_SECONDS` | `15` | SSE 心跳间隔 |
| `WORKER_HEALTH_PORT` | `8001` | Worker 健康检查端口 |
| `DATABASE_URL` | `postgresql://video:video@127.0.0.1:5432/video_tasks` | Postgres 连接串（Compose 中由 `POSTGRES_*` 拼接） |
| `CONSUMER_INVISIBLE_SECONDS` | `1800` | SimpleConsumer 消息不可见时间 |
| `CONSUMER_AWAIT_SECONDS` | `5` | SimpleConsumer 拉取等待时间 |
| `CONSUMER_RETRY_SECONDS` | `15` | 瞬时失败后的重试延迟 |
| `WHISPER_MODEL` | `small` | faster-whisper 模型名或本地模型目录 |
| `DEVICE` | `cpu` | faster-whisper 设备 |
| `COMPUTE_TYPE` | `int8` | faster-whisper 计算类型 |
| `WHISPER_LANGUAGE` | 未设置（自动检测） | 可固定为 `zh`、`en` 等 |
| `WHISPER_DOWNLOAD_ROOT` | 容器内 `/models` | 模型缓存目录（Compose 使用命名卷） |
| `LOCAL_MEDIA_DIR` | 容器内 `/media` | 本地视频挂载根目录 |
| `UPLOAD_DIR` | 容器内 `/uploads` | `POST /tasks/upload` 的共享存储目录（API 可写，Worker 只读） |
| `UPLOAD_MAX_BYTES` | `2147483648` | 上传文件大小上限（字节） |
| `DEEPSEEK_API_KEY` | 空 | `/qa/ask` 的 DeepSeek 密钥；为空时返回 503 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | DeepSeek API 基地址 |
| `DEEPSEEK_MODEL` | `deepseek-chat` | 生成模型 |
| `DEEPSEEK_TIMEOUT_SECONDS` | `60` | 上游调用超时（秒） |
| `DEEPSEEK_MAX_TOKENS` | `1024` | 生成上限 |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | 384 维 embedding 模型 |
| `EMBEDDING_DEVICE` | `cpu` | embedding 设备 |
| `EMBEDDING_CACHE_DIR` | 容器内 `/qa_models`（Compose 命名卷） | Hugging Face 模型缓存 |
| `QA_CANDIDATE_K` | `20` | 向量、关键词各自 Top-K 的候选数量 |
| `QA_RECALL_K` | `10` | RRF 融合后的召回数量 |
| `QA_RRF_K` | `60` | RRF 平滑常数 k |

## 目录结构

```text
video-task-service/
├── docker-compose.yml
├── broker.conf
├── scripts/init-rocketmq.sh
├── README.md
├── VERIFICATION.md             # Step 2 转写验收记录
├── QA_VERIFICATION.md          # Step 3 检索问答验收记录
├── media/                       # 本地测试视频（挂载到 worker:/media:ro）
└── server/
    ├── Dockerfile
    ├── requirements.txt
    ├── requirements-qa.txt       # API 的 QA 依赖（CPU torch、sentence-transformers、httpx）
    ├── migrations/
    │   ├── 001_create_segments.sql
    │   └── 002_add_qa_embeddings.sql
    ├── app/
    │   ├── api.py                # FastAPI 路由、SSE、上传与 /qa/ask
    │   ├── uploads.py            # multipart 上传落盘与校验
    │   ├── worker.py             # SimpleConsumer 循环与状态机
    │   ├── store.py              # Redis 任务记录
    │   ├── events.py             # SSE 事件格式化与历史回放
    │   ├── models.py
    │   ├── config.py
    │   ├── rmq.py
    │   └── logging_config.py
    ├── qa/
    │   ├── retrieval.py          # pgvector / 全文检索与 RRF
    │   ├── embeddings.py         # sentence-transformers 延迟加载与编码
    │   ├── generation.py         # DeepSeek JSON 模式调用
    │   ├── validation.py         # 引用落域校验与降级
    │   ├── service.py            # QA 流程编排
    │   ├── models.py
    │   └── errors.py
    ├── tests/
    │   ├── test_qa_models.py
    │   ├── test_qa_rrf.py
    │   └── test_qa_validation.py
    └── worker/
        └── ai/
            ├── media.py          # yt-dlp/本地解析、FFmpeg 提取与切片
            ├── transcription.py  # faster-whisper 分块转写、时间戳对齐与去重
            ├── repository.py     # Postgres Segment 读写
            ├── pipeline.py       # 转写流程编排
            ├── models.py
            └── errors.py
```

## 说明

- Step 2 转写验收输出（Segment、时间戳、幂等、失败路径、瞬时失败重试、Compose 状态）见 [VERIFICATION.md](VERIFICATION.md)；Step 3 检索问答验收输出（INFO/REFUSAL、409、落域校验、RRF）见 [QA_VERIFICATION.md](QA_VERIFICATION.md)。
- Redis 仅保存任务状态，不用于消息队列，且关闭持久化；`docker compose down` 后任务记录会清空。
- Postgres 使用命名卷 `postgres_data`；迁移脚本只在首次创建数据卷时执行。修改 schema 后需自行应用迁移或重建数据卷。
- API 生产者与 Worker 消费者都只配置 Proxy gRPC 地址 `broker:8081`。
- 测试机器的网络如果对某些公开视频返回人机验证，yt-dlp 会明确失败，任务不会静默跳过。
