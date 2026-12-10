"""LangGraph 节点契约测试（Fake LLM / Fake Retriever）。"""

from __future__ import annotations

import logging
from time import monotonic
from types import SimpleNamespace

from app.agents import nodes, runtime
from app.agents.schemas import (
    AnalyzeEvidenceOutput,
    FinalAnswerOutput,
    PlanQueriesOutput,
    SufficiencyDecision,
)
from app.agents.state import RetrievedChunk
from app.core.config import Settings
from app.services import citation_service
from app.services.retrieval_service import RetrievedChunk as ServiceHit

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
SESSION_ID = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
RUN_ID = "c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f"


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def _result(payload, *, tokens: int = 8, fallback: int = 0):
    return SimpleNamespace(
        payload=payload,
        token_used=tokens,
        fallback_count=fallback,
        prompt_tokens=tokens // 2,
        completion_tokens=tokens - tokens // 2,
    )


class FakeLLM:
    def __init__(self, *results) -> None:
        self.results = list(results)
        self.calls: list[str] = []

    async def __call__(self, schema, **kwargs):
        self.calls.append(schema.__name__)
        return self.results.pop(0)


async def _retrieve(**kwargs) -> list[ServiceHit]:
    return []


async def _no_tool_selection(**kwargs):
    return SimpleNamespace(
        payload=None,
        tool_calls=[],
        token_used=0,
        fallback_count=0,
        prompt_tokens=0,
        completion_tokens=0,
    )


async def _no_fetch_neighbors(**kwargs) -> list[ServiceHit]:
    return []


def _config(
    llm: FakeLLM,
    *,
    retrieve=_retrieve,
    settings=None,
    hits=None,
    call_with_tools=_no_tool_selection,
    fetch_neighbors=_no_fetch_neighbors,
) -> dict:
    deps = runtime.AgentDeps(
        settings=settings or _settings(),
        call_structured=llm,
        call_with_tools=call_with_tools,
        retrieve=retrieve,
        fetch_neighbors=fetch_neighbors,
        build_citations=citation_service.build_citations,
    )
    return {
        "configurable": {
            "agent_deps": deps,
            "metrics": {
                "fallback_count": 0,
                "llm_call_count": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "citation_filtered_count": 0,
                "hits_by_id": hits or {},
                "filename_map": {"doc-1": "报告.pdf"},
                "last_new_chunk_count": 0,
                "last_findings": [],
                "last_conflicts": [],
            },
        }
    }


def _state(**overrides) -> dict:
    base = dict(
        user_id=USER_ID,
        session_id=SESSION_ID,
        agent_run_id=RUN_ID,
        question="主要风险有哪些？",
        document_ids=["doc-1"],
        max_iterations=3,
        token_budget=60000,
        timeout_seconds=120,
        iteration=0,
        queries=[],
        searched_queries=[],
        retrieved_chunks=[],
        max_score=0.0,
        findings=[],
        used_chunk_ids=[],
        conflicts=[],
        missing_information="",
        next_queries=[],
        is_sufficient=False,
        no_new_evidence_rounds=0,
        neighbor_tool_calls=[],
        neighbor_call_count=0,
        neighbor_total_chunk_count=0,
        neighbor_chunk_count=0,
        neighbor_expanded_chunk_ids=[],
        neighbor_expand_requested=False,
        neighbor_empty_expansion_count=0,
        pending_decision=None,
        token_used=0,
        started_at=monotonic(),
        iterations=[],
        final_answer="",
        confidence="low",
        citations=[],
        stop_reason=None,
        status="planning",
    )
    base.update(overrides)
    return base


async def test_plan_queries_dedupes_and_counts_tokens():
    llm = FakeLLM(_result(PlanQueriesOutput(queries=[" 风险 ", "风险", "合规"])))
    config = _config(llm, settings=_settings(agent_max_queries_per_round=2))

    result = await nodes.plan_queries(_state(), config)

    assert result["iteration"] == 1
    assert result["queries"] == ["风险", "合规"]
    assert result["searched_queries"] == ["风险", "合规"]
    assert result["token_used"] == 8
    assert config["configurable"]["metrics"]["llm_call_count"] == 1


async def test_plan_queries_falls_back_to_original_question():
    llm = FakeLLM(_result(None))
    result = await nodes.plan_queries(_state(searched_queries=["主要风险有哪些？"]), _config(llm))
    assert result["stop_reason"] == "no_new_queries"
    assert result["queries"] == []


