# Alethix · 探赜

基于 **LangGraph + Qdrant + FastAPI** 的智能阅读检索解答智能体（Agentic / Iterative RAG）。

上传文档后，你可以基于一篇或多篇文档提问。智能体会先检索一次，再判断证据是否充分；**不足则自动生成新的检索查询继续追查**，直到形成结论，最终给出带引用、可核验的答案。

> 与普通 RAG「查一次就回答」不同，本系统把文档检索变成一个**可循环、可判断、可追踪**的调研过程。

```
普通 RAG：  问题 → 一次检索 → TopK → 生成答案

探  赜：    问题 → 生成查询 → 检索 → 分析证据 → 判断是否充分
                      ↑                              ↓
                      └────────── 不足则继续 ←───────┘
                                  充分则生成带引用的答案
```

---

## 快速开始

### 1. 前置条件

| 工具                | 版本要求               | 说明         |
| ------------------- | ---------------------- | ------------ |
| Python              | ≥ 3.11（实测 3.12.13） | 后端         |
| uv                  | ≥ 0.11（实测 0.11.25） | 后端依赖管理 |
| Node.js             | ≥ 22（实测 24.18.0）   | 前端与工具链 |
| Docker + Compose v2 | 实测 v2.32.4           | 中间件容器   |

### 2. 环境变量

```bash
cp .env.example .env
```

