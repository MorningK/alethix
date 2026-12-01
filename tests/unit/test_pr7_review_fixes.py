"""PR #7 CodeRabbit 评审意见的回归测试。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from app.api import ask as ask_api
from app.core.config import Settings
from app.services import ask_service, observability_service
from app.services import reconciliation_service as reconciliation
from scripts import eval_metrics
from workers import cleanup_worker


class FakeResult:
    def __init__(self, rows: list[tuple], rowcount: int | None = None) -> None:
        self._rows = rows
        self.rowcount = len(rows) if rowcount is None else rowcount

    def all(self) -> list[tuple]:
        return self._rows


class FakeSession:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows
        self.execute_count = 0
        self.commits = 0

    async def execute(self, statement):  # noqa: ANN001
        self.execute_count += 1
        return FakeResult(self.rows)

    async def commit(self) -> None:
        self.commits += 1


def _patch_scope(monkeypatch, rows: list[tuple]) -> FakeSession:
    session = FakeSession(rows)

    @asynccontextmanager
    async def fake_scope():
        yield session

    monkeypatch.setattr(reconciliation.postgres, "session_scope", fake_scope)
    monkeypatch.setattr(reconciliation.observability_service, "emit_metric", lambda *_a, **_k: None)
    return session


async def test_reconcile_alert_uses_keyword_message(monkeypatch):
    _patch_scope(monkeypatch, [("doc-1", "user-1")])
    alerts: list[dict] = []

    def emit_alert(rule: str, severity: str, **fields):  # noqa: ANN001
        alerts.append({"rule": rule, "severity": severity, **fields})

    monkeypatch.setattr(reconciliation.observability_service, "emit_alert", emit_alert)

    async def count_pg(document_id: str) -> int:
        return 3

    async def count_qdrant(document_id: str, user_id: str) -> int:
        return 2

    async def rebuild(document_id: str) -> None:
        return None

    await reconciliation.reconcile_documents(
        count_pg=count_pg, count_qdrant=count_qdrant, rebuild_document=rebuild
    )
    assert len(alerts) == 1
    assert alerts[0]["message"] == "PG/Qdrant 对账发现差异"


async def test_reconcile_advances_cursor(monkeypatch):
    session = _patch_scope(monkeypatch, [("doc-a", "user-1"), ("doc-b", "user-1")])
    monkeypatch.setattr(reconciliation, "_local_reconcile_cursor", None)
    monkeypatch.setattr(reconciliation.redis_db, "get_reconcile_cursor", lambda: None)
    saved: list[str | None] = []

    async def save_cursor(value: str | None) -> None:
        saved.append(value)

    monkeypatch.setattr(reconciliation, "_save_reconcile_cursor", save_cursor)

    async def same_count(*_args) -> int:
        return 1

    await reconciliation.reconcile_documents(
        count_pg=same_count, count_qdrant=same_count, rebuild_document=same_count
    )
    assert saved == ["doc-b"]
    assert session.execute_count == 1


async def test_cleanup_soft_deleted_keeps_failed_tombstone(monkeypatch):
    _patch_scope(monkeypatch, [("doc-1",)])
    saved: list[str | None] = []
    monkeypatch.setattr(reconciliation, "_local_cleanup_cursor", None)
    monkeypatch.setattr(reconciliation.redis_db, "get_cleanup_cursor", lambda: None)

    async def save_cursor(value: str | None) -> None:
        saved.append(value)

    monkeypatch.setattr(reconciliation, "_save_cleanup_cursor", save_cursor)

    async def failing_purge(document_id: str) -> None:
        raise RuntimeError("qdrant down")

    cleaned = await reconciliation.cleanup_soft_deleted(purge=failing_purge)
    assert cleaned == 0
    assert saved == ["doc-1"]


async def test_fix_stalled_documents_invalidates_doc_task(monkeypatch):
    session = _patch_scope(monkeypatch, [("doc-1",)])
    deleted: list[str] = []

    async def delete_doc_task(document_id: str) -> None:
        deleted.append(document_id)

    monkeypatch.setattr(reconciliation.redis_db, "delete_doc_task", delete_doc_task)

    fixed = await reconciliation.fix_stalled_documents(timeout_seconds=60)
    assert fixed == 1
    assert deleted == ["doc-1"]
    assert session.execute_count == 2


async def test_cleanup_worker_interval_mode_survives_round_failure(monkeypatch):
    stop_event = asyncio.Event()
    calls = 0

    async def fake_run_once(settings: Settings) -> None:  # noqa: ARG001
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("recoverable")
        stop_event.set()

    monkeypatch.setattr(cleanup_worker, "get_settings", lambda: Settings())
    monkeypatch.setattr(cleanup_worker.postgres, "init_postgres", lambda *_a: None)
    monkeypatch.setattr(cleanup_worker.redis_db, "init_redis", lambda *_a: None)
    monkeypatch.setattr(cleanup_worker.qdrant_service, "init_qdrant", lambda *_a: None)
    monkeypatch.setattr(cleanup_worker, "run_once", fake_run_once)

    async def fake_close() -> None:
        return None

    monkeypatch.setattr(cleanup_worker, "_close", fake_close)

    await asyncio.wait_for(
        cleanup_worker._amain(once=False, interval=1, stop_event=stop_event),
        timeout=5,
    )
    assert calls == 2


def test_stream_failure_and_cancellation_metrics(monkeypatch):
    emitted: list[tuple] = []

    def emit_metric(name: str, **fields):  # noqa: ANN003
        emitted.append((name, fields))

    def emit_alert(rule: str, severity: str, **fields):  # noqa: ANN003
        emitted.append(("alert", {"rule": rule, "severity": severity, **fields}))

    monkeypatch.setattr(ask_api.observability_service, "emit_metric", emit_metric)
    monkeypatch.setattr(ask_api.observability_service, "emit_alert", emit_alert)

    ask_api._emit_failed_run_metric("run-failed", internal_error=True)
    ask_api._emit_failed_run_metric("run-client", internal_error=False)
    ask_api._emit_cancelled_run_metric("run-cancelled")

    completed = [fields for name, fields in emitted if name == "agent_run_completed"]
    assert [item["stop_reason"] for item in completed] == ["internal_error", "client_error"]
    assert any(name == "agent_run_cancelled" for name, _ in emitted)
    alerts = [fields for name, fields in emitted if name == "alert"]
    assert len(alerts) == 1
    assert alerts[0]["rule"] == "agent_internal_error"
    assert alerts[0]["agent_run_id"] == "run-failed"


def test_rate_limit_alert_is_deferred_to_m6():
    settings = Settings(obs_rate_limit_events_max=0)
    snapshot = {
        "document_failure_rate": 0.0,
        "internal_error_rate": 0.0,
        "answer_p95_ms": 100,
        "average_iterations": 2.0,
        "citation_filtered_avg": 0.0,
        "fallback_avg": 0.0,
        "rate_limit_events": 999,
        "queue_backlog": 0,
    }
    rules = {item["rule"] for item in observability_service.evaluate_alerts(snapshot, settings)}
    assert "rate_limit_frequent" not in rules


def test_empty_answer_is_failed_and_reviewed():
    case = eval_metrics.EvalCase(
        id="EMPTY-1",
        question="要点？",
        document_ids=["doc-1"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    result, review = eval_metrics.score_case(
        case,
        {
            "answer": "   ",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
            "iterations": [{"retrieval_duration_ms": 10}],
        },
    )
    assert review is True
    assert result.error == "empty_answer"
    assert eval_metrics._case_passed(result) is False


def test_half_true_sentence_requires_manual_review():
    case = eval_metrics.EvalCase(
        id="HALF-1",
        question="保留期和导出链接？",
        document_ids=["doc-1"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    result, review = eval_metrics.score_case(
        case,
        {
            "answer": "数据保留期为 90 天，并且导出链接永久有效。",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
            "iterations": [{"retrieval_duration_ms": 10}],
        },
    )
    assert review is True
    assert result.evidence_coverage == 1.0
    assert result.supported_sentence_count < result.sentence_count


def test_single_retrieval_p95_gate_is_enforced():
    result = eval_metrics.EvalResult(
        case_id="P95-1",
        answer="ok",
        citations=[],
        iteration_count=2,
        duration_ms=100,
        evidence_coverage=1.0,
        citation_accuracy=1.0,
        supported_sentence_count=1,
        sentence_count=1,
        retrieval_duration_ms=[1200, 100, 100],
    )
    report = eval_metrics.compute_report([result], gates=eval_metrics.DEFAULT_GATES)
    assert report.retrieval_sample_count == 3
    assert report.retrieval_p95_ms > 800
    assert "单轮检索 P95 超过阈值" in report.gate_failures


def test_missing_retrieval_samples_fail_gate():
    result = eval_metrics.EvalResult(
        case_id="P95-2",
        answer="ok",
        citations=[],
        iteration_count=2,
        duration_ms=100,
        evidence_coverage=1.0,
        citation_accuracy=1.0,
        supported_sentence_count=1,
        sentence_count=1,
    )
    report = eval_metrics.compute_report([result], gates=eval_metrics.DEFAULT_GATES)
    assert "缺少单轮检索耗时数据" in report.gate_failures


async def test_mark_run_failed_can_skip_internal_error_reason():
    run = SimpleNamespace(user_id="user-1", status="running", stop_reason=None)

    class FakeDb:
        async def get(self, _model, _run_id):
            return run

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    await ask_service.mark_run_failed(
        agent_run_id="run-1", user_id="user-1", db=FakeDb(), stop_reason=None
    )
    assert run.status == "failed"
    assert run.stop_reason is None


def test_half_true_sentence_with_qie_requires_manual_review():
    case = eval_metrics.EvalCase(
        id="HALF-2",
        question="保留期和导出链接？",
        document_ids=["doc-1"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    result, review = eval_metrics.score_case(
        case,
        {
            "answer": "数据保留期为 90 天且导出链接永久有效。",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
            "iterations": [{"retrieval_duration_ms": 10}],
        },
    )
    assert review is True
    assert result.supported_sentence_count < result.sentence_count


def test_short_unsupported_assertion_requires_manual_review():
    case = eval_metrics.EvalCase(
        id="SHORT-1",
        question="保留期和费用？",
        document_ids=["doc-1"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    result, review = eval_metrics.score_case(
        case,
        {
            "answer": "数据保留期为 90 天，免费。",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
            "iterations": [{"retrieval_duration_ms": 10}],
        },
    )
    assert review is True


def test_partial_missing_retrieval_samples_fail_gate():
    base = dict(
        answer="ok",
        citations=[],
        duration_ms=100,
        evidence_coverage=1.0,
        citation_accuracy=1.0,
        supported_sentence_count=1,
        sentence_count=1,
    )
    results = [
        eval_metrics.EvalResult(
            case_id="P95-3",
            iteration_count=2,
            retrieval_duration_ms=[100, 120],
            retrieval_expected_count=2,
            **base,
        ),
        eval_metrics.EvalResult(
            case_id="P95-4",
            iteration_count=2,
            retrieval_duration_ms=[100],
            retrieval_expected_count=2,
            **base,
        ),
    ]
    report = eval_metrics.compute_report(results, gates=eval_metrics.DEFAULT_GATES)
    assert report.retrieval_sample_count == 3
    assert report.retrieval_missing_cases == ["P95-4"]
    assert "部分评测题缺少单轮检索耗时数据" in report.gate_failures
