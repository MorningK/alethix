"""LangGraph 七节点实现。

节点只负责产出状态增量，终止判断集中在 routing.resolve_stop_reason。
LLM、检索与引用构造通过 AgentDeps 注入，便于单元测试替换。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import asdict
from time import monotonic
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.agents import prompts, runtime
from app.agents.routing import (
    MAX_EMPTY_NEIGHBOR_EXPANSIONS,
    can_expand_neighbors,
    resolve_stop_reason,
)
from app.agents.schemas import (
    AnalyzeEvidenceOutput,
    FinalAnswerOutput,
    NeighborToolCall,
    NeighborToolSelection,
    PlanQueriesOutput,
    SufficiencyDecision,
)
from app.agents.state import (
    AgentState,
    IterationRecord,
)
from app.agents.state import (
    Citation as StateCitation,
)
from app.agents.state import (
    RetrievedChunk as StateRetrievedChunk,
)
from app.core.logging import get_logger, safe_extra
from app.services.retrieval_service import NeighborAnchor
from app.services.retrieval_service import RetrievedChunk as ServiceRetrievedChunk

logger = get_logger(__name__)

LOW_RELEVANCE_ANSWER = "当前文档中未找到足够相关的证据来回答该问题。"
_NO_EVIDENCE_NOTICE = "未能定位到可核验的原文依据。"

_DEFAULT_CONFIDENCE: dict[str, str] = {
    "sufficient": "high",
    "max_iterations_reached": "medium",
    "no_new_queries": "medium",
    "no_new_evidence": "medium",
    "low_relevance": "low",
    "budget_exceeded": "low",
    "internal_error": "low",
}

_WHITESPACE = re.compile(r"\s+")
_BRACKETED_TEXT = re.compile(r"\[([^\[\]\n]+)\]")
_UUID_CITATION = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_CHUNK_ID_CITATION_PREFIX = "chunk_id:"
_INVALID_MARKER_NOTICE = "已移除无法核验的引用标记。"


def _normalize_query(value: str) -> str:
    return _WHITESPACE.sub("", value).casefold()


def _dedupe(values: list[str]) -> list[str]:
    return list(
        dict.fromkeys(value for value in values if isinstance(value, str) and value.strip())
    )


def _build_quote_hints(citations: Sequence[Any], valid_ids: Sequence[str]) -> dict[str, str]:
    """与 _dedupe 保持一致：同一 chunk_id 的 quote 以首次出现为准。"""
    valid = set(valid_ids)
    hints: dict[str, str] = {}
    for item in citations:
        if item.chunk_id in valid:
            hints.setdefault(item.chunk_id, item.quote)
    return hints


def _reset_round_metrics(metrics: dict[str, Any], state: AgentState) -> None:
    """重置仅属于当前检索轮的统计，供多次 analyze 累计。"""
    metrics["round_new_chunk_count"] = 0
    metrics["round_findings"] = []
    metrics["round_conflicts"] = []
    metrics["round_had_new_evidence"] = False
    metrics["round_start_no_new_evidence_rounds"] = int(state.get("no_new_evidence_rounds", 0))


def _round_metrics_snapshot(metrics: dict[str, Any]) -> dict[str, Any]:
    """读取当前轮累计统计，供迭代记录与流式事件使用。"""
    return {
        "last_new_chunk_count": int(metrics.get("round_new_chunk_count", 0)),
        "last_findings": list(metrics.get("round_findings") or []),
        "last_conflicts": list(metrics.get("round_conflicts") or []),
    }


def _sanitize_answer_markers(answer: str, valid_ids: set[str]) -> tuple[str, list[str]]:
    """移除裸 UUID 或 [chunk_id: UUID] 形状且不在白名单中的引用，保留普通方括号文本。"""
    invalid: list[str] = []
    allowed = {item.casefold() for item in valid_ids}

    def _replace(match: re.Match[str]) -> str:
        marker = match.group(1).strip()
        if marker.casefold().startswith(_CHUNK_ID_CITATION_PREFIX):
            marker = marker[len(_CHUNK_ID_CITATION_PREFIX) :].strip()
        if not _UUID_CITATION.fullmatch(marker):
            return match.group(0)
        if marker.casefold() in allowed:
            return match.group(0)
        invalid.append(marker)
        return ""

    return _BRACKETED_TEXT.sub(_replace, answer), invalid


def _account(
    result: Any,
    state: AgentState,
    config: RunnableConfig,
    *,
    step: str = "unknown",
) -> int:
    """累加 token、耗时与降级次数，返回新的 token_used。"""
    metrics = runtime.get_metrics(config)
    fallback_count = int(getattr(result, "fallback_count", 0))
    prompt_tokens = int(getattr(result, "prompt_tokens", 0))
    completion_tokens = int(getattr(result, "completion_tokens", 0))
    duration_ms = int(getattr(result, "duration_ms", 0))

    metrics["fallback_count"] = int(metrics.get("fallback_count", 0)) + fallback_count
    metrics["llm_call_count"] = int(metrics.get("llm_call_count", 0)) + 1
    metrics["prompt_tokens"] = int(metrics.get("prompt_tokens", 0)) + prompt_tokens
    metrics["completion_tokens"] = int(metrics.get("completion_tokens", 0)) + completion_tokens
    metrics["llm_duration_ms"] = int(metrics.get("llm_duration_ms", 0)) + duration_ms

    logger.info(
        "LLM 节点汇总",
        extra=safe_extra(
            node=step,
            step=step,
            duration_ms=duration_ms,
            total_duration_ms=metrics["llm_duration_ms"],
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            token_used=prompt_tokens + completion_tokens,
            fallback_count=fallback_count,
            llm_call_count=metrics["llm_call_count"],
        ),
    )
    return int(state.get("token_used", 0)) + int(getattr(result, "token_used", 0))


def _build_retrieved_context(
    chunks: list[StateRetrievedChunk], max_chars: int, max_items: int = 12
) -> str:
    blocks: list[str] = []
    for chunk in chunks[:max_items]:
        location: list[str] = []
        if chunk.page is not None:
            location.append(f"第 {chunk.page} 页")
        if chunk.section:
            location.append(str(chunk.section))
        header = f"[chunk_id: {chunk.chunk_id}]（来源：{chunk.filename}" + (
            f"，{'，'.join(location)}）" if location else "）"
        )
        content = chunk.content.strip()[:max_chars]
        if len(chunk.content.strip()) > max_chars:
            content += "……（已截断）"
        blocks.append(f"{header}\n{content}")
    return "\n\n".join(blocks)


def _hits_from_metrics(config: RunnableConfig) -> list[ServiceRetrievedChunk]:
    hits_by_id = runtime.get_metrics(config).get("hits_by_id") or {}
    hits = [ServiceRetrievedChunk(**data) for data in hits_by_id.values()]
    return sorted(hits, key=lambda hit: hit.score, reverse=True)


async def plan_queries(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-1：规划本轮查询。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    metrics = runtime.get_metrics(config)
    iteration = int(state.get("iteration", 0)) + 1

    result = await deps.call_structured(
        PlanQueriesOutput,
        messages=[
            (
                "user",
                prompts.render_plan_queries(
                    question=state["question"],
                    searched_queries=list(state.get("searched_queries") or []),
                    findings=list(state.get("findings") or []),
                    missing_information=str(state.get("missing_information") or ""),
                    iteration=iteration,
                    history_findings=list(metrics.get("history_findings") or []),
                ),
            )
        ],
        settings=settings,
        node="plan_queries",
        temperature=0,
    )
    token_used = _account(result, state, config, step="plan_queries")
    payload = result.payload

    candidates = list(payload.queries) if payload is not None else [state["question"]]
    seen = {_normalize_query(value) for value in state.get("searched_queries") or []}
    deduped: list[str] = []
    for raw in candidates:
        query = str(raw).strip()
        key = _normalize_query(query)
        if not query or key in seen:
            continue
        seen.add(key)
        deduped.append(query)
    deduped = deduped[: settings.agent_max_queries_per_round]

    return {
        "iteration": iteration,
        "queries": deduped,
        "searched_queries": deduped,
        "stop_reason": "no_new_queries" if not deduped else None,
        "token_used": token_used,
        "status": "planning",
    }


async def retrieve_documents(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-2：并发检索、合并去重并计算本轮最高分。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    metrics = runtime.get_metrics(config)
    started = monotonic()
    _reset_round_metrics(metrics, state)

    if state.get("stop_reason") or not state.get("queries"):
        metrics["last_retrieval_duration_ms"] = 0
        return {
            "retrieved_chunks": [],
            "max_score": 0.0,
            "neighbor_tool_calls": [],
            "neighbor_chunk_count": 0,
            "neighbor_empty_expansion_count": 0,
            "neighbor_expand_requested": False,
            "status": "retrieving",
        }

    tasks = [
        deps.retrieve(
            query=query,
            user_id=state["user_id"],
            document_ids=list(state.get("document_ids") or []),
            top_k=settings.agent_top_k_per_query,
            score_threshold=None,
            settings=settings,
        )
        for query in state["queries"]
    ]
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)

    merged: dict[str, ServiceRetrievedChunk] = {}
    errors: list[BaseException] = []
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            errors.append(outcome)
            logger.warning(
                "多轮检索中的单条查询失败",
                extra=safe_extra(reason=type(outcome).__name__),
            )
            continue
        for hit in outcome:
            current = merged.get(hit.chunk_id)
            if current is None or hit.score > current.score:
                merged[hit.chunk_id] = hit
    if not merged and errors:
        raise errors[0]

    metrics["last_retrieval_duration_ms"] = int((monotonic() - started) * 1000)
    for hit in merged.values():
        metrics.setdefault("hits_by_id", {})[hit.chunk_id] = asdict(hit)

    ranked = sorted(merged.values(), key=lambda hit: hit.score, reverse=True)
    chunks = [
        StateRetrievedChunk(
            doc_id=hit.document_id,
            chunk_id=hit.chunk_id,
            content=hit.content,
            score=hit.score,
            filename=hit.title or "未知文档",
            page=hit.page,
            section=hit.section,
            chunk_index=hit.chunk_index,
            source=hit.source,
        )
        for hit in ranked[: settings.agent_max_evidence_per_round]
    ]
    max_score = ranked[0].score if ranked else 0.0
    return {
        "retrieved_chunks": chunks,
        "max_score": max_score,
        "neighbor_tool_calls": [],
        "neighbor_chunk_count": 0,
        "neighbor_empty_expansion_count": 0,
        "neighbor_expand_requested": False,
        "stop_reason": "low_relevance" if max_score < settings.agent_score_threshold else None,
        "status": "retrieving",
    }


def _format_neighbor_candidates(
    chunks: list[StateRetrievedChunk],
    limit: int,
    *,
    exclude_ids: set[str] | None = None,
) -> str:
    """给工具选择/决策节点提供精简候选，避免把整篇原文塞进 Prompt。"""
    lines: list[str] = []
    for chunk in chunks:
        if chunk.chunk_index is None:
            continue
        if exclude_ids and chunk.chunk_id in exclude_ids:
            continue
        if len(lines) >= limit:
            break
        snippet = " ".join(chunk.content.strip().split())[:160]
        lines.append(
            f"- chunk_id={chunk.chunk_id} | doc_id={chunk.doc_id} | "
            f"chunk_index={chunk.chunk_index} | score={chunk.score:.3f}\n"
            f"  摘录：{snippet}"
        )
    return "\n".join(lines) or "无可用候选分片"


async def select_neighbor_chunks(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-3：由 LLM 自主决定是否补召相邻分片。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    if state.get("stop_reason"):
        return {
            "neighbor_tool_calls": [],
            "neighbor_expand_requested": False,
            "status": "retrieving",
        }

    remaining_chunks = int(settings.agent_neighbor_max_chunks) - int(
        state.get("neighbor_total_chunk_count", 0)
    )
    if (
        remaining_chunks <= 0
        or int(state.get("neighbor_empty_expansion_count", 0)) >= MAX_EMPTY_NEIGHBOR_EXPANSIONS
    ):
        return {
            "neighbor_tool_calls": [],
            "neighbor_expand_requested": False,
            "status": "retrieving",
        }

    expanded = set(state.get("neighbor_expanded_chunk_ids") or [])
    candidates = [
        chunk
        for chunk in (state.get("retrieved_chunks") or [])
        if chunk.chunk_index is not None and chunk.chunk_id not in expanded
    ]
    if not candidates:
        return {
            "neighbor_tool_calls": [],
            "neighbor_expand_requested": False,
            "status": "retrieving",
        }

    max_anchors = min(2, max(1, int(settings.agent_neighbor_max_anchors)))
    max_span = min(2, max(1, int(settings.agent_neighbor_span)))
    candidate_limit = max_anchors * 3
    result = await deps.call_with_tools(
        fallback_schema=NeighborToolSelection,
        messages=[
            (
                "user",
                prompts.render_select_neighbor_chunks(
                    question=state["question"],
                    candidates=_format_neighbor_candidates(candidates, candidate_limit),
                    max_anchors=max_anchors,
                    max_span=max_span,
                ),
            )
        ],
        settings=settings,
        node="select_neighbor_chunks",
        temperature=0,
    )
    token_used = _account(result, state, config, step="select_neighbor_chunks")

    raw_calls: list[NeighborToolCall] = []
    if result.tool_calls:
        for item in result.tool_calls:
            try:
                args = dict(item.get("args") or {})
                if "span" in args:
                    try:
                        args["span"] = max(1, min(int(args["span"]), 2))
                    except (TypeError, ValueError):
                        args["span"] = 1
                if isinstance(args.get("chunk_ids"), list):
                    args["chunk_ids"] = args["chunk_ids"][:max_anchors]
                raw_calls.append(NeighborToolCall.model_validate(args))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "邻居工具参数校验失败",
                    extra=safe_extra(reason=type(exc).__name__),
                )
    elif isinstance(result.payload, NeighborToolSelection):
        raw_calls = list(result.payload.tool_calls)

    allowed_ids = {chunk.chunk_id for chunk in candidates[:candidate_limit]}
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for call in raw_calls:
        chunk_ids = [
            chunk_id
            for chunk_id in _dedupe(list(call.chunk_ids))
            if chunk_id in allowed_ids and chunk_id not in seen
        ][:max_anchors]
        if not chunk_ids:
            continue
        seen.update(chunk_ids)
        selected.append(
            {
                "chunk_ids": chunk_ids,
                "span": min(max(1, int(call.span or 1)), max_span),
                "reason": str(call.reason or ""),
            }
        )
        break

    empty_count = int(state.get("neighbor_empty_expansion_count", 0))
    if not selected:
        empty_count += 1
    return {
        "neighbor_tool_calls": selected,
        "neighbor_expand_requested": False,
        "neighbor_empty_expansion_count": empty_count,
        "token_used": token_used,
        "status": "retrieving",
    }


async def expand_neighbors(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-4：执行 LLM 选择的邻居补召并合并进本轮证据。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    calls = list(state.get("neighbor_tool_calls") or [])
    remaining = int(settings.agent_neighbor_max_chunks) - int(
        state.get("neighbor_total_chunk_count", 0)
    )
    if not calls or remaining <= 0:
        return {"neighbor_tool_calls": [], "status": "retrieving"}

    expanded = set(state.get("neighbor_expanded_chunk_ids") or [])
    by_id = {chunk.chunk_id: chunk for chunk in (state.get("retrieved_chunks") or [])}
    anchors: list[NeighborAnchor] = []
    span = 1
    for call in calls:
        span = max(1, int(call.get("span") or 1))
        for chunk_id in list(call.get("chunk_ids") or []):
            if chunk_id in expanded or chunk_id in {item.chunk_id for item in anchors}:
                continue
            chunk = by_id.get(str(chunk_id))
            if chunk is None or chunk.chunk_index is None:
                continue
            anchors.append(
                NeighborAnchor(
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.doc_id,
                    chunk_index=chunk.chunk_index,
                    score=chunk.score,
                )
            )
    anchors = anchors[: max(1, int(settings.agent_neighbor_max_anchors))]
    if not anchors:
        return {"neighbor_tool_calls": [], "status": "retrieving"}

    current = list(state.get("retrieved_chunks") or [])
    existing_ids = {chunk.chunk_id for chunk in current}
    try:
        hits = await deps.fetch_neighbors(
            user_id=state["user_id"],
            anchors=anchors,
            document_ids=list(state.get("document_ids") or []),
            exclude_ids=existing_ids,
            span=span,
            max_chunks=remaining,
            score_decay=settings.agent_neighbor_score_decay,
            settings=settings,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("邻居工具执行失败", extra=safe_extra(reason=type(exc).__name__))
        hits = []

    added_state: list[StateRetrievedChunk] = []
    added_hits: list[ServiceRetrievedChunk] = []
    for hit in hits:
        if hit.chunk_id in existing_ids:
            continue
        existing_ids.add(hit.chunk_id)
        added_hits.append(hit)
        added_state.append(
            StateRetrievedChunk(
                doc_id=hit.document_id,
                chunk_id=hit.chunk_id,
                content=hit.content,
                score=hit.score,
                filename=hit.title or "未知文档",
                page=hit.page,
                section=hit.section,
                chunk_index=hit.chunk_index,
                source=hit.source,
            )
        )

    cap = int(settings.agent_max_evidence_per_round)
    retained_neighbor_state = sorted(added_state, key=lambda chunk: chunk.score, reverse=True)[:cap]
    retained_ids = {chunk.chunk_id for chunk in retained_neighbor_state}
    retained_hits = [hit for hit in added_hits if hit.chunk_id in retained_ids]
    kept_current = sorted(current, key=lambda chunk: chunk.score, reverse=True)[
        : cap - len(retained_neighbor_state)
    ]
    merged = sorted(
        [*kept_current, *retained_neighbor_state],
        key=lambda chunk: chunk.score,
        reverse=True,
    )
    metrics = runtime.get_metrics(config)
    for hit in retained_hits:
        metrics.setdefault("hits_by_id", {})[hit.chunk_id] = asdict(hit)

    empty_count = 0 if retained_hits else int(state.get("neighbor_empty_expansion_count", 0)) + 1
    return {
        "retrieved_chunks": merged,
        "neighbor_tool_calls": [],
        "neighbor_expanded_chunk_ids": [anchor.chunk_id for anchor in anchors],
        "neighbor_call_count": int(state.get("neighbor_call_count", 0)) + 1,
        "neighbor_total_chunk_count": int(state.get("neighbor_total_chunk_count", 0))
        + len(retained_hits),
        "neighbor_chunk_count": int(state.get("neighbor_chunk_count", 0)) + len(retained_hits),
        "neighbor_empty_expansion_count": empty_count,
        "status": "retrieving",
    }


async def analyze_evidence(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-3：提取发现、校验 chunk_id 并统计新增证据。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    metrics = runtime.get_metrics(config)

    if state.get("stop_reason"):
        metrics.update(_round_metrics_snapshot(metrics))
        return {"status": "analyzing"}

    context = _build_retrieved_context(
        list(state.get("retrieved_chunks") or []),
        settings.agent_max_chunk_chars,
        settings.agent_max_evidence_per_round,
    )
    result = await deps.call_structured(
        AnalyzeEvidenceOutput,
        messages=[("user", prompts.render_analyze_evidence(state["question"], context))],
        settings=settings,
        node="analyze_evidence",
        temperature=0.2,
    )
    token_used = _account(result, state, config, step="analyze_evidence")
    payload = result.payload

    current_ids = {chunk.chunk_id for chunk in state.get("retrieved_chunks") or []}
    declared_ids = _dedupe(list(payload.used_chunk_ids) if payload else [])
    valid_ids = [chunk_id for chunk_id in declared_ids if chunk_id in current_ids]
    previous_ids = set(state.get("used_chunk_ids") or [])
    new_ids = [chunk_id for chunk_id in valid_ids if chunk_id not in previous_ids]

    previous_findings = set(state.get("findings") or [])
    new_findings = [
        item
        for item in _dedupe(list(payload.findings) if payload else [])
        if item not in previous_findings
    ]
    previous_conflicts = set(state.get("conflicts") or [])
    new_conflicts = [
        item
        for item in _dedupe(list(payload.conflicts) if payload else [])
        if item not in previous_conflicts
    ]

    metrics["round_new_chunk_count"] = int(metrics.get("round_new_chunk_count", 0)) + len(new_ids)
    metrics["round_findings"] = _dedupe([*list(metrics.get("round_findings") or []), *new_findings])
    metrics["round_conflicts"] = _dedupe(
        [*list(metrics.get("round_conflicts") or []), *new_conflicts]
    )
    metrics["round_had_new_evidence"] = bool(
        metrics.get("round_had_new_evidence") or new_ids or new_findings
    )
    metrics.update(_round_metrics_snapshot(metrics))

    round_start_counter = int(
        metrics.get("round_start_no_new_evidence_rounds", state.get("no_new_evidence_rounds", 0))
    )
    counter = 0 if metrics["round_had_new_evidence"] else round_start_counter + 1

    return {
        "findings": new_findings,
        "used_chunk_ids": new_ids,
        "conflicts": new_conflicts,
        "no_new_evidence_rounds": counter,
        "token_used": token_used,
        "status": "analyzing",
    }


async def decide_next_step(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-4：判断证据是否充分，必要时回退到相邻分片选择。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    metrics = runtime.get_metrics(config)
    pre_stop = state.get("stop_reason")
    expanded = set(state.get("neighbor_expanded_chunk_ids") or [])
    candidate_summary = _format_neighbor_candidates(
        list(state.get("retrieved_chunks") or []),
        int(settings.agent_max_evidence_per_round),
        exclude_ids=expanded,
    )

    is_sufficient = False
    missing_information = ""
    next_queries: list[str] = []
    need_neighbor_expand = False
    neighbor_reason = ""
    reason = str(pre_stop or "")
    token_used = int(state.get("token_used", 0))

    if not pre_stop:
        result = await deps.call_structured(
            SufficiencyDecision,
            messages=[
                (
                    "user",
                    prompts.render_decide_next_step(
                        question=state["question"],
                        findings=list(state.get("findings") or []),
                        conflicts=list(state.get("conflicts") or []),
                        searched_queries=list(state.get("searched_queries") or []),
                        iteration=int(state.get("iteration", 0)),
                        max_iterations=int(
                            state.get("max_iterations", settings.agent_max_iterations)
                        ),
                        history_findings=list(metrics.get("history_findings") or []),
                        retrieved_chunks_summary=candidate_summary,
                    ),
                )
            ],
            settings=settings,
            node="decide_next_step",
            temperature=0,
        )
        token_used = _account(result, state, config, step="decide_next_step")
        payload = result.payload
        if payload is not None:
            is_sufficient = bool(payload.is_sufficient)
            missing_information = str(payload.missing_information or "")
            need_neighbor_expand = bool(getattr(payload, "need_neighbor_expand", False))
            neighbor_reason = str(getattr(payload, "neighbor_reason", "") or "")
            next_queries = (
                [] if is_sufficient or need_neighbor_expand else _dedupe(list(payload.new_queries))
            )
            reason = str(payload.reason or "")

    projected: dict[str, Any] = dict(state)
    projected.update(is_sufficient=is_sufficient, token_used=token_used)
    stop_reason = resolve_stop_reason(projected, settings=settings)

    can_expand = bool(
        not pre_stop
        and not is_sufficient
        and need_neighbor_expand
        and stop_reason is None
        and can_expand_neighbors(state, settings)
    )
    if can_expand:
        pending_raw = dict(state.get("pending_decision") or {})
        pending_reason = str(pending_raw.get("reason") or "")
        combined_reason = f"{pending_reason}；{reason}" if pending_reason else reason
        return {
            "is_sufficient": False,
            "missing_information": missing_information
            or str(pending_raw.get("missing_information") or ""),
            "next_queries": [],
            "iterations": [],
            "stop_reason": None,
            "neighbor_expand_requested": True,
            "pending_decision": {
                "reason": combined_reason,
                "missing_information": missing_information
                or str(pending_raw.get("missing_information") or ""),
                "neighbor_reason": neighbor_reason or str(pending_raw.get("neighbor_reason") or ""),
            },
            "token_used": token_used,
            "status": "deciding",
        }

    pending_raw = dict(state.get("pending_decision") or {})
    if pending_raw:
        prior_reason = str(pending_raw.get("reason") or "")
        prior_neighbor = str(pending_raw.get("neighbor_reason") or "")
        reason = f"{prior_reason}；相邻分片补召后：{reason}" if prior_reason else reason
        if prior_neighbor:
            reason = f"{reason}（先前补召依据：{prior_neighbor}）"
        missing_information = missing_information or str(
            pending_raw.get("missing_information") or ""
        )

    record = IterationRecord(
        iteration=int(state.get("iteration", 0)),
        queries=list(state.get("queries") or []),
        retrieved_chunk_count=len(state.get("retrieved_chunks") or []),
        new_chunk_count=int(metrics.get("last_new_chunk_count", 0)),
        findings=list(metrics.get("last_findings") or []),
        conflicts=list(metrics.get("last_conflicts") or []),
        decision="answer" if stop_reason else "continue",
        reason=reason,
        max_score=float(state.get("max_score", 0.0)),
        missing_information=missing_information or None,
        retrieval_duration_ms=int(metrics.get("last_retrieval_duration_ms", 0) or 0),
        neighbor_chunk_count=int(state.get("neighbor_chunk_count", 0)),
    )

    return {
        "is_sufficient": is_sufficient,
        "missing_information": missing_information,
        "next_queries": next_queries,
        "iterations": [record],
        "stop_reason": stop_reason,
        "neighbor_expand_requested": False,
        "pending_decision": None,
        "token_used": token_used,
        "status": "deciding",
    }


def _citation_context(hits: list[ServiceRetrievedChunk], settings: Any) -> str:
    blocks: list[str] = []
    for hit in hits[: settings.agent_max_evidence_per_round]:
        location: list[str] = []
        if hit.page is not None:
            location.append(f"第 {hit.page} 页")
        if hit.section:
            location.append(str(hit.section))
        header = f"[chunk_id: {hit.chunk_id}]（来源：{hit.title or '未知文档'}" + (
            f"，{'，'.join(location)}）" if location else "）"
        )
        content = hit.content.strip()[: settings.agent_max_chunk_chars]
        blocks.append(f"{header}\n{content}")
    return "\n\n".join(blocks)


async def final_answer(state: AgentState, config: RunnableConfig) -> dict:
    """NODE-5：生成带引用的最终答案。"""
    deps = runtime.get_agent_deps(config)
    settings = deps.settings
    metrics = runtime.get_metrics(config)
    stop_reason = str(state.get("stop_reason") or "")
    token_used = int(state.get("token_used", 0))
    hits = _hits_from_metrics(config)
    hit_by_id = {hit.chunk_id: hit for hit in hits}
    whitelist = set(state.get("used_chunk_ids") or [])

    has_accumulated_evidence = bool(state.get("findings") or state.get("used_chunk_ids"))
    if stop_reason == "low_relevance" and not has_accumulated_evidence:
        citations, _ = deps.build_citations(
            hits[:3], metrics.get("filename_map") or {}, [], settings=settings
        )
        return {
            "final_answer": LOW_RELEVANCE_ANSWER,
            "confidence": "low",
            "citations": [
                StateCitation(
                    doc_id=item.document_id,
                    chunk_id=item.chunk_id,
                    filename=item.filename,
                    page=item.page,
                    section=item.section,
                    quote=item.quote,
                )
                for item in citations
            ],
            "stop_reason": stop_reason,
            "status": "done",
        }

    evidence_hits = [hit for hit in hits if hit.chunk_id in whitelist]
    guidance = runtime.stop_reason_guidance(stop_reason)
    if stop_reason == "low_relevance":
        guidance = (
            "注意：最新一轮检索相关度不足，已停止继续检索；"
            "请基于已收集证据给出部分结论，并明确说明仍存在的信息缺口。"
        )
    result = await deps.call_structured(
        FinalAnswerOutput,
        messages=[
            (
                "user",
                prompts.render_final_answer(
                    question=state["question"],
                    findings=list(state.get("findings") or []),
                    evidence_context=_citation_context(evidence_hits, settings),
                    stop_reason_guidance=guidance,
                ),
            )
        ],
        settings=settings,
        node="final_answer",
        temperature=0.2,
    )
    token_used = _account(result, state, config, step="final_answer")
    payload = result.payload

    declared = _dedupe([item.chunk_id for item in payload.citations]) if payload else []
    valid_ids = [
        chunk_id for chunk_id in declared if chunk_id in whitelist and chunk_id in hit_by_id
    ]
    filtered_count = len(declared) - len(valid_ids)
    metrics["citation_filtered_count"] = filtered_count

    quote_hints = _build_quote_hints(payload.citations, valid_ids) if payload else {}
    citations, _ = (
        deps.build_citations(
            hits,
            metrics.get("filename_map") or {},
            valid_ids,
            settings=settings,
            quote_hints=quote_hints,
        )
        if valid_ids
        else ([], filtered_count)
    )
    answer = (
        payload.answer.strip()
        if payload and payload.answer.strip()
        else ("基于当前已检索到的内容，暂时无法形成可靠结论。")
    )
    answer, invalid_markers = _sanitize_answer_markers(answer, set(valid_ids))
    if invalid_markers:
        metrics["invalid_citation_marker_count"] = len(invalid_markers)
        answer = f"{answer.rstrip()}\n\n{_INVALID_MARKER_NOTICE}"

    confidence = str(payload.confidence) if payload else _DEFAULT_CONFIDENCE.get(stop_reason, "low")
    if stop_reason == "low_relevance" or invalid_markers:
        confidence = "low"
    if not citations:
        confidence = "low"
        answer = f"{answer}\n\n{_NO_EVIDENCE_NOTICE}"

    return {
        "final_answer": answer,
        "confidence": confidence,
        "citations": [
            StateCitation(
                doc_id=item.document_id,
                chunk_id=item.chunk_id,
                filename=item.filename,
                page=item.page,
                section=item.section,
                quote=item.quote,
            )
            for item in citations
        ],
        "token_used": token_used,
        "status": "done",
    }


__all__ = [
    "analyze_evidence",
    "decide_next_step",
    "expand_neighbors",
    "final_answer",
    "plan_queries",
    "retrieve_documents",
    "select_neighbor_chunks",
]