async def test_retrieve_documents_merges_by_chunk_id_and_detects_low_score():
    calls: list[str] = []

    async def _fake_retrieve(**kwargs) -> list[ServiceHit]:
        calls.append(kwargs["query"])
        return [
            ServiceHit(
                chunk_id="chunk-1",
                document_id="doc-1",
                content="风险A",
                score=0.2,
            ),
            ServiceHit(
                chunk_id="chunk-2",
                document_id="doc-1",
                content="风险B",
                score=0.6,
            ),
        ]

    llm = FakeLLM()
    config = _config(llm, retrieve=_fake_retrieve, settings=_settings(agent_score_threshold=0.35))
    result = await nodes.retrieve_documents(_state(queries=["风险", "合规"]), config)

    assert calls == ["风险", "合规"]
    assert result["max_score"] == 0.6
    assert len(result["retrieved_chunks"]) == 2
    assert result["stop_reason"] is None


async def test_retrieve_documents_sets_low_relevance():
    async def _low_score(**kwargs) -> list[ServiceHit]:
        return [ServiceHit(chunk_id="c1", document_id="doc-1", content="无关", score=0.1)]

    result = await nodes.retrieve_documents(
        _state(queries=["风险"]),
        _config(FakeLLM(), retrieve=_low_score, settings=_settings(agent_score_threshold=0.35)),
    )
    assert result["stop_reason"] == "low_relevance"


async def test_analyze_evidence_filters_fake_chunk_ids():
    llm = FakeLLM(
        _result(
            AnalyzeEvidenceOutput(
                findings=["第 3 页提到合规风险", "编造的发现"],
                used_chunk_ids=["chunk-1", "fake-chunk"],
                conflicts=["A 与 B 冲突"],
                reasoning="分析完成",
            )
        )
    )
    state = _state(
        iteration=1,
        searches=None,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="合规风险",
                score=0.8,
                filename="报告.pdf",
            )
        ],
    )
    result = await nodes.analyze_evidence(state, _config(llm))

    assert result["used_chunk_ids"] == ["chunk-1"]
    assert len(result["findings"]) == 2
    assert result["conflicts"] == ["A 与 B 冲突"]
    assert result["no_new_evidence_rounds"] == 0


async def test_analyze_evidence_counts_no_new_evidence():
    llm = FakeLLM(
        _result(AnalyzeEvidenceOutput(findings=[], used_chunk_ids=[], conflicts=[], reasoning=""))
    )
    state = _state(
        iteration=2,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1", chunk_id="chunk-1", content="X", score=0.8, filename="报告.pdf"
            )
        ],
        used_chunk_ids=["chunk-1"],
        findings=["已有发现"],
    )
    result = await nodes.analyze_evidence(state, _config(llm))
    assert result["no_new_evidence_rounds"] == 1


async def test_decide_next_step_skips_llm_after_pre_stop():
    llm = FakeLLM()
    state = _state(iteration=1, stop_reason="low_relevance", queries=["风险"])
    result = await nodes.decide_next_step(state, _config(llm))

    assert llm.calls == []
    assert result["iterations"][0].decision == "answer"
    assert result["stop_reason"] == "low_relevance"


async def test_decide_next_step_continues_when_insufficient():
    llm = FakeLLM(
        _result(
            SufficiencyDecision(
                is_sufficient=False,
                missing_information="缺少风险等级",
                new_queries=["风险等级"],
                reason="证据不足",
            )
        )
    )
    result = await nodes.decide_next_step(_state(iteration=1), _config(llm))
    assert result["iterations"][0].decision == "continue"
    assert result["next_queries"] == ["风险等级"]
    assert result["stop_reason"] is None


async def test_final_answer_filters_fake_citations():
    hit = ServiceHit(chunk_id="chunk-1", document_id="doc-1", content="合规风险原文", score=0.9)
    llm = FakeLLM(
        _result(
            FinalAnswerOutput(
                answer="存在合规风险 [chunk-1]",
                confidence="high",
                citations=[
                    {
                        "chunk_id": "chunk-1",
                        "document_id": "doc-1",
                        "filename": "报告.pdf",
                        "quote": "伪造",
                    },
                    {
                        "chunk_id": "fake",
                        "document_id": "doc-1",
                        "filename": "报告.pdf",
                        "quote": "伪造",
                    },
                ],
            )
        )
    )
    config = _config(
        llm,
        hits={"chunk-1": hit.__dict__},
    )
    config["configurable"]["metrics"]["filename_map"] = {"doc-1": "报告.pdf"}
    state = _state(used_chunk_ids=["chunk-1"], stop_reason="sufficient")

    result = await nodes.final_answer(state, config)

    assert len(result["citations"]) == 1
    assert result["citations"][0].quote == "合规风险原文"
    assert result["confidence"] == "high"
    assert config["configurable"]["metrics"]["citation_filtered_count"] == 1


