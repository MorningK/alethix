"""M5 观测服务单元测试。"""

from __future__ import annotations

from app.core.config import Settings
from app.services import observability_service


def test_emit_metric_uses_safe_extra(caplog):
    with caplog.at_level("INFO"):
        observability_service.emit_metric("test_metric", created=1, value=2)
    record = caplog.records[-1]
    assert record.event == "metric"
    assert record.metric == "test_metric"
    assert record.field_created == 1
    assert record.value == 2


def test_emit_agent_run_metric_alerts_internal_error(caplog):
    with caplog.at_level("INFO"):
        observability_service.emit_agent_run_metric(
            agent_run_id="run-1",
            status="failed",
            stop_reason="internal_error",
            duration_ms=10,
            iteration_count=0,
            citation_filtered_count=0,
            fallback_count=0,
        )
    assert any(getattr(record, "event", None) == "metric" for record in caplog.records)
    assert any(
        getattr(record, "alert_rule", None) == "agent_internal_error" for record in caplog.records
    )


def test_evaluate_alerts_thresholds():
    settings = Settings(
        obs_document_failure_rate_max=0.05,
        obs_internal_error_rate_max=0.01,
        obs_answer_p95_ms_max=25000,
        obs_avg_iterations_max=4.0,
        obs_citation_filtered_avg_max=1.0,
        obs_fallback_avg_max=0.3,
        obs_queue_backlog_max=100,
    )
    healthy = {
        "document_failure_rate": 0.01,
        "internal_error_rate": 0.0,
        "answer_p95_ms": 1000,
        "average_iterations": 2.0,
        "citation_filtered_avg": 0.2,
        "fallback_avg": 0.1,
        "rate_limit_events": 0,
        "queue_backlog": 10,
    }
    assert observability_service.evaluate_alerts(healthy, settings) == []

    unhealthy = dict(healthy)
    unhealthy.update(
        document_failure_rate=0.2,
        internal_error_rate=0.05,
        answer_p95_ms=30000,
        queue_backlog=200,
    )
    alerts = observability_service.evaluate_alerts(unhealthy, settings)
    rules = {item["rule"] for item in alerts}
    assert {
        "document_failure_rate_high",
        "agent_internal_error_rate_high",
        "answer_p95_timeout",
        "queue_backlog_high",
    }.issubset(rules)
