"""问答取消信号：Redis 跨 worker 广播 + 进程内运行任务注册表。

取消请求可能落到与运行任务不同的 worker，因此用 Redis 标记 + Pub/Sub 传递信号；
每个 worker 只取消自己进程内注册的任务。Redis 不可用时降级为进程内取消。
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger, safe_extra
from app.db import redis as redis_db

logger = get_logger(__name__)


class RunCancelService:
    """跨 worker 的取消信号服务；任务注册表仅保存本进程内的 asyncio.Task。"""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._local_requests: set[str] = set()
        self._cancelling: set[str] = set()
        self._listener_task: asyncio.Task[None] | None = None
        self._degraded = False
        self._ttl_seconds = get_settings().sse_event_ttl_seconds

    def register_task(self, agent_run_id: str, task: asyncio.Task[Any]) -> None:
        self._tasks[agent_run_id] = task

    def unregister_task(self, agent_run_id: str) -> None:
        self._tasks.pop(agent_run_id, None)

    def cancel_local(self, agent_run_id: str) -> bool:
        """取消本进程内运行的任务，返回是否找到正在运行的任务。"""
        task = self._tasks.get(agent_run_id)
        if task is None or task.done():
            return False
        if agent_run_id in self._cancelling:
            return True
        # 只取消一次：SSE 断连路径可能随后再次触发取消，避免打断取消分支的落库。
        self._cancelling.add(agent_run_id)
        task.cancel()
        return True

    def is_cancelling(self, agent_run_id: str) -> bool:
        return agent_run_id in self._cancelling

    async def request_cancel(self, agent_run_id: str) -> None:
        """写入取消标记并广播；同时立即取消本进程任务。"""
        self._local_requests.add(agent_run_id)
        try:
            client = redis_db.get_redis()
            await client.set(redis_db.key_cancel_request(agent_run_id), "1", ex=self._ttl_seconds)
            await client.publish(redis_db.CANCEL_CHANNEL, agent_run_id)
        except Exception as exc:  # noqa: BLE001
            if not self._degraded:
                logger.warning(
                    "取消信号广播失败，降级为进程内取消",
                    extra=safe_extra(reason=type(exc).__name__),
                )
            self._degraded = True
        self.cancel_local(agent_run_id)

    async def is_requested(self, agent_run_id: str) -> bool:
        if agent_run_id in self._local_requests:
            return True
        if self._degraded:
            return False
        try:
            exists = await redis_db.get_redis().exists(redis_db.key_cancel_request(agent_run_id))
        except Exception as exc:  # noqa: BLE001
            if not self._degraded:
                logger.warning(
                    "读取取消标记失败，降级为进程内取消",
                    extra=safe_extra(reason=type(exc).__name__),
                )
            self._degraded = True
            return False
        return bool(exists)

    async def clear_request(self, agent_run_id: str) -> None:
        self._local_requests.discard(agent_run_id)
        self._cancelling.discard(agent_run_id)
        if self._degraded:
            return
        try:
            await redis_db.get_redis().delete(redis_db.key_cancel_request(agent_run_id))
        except Exception as exc:  # noqa: BLE001
            if not self._degraded:
                logger.warning(
                    "清理取消标记失败",
                    extra=safe_extra(reason=type(exc).__name__),
                )
            self._degraded = True

    async def start(self) -> None:
        """启动每个 worker 的 Pub/Sub 监听；测试环境或 Redis 未初始化时降级。"""
        if self._listener_task is not None and not self._listener_task.done():
            return
        settings = get_settings()
        if settings.app_env == "test" or not redis_db.client_state()["initialized"]:
            self._degraded = True
            return
        self._listener_task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._listener_task is None:
            return
        self._listener_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await self._listener_task
        self._listener_task = None

    async def _listen(self) -> None:
        pubsub: Any = None
        while True:
            try:
                pubsub = redis_db.get_redis().pubsub()
                await pubsub.subscribe(redis_db.CANCEL_CHANNEL)
                self._degraded = False
                while True:
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if not message or message.get("type") != "message":
                        continue
                    data = message.get("data")
                    agent_run_id = data.decode() if isinstance(data, bytes) else str(data)
                    if self.cancel_local(agent_run_id):
                        logger.info(
                            "收到跨 worker 取消信号",
                            extra=safe_extra(agent_run_id=agent_run_id),
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if not self._degraded:
                    logger.warning(
                        "取消信号监听中断，稍后重试",
                        extra=safe_extra(reason=type(exc).__name__),
                    )
                self._degraded = True
                await asyncio.sleep(1)
            finally:
                if pubsub is not None:
                    with suppress(Exception):
                        await pubsub.aclose()
                    pubsub = None


_cancel_service: RunCancelService | None = None


def get_cancel_service() -> RunCancelService:
    global _cancel_service
    if _cancel_service is None:
        _cancel_service = RunCancelService()
    return _cancel_service


def set_cancel_service(service: RunCancelService | None) -> None:
    """供测试注入假服务。"""
    global _cancel_service
    _cancel_service = service
