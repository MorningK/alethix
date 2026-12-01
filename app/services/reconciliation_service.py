"""PG / Qdrant 一致性对账与补偿。

PG 为权威源；Qdrant 可由 PG 重建。对账按文档粒度执行，避免逐 chunk 查询。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from app.core.config import Settings, get_settings
from app.core.logging import get_logger, safe_extra
from app.db import postgres
from app.db import redis as redis_db
from app.models.document import Chunk, Document
from app.services import ingestion_service, observability_service, qdrant_service

logger = get_logger(__name__)

_local_reconcile_cursor: str | None = None
_local_cleanup_cursor: str | None = None

CountFn = Callable[[str], Awaitable[int]]
QdrantCountFn = Callable[[str, str], Awaitable[int]]
RebuildFn = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class ReconcileResult:
    checked: int
    mismatched: list[str] = field(default_factory=list)
    rebuilt: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def _pg_chunk_count(document_id: str) -> int:
    async with postgres.session_scope() as session:
        value = await session.scalar(
            select(func.count(Chunk.id)).where(Chunk.document_id == document_id)
        )
    return int(value or 0)


async def _qdrant_point_count(settings: Settings, document_id: str, user_id: str) -> int:
    return await asyncio.to_thread(
        qdrant_service.count_by_document_id, settings, user_id, document_id
    )


async def _load_reconcile_cursor() -> str | None:
    """读取批次游标；Redis 不可用时回退到进程内游标。"""
    global _local_reconcile_cursor
    try:
        value = await redis_db.get_reconcile_cursor()
        if value:
            _local_reconcile_cursor = value
    except Exception as exc:  # noqa: BLE001  Redis 不可用时仍可用本地游标轮换
        logger.warning("读取对账游标失败：%s", exc)
    return _local_reconcile_cursor


async def _save_reconcile_cursor(document_id: str | None) -> None:
    """保存批次游标；None 表示下一轮从头开始。"""
    global _local_reconcile_cursor
    _local_reconcile_cursor = document_id
    try:
        await redis_db.set_reconcile_cursor(document_id)
    except Exception as exc:  # noqa: BLE001  Redis 不可用不阻断对账主流程
        logger.warning("写入对账游标失败：%s", exc)


async def _load_cleanup_cursor() -> str | None:
    """读取软删清理游标；Redis 不可用时回退到进程内游标。"""
    global _local_cleanup_cursor
    try:
        value = await redis_db.get_cleanup_cursor()
        if value:
            _local_cleanup_cursor = value
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取软删清理游标失败：%s", exc)
    return _local_cleanup_cursor


async def _save_cleanup_cursor(document_id: str | None) -> None:
    """保存软删清理游标；None 表示下一轮从头开始。"""
    global _local_cleanup_cursor
    _local_cleanup_cursor = document_id
    try:
        await redis_db.set_cleanup_cursor(document_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("写入软删清理游标失败：%s", exc)


async def reconcile_documents(
    *,
    settings: Settings | None = None,
    limit: int | None = None,
    rebuild: bool = True,
    count_pg: CountFn | None = None,
    count_qdrant: QdrantCountFn | None = None,
    rebuild_document: RebuildFn | None = None,
) -> ReconcileResult:
    """比较 ready 文档的 PG 切片数与 Qdrant Point 数，差异则重建。"""
    settings = settings or get_settings()
    cursor = await _load_reconcile_cursor()
    statement = select(Document.id, Document.user_id).where(
        Document.status == "ready",
        Document.deleted_at.is_(None),
    )
    if cursor:
        statement = statement.where(Document.id > cursor)
    statement = statement.order_by(Document.id.asc())
    if limit is not None:
        statement = statement.limit(max(0, limit))
    async with postgres.session_scope() as session:
        documents = [(str(row[0]), str(row[1])) for row in (await session.execute(statement)).all()]

    pg_counter = count_pg or _pg_chunk_count
    qdrant_counter = count_qdrant or (
        lambda document_id, user_id: _qdrant_point_count(settings, document_id, user_id)
    )
    rebuilder = rebuild_document or (
        lambda document_id: ingestion_service.rebuild_document(document_id, settings=settings)
    )

    result = ReconcileResult(checked=len(documents))
    for document_id, user_id in documents:
        try:
            pg_count = await pg_counter(document_id)
            qdrant_count = await qdrant_counter(document_id, user_id)
            if pg_count == qdrant_count:
                continue
            result.mismatched.append(document_id)
            logger.warning(
                "文档向量对账发现差异",
                extra=safe_extra(
                    document_id=document_id,
                    pg_chunk_count=pg_count,
                    qdrant_point_count=qdrant_count,
                ),
            )
            if rebuild:
                await rebuilder(document_id)
                result.rebuilt.append(document_id)
        except Exception as exc:  # noqa: BLE001  单文档失败不阻断整批
            result.errors.append(document_id)
            logger.error(
                "文档对账补偿失败：%s",
                exc,
                extra=safe_extra(document_id=document_id),
            )

    await _save_reconcile_cursor(documents[-1][0] if documents else None)
    observability_service.emit_metric(
        "reconcile_completed",
        checked=result.checked,
        mismatched=len(result.mismatched),
        rebuilt=len(result.rebuilt),
        errors=len(result.errors),
    )
    if result.mismatched or result.errors:
        observability_service.emit_alert(
            "pg_qdrant_mismatch",
            "P2",
            message="PG/Qdrant 对账发现差异",
            checked=result.checked,
            mismatched=len(result.mismatched),
            rebuilt=len(result.rebuilt),
            errors=len(result.errors),
        )
    return result


async def cleanup_soft_deleted(
    *, limit: int = 100, purge: Callable[[str], Awaitable[None]] | None = None
) -> int:
    """提交软删文档的物理清理任务；游标轮换避免失败 tombstone 阻塞后续文档。"""
    cursor = await _load_cleanup_cursor()

    def select_batch(after: str | None) -> Any:
        statement = select(Document.id).where(Document.deleted_at.is_not(None))
        if after:
            statement = statement.where(Document.id > after)
        return statement.order_by(Document.id.asc()).limit(limit)

    async with postgres.session_scope() as session:
        rows = (await session.execute(select_batch(cursor))).all()
        if not rows and cursor:
            await _save_cleanup_cursor(None)
            rows = (await session.execute(select_batch(None))).all()
    document_ids = [str(row[0]) for row in rows]
    purger = purge or ingestion_service.purge_document
    cleaned = 0
    for document_id in document_ids:
        try:
            await purger(document_id)
            cleaned += 1
        except Exception as exc:  # noqa: BLE001
            logger.error("软删文档清理失败：%s", exc, extra=safe_extra(document_id=document_id))
    if document_ids:
        await _save_cleanup_cursor(document_ids[-1])
    if cleaned:
        observability_service.emit_metric("soft_deleted_cleaned", count=cleaned)
    return cleaned


async def fix_stalled_documents(
    *, timeout_seconds: int = 3600, limit: int = 100, now: Any | None = None
) -> int:
    """将超时未进入终态的文档标记为 failed，避免队列悬挂。"""
    current = now or datetime.now(UTC)
    threshold = current - timedelta(seconds=timeout_seconds)
    async with postgres.session_scope() as session:
        rows = (
            await session.execute(
                select(Document.id)
                .where(
                    Document.status.in_(["uploaded", "parsing", "chunking", "embedding"]),
                    Document.updated_at < threshold,
                )
                .order_by(Document.id.asc())
                .limit(limit)
            )
        ).all()
        document_ids = [str(row[0]) for row in rows]
        if not document_ids:
            return 0
        result = await session.execute(
            update(Document)
            .where(
                Document.id.in_(document_ids),
                Document.status.in_(["uploaded", "parsing", "chunking", "embedding"]),
                Document.updated_at < threshold,
            )
            .values(
                status="failed",
                error_code="4001004",
                error_message="文档处理超时",
                updated_at=current,
            )
        )
        await session.commit()
    fixed = int(result.rowcount or 0)
    if fixed:
        for document_id in document_ids:
            try:
                await redis_db.delete_doc_task(document_id)
            except Exception as exc:  # noqa: BLE001  PG 为权威源，缓存过期后自然恢复
                logger.warning(
                    "超时文档状态缓存清理失败：%s",
                    exc,
                    extra=safe_extra(document_id=document_id),
                )
        observability_service.emit_metric("stalled_documents_fixed", count=fixed)
    return fixed