async def test_final_answer_low_relevance_skips_llm():
    llm = FakeLLM()
    result = await nodes.final_answer(_state(stop_reason="low_relevance"), _config(llm))
    assert llm.calls == []
    assert result["confidence"] == "low"
    assert result["final_answer"] == nodes.LOW_RELEVANCE_ANSWER


async def test_final_answer_keeps_partial_answer_when_evidence_exists():
    hit = ServiceHit(chunk_id="chunk-1", document_id="doc-1", content="合规风险", score=0.9)
    llm = FakeLLM(
        _result(
            FinalAnswerOutput(
                answer="部分结论 [chunk-1]",
                confidence="high",
                citations=[{"chunk_id": "chunk-1", "document_id": "doc-1"}],
            )
        )
    )
    config = _config(llm, hits={hit.chunk_id: hit.__dict__})
    state = _state(
        stop_reason="low_relevance",
        findings=["第 3 页提到合规风险"],
        used_chunk_ids=["chunk-1"],
    )

    result = await nodes.final_answer(state, config)

    assert result["final_answer"] != nodes.LOW_RELEVANCE_ANSWER
    assert "部分结论" in result["final_answer"]
    assert result["confidence"] == "low"


async def test_final_answer_removes_unverifiable_uuid_markers():
    valid_id = "751f4bd8-05fc-47ee-b515-74d4d6615777"
    invalid_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    hit = ServiceHit(chunk_id=valid_id, document_id="doc-1", content="合规风险", score=0.9)
    llm = FakeLLM(
        _result(
            FinalAnswerOutput(
                answer=f"结论 [{invalid_id}] 与 [{valid_id}]",
                confidence="high",
                citations=[{"chunk_id": valid_id, "document_id": "doc-1"}],
            )
        )
    )
    config = _config(llm, hits={hit.chunk_id: hit.__dict__})

    result = await nodes.final_answer(
        _state(stop_reason="sufficient", used_chunk_ids=[valid_id]), config
    )

    assert invalid_id not in result["final_answer"]
    assert valid_id in result["final_answer"]
    assert result["confidence"] == "low"
    assert config["configurable"]["metrics"]["invalid_citation_marker_count"] == 1


async def test_final_answer_removes_unverifiable_prefixed_citation_markers():
    valid_id = "751f4bd8-05fc-47ee-b515-74d4d6615777"
    invalid_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    hit = ServiceHit(chunk_id=valid_id, document_id="doc-1", content="合规风险", score=0.9)
    llm = FakeLLM(
        _result(
            FinalAnswerOutput(
                answer=f"结论 [chunk_id: {invalid_id}] 与 [chunk_id: {valid_id}]",
                confidence="high",
                citations=[{"chunk_id": valid_id, "document_id": "doc-1"}],
            )
        )
    )
    config = _config(llm, hits={hit.chunk_id: hit.__dict__})

    result = await nodes.final_answer(
        _state(stop_reason="sufficient", used_chunk_ids=[valid_id]), config
    )

    assert f"[chunk_id: {invalid_id}]" not in result["final_answer"]
    assert f"[chunk_id: {valid_id}]" in result["final_answer"]
    assert result["confidence"] == "low"
    assert config["configurable"]["metrics"]["invalid_citation_marker_count"] == 1


async def test_final_answer_preserves_ordinary_bracketed_text():
    valid_id = "751f4bd8-05fc-47ee-b515-74d4d6615777"
    hit = ServiceHit(chunk_id=valid_id, document_id="doc-1", content="合规风险", score=0.9)
    llm = FakeLLM(
        _result(
            FinalAnswerOutput(
                answer=f"范围为 [0, 1]。[{valid_id}]",
                confidence="high",
                citations=[{"chunk_id": valid_id, "document_id": "doc-1"}],
            )
        )
    )
    config = _config(llm, hits={hit.chunk_id: hit.__dict__})

    result = await nodes.final_answer(
        _state(stop_reason="sufficient", used_chunk_ids=[valid_id]), config
    )

    assert "[0, 1]" in result["final_answer"]
    assert result["confidence"] == "high"
    assert "invalid_citation_marker_count" not in config["configurable"]["metrics"]


