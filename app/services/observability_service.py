"""M5 观测指标与告警。

不引入新的监控依赖：指标以结构化日志输出，告警由日志平台按 event=alert 聚合。
禁止记录文档正文、问题原文、密钥与完整 token。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from app.core.config import Settings
from app.core.logging import get_logger, safe_extra
from app.db import postgres
from app.db import redis as redis_db
from app.models.agent import AgentRun
from app.models.document import Document

logger = get_logger(__name__)


def emit_metric(name: str, **fields: Any) -> None:
    """输出单条指标事件。"""
    logger.info("metric %s", name, extra=safe_extra(event="metric", metric=name, **fields))


def emit_alert(rule: str, severity: str, **fields: Any) -> None:
    """输出告警事件；P1 用 ERROR，其余用 WARNING。"""
    level = logging.ERROR if severity == "P1" else logging.WARNING
    logger.log(
        level,
        "alert %s",
        rule,
        extra=safe_extra(event="alert", alert_rule=rule, severity=severity, **fields),
    )


def emit_agent_run_metric(
    *,
    agent_run_id: str,
    status: str,
    stop_reason: str | None,
    duration_ms: int | None,
    iteration_count: int,
    citation_filtered_count: int,
    fallback_count: int,
    token_used: int | None = None,
) -> None:
    """汇总调研运行指标；字段均来自落库数据，不包含问题文本。"""
    emit_metric(
        "agent_run_completed",
        agent_run_id=agent_run_id,
        status=status,
        stop_reason=stop_reason,
        duration_ms=duration_ms or 0,
        iteration_count=iteration_count,
        citation_filtered_count=citation_filtered_count,
        fallback_count=fallback_count,
        token_used=token_used or 0,
    )
    if status == "failed" and stop_reason == "internal_error":
        emit_alert(
            "agent_internal_error",
            "P1",
            agent_run_id=agent_run_id,
            stop_reason=stop_reason,
        )


def emit_agent_run_cancelled(*, agent_run_id: str) -> None:
    """客户端主动取消：记录独立指标，不按内部错误告警。"""
    emit_metric("agent_run_cancelled", agent_run_id=agent_run_id)


def _percentile(values: Sequence[int], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower))


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


async def _queue_backlog() -> int:
    try:
        client = redis_db.get_redis()
        ingest = await client.llen(redis_db.key_ingest_queue())
        purge = await client.llen(redis_db.key_purge_queue())
        return int(ingest) + int(purge)
    except Exception:  # noqa: BLE001  Redis 不可用不阻断观测
        return 0


async def collect_snapshot(
    settings: Settings,
    *,
    window_minutes: int = 5,
    p95_window_minutes: int = 15,
) -> dict[str, float | int]:
    """从 PG / Redis 聚合观测窗口快照。"""
    now = datetime.now(UTC)
    recent = now - timedelta(minutes=window_minutes)
    p95_since = now - timedelta(minutes=p95_window_minutes)

    async with postgres.session_scope() as session:
        doc_total = int(
            await session.scalar(
                select(func.count(Document.id)).where(Document.created_at >= recent)
            )
            or 0
        )
        doc_failed = int(
            await session.scalar(
                select(func.count(Document.id)).where(
                    Document.created_at >= recent,
                    Document.status == "failed",
                )
            )
            or 0
        )
        run_total = int(
            await session.scalar(
                select(func.count(AgentRun.id)).where(AgentRun.started_at >= recent)
            )
            or 0
        )
        run_internal = int(
            await session.scalar(
                select(func.count(AgentRun.id)).where(
                    AgentRun.started_at >= recent,
                    AgentRun.stop_reason == "internal_error",
                )
            )
            or 0
        )
        rows = (
            await session.execute(
                select(
                    AgentRun.duration_ms,
                    AgentRun.iteration_count,
                    AgentRun.citation_filtered_count,
                    AgentRun.fallback_count,
                ).where(
                    AgentRun.started_at >= p95_since,
                    AgentRun.status == "done",
                )
            )
        ).all()

    durations = [int(row[0]) for row in rows if row[0] is not None]
    return {
        "document_failure_rate": _ratio(doc_failed, doc_total),
        "internal_error_rate": _ratio(run_internal, run_total),
        "answer_p95_ms": _percentile(durations, 0.95),
        "average_iterations": (sum(int(row[1]) for row in rows) / len(rows) if rows else 0.0),
        "citation_filtered_avg": (sum(int(row[2]) for row in rows) / len(rows) if rows else 0.0),
        "fallback_avg": (sum(int(row[3]) for row in rows) / len(rows) if rows else 0.0),
        "queue_backlog": await _queue_backlog(),
        "rate_limit_events": 0,
        "reconcile_interval_seconds": settings.obs_reconcile_interval_seconds,
    }


def evaluate_alerts(snapshot: dict[str, float | int], settings: Settings) -> list[dict[str, Any]]:
    """按 prd/06 §5.2 判断告警。"""

    def alert(rule: str, severity: str, message: str) -> dict[str, Any]:
        return {"rule": rule, "severity": severity, "message": message, "snapshot": snapshot}

    alerts: list[dict[str, Any]] = []
    if snapshot["document_failure_rate"] > settings.obs_document_failure_rate_max:
        alerts.append(alert("document_failure_rate_high", "P1", "文档失败率过高"))
    if snapshot["internal_error_rate"] > settings.obs_internal_error_rate_max:
        alerts.append(alert("agent_internal_error_rate_high", "P1", "智能体内部错误率过高"))
    if snapshot["answer_p95_ms"] > settings.obs_answer_p95_ms_max:
        alerts.append(alert("answer_p95_timeout", "P2", "答案 P95 超时"))
    if snapshot["average_iterations"] > settings.obs_avg_iterations_max:
        alerts.append(alert("average_iterations_high", "P2", "平均轮次异常"))
    if snapshot["citation_filtered_avg"] > settings.obs_citation_filtered_avg_max:
        alerts.append(alert("citation_filtered_high", "P2", "引用剔除率异常"))
    if snapshot["fallback_avg"] > settings.obs_fallback_avg_max:
        alerts.append(alert("fallback_high", "P2", "结构化输出降级次数异常"))
    # rate_limit_frequent 延期至 M6：当前没有真实限流事件 producer，
    # snapshot 中的 rate_limit_events 仅保留字段兼容，不参与告警判断。
    if snapshot["queue_backlog"] > settings.obs_queue_backlog_max:
        alerts.append(alert("queue_backlog_high", "P2", "入库队列积压"))
    return alerts


def emit_alerts(alerts: Sequence[dict[str, Any]]) -> None:
    """输出告警事件。"""
    for item in alerts:
        emit_alert(
            str(item["rule"]),
            str(item["severity"]),
            message=item["message"],
        )
