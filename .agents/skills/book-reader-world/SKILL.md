---
name: book-reader-world
description: Alethix（探赜）项目的可复用工程事实、评测口径与联调约束。
---

# Book Reader World Knowledge

## 项目事实

- 项目是 Alethix（探赜）：基于 FastAPI + LangGraph + PostgreSQL + Redis + Qdrant 的 Agentic RAG。
- 后端入口 `app/main.py`，API 前缀 `/api/v1`；前端在 `web/src`，Vite 开发代理转发 `/api`。
- 开发命令：`docker compose up -d`、`uv run alembic upgrade head`、`uv run python -m workers.ingest_worker`、`uv run uvicorn app.main:app --port 8000`。
- 前端命令：`cd web && npm install && npm run dev`；构建 `npm run build`。
- CI 在 `.github/workflows/ci.yml`：Python `compileall`、`uv run pytest -q`、前端 `npm run build`。

## 评测口径

- 评测集位于 `tests/eval/questions.jsonl`，语料映射在 `tests/eval/corpus/manifest.json`。
- 语料使用 `[chunk:xxx]` 稳定锚点，评测集中的 `expected_chunk_ids` 指向锚点名，而非运行时 Qdrant UUID。
- 运行命令：`uv run python scripts/eval_runner.py`；PDF 语料由 `uv run python scripts/build_eval_pdf.py` 生成。
- 指标定义在 `prd/06-roadmap-and-risks.md §4.3`，门禁在 `tests/eval/gates.json`。
- 引用准确率与幻觉率含启发式判断，命中的题会写入人工复核清单，不能直接当作最终人工结论。
- 评测 runner 每题创建独立会话，按该题 `document_ids` 限定范围，避免前序 findings 污染。
- 空答案、半真句子和缺失检索耗时样本都会阻断评测通过；单轮检索 P95 为强制门禁。
- 幻觉判断按独立断言拆分，识别“且/并且”等连接词；短断言同样参与支撑校验。
- API-6 `iterations[].retrieval_duration_ms` 是可选兼容字段，默认 0，runner 用它计算检索 P95；部分题目缺样本也会阻断发版。
- `rate_limit_frequent` 告警延期至 M6；流式取消输出 `agent_run_cancelled`，4xx 输出 `client_error`，两者都不按内部错误告警。
- 软删 tombstone 清理与 PG/Qdrant 对账均通过 Redis 游标轮换，失败 tombstone 保留重试且不阻塞后续文档。

## 工程约束

- 所有新增日志字段必须通过 `app/core/logging.py::safe_extra` 构造，避免保留字段冲突。
- 不记录文档正文、API key 或完整 token。
- API 编号必须稳定；新增接口不得复用废弃编号，并需同步 `prd/05-api-spec.md` 与 `prd/04-data-model.md`。
- 前端错误码文案在 `web/src/utils/errorMessages.ts`，以 `prd/05-api-spec.md` 和 `app/core/errors.py` 为准。
- 临时文件统一放在项目根 `temp/`，任务结束需经用户确认后整体删除。
