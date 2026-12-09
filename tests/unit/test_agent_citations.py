"""引用白名单与原文重建测试。"""

from __future__ import annotations

from types import SimpleNamespace

from app.agents.nodes import _build_quote_hints
from app.core.config import Settings
from app.services.citation_service import build_citations
from app.services.retrieval_service import RetrievedChunk


def test_citation_uses_original_content_and_filters_fake_ids():
    settings = Settings(_env_file=None, citation_quote_chars=50)
    hits = [
        RetrievedChunk(
            chunk_id="chunk-1",
            document_id="doc-1",
            content="合规风险原文" * 20,
            score=0.9,
            page=3,
            section="风险",
            title="报告.pdf",
        )
    ]

    citations, filtered = build_citations(
        hits,
        {"doc-1": "报告.pdf"},
        ["chunk-1", "fake-chunk"],
        settings=settings,
    )

    assert filtered == 1
    assert len(citations) == 1
    assert citations[0].quote.startswith("合规风险原文")
    assert citations[0].quote.endswith("…")
    assert citations[0].filename == "报告.pdf"
    assert citations[0].page == 3


def test_citation_uses_hint_window_when_quote_matches_middle_of_chunk():
    settings = Settings(_env_file=None, citation_quote_chars=40)
    content = f"{'开头段落。' * 12}关键结论在中部。{'结尾段落。' * 12}"
    hits = [RetrievedChunk(chunk_id="chunk-1", document_id="doc-1", content=content, score=0.9)]

    citations, _ = build_citations(
        hits,
        {},
        ["chunk-1"],
        settings=settings,
        quote_hints={"chunk-1": "关键结论在中部。"},
    )

    quote = citations[0].quote
    assert "关键结论在中部。" in quote
    assert quote.rstrip("…") in content
    assert len(quote.rstrip("…")) <= 40
    assert quote.endswith("…")


def test_citation_falls_back_to_head_when_hint_is_not_found():
    settings = Settings(_env_file=None, citation_quote_chars=40)
    content = "开头内容。" * 20
    hits = [RetrievedChunk(chunk_id="chunk-1", document_id="doc-1", content=content, score=0.9)]

    citations, _ = build_citations(
        hits,
        {},
        ["chunk-1"],
        settings=settings,
        quote_hints={"chunk-1": "不存在的摘录"},
    )

    assert citations[0].quote.startswith("开头内容。")
    assert citations[0].quote.endswith("…")


def test_no_declared_ids_falls_back_to_all_hits():
    settings = Settings(_env_file=None)
    hits = [
        RetrievedChunk(chunk_id="a", document_id="doc-1", content="A", score=0.8),
        RetrievedChunk(chunk_id="b", document_id="doc-1", content="B", score=0.7),
    ]
    citations, filtered = build_citations(hits, {}, [], settings=settings)
    assert [item.chunk_id for item in citations] == ["a", "b"]
    assert filtered == 0


def test_quote_hints_keep_first_occurrence():
    """同一 chunk_id 多次声明时，quote 与去重顺序一致，取首次出现。"""
    citations = [
        SimpleNamespace(chunk_id="chunk-1", quote="第一句"),
        SimpleNamespace(chunk_id="chunk-2", quote="另一句"),
        SimpleNamespace(chunk_id="chunk-1", quote="第二句"),
    ]

    hints = _build_quote_hints(citations, ["chunk-1", "chunk-2"])

    assert hints == {"chunk-1": "第一句", "chunk-2": "另一句"}
