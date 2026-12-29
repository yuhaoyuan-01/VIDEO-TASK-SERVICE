# QA 验证记录（pgvector 混合检索 + DeepSeek + 引用落域校验）

验证时间：2026-12-29（Asia/Shanghai；容器日志使用 UTC）。以下均为实际运行输出，不是示例数据。

验证环境：六个 Compose 服务均 `healthy`；Postgres 为 `pgvector/pgvector:pg16`（`vector` 扩展 `1.0.0`），DeepSeek 模型 `deepseek-chat`，embedding 模型 `sentence-transformers/all-MiniLM-L6-v2`（384 维）。
测试对象为已入库视频 `local-ff485c9d64081266`：数据库中保留 30 个唯一 Segment（连同重复任务的 90 行），验证时 0 行缺少 embedding；测试媒体文件已在 Step 2 清理，本轮只查询 Postgres 中保留的 Segment。
DeepSeek 密钥只放在本地 `.env` 中，未写入本记录。

## 1. INFO 问答

请求：

```bash
curl -sS -X POST http://127.0.0.1:8000/qa/ask \
  -H 'Content-Type: application/json' \
  -d '{"video_id":"local-ff485c9d64081266","question":"Where did the archive begin?"}'
```

实际响应（HTTP 200）：

```json
{"severity":"INFO","answer":"The archive began in a narrow room above a bakery. [00:15]","citations":[{"start_sec":15.0,"end_sec":18.0}]}
```

引用区间 `[15.0, 18.0]` 与召回 Segment id=2（`[15, 18]`，transcript `The archive began in a narrow room above a bakery.`）重叠。
回答中的 `[00:15]` 和 citations 都通过程序级落域校验。

## 2. REFUSAL 问答

请求：

```bash
curl -sS -X POST http://127.0.0.1:8000/qa/ask \
  -H 'Content-Type: application/json' \
  -d '{"video_id":"local-ff485c9d64081266","question":"What is the capital of France?"}'
```

实际响应（HTTP 200）：

```json
{"severity":"REFUSAL","answer":"根据当前视频内容，无法回答该问题。","citations":[]}
```

该问题在召回 Segment 中不存在；模型返回 REFUSAL，响应使用代码内固定拒答模板且 citations 为空。

## 3. Segment 尚未就绪

请求：

```bash
curl -sS -X POST http://127.0.0.1:8000/qa/ask \
  -H 'Content-Type: application/json' \
  -d '{"video_id":"video-not-ready","question":"What happened?"}'
```

实际响应（HTTP 409）：

```json
{"detail":"No indexed segments for this video yet"}
```

## 4. 落域校验与降级

测试中构造 LLM 回复：citation 为 `[120, 125]`、正文带 `[02:00]`，而本次召回的唯一 Segment 区间是 `[15, 18]`。
`test_qa_validation.py` 中的用例如下（`segment(15, 18)` 表示区间为 `[15, 18]` 的召回 Segment）：

```python
answer = QAAnswer(
    severity="INFO",
    answer="The archive began above a bakery [02:00].",
    citations=[{"start_sec": 120, "end_sec": 125}],
)

result = validate_answer(answer, [segment(15, 18)])
grounded = ground_answer(answer, [segment(15, 18)])

self.assertFalse(result.valid)
self.assertTrue(
    any("citation[0]" in reason and "outside" in reason for reason in result.reasons)
)
self.assertEqual(grounded.severity, "REFUSAL")
self.assertEqual(grounded.answer, REFUSAL_ANSWER)
self.assertEqual(grounded.citations, [])
```

实际单元测试输出：

```text
test_fabricated_citation_is_rejected_and_downgraded_to_refusal (tests.test_qa_validation.ValidateAnswerTests.test_fabricated_citation_is_rejected_and_downgraded_to_refusal) ... ok

----------------------------------------------------------------------
Ran 1 test in 0.000s

OK
```

直接调用校验与降级函数得到：

```text
valid = False
reasons = ('citation[0] [120.000, 125.000] is outside the recalled Segment union', 'marker [02:00] is outside the recalled Segment union')
grounded = {"severity":"REFUSAL","answer":"根据当前视频内容，无法回答该问题。","citations":[]}
```

即：越界的 citation 或超出容差的 `[mm:ss]` 会让整个 INFO 回答降级为 REFUSAL；当前实现选择“整条回答降级”，而不是局部移除引用。
`validate_answer` 和 `ground_answer` 是不依赖数据库、网络或 LLM 的纯函数。

补充：`[mm:ss]` 只有整秒精度，而模型常把分块起点向下取整（例如 Segment 14.28 被引用为 `[00:14]`）。因此 `validate_answer` 对 `[mm:ss]` 标记允许 1 秒容差；Citation 的区间仍要求完全落在召回并集内，不放松。对应用例为 `test_marker_rounded_to_whole_second_before_fractional_segment_is_valid`。

## 5. RRF 混合检索证据

调用 `QAService.retrieve_context`（只检索、不调用 LLM），问题为 `Where was the collection kept originally?`。
实际输出（transcript 只在打印时截断到 75 个字符）：