async def test_decide_next_step_records_score_and_missing_information():
    llm = FakeLLM(
        _result(
            SufficiencyDecision(
                is_sufficient=False,
                missing_information="缺少风险等级",
                new_queries=["风险等级"],
                reason="证据不足",
            )
        )
    )
    result = await nodes.decide_next_step(_state(iteration=1, max_score=0.8), _config(llm))
    record = result["iterations"][0]
    assert record.max_score == 0.8
    assert record.missing_information == "缺少风险等级"


async def test_select_neighbor_chunks_uses_llm_tool_call():
    calls: list[dict] = []

    async def _select(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            payload=None,
            tool_calls=[
                {
                    "name": "fetch_adjacent_chunks",
                    "args": {
                        "chunk_ids": ["chunk-1", "fake-chunk"],
                        "span": 3,
                        "reason": "只有结论没有依据",
                    },
                    "id": "call-1",
                }
            ],
            token_used=4,
            fallback_count=0,
            prompt_tokens=2,
            completion_tokens=2,
        )

    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ]
    )
    config = _config(
        FakeLLM(),
        call_with_tools=_select,
        settings=_settings(agent_neighbor_span=2, agent_neighbor_max_anchors=2),
    )

    result = await nodes.select_neighbor_chunks(state, config)

    assert calls[0]["fallback_schema"].__name__ == "NeighborToolSelection"
    assert result["neighbor_tool_calls"] == [
        {"chunk_ids": ["chunk-1"], "span": 2, "reason": "只有结论没有依据"}
    ]
    assert result["token_used"] == 4


async def test_select_neighbor_chunks_allows_calls_after_previous_calls():
    invoked = False

    async def _select(**kwargs):
        nonlocal invoked
        invoked = True
        return SimpleNamespace(
            payload=None,
            tool_calls=[
                {
                    "name": "fetch_adjacent_chunks",
                    "args": {"chunk_ids": ["chunk-1"], "span": 1, "reason": "缺依据"},
                    "id": "call-1",
                }
            ],
            token_used=0,
            fallback_count=0,
            prompt_tokens=0,
            completion_tokens=0,
        )

    state = _state(
        neighbor_call_count=2,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
    )
    config = _config(FakeLLM(), call_with_tools=_select)

    result = await nodes.select_neighbor_chunks(state, config)

    assert invoked is True
    assert result["neighbor_tool_calls"][0]["chunk_ids"] == ["chunk-1"]


async def test_select_neighbor_chunks_skips_when_chunk_budget_exhausted():
    invoked = False

    async def _select(**kwargs):
        nonlocal invoked
        invoked = True
        return SimpleNamespace(
            payload=None,
            tool_calls=[],
            token_used=0,
            fallback_count=0,
            prompt_tokens=0,
            completion_tokens=0,
        )

    state = _state(
        neighbor_total_chunk_count=6,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
    )
    config = _config(FakeLLM(), call_with_tools=_select)

    result = await nodes.select_neighbor_chunks(state, config)

    assert invoked is False
    assert result["neighbor_tool_calls"] == []


async def test_expand_neighbors_merges_evidence_and_records_metrics():
    captured: dict = {}

    async def _fetch(**kwargs):
        captured.update(kwargs)
        return [
            ServiceHit(
                chunk_id="chunk-2",
                document_id="doc-1",
                content="风险等级为高。",
                score=0.64,
                chunk_index=4,
                source="neighbor",
            )
        ]

    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
        neighbor_tool_calls=[{"chunk_ids": ["chunk-1"], "span": 1, "reason": "缺依据"}],
    )
    config = _config(
        FakeLLM(),
        fetch_neighbors=_fetch,
        settings=_settings(agent_max_evidence_per_round=5, agent_neighbor_max_chunks=6),
    )

    result = await nodes.expand_neighbors(state, config)

    assert captured["user_id"] == USER_ID
    assert captured["document_ids"] == ["doc-1"]
    assert [chunk.chunk_id for chunk in result["retrieved_chunks"]] == ["chunk-1", "chunk-2"]
    assert result["neighbor_chunk_count"] == 1
    assert result["neighbor_call_count"] == 1
    assert result["neighbor_total_chunk_count"] == 1
    assert result["neighbor_expanded_chunk_ids"] == ["chunk-1"]
    assert "chunk-2" in config["configurable"]["metrics"]["hits_by_id"]


