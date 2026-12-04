"""检索服务单测：过滤条件、命中归一化与异常映射。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.core.errors import ERR_LLM_UNAVAILABLE, ERR_VECTORDB_UNAVAILABLE, ApiError
from app.services import qdrant_service, retrieval_service
from app.services.retrieval_service import NeighborAnchor

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
DOC_ID = "3a71b0c2-5e6f-4a8b-9c1d-2e3f4a5b6c7d"
CHUNK_ID = "b1e2d3c4-5f6a-7b8c-9d0e-1f2a3b4c5d6e"


def _settings() -> Settings:
    return Settings(embedding_dim=3, agent_top_k_per_query=5, agent_score_threshold=0.35)


def _point() -> SimpleNamespace:
    return SimpleNamespace(
        id=CHUNK_ID,
        score=0.82,
        payload={
            "user_id": USER_ID,
            "doc_id": DOC_ID,
            "content": "数据合规风险需要重点关注。",
            "chunk_index": 3,
            "page": 5,
            "section": "3.2 风险分析",
            "title": "AI 行业报告",
        },
    )


def _neighbor_point(chunk_id: str, index: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=chunk_id,
        score=0.0,
        payload={
            "user_id": USER_ID,
            "doc_id": DOC_ID,
            "content": "补充的风险等级说明。",
            "chunk_index": index,
        },
    )


async def test_search_builds_filter_and_normalizes_hits(monkeypatch):
    captured: dict = {}

    async def _embed(texts, settings=None):
        captured["texts"] = texts
        return [[0.1, 0.2, 0.3]]

    def _query(settings, vector, query_filter, **kwargs):
        captured["filter"] = query_filter
        captured["kwargs"] = kwargs
        return [_point()]

    monkeypatch.setattr(retrieval_service, "embed_texts", _embed)
    monkeypatch.setattr(qdrant_service, "query_points", _query)

    hits = await retrieval_service.search(
        query="风险有哪些",
        user_id=USER_ID,
        document_ids=[DOC_ID],
        top_k=5,
        score_threshold=0.35,
        settings=_settings(),
    )

    assert captured["texts"] == ["风险有哪些"]
    conditions = captured["filter"].must
    assert conditions[0].key == "user_id"
    assert conditions[0].match.value == USER_ID
    assert conditions[1].key == "doc_id"
    assert conditions[1].match.value == DOC_ID
    assert captured["kwargs"]["limit"] == 5
    assert len(hits) == 1
    assert hits[0].chunk_id == CHUNK_ID
    assert hits[0].document_id == DOC_ID
    assert hits[0].score == 0.82
    assert hits[0].page == 5


async def test_search_maps_embedding_failure(monkeypatch):
    async def _embed(texts, settings=None):
        raise RuntimeError("embedding down")

    monkeypatch.setattr(retrieval_service, "embed_texts", _embed)
    with pytest.raises(ApiError) as exc:
        await retrieval_service.search(query="风险", user_id=USER_ID, settings=_settings())
    assert exc.value.code == ERR_LLM_UNAVAILABLE
    assert exc.value.status == 503


async def test_search_maps_qdrant_failure(monkeypatch):
    async def _embed(texts, settings=None):
        return [[0.1, 0.2, 0.3]]

    def _query(*args, **kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(retrieval_service, "embed_texts", _embed)
    monkeypatch.setattr(qdrant_service, "query_points", _query)
    with pytest.raises(ApiError) as exc:
        await retrieval_service.search(query="风险", user_id=USER_ID, settings=_settings())
    assert exc.value.code == ERR_VECTORDB_UNAVAILABLE
    assert exc.value.status == 503


async def test_fetch_neighbor_chunks_filters_dedupes_and_decays(monkeypatch):
    captured: dict = {}

    def _scroll(settings, query_filter, *, limit):
        captured["filter"] = query_filter
        captured["limit"] = limit
        return [
            _point(),
            _neighbor_point("neighbor-1", 2),
            _neighbor_point("neighbor-1", 2),
            _neighbor_point("neighbor-2", 4),
        ]

    monkeypatch.setattr(qdrant_service, "scroll_points", _scroll)
    hits = await retrieval_service.fetch_neighbor_chunks(
        user_id=USER_ID,
        anchors=[
            NeighborAnchor(CHUNK_ID, DOC_ID, 3, 0.9),
            NeighborAnchor("duplicate-anchor", DOC_ID, 3, 0.7),
        ],
        document_ids=[DOC_ID],
        span=1,
        max_chunks=2,
        score_decay=0.8,
        settings=_settings(),
    )

    assert [hit.chunk_id for hit in hits] == ["neighbor-1", "neighbor-2"]
    assert all(hit.source == "neighbor" for hit in hits)
    assert hits[0].score == pytest.approx(0.72)
    assert captured["filter"].must[0].key == "user_id"
    assert captured["filter"].must[1].match.value == DOC_ID
    assert len(captured["filter"].should) == 1
    assert captured["limit"] == 4


async def test_fetch_neighbor_chunks_fails_open(monkeypatch):
    def _scroll(*args, **kwargs):
        raise RuntimeError("qdrant down")

    monkeypatch.setattr(qdrant_service, "scroll_points", _scroll)
    hits = await retrieval_service.fetch_neighbor_chunks(
        user_id=USER_ID,
        anchors=[NeighborAnchor(CHUNK_ID, DOC_ID, 3, 0.8)],
        settings=_settings(),
    )
    assert hits == []


async def test_fetch_neighbor_chunks_excludes_current_evidence(monkeypatch):
    def _scroll(*args, **kwargs):
        return [
            _point(),
            _neighbor_point("neighbor-1", 2),
            _neighbor_point("neighbor-2", 4),
        ]

    monkeypatch.setattr(qdrant_service, "scroll_points", _scroll)
    hits = await retrieval_service.fetch_neighbor_chunks(
        user_id=USER_ID,
        anchors=[NeighborAnchor(CHUNK_ID, DOC_ID, 3, 0.8)],
        exclude_ids=["neighbor-1"],
        max_chunks=1,
        settings=_settings(),
    )
    assert [hit.chunk_id for hit in hits] == ["neighbor-2"]
