"""Redis 异步客户端。

键设计规范见 prd/04-data-model.md §7：全部键必须设置 TTL。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from redis.asyncio import Redis

_client: Redis | None = None


def init_redis(url: str) -> None:
    """创建 Redis 客户端。在应用启动时调用一次。"""
    global _client
    _client = Redis.from_url(
        url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
    )


async def close_redis() -> None:
    """关闭客户端。在应用关闭时调用。"""
    global _client
    if _client is not None:
        await _client.aclose()
    _client = None


def get_redis() -> Redis:
    """获取 Redis 客户端。"""
    if _client is None:
        raise RuntimeError("Redis 未初始化，请先调用 init_redis()")
    return _client


async def check_redis() -> bool:
    """连通性探测，用于健康检查。"""
    if _client is None:
        return False
    try:
        await _client.ping()
        return True
    except Exception:
        return False


def client_state() -> dict[str, Any]:
    """客户端状态快照。"""
    if _client is None:
        return {"initialized": False}
    return {"initialized": True}


# ---------------- 常用键构造（prd/04-data-model.md §7.1） ----------------
def key_doc_task(document_id: str) -> str:
    return f"doc:task:{document_id}"


def key_doc_lock(document_id: str) -> str:
    return f"doc:lock:{document_id}"


def key_embedding_cache(
    query: str,
    *,
    embedding_model: str,
    embedding_base_url: str,
    embedding_dim: int,
) -> str:
    import hashlib

    identity = f"{embedding_model}|{embedding_base_url}|{embedding_dim}|{query}"
    return f"emb:q:{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"


def key_rate_limit(scope: str, user_id: str, minute: int) -> str:
    return f"rate:{scope}:{user_id}:{minute}"


def key_reconcile_cursor() -> str:
    return "obs:reconcile:cursor"


def key_cleanup_cursor() -> str:
    return "obs:cleanup:cursor"


def key_session_lock(session_id: str) -> str:
    return f"sess:lock:{session_id}"


def key_sse_events(agent_run_id: str) -> str:
    return f"ask:events:{agent_run_id}"


def key_sse_events_seq(agent_run_id: str) -> str:
    return f"ask:events:{agent_run_id}:seq"


def key_sse_terminal(agent_run_id: str) -> str:
    return f"ask:events:{agent_run_id}:terminal"


CANCEL_CHANNEL = "ask:cancel"


def key_cancel_request(agent_run_id: str) -> str:
    """问答取消标记；带 TTL，避免长期残留。"""
    return f"ask:cancel:{agent_run_id}"


# ---------------- 任务队列（M1 文档入库） ----------------
def key_ingest_queue() -> str:
    return "queue:ingest"


def key_purge_queue() -> str:
    return "queue:purge"


def key_doc_retry(document_id: str) -> str:
    return f"doc:retry:{document_id}"


async def enqueue_ingest(document_id: str) -> None:
    """投递入库任务（API-2 上传成功后调用）。"""
    await get_redis().rpush(key_ingest_queue(), document_id)


async def enqueue_purge(document_id: str) -> None:
    """投递物理清理任务（API-5 软删成功后调用）。"""
    await get_redis().rpush(key_purge_queue(), document_id)


async def pop_task(queues: Sequence[str], timeout: int = 5) -> tuple[str, str] | None:
    """阻塞弹出任务，返回 (队列名, document_id)；超时返回 None。

    BLPOP 的服务端阻塞时间必须小于客户端 socket_timeout——redis-py 不会为阻塞命令
    延长 socket 超时，否则空闲时连接先被客户端断开并抛 TimeoutError。无 socket_timeout
    配置时保持调用方传入的 timeout。
    """
    client = get_redis()
    socket_timeout = client.connection_pool.connection_kwargs.get("socket_timeout")
    if socket_timeout is not None:
        timeout = min(timeout, max(1, int(socket_timeout) - 1))
    result = await client.blpop(list(queues), timeout=timeout)
    if result is None:
        return None
    queue_name, document_id = result
    return queue_name, document_id


async def set_doc_task(document_id: str, payload: dict[str, Any], ttl_seconds: int) -> None:
    """写入任务状态快照（API-3 快路径数据源），统一带 TTL。"""
    await get_redis().set(
        key_doc_task(document_id), json.dumps(payload, ensure_ascii=False), ex=ttl_seconds
    )


async def get_doc_task(document_id: str) -> dict[str, Any] | None:
    """读取任务状态快照；不存在或损坏时返回 None（回退 PostgreSQL）。"""
    raw = await get_redis().get(key_doc_task(document_id))
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


async def delete_doc_task(document_id: str) -> None:
    """删除任务状态快照（软删后立即使 API-3 回退 PostgreSQL，避免查到已删文档）。"""
    await get_redis().delete(key_doc_task(document_id))


async def get_reconcile_cursor() -> str | None:
    """读取对账批次游标。"""
    return await get_redis().get(key_reconcile_cursor())


async def set_reconcile_cursor(document_id: str | None, ttl_seconds: int = 604800) -> None:
    """保存对账批次游标；传 None 时清除，使下一轮从头开始。"""
    if document_id is None:
        await get_redis().delete(key_reconcile_cursor())
        return
    await get_redis().set(key_reconcile_cursor(), document_id, ex=ttl_seconds)


async def get_cleanup_cursor() -> str | None:
    """读取软删清理批次游标。"""
    return await get_redis().get(key_cleanup_cursor())


async def set_cleanup_cursor(document_id: str | None, ttl_seconds: int = 604800) -> None:
    """保存软删清理批次游标；传 None 时从头开始。"""
    if document_id is None:
        await get_redis().delete(key_cleanup_cursor())
        return
    await get_redis().set(key_cleanup_cursor(), document_id, ex=ttl_seconds)


async def acquire_doc_lock(document_id: str, ttl_seconds: int = 600) -> bool:
    """获取文档处理幂等锁（prd/04 §7.1 doc:lock:{id}），已被持有返回 False。"""
    return bool(await get_redis().set(key_doc_lock(document_id), "1", nx=True, ex=ttl_seconds))


async def release_doc_lock(document_id: str) -> None:
    await get_redis().delete(key_doc_lock(document_id))


_SESSION_LOCK_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


async def acquire_session_lock(session_id: str, ttl_seconds: int = 180) -> str | None:
    """获取会话锁；成功返回 owner token，已被持有返回 None。"""
    token = str(uuid.uuid4())
    acquired = await get_redis().set(key_session_lock(session_id), token, nx=True, ex=ttl_seconds)
    return token if acquired else None


async def release_session_lock(session_id: str, token: str) -> bool:
    """仅释放本请求持有的锁，避免误删后续请求的租约。"""
    released = await get_redis().eval(
        _SESSION_LOCK_RELEASE_SCRIPT, 1, key_session_lock(session_id), token
    )
    return bool(released)


async def next_retry_count(document_id: str, ttl_seconds: int = 86400) -> int:
    """重试计数自增并返回（worker 有限重试）。"""
    client = get_redis()
    count = int(await client.incr(key_doc_retry(document_id)))
    await client.expire(key_doc_retry(document_id), ttl_seconds)
    return count


async def clear_retry_count(document_id: str) -> None:
    await get_redis().delete(key_doc_retry(document_id))