async def test_account_accumulates_duration_and_logs_summary(caplog):
    caplog.set_level(logging.INFO, logger="app.agents.nodes")
    config = _config(FakeLLM())
    result = SimpleNamespace(
        token_used=8,
        fallback_count=1,
        prompt_tokens=5,
        completion_tokens=3,
        duration_ms=25,
    )

    token_used = nodes._account(result, _state(token_used=10), config, step="plan_queries")

    metrics = config["configurable"]["metrics"]
    assert token_used == 18
    assert metrics["llm_duration_ms"] == 25
    assert metrics["llm_call_count"] == 1
    record = next(item for item in caplog.records if item.getMessage() == "LLM 节点汇总")
    assert record.node == "plan_queries"
    assert record.step == "plan_queries"
    assert record.duration_ms == 25
    assert record.total_duration_ms == 25
    assert record.prompt_tokens == 5
    assert record.completion_tokens == 3
    assert record.token_used == 8
    assert record.fallback_count == 1
    assert record.llm_call_count == 1


async def test_decide_requests_neighbor_expand_and_defers_iteration():
    llm = FakeLLM(
        _result(
            SufficiencyDecision(
                is_sufficient=False,
                missing_information="只找到结论，缺少依据",
                new_queries=[],
                need_neighbor_expand=True,
                neighbor_reason="结论前的上下文被切断",
                reason="局部上下文不足",
            )
        )
    )
    state = _state(
        iteration=1,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
    )

    result = await nodes.decide_next_step(state, _config(llm))

    assert result["neighbor_expand_requested"] is True
    assert result["iterations"] == []
    assert result["stop_reason"] is None
    assert result["next_queries"] == []
    assert result["pending_decision"]["neighbor_reason"] == "结论前的上下文被切断"
    assert result["pending_decision"]["reason"] == "局部上下文不足"


async def test_decide_ignores_neighbor_request_without_candidates():
    llm = FakeLLM(
        _result(
            SufficiencyDecision(
                is_sufficient=False,
                missing_information="缺少依据",
                new_queries=[],
                need_neighbor_expand=True,
                neighbor_reason="上下文不足",
                reason="无候选可补召",
            )
        )
    )

    result = await nodes.decide_next_step(_state(iteration=1, retrieved_chunks=[]), _config(llm))

    assert result["neighbor_expand_requested"] is False
    assert len(result["iterations"]) == 1
    assert result["iterations"][0].decision == "continue"


async def test_decide_merges_pending_decision_into_final_record():
    llm = FakeLLM(
        _result(
            SufficiencyDecision(
                is_sufficient=False,
                missing_information="仍缺具体数据",
                new_queries=["补查"],
                need_neighbor_expand=False,
                reason="补召后仍不充分",
            )
        )
    )
    state = _state(
        iteration=1,
        pending_decision={
            "reason": "缺口在上下文",
            "missing_information": "缺少依据",
            "neighbor_reason": "结论前被切断",
        },
    )

    result = await nodes.decide_next_step(state, _config(llm))

    record = result["iterations"][0]
    assert result["neighbor_expand_requested"] is False
    assert result["pending_decision"] is None
    assert result["next_queries"] == ["补查"]
    assert "相邻分片补召后：补召后仍不充分" in record.reason
    assert "先前补召依据：结论前被切断" in record.reason
    assert record.missing_information == "仍缺具体数据"


async def test_select_neighbor_chunks_clears_expand_request():
    async def _select(**kwargs):
        return SimpleNamespace(
            payload=None,
            tool_calls=[
                {
                    "name": "fetch_adjacent_chunks",
                    "args": {"chunk_ids": ["chunk-1"], "span": 1, "reason": "补上下文"},
                    "id": "call-1",
                }
            ],
            token_used=0,
            fallback_count=0,
            prompt_tokens=0,
            completion_tokens=0,
        )

    state = _state(
        neighbor_expand_requested=True,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
    )

    result = await nodes.select_neighbor_chunks(state, _config(FakeLLM(), call_with_tools=_select))

    assert result["neighbor_expand_requested"] is False
    assert result["neighbor_tool_calls"][0]["chunk_ids"] == ["chunk-1"]


