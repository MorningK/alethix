# M5 评测集说明

本目录包含回归评测集、语料、门禁阈值与最近一次评测输出。

## 文件

- `questions.jsonl`：30 题评测集，字段为 `question` / `document_ids` / `expected_points` / `expected_chunk_ids` / `has_conflict` / `answerable`。
- `corpus/manifest.json`：评测题中的逻辑文档 ID 到语料文件名的映射。
- `corpus/`：PDF / Markdown / TXT 语料。`.source.md` 是 PDF 的可编辑源文件。
- `gates.json`：证据覆盖率、引用准确率、幻觉率、轮次、耗时与通过率门禁。
- `last_report.json` / `last_review.md`：最近一次评测输出与人工复核清单（运行后生成）。

## 稳定 chunk 标记

运行时 Qdrant `chunk_id` 是 UUID，无法在评测集中预先写死。语料正文使用 `[chunk:xxx]` 作为稳定证据锚点，`expected_chunk_ids` 填写锚点名。引用准确率会检查引用原文是否包含这些锚点或 `expected_points`。

## 运行前提

1. 中间件已启动：`docker compose up -d`。
2. 数据库已迁移：`uv run alembic upgrade head`。
3. ingest worker 正在运行：`uv run python -m workers.ingest_worker`。
4. 后端已启动：`uv run uvicorn app.main:app --port 8000`。
5. LLM 与 Embedding 配置可用。

如需重新生成 PDF 语料：

```bash
uv run python scripts/build_eval_pdf.py
```

## 运行评测

```bash
uv run python scripts/eval_runner.py
```

常用参数：

```bash
uv run python scripts/eval_runner.py --limit 6 --workers 2
uv run python scripts/eval_runner.py --baseline tests/eval/last_report.json
uv run python scripts/eval_runner.py --allow-gate-failure
```

runner 会先上传并等待全部语料进入 `ready`，再创建评测会话并逐题调用 `POST /api/v1/ask`。单题失败会被记录为执行错误，不会阻断整批评测。

## 指标口径

- 证据覆盖率：标准答案要点出现在答案或引用原文中的比例。
- 引用准确率：引用原文命中稳定 chunk 标记或答案要点的比例；无答案场景要求零引用。
- 幻觉率：未被答案要点、chunk 标记或拒答文案支撑的独立断言占比。“且”“并且”等连接词会拆分断言；短断言也参与判定，半真句子会进入人工复核清单。
- 冲突识别率：`has_conflict=true` 的题是否明确出现冲突/不一致/差异表述。
- 拒答准确率：`answerable=false` 的题是否明确声明未找到或证据不足。
- 平均轮次与端到端 P95：直接取问答接口返回值；空答案会被判失败并进入复核。
- 单轮检索 P95：取 API-6 `iterations[].retrieval_duration_ms`；部分题目缺失耗时样本同样阻断发版，报告会列出缺失题号。
- 每题使用独立会话并限定该题的 `document_ids`，避免前序 findings 影响后续评测结果。

自动指标不能替代人工判断。凡进入 `last_review.md` 的题，需要人工确认引用是否真正支撑断言，再决定是否发版。
