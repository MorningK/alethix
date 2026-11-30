"""清理与一致性补偿 worker。

职责：
    - 修正超时未进入终态的文档
    - 清理软删文档的物理数据
    - 对账 PG chunks 与 Qdrant Point，差异则按文档重建
    - 聚合观测快照并输出告警

策略见 prd/04-data-model.md §5.2 / §5.3 与 prd/06-roadmap-and-risks.md §5。
"""

from __future__ import annotations

import argparse
import asyncio
import signal
from typing import Any

from app.core.config import Settings, get_settings
from app.core.logging import get_logger, safe_extra
from app.db import postgres
from app.db import redis as redis_db
from app.services import observability_service, qdrant_service, reconciliation_service

logger = get_logger(__name__)


async def reconcile() -> Any:
    """兼容旧调用入口：执行一次 PG/Qdrant 对账。"""
    return await reconciliation_service.reconcile_documents()


async def run_once(settings: Settings) -> None:
    """执行一轮清理、对账与观测。"""
    fixed = await reconciliation_service.fix_stalled_documents(
        timeout_seconds=settings.obs_stalled_document_timeout_seconds
    )
    cleaned = await reconciliation_service.cleanup_soft_deleted()
    result = await reconciliation_service.reconcile_documents(
        limit=settings.obs_reconcile_batch_size
    )
    snapshot = await observability_service.collect_snapshot(settings)
    alerts = observability_service.evaluate_alerts(snapshot, settings)
    observability_service.emit_alerts(alerts)
    logger.info(
        "清理与对账完成",
        extra=safe_extra(
            stalled_fixed=fixed,
            soft_deleted_cleaned=cleaned,
            reconcile_checked=result.checked,
            reconcile_mismatched=len(result.mismatched),
            alert_count=len(alerts),
        ),
    )


async def _close() -> None:
    for close in (redis_db.close_redis, postgres.close_postgres):
        try:
            await close()
        except Exception:  # noqa: BLE001
            pass
    qdrant_service.close_qdrant()


async def _amain(*, once: bool, interval: int, stop_event: asyncio.Event | None = None) -> None:
    settings = get_settings()
    postgres.init_postgres(settings)
    redis_db.init_redis(settings.redis_url)
    qdrant_service.init_qdrant(settings)
    stop = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # Windows 无 add_signal_handler
            signal.signal(sig, lambda *_: stop.set())

    try:
        while True:
            try:
                await run_once(settings)
            except Exception:  # noqa: BLE001  interval 模式容忍单轮失败
                if once:
                    raise
                logger.exception("清理与对账单轮失败，将在下一轮重试")
            if once:
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                break
            except TimeoutError:
                continue
    finally:
        await _close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="清理与一致性补偿 worker")
    parser.add_argument("--once", action="store_true", help="只执行一轮后退出")
    parser.add_argument(
        "--interval",
        type=int,
        default=None,
        help="循环执行间隔秒数；默认取配置 obs_reconcile_interval_seconds",
    )
    args = parser.parse_args(argv)
    interval = args.interval or get_settings().obs_reconcile_interval_seconds
    asyncio.run(_amain(once=args.once, interval=interval))


if __name__ == "__main__":
    main()