```text
QUESTION: Where was the collection kept originally?
VECTOR_TOP5:
  rank=1 id=4 [34.00,38.00] sim=0.4941 | Nobody expected the collection to become important, but it did.
  rank=2 id=28 [222.62,227.20] sim=0.4092 | They are a way of respecting the people whose voices appear in the collecti
  rank=3 id=23 [190.00,196.00] sim=0.3906 | The room above the bakery is gone now, but the archive lives in a climate c
  rank=4 id=6 [55.00,56.64] sim=0.3726 | storage room.
  rank=5 id=2 [15.00,18.00] sim=0.3659 | The archive began in a narrow room above a bakery.
KEYWORD_HITS:
  rank=1 id=4 [34.00,38.00] score=0.1000 | Nobody expected the collection to become important, but it did.
  rank=2 id=14 [110.00,113.00] score=0.1000 | The team made a copy and set the original aside.
  rank=3 id=28 [222.62,227.20] score=0.1000 | They are a way of respecting the people whose voices appear in the collecti
FUSED_TOP10:
  rank=1 id=4 [34.00,38.00] vector_rank=1 keyword_rank=1 rrf=0.032787 | Nobody expected the collection to become important, but it did.
  rank=2 id=28 [222.62,227.20] vector_rank=2 keyword_rank=3 rrf=0.032002 | They are a way of respecting the people whose voices appear in the collecti
  rank=3 id=14 [110.00,113.00] vector_rank=6 keyword_rank=2 rrf=0.031281 | The team made a copy and set the original aside.
  rank=4 id=23 [190.00,196.00] vector_rank=3 keyword_rank=None rrf=0.015873 | The room above the bakery is gone now, but the archive lives in a climate c
  rank=5 id=6 [55.00,56.64] vector_rank=4 keyword_rank=None rrf=0.015625 | storage room.
  rank=6 id=2 [15.00,18.00] vector_rank=5 keyword_rank=None rrf=0.015385 | The archive began in a narrow room above a bakery.
  rank=7 id=5 [46.00,53.00] vector_rank=7 keyword_rank=None rrf=0.014925 | In the autumn of 1998, the station received a grant to begin a careful pres
  rank=8 id=7 [56.00,59.00] vector_rank=8 keyword_rank=None rrf=0.014706 | The second was to build a simple catalog.
  rank=9 id=25 [211.00,212.00] vector_rank=9 keyword_rank=None rrf=0.014493 | Who made it?
  rank=10 id=29 [230.12,234.72] vector_rank=10 keyword_rank=None rrf=0.014286 | The story is not finished, and neither is the work of the archive.
```

RRF 按 `score(doc) = Σ 1/(60 + rank)` 计算（rank 从 1 开始），每个来源只使用排名，不使用相似度或关键词原始分数。
例如 id=4 在两个来源都排第 1，得分为 `2/61 = 0.032787`；仅在向量检索出现的 id=23 得分为 `1/(60+3) = 0.015873`。

该问题同时存在“关键词命中”和“语义命中”：

- 关键词检索只命中包含 `collection` / `original` 等词的 id 4、14、28；向量检索则把语义相关的 id 2（“archive began in a narrow room above a bakery”，回答“最初在哪”）和 id 23（“archive lives in a climate controlled building across town”，回答“现在在哪”）召回了。
- 融合后的 Top-10 中，id 2 和 id 23 的 `keyword_rank` 都是 `None`，说明它们完全靠向量检索进入最终上下文；这说明 RRF 融合确实补充了关键词不匹配但语义相关的 Segment。
- 这个示例中未观察到“仅关键词命中”的情况；RRF 对两个来源的排名一视同仁，相关融合逻辑由单元测试覆盖。

实现备注：关键词查询使用 `plainto_tsquery('english', question)`，并将查询中的 `&` 转为 `|`；初始的 `simple` + AND 配置对自然语言问题没有关键词召回，因此切换为 English 归一化 + OR，同时 `segments.search_vector` 使用 `to_tsvector('english', ...)`。新的索引和列定义见 `server/migrations/002_add_qa_embeddings.sql`。

## 6. 自动化测试与运行状态

单元测试（API 镜像内、最终代码）：

```bash
docker compose exec -T api python -m unittest discover -s tests -v
```

```text
Ran 20 tests in 0.001s

OK
```

20 个用例覆盖 `QAAnswer`/`Citation`/`QARequest` 契约、RRF 排名与分数、以及引用/`[mm:ss]` 落域校验（含 1 秒标记容差）。

Compose 状态：`api`、`worker`、`postgres`、`redis`、`broker`、`namesrv` 六个服务均为 `healthy`。
健康检查实际输出：

```text
api /health: {"status":"ok","checks":{"redis":"ok","rocketmq_producer":"ok"},"sse_subscribers":0}
worker /health: {"status": "ok", "checks": {"redis": "ok", "postgres": "ok", "rocketmq_consumer": "ok"}}
```

## 7. 验证边界

- DeepSeek 的回答内容具有不确定性；本轮真实调用返回了上述 INFO 和 REFUSAL。时间戳引用由代码校验，不依赖模型自觉。
- 本轮实际 RRF 只展示了“向量补充关键词”的方向；反向（仅关键词命中后进入融合结果）用 RRF 单元测试覆盖融合规则，未在真实查询中得到一个单独的降级前证据。
- `QA` schema 和 embedding 依赖 `002_add_qa_embeddings.sql`；在已存在的数据卷上需要手动应用迁移。对旧数据和缺失 embedding 的补全是在首次问答请求时由 API 完成的。
- 未在全新 `postgres_data` 数据卷上从头验证迁移自动执行；当前库是在已有数据卷上手动应用 `002_add_qa_embeddings.sql` 的。
- 未在缺少 `DEEPSEEK_API_KEY`、DeepSeek 上游不可用，或真实返回非 JSON/超时时单独运行验证 `503`/降级路径；本轮运行验证覆盖了 INFO、REFUSAL、409，解析失败降级由代码路径保证。
- 所有公开视频链接下载、转写相关的验证边界见 [VERIFICATION.md](VERIFICATION.md)。