然后填写 `OPENAI_API_KEY`。使用本地 TEI 做 Embedding 时，请**只**改 `EMBEDDING_BASE_URL`，
不要动 `OPENAI_BASE_URL`——详见下方 [注意事项](#注意事项)。

### 3. 启动中间件

```bash
docker compose up -d          # Qdrant / PostgreSQL / Redis
docker compose ps             # 确认三个服务均为 healthy
```

可选（本地 Embedding，默认不启动）：

```bash
docker compose --profile local-emb up -d
```

### 4. 启动后端

```bash
uv sync                                        # 安装依赖
uv run alembic upgrade head                    # 应用数据库迁移（documents / chunks / sessions / 问答表）
uv run python scripts/init_qdrant.py           # 初始化向量集合与索引
uv run uvicorn app.main:app --port 8000 --reload
```

验证：

```bash
curl -H "X-User-Id: <uuid>" http://127.0.0.1:8000/healthz
# {"status":"ok","app_env":"dev","components":{"postgres":"ok","redis":"ok","qdrant":"ok"}}
```

### 5. 启动前端

```bash
cd web
npm install
npm run dev          # http://localhost:5173
```

前端通过 Vite proxy 把 `/api` 转发到后端，开发期无需配置 CORS。

### 6. 启动入库 worker（M1 起必需）

文档上传后进入异步入库队列，必须单独运行 worker 消费：

```bash
uv run python -m workers.ingest_worker
```

worker 消费 `queue:ingest`（解析 / 切片 / 向量化 / 写 Qdrant）与 `queue:purge`
（软删文档的物理清理）两类任务，带幂等锁与有限重试；Ctrl+C 优雅退出。

---

## 技术栈

### 后端

| 层次            | 选型                                                           |
| --------------- | -------------------------------------------------------------- |
| Web             | FastAPI + Uvicorn                                              |
| 编排            | LangGraph（五节点显式状态机）                                  |
| LLM / Embedding | OpenAI 兼容接口（可切 vLLM / DeepSeek / Qwen / TEI）           |
| 向量库          | Qdrant（`document_chunks`，命名向量 `dense`，1536 维，COSINE） |
| 关系库          | PostgreSQL（SQLAlchemy 异步 + Alembic）                        |
| 缓存            | Redis                                                          |
| 依赖管理        | uv + `pyproject.toml`                                          |

### 前端

| 层次   | 选型                                       |
| ------ | ------------------------------------------ |
| 框架   | React 19 + TypeScript 7                    |
| 构建   | Vite 8                                     |
| 组件库 | Ant Design 6                               |
| 样式   | Tailwind CSS 4（仅布局，已禁用 preflight） |
| 状态   | TanStack Query（服务端）+ Zustand（UI）    |
| SSE    | `@microsoft/fetch-event-source`            |

### 中间件

| 服务        | 端口        | 说明                                                        |
| ----------- | ----------- | ----------------------------------------------------------- |
| Qdrant      | 6333 / 6334 | REST + gRPC，Dashboard 在 `http://localhost:6333/dashboard` |
| PostgreSQL  | 5432        | 权威数据源                                                  |
| Redis       | 6379        | 任务状态、缓存、限流                                        |
| TEI（可选） | 8080        | 本地 Embedding，`--profile local-emb` 才启动                |

---

## 目录结构

```text
.
├── app/                    # 后端主包
│   ├── main.py             # FastAPI 入口：lifespan、CORS、全局异常、健康检查
│   ├── api/                # 路由：documents / sessions / ask
│   ├── core/               # config、logging、errors、security
│   ├── services/           # 业务服务（qdrant / llm / retrieval / observability / reconciliation …）
│   ├── agents/             # LangGraph：state / nodes / routing / graph / prompts
│   ├── models/             # SQLAlchemy ORM
│   ├── schemas/            # Pydantic DTO
│   └── db/                 # postgres / redis
├── workers/                # 异步任务（ingest_worker / cleanup_worker）
├── migrations/             # Alembic（versions/ 下为迁移脚本，env.py 异步迁移）
├── scripts/                # init_qdrant、eval_runner、check_eval_setup、build_eval_pdf
├── tests/                  # 单元测试与 eval/ 评测集
├── web/                    # 前端工程
│   └── src/
│       ├── pages/          # 文档管理、问答调研
│       ├── components/     # 布局与公共组件
│       ├── api/            # axios 与 SSE 封装
│       ├── types/          # 接口类型定义
│       ├── hooks/          # 轮询、调研流、会话
│       ├── store/          # Zustand
│       └── utils/          # 错误码映射、格式化
├── prd/                    # 产品与技术文档（8 篇）
├── docker-compose.yml      # 开发中间件
├── pyproject.toml / uv.lock
└── package.json            # 仓库级工具链（oxlint / oxfmt / husky）
```

---

## 常用命令

### 后端

| 命令                                           | 说明            |
| ---------------------------------------------- | --------------- |
| `uv sync`                                      | 安装依赖        |
| `uv run uvicorn app.main:app --reload`         | 启动开发服务    |
| `uv run pytest`                                | 运行测试        |
| `uv run ruff check .` / `uv run ruff format .` | 检查 / 格式化   |
| `uv run python scripts/init_qdrant.py`         | 初始化向量集合  |
| `uv run alembic upgrade head`                  | 应用数据库迁移  |
| `uv run python -m workers.ingest_worker`       | 启动入库 worker |

### 前端

| 命令                              | 说明                |
| --------------------------------- | ------------------- |
| `npm run dev`                     | 开发服务（5173）    |
| `npm run build`                   | 类型检查 + 生产构建 |
| `npm run typecheck`               | 仅类型检查          |
| `npm run lint` / `npm run format` | oxlint / oxfmt      |

### 仓库级（在根目录执行）

| 命令                                      | 说明                    |
| ----------------------------------------- | ----------------------- |
| `npm run lint`                            | 检查前端代码（oxlint）  |
| `npm run format` / `npm run format:check` | oxfmt 格式化 / 校验     |
| `npm run lint:py` / `npm run format:py`   | 后端 ruff 检查 / 格式化 |
| `npx lint-staged`                         | 手动执行暂存区检查      |

---

## 代码规范与 Git Hooks

提交前会通过 **husky + lint-staged** 自动检查**暂存文件**：

| 文件                                  | 执行的检查                         |
| ------------------------------------- | ---------------------------------- |
| `web/src/**/*.{ts,tsx}`               | `oxlint --fix` → `oxfmt`           |
| `web/src/**/*.css`                    | `oxfmt`                            |
| `*.{json,md,yml,yaml}`                | `oxfmt`                            |
| `{app,workers,scripts,tests}/**/*.py` | `ruff check --fix` → `ruff format` |

> 首次克隆后需先执行根目录的 `npm install`，它会通过 `prepare` 脚本自动安装 Git Hooks。

**为什么用 oxlint / oxfmt 而不是 ESLint / Prettier？**
`typescript-eslint` 的 peer 约束是 `typescript >=4.8.4 <6.1.0`，**不支持本项目使用的 TypeScript 7**。
oxlint 与 oxfmt 由 Rust 实现、原生解析 TS/TSX，无此限制，且语言支持覆盖 TS / CSS / JSON / YAML / Markdown。

**换行符**：仓库通过 `.gitattributes` 统一为 LF。Windows 下若发现大量文件显示为已修改，
请确认 `.gitattributes` 生效；建议将首次格式化的提交加入 `.git-blame-ignore-revs`。

---

## 健康检查

| 端点                 | 说明                                                               |
| -------------------- | ------------------------------------------------------------------ |
| `GET /healthz`       | 返回各中间件连通性明细，任一不可用仍返回 200（`status: degraded`） |
| `GET /api/v1/health` | 业务前缀下的简易探活                                               |
| `GET /docs`          | Swagger UI                                                         |

---

## 注意事项

### 1. LLM 与 Embedding 的端点必须分开配置

两者默认都走 `OPENAI_BASE_URL`，但**实际常来自不同服务**。若把 `OPENAI_BASE_URL` 指向 TEI，
大模型调用会全部失败——因为 TEI 只实现 `/v1/embeddings`，没有 `/v1/chat/completions`。

正确做法是只设置专用变量（留空时自动回退到通用值）：

```bash
EMBEDDING_BASE_URL=http://localhost:8080/v1   # 只改这个
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_DIM=1024                            # bge-m3 是 1024 维，非 1536
QDRANT_COLLECTION=document_chunks_bgem3       # 必须换一个集合，禁止与 1536 维混用
TEI_SERVED_MODEL_NAME=BAAI/bge-m3             # 必须与 EMBEDDING_MODEL 一致，否则 TEI 告警
```

`TEI_SERVED_MODEL_NAME` 会作为 TEI OpenAI 兼容端点的 `served_model_name`，必须与客户端
`EMBEDDING_MODEL` 完全一致；若两者不一致，TEI 会对每个 `/v1/embeddings` 请求打印
`model=... has not been found` 告警（向量结果仍可正常返回）。

本地 TEI 默认**无需鉴权**。`docker-compose.yml` 通过可选的 `tei.env` 文件传 `API_KEY`：文件不存在时
完全不传，避免空字符串被 TEI 当作“启用鉴权但 key 为空”而导致 `/v1/embeddings` 返回 401。
若确实需要鉴权：

1. 复制 `tei.env.example` 为 `tei.env`，并设置非空 `API_KEY`；
2. 在根目录 `.env` 设置相同的非空 `EMBEDDING_API_KEY`（不能回退到 `OPENAI_API_KEY`）；
3. 重建容器：

```bash
docker compose --profile local-emb up -d --force-recreate tei
```

### 2. Qdrant 升级前必须确认存储兼容性

Qdrant 存储格式跨版本不保证兼容。`docker-compose.yml` 中固定为 `v1.12.x`（与 `qdrant-client`
的 `>=1.12,<1.14` 约束对齐）。**切勿直接改版本号后重建容器**，否则会因 segment 反序列化失败
导致启动崩溃。升级前请先备份或确认迁移路径。

### 3. 业务功能进度说明

当前进度：**M0 基础设施、M1 文档入库、M2 单次检索问答、M3 多轮调研、M4 流式与会话、M5 质量与观测已完成**，
前端 **F1 脚手架、F2 文档管理、F3 问答与调研过程、F4 会话管理、F5 打磨与联调已完成**；M6 生产就绪待实现。

M1 已打通「上传 → 解析 → 切片 → 向量化 → 入库」链路（API-2 ~ API-5 + ingest worker）。
M2 已实现 API-1 创建会话与 API-6 单次问答：单次 embedding + Qdrant 检索 + 带引用答案，
引用只从命中切片白名单生成。
M3 已将 API-6 内部编排升级为 LangGraph 七节点状态机：查询规划 → 并发检索 →
**邻居补召工具选择与执行（可选）** → 证据分析 → 充分性决策 → 带引用终答；证据不足时自动追查，
命中七类终止策略之一即收尾。LLM 可通过 `fetch_adjacent_chunks` 工具选择“相关但上下文不完整”的命中分片，
服务端按 `doc_id + chunk_index` 批量补召前后邻居，补召结果进入同一轮证据分析与引用白名单；
锚点数与全程新增分片数有上限，调用次数不设固定上限，由最大轮次、Token 预算、超时与连续 2 次零产出短路兜底（空选择也计入零产出）；补召结果在证据上限中预留名额，补召分片降权计分且不抬高 `max_score`。
充分性决策若判断缺口来自局部上下文，可回到相邻分片选择再补召一次，不消耗新轮次；同一轮多次补召只保留一条迭代记录。
迁移 `0003_langgraph_checkpoints` 由 Alembic 管理 LangGraph checkpointer 表。

M4 已实现 API-7 `POST /ask/stream`（SSE）与 API-8 会话历史：流式按 `started →
(iteration → retrieved → reasoning)* → final_answer` 推送过程事件，支持 15 秒心跳、
`Last-Event-ID` 重放（最近 100 条）、客户端断开取消图执行与会话锁释放；追问复用最近 3 轮
`findings`，进入图前做一次指代消解改写，失败时原样透传。API-6 与 API-7 共用校验、
范围解析、会话锁与落库逻辑，请求/响应契约保持不变。

已知偏差：`documents.user_id` 暂无 `users` 外键（DDL 中的 users 表随鉴权里程碑 M6 建立时补齐）。
会话列表/切换/删除已由 API-9 / API-10 与前端会话栏承接，问答页同时支持 URL 与会话栏切换。

### 4. M1 手工端到端验证

```bash
docker compose up -d                                   # 中间件
uv run alembic upgrade head                            # 迁移
uv run python -m workers.ingest_worker                 # 另开一个终端跑 worker

# 上传（X-User-Id 为任意 UUID，缺失返回 401）
curl -X POST http://127.0.0.1:8000/api/v1/documents/upload \
  -H "X-User-Id: 9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34" \
  -F "file=@./some.pdf"

# 轮询状态直至 ready（六态：uploaded → parsing → chunking → embedding → ready / failed）
curl -H "X-User-Id: <uuid>" http://127.0.0.1:8000/api/v1/documents/<document_id>/status

# 删除（软删 + 异步清理 Qdrant Point 与本地文件）
curl -X DELETE -H "X-User-Id: <uuid>" \
  http://127.0.0.1:8000/api/v1/documents/<document_id>
```

重复上传同一文件返回 `deduplicated: true`；空文档 / 扫描件 / 加密 PDF 返回
`4001004`；处理中的文档删除返回 `4091002`。

### 5. M2 手工验证

```bash
# 创建会话（default_document_ids 可省略；不填表示全部就绪文档）
curl -X POST http://127.0.0.1:8000/api/v1/sessions \
  -H "X-User-Id: <uuid>" \
  -H "Content-Type: application/json" \
  -d '{"title":"报告研读","default_document_ids":[]}'

# 单次问答：返回答案、置信度、stop_reason 与带原文摘录的 citations
curl -X POST http://127.0.0.1:8000/api/v1/ask \
  -H "X-User-Id: <uuid>" \
  -H "Content-Type: application/json" \
  -d '{"session_id":"<session_uuid>","question":"文档提到的主要风险有哪些？","document_ids":[]}'
```

前端在 `/documents` 完成上传、状态追踪、删除与勾选；点击「基于选中文档发起提问」会创建会话并跳转到 `/chat/<session_id>`。
问答页已接入流式调研时间线、答案/引用面板与追问输入，检索范围可通过 Tag 临时移除并在本页恢复。

### 6. M3 多轮调研说明

`/api/v1/ask` 的请求与响应契约保持不变，内部已切换为多轮调研：

- `iterations` 返回每一轮的查询、召回数、新增证据数、发现、冲突与决策；
- `stop_reason` 可能是 `sufficient` / `max_iterations_reached` / `no_new_queries` /
  `no_new_evidence` / `low_relevance` / `budget_exceeded`；
- `citations` 只接受累计 `used_chunk_ids` 白名单内的引用，`quote` 从切片原文重建；
- 同一会话在 Redis 可用时使用互斥锁，冲突返回 `4094001`；Redis 不可用时回落到 PostgreSQL 行锁。

启动或迁移后需执行 `uv run alembic upgrade head` 以创建 LangGraph checkpointer 表。

### 7. M4 流式问答与会话历史验证

```bash
# SSE 流式问答：逐行观察 started / iteration / retrieved / reasoning / final_answer
curl -N -X POST http://127.0.0.1:8000/api/v1/ask/stream \
  -H "X-User-Id: <uuid>" \
  -H "Content-Type: application/json" \
  -d '{"session_id":"<session_uuid>","question":"主要风险有哪些？","document_ids":[]}'

# 会话历史：按时间正序，assistant 消息自带 citations
curl -H "X-User-Id: <uuid>" \
  "http://127.0.0.1:8000/api/v1/sessions/<session_uuid>/messages?page=1&page_size=20"
```

断线重连时同时携带 `Last-Event-ID: <上一条事件编号>` 与 `X-Agent-Run-Id: <原 agent_run_id>`，
服务端校验运行归属后只回放/尾随原运行的事件，不会启动新调研或重复落库；空闲 15 秒会收到
`: ping` 注释行。若运行已完成/失败且没有可重放事件，服务端会关闭该 SSE 流而不是持续心跳。
前端在 `/chat/<session_id>` 提供停止按钮，点击或切换会话会 `abort()` 并取消服务端图执行。

SSE 事件优先存于 Redis 以支持多 worker 重放；Redis 故障期间自动回退到进程内存，
此时 `Last-Event-ID` 重放仅在产生事件的同一进程内有效。

### 8. M5 评测、观测与对账验证

评测集与指标口径见 [`tests/eval/README.md`](./tests/eval/README.md)。完整评测需要运行中的后端与可用模型。

LLM 调用会逐次输出结构化日志，记录 `node`、`step`、`duration_ms` 与 token 明细（含降级重试）；节点级日志同时累加 `llm_duration_ms`。日志不包含 Prompt、文档正文或模型响应正文。

```bash
uv run python scripts/check_eval_setup.py     # CI 轻量自检
uv run python scripts/eval_runner.py           # 全量评测，输出 last_report.json
uv run python scripts/eval_runner.py --limit 6 # 快速抽样
```

清理与一致性补偿 worker 可单次或循环执行：

```bash
uv run python -m workers.cleanup_worker --once
uv run python -m workers.cleanup_worker --interval 3600
```

评审修复后的关键口径：

- 评测 runner 为每题创建独立会话，空答案、半真句子与缺失检索耗时样本都会阻断通过。
- API-6 `iterations[].retrieval_duration_ms` 为可选字段，runner 用它计算单轮检索 P95。
- Qdrant 删除失败时保留软删 tombstone 供后续重试；对账与软删清理批次均通过 Redis 游标轮换，失败 tombstone 不会阻塞后续文档。
- 流式问答仅服务端内部错误输出 `agent_run_completed(status=failed, stop_reason=internal_error)` 并触发 P1；4xx 业务失败使用 `client_error`，客户端取消输出 `agent_run_cancelled`，两者都不触发 P1。
- `rate_limit_frequent` 延期至 M6，当前 M5 不参与告警判断。
- 评测中“且”会拆分独立断言，短断言同样参与支撑校验；部分题目缺失检索耗时样本也会阻断发版。

---

## 文档

完整的产品与技术文档位于 [`prd/`](./prd)，建议按编号顺序阅读：

| 编号 | 文档                                        | 内容                                  |
| ---- | ------------------------------------------- | ------------------------------------- |
| —    | [README](./prd/README.md)                   | 文档入口、术语表、编号体系            |
| 01   | [产品需求](./prd/01-prd.md)                 | 功能/非功能需求、验收标准、MVP 边界   |
| 02   | [总体架构](./prd/02-architecture.md)        | 分层、流程时序、技术选型与配置清单    |
| 03   | [智能体设计](./prd/03-agent-design.md)      | 状态机、五节点契约、终止策略、Prompt  |
| 04   | [数据模型](./prd/04-data-model.md)          | PostgreSQL DDL、Qdrant 设计、Redis 键 |
| 05   | [接口规范](./prd/05-api-spec.md)            | REST 接口、SSE 事件契约、错误码       |
| 06   | [路线与风险](./prd/06-roadmap-and-risks.md) | 演进路线、里程碑、风险登记            |
| 07   | [前端实现路线](./prd/07-frontend.md)        | 页面结构、组件划分、状态管理          |

---

## 开发路线

| 阶段 | 内容                                       | 状态      |
| ---- | ------------------------------------------ | --------- |
| M0   | 基础设施（中间件、配置体系）               | ✅ 已完成 |
| M1   | 文档入库（解析、切片、向量化）             | ✅ 已完成 |
| M2   | 基础问答（单次检索、带引用答案）           | ✅ 已完成 |
| M3   | **多轮调研**（LangGraph 五节点、终止策略） | ✅ 已完成 |
| M4   | **流式与会话**（SSE、历史、追问）          | ✅ 已完成 |
| M5   | 质量与观测（评测集、指标、对账）           | 已完成    |
| M6   | 生产就绪（限流、部署、压测）               | ⬜ 待实现 |

前端对应 F1~F5 里程碑：F1 脚手架、F2 文档管理、F3 问答调研、F4 会话管理与 F5 打磨联调均已完成；
详见 [prd/07-frontend.md](./prd/07-frontend.md#11-里程碑与工期估算)。

---

## 许可

内部项目，暂未开放授权。