async def test_expand_neighbors_reserves_slots_and_accumulates_count():
    captured: dict = {}

    async def _fetch(**kwargs):
        captured.update(kwargs)
        captured["exclude_ids"] = set(kwargs["exclude_ids"])
        return [
            ServiceHit(
                chunk_id="neighbor-3",
                document_id="doc-1",
                content="风险等级为高。",
                score=0.64,
                chunk_index=5,
                source="neighbor",
            )
        ]

    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="风险A",
                score=0.9,
                filename="报告.pdf",
                chunk_index=3,
            ),
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-2",
                content="风险B",
                score=0.9,
                filename="报告.pdf",
                chunk_index=4,
            ),
        ],
        neighbor_tool_calls=[{"chunk_ids": ["chunk-1"], "span": 1, "reason": "补上下文"}],
        neighbor_chunk_count=1,
    )
    config = _config(
        FakeLLM(),
        fetch_neighbors=_fetch,
        settings=_settings(agent_max_evidence_per_round=2),
    )

    result = await nodes.expand_neighbors(state, config)

    ids = {chunk.chunk_id for chunk in result["retrieved_chunks"]}
    assert "neighbor-3" in ids
    assert len(ids) == 2
    assert captured["exclude_ids"] == {"chunk-1", "chunk-2"}
    assert result["neighbor_chunk_count"] == 2
    assert result["neighbor_empty_expansion_count"] == 0


async def test_select_neighbor_chunks_stops_after_zero_yield_cycles():
    invoked = False

    async def _select(**kwargs):
        nonlocal invoked
        invoked = True
        return _no_tool_selection()

    state = _state(
        neighbor_empty_expansion_count=2,
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ],
    )

    result = await nodes.select_neighbor_chunks(state, _config(FakeLLM(), call_with_tools=_select))

    assert invoked is False
    assert result["neighbor_tool_calls"] == []


async def test_analyze_evidence_accumulates_round_local_results():
    llm = FakeLLM(
        _result(
            AnalyzeEvidenceOutput(
                findings=["新发现"], used_chunk_ids=["chunk-1"], conflicts=[], reasoning=""
            )
        ),
        _result(
            AnalyzeEvidenceOutput(
                findings=["新发现"], used_chunk_ids=["chunk-1"], conflicts=[], reasoning=""
            )
        ),
    )
    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ]
    )
    config = _config(llm)

    first = await nodes.analyze_evidence(state, config)
    second = await nodes.analyze_evidence({**state, **first}, config)

    metrics = config["configurable"]["metrics"]
    assert metrics["last_findings"] == ["新发现"]
    assert metrics["last_new_chunk_count"] == 1
    assert second["no_new_evidence_rounds"] == 0


async def test_retrieve_documents_early_return_resets_neighbor_count():
    result = await nodes.retrieve_documents(
        _state(stop_reason="sufficient", queries=[], neighbor_chunk_count=3),
        _config(FakeLLM()),
    )
    assert result["neighbor_chunk_count"] == 0
    assert result["neighbor_tool_calls"] == []


async def test_select_neighbor_chunks_increments_empty_count_on_no_selection():
    async def _select(**kwargs):
        return SimpleNamespace(
            payload=None,
            tool_calls=[],
            token_used=0,
            fallback_count=0,
            prompt_tokens=0,
            completion_tokens=0,
        )

    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ]
    )

    result = await nodes.select_neighbor_chunks(state, _config(FakeLLM(), call_with_tools=_select))

    assert result["neighbor_tool_calls"] == []
    assert result["neighbor_empty_expansion_count"] == 1


async def test_analyze_evidence_resets_counter_for_productive_round():
    config = _config(
        FakeLLM(
            _result(
                AnalyzeEvidenceOutput(
                    findings=["新发现"],
                    used_chunk_ids=["chunk-1"],
                    conflicts=[],
                    reasoning="",
                )
            )
        )
    )
    config["configurable"]["metrics"]["round_start_no_new_evidence_rounds"] = 1
    state = _state(
        retrieved_chunks=[
            RetrievedChunk(
                doc_id="doc-1",
                chunk_id="chunk-1",
                content="存在合规风险。",
                score=0.8,
                filename="报告.pdf",
                chunk_index=3,
            )
        ]
    )

    result = await nodes.analyze_evidence(state, config)

    assert result["no_new_evidence_rounds"] == 0
