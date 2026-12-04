"""检索服务。

职责：查询向量化 → Qdrant 单次检索 → 命中结果归一化。

约束见 prd/03-agent-design.md §6.1 / §6.2：
    - user_id 过滤必须无条件附加（AG-1.2）
    - 检索与入库使用同一 Embedding 模型（避免维度/语义不一致）
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.core.config import Settings, get_settings
from app.core.errors import ERR_LLM_UNAVAILABLE, ERR_VECTORDB_UNAVAILABLE, ApiError
from app.core.logging import get_logger, safe_extra
from app.db import redis as redis_db
from app.services import qdrant_service
from app.services.embedding_service import embed_texts

logger = get_logger(__name__)


def _query_cache_key(query: str, settings: Settings) -> str:
    return redis_db.key_embedding_cache(
        query,
        embedding_model=settings.embedding_model,
        embedding_base_url=settings.resolved_embedding_base_url,
        embedding_dim=settings.embedding_dim,
    )


@dataclass(frozen=True)
class RetrievedChunk:
    """归一化后的检索命中，供答案生成与引用构造复用。"""

    chunk_id: str
    document_id: str
    content: str
    score: float
    chunk_index: int | None = None
    page: int | None = None
    section: str | None = None
    title: str | None = None
    source: Literal["vector", "neighbor"] = "vector"


@dataclass(frozen=True)
class NeighborAnchor:
    """相邻分片补召的锚点，来自已检出的命中分片。"""

    chunk_id: str
    document_id: str
    chunk_index: int
    score: float = 0.0


async def search(
    *,
    query: str,
    user_id: str,
    document_ids: list[str] | None = None,
    top_k: int = 10,
    score_threshold: float | None = None,
    settings: Settings | None = None,
) -> list[RetrievedChunk]:
    """执行单次检索；返回按分数降序排列的命中切片。"""
    s = settings or get_settings()
    query_filter = qdrant_service.build_filter(user_id, document_ids)

    try:
        cached = None
        try:
            raw = await redis_db.get_redis().get(_query_cache_key(query, s))
            if raw:
                candidate = json.loads(raw)
                if isinstance(candidate, list) and candidate:
                    cached = [float(value) for value in candidate]
        except Exception:  # noqa: BLE001
            cached = None

        if cached is not None:
            vectors = [cached]
        else:
            vectors = await embed_texts([query], s)
            if vectors:
                try:
                    await redis_db.get_redis().set(
                        _query_cache_key(query, s),
                        json.dumps(vectors[0]),
                        ex=s.agent_embedding_cache_ttl_seconds,
                    )
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("查询向量化失败", extra=safe_extra(reason=type(exc).__name__))
        raise ApiError(
            ERR_LLM_UNAVAILABLE,
            "Embedding 服务不可用，请稍后重试",
            status=503,
            details={"stage": "embedding"},
        ) from exc

    if not vectors:
        return []

    try:
        points = await asyncio.to_thread(
            qdrant_service.query_points,
            s,
            vectors[0],
            query_filter,
            limit=top_k,
            score_threshold=score_threshold,
        )
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Qdrant 检索失败", extra=safe_extra(reason=type(exc).__name__))
        raise ApiError(
            ERR_VECTORDB_UNAVAILABLE,
            "向量检索服务不可用，请稍后重试",
            status=503,
            details={"stage": "retrieval"},
        ) from exc

    hits = [
        hit
        for point in points
        if (hit := _normalize_point(point, score=float(point.score), source="vector")) is not None
    ]
    return hits


def _normalize_point(point, *, score: float, source: Literal["vector", "neighbor"]):
    """把 Qdrant Point 归一化为检索命中；缺少必要 payload 时返回 None。"""
    payload = point.payload or {}
    document_id = str(payload.get("doc_id") or "")
    content = str(payload.get("content") or "")
    if not document_id or not content:
        return None

    raw_index = payload.get("chunk_index")
    try:
        chunk_index = int(raw_index) if raw_index is not None else None
    except (TypeError, ValueError):
        chunk_index = None

    return RetrievedChunk(
        chunk_id=str(point.id),
        document_id=document_id,
        content=content,
        score=score,
        chunk_index=chunk_index,
        page=payload.get("page"),
        section=payload.get("section"),
        title=payload.get("title"),
        source=source,
    )


async def fetch_neighbor_chunks(
    *,
    user_id: str,
    anchors: Sequence[NeighborAnchor],
    document_ids: Sequence[str] | None = None,
    exclude_ids: Sequence[str] | None = None,
    span: int = 1,
    max_chunks: int = 6,
    score_decay: float = 0.8,
    settings: Settings | None = None,
) -> list[RetrievedChunk]:
    """按文档内相邻位置补召分片；失败时降级为空结果，不阻断主问答。"""
    s = settings or get_settings()
    if max_chunks <= 0 or not anchors:
        return []

    allowed_docs = set(document_ids or [])
    seen_anchors: set[tuple[str, int]] = set()
    normalized: list[NeighborAnchor] = []
    for anchor in anchors:
        if anchor.chunk_index < 0:
            continue
        if allowed_docs and anchor.document_id not in allowed_docs:
            continue
        key = (anchor.document_id, anchor.chunk_index)
        if key in seen_anchors:
            continue
        seen_anchors.add(key)
        normalized.append(anchor)
        if len(normalized) >= s.agent_neighbor_max_anchors:
            break

    if not normalized:
        return []

    query_filter = qdrant_service.build_neighbor_scroll_filter(
        user_id,
        [(anchor.document_id, anchor.chunk_index) for anchor in normalized],
        document_ids=document_ids,
        span=span,
    )
    if query_filter is None:
        return []

    try:
        points = await asyncio.to_thread(
            qdrant_service.scroll_points,
            s,
            query_filter,
            limit=max(max_chunks * 2, len(normalized) * (span * 2 + 1)),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("相邻分片补召失败", extra=safe_extra(reason=type(exc).__name__))
        return []

    anchor_ids = {anchor.chunk_id for anchor in normalized}
    excluded_ids = set(exclude_ids or ())
    score_by_doc: dict[str, float] = {}
    for anchor in normalized:
        score_by_doc[anchor.document_id] = max(
            score_by_doc.get(anchor.document_id, 0.0), anchor.score
        )

    chunks: list[RetrievedChunk] = []
    seen_ids: set[str] = set()
    for point in points:
        payload = point.payload or {}
        doc_id = str(payload.get("doc_id") or "")
        chunk = _normalize_point(
            point,
            score=score_by_doc.get(doc_id, 0.0) * score_decay,
            source="neighbor",
        )
        if (
            chunk is None
            or chunk.chunk_id in anchor_ids
            or chunk.chunk_id in excluded_ids
            or chunk.chunk_id in seen_ids
        ):
            continue
        seen_ids.add(chunk.chunk_id)
        chunks.append(chunk)
        if len(chunks) >= max_chunks:
            break
    return chunks


__all__ = ["NeighborAnchor", "RetrievedChunk", "fetch_neighbor_chunks", "search"]
