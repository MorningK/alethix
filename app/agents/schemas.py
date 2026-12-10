"""四个 LLM 节点的结构化输出模型。

与 prd/03-agent-design.md §3 各节点契约一致，用于 with_structured_output。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class PlanQueriesOutput(BaseModel):
    """NODE-1 plan_queries 输出。"""

    queries: list[str] = Field(
        min_length=1,
        max_length=3,
        description="1~3 条用于向量检索的查询，简洁、互不重复",
    )


class AnalyzeEvidenceOutput(BaseModel):
    """NODE-3 analyze_evidence 输出。"""

    findings: list[str] = Field(description="与问题相关的事实陈述，每条独立、简洁、可验证")
    used_chunk_ids: list[str] = Field(description="支撑上述发现的 chunk_id，必须来自给定片段")
    conflicts: list[str] = Field(default_factory=list, description="片段之间的矛盾")
    reasoning: str = Field(description="分析过程说明")


class SufficiencyDecision(BaseModel):
    """NODE-4 decide_next_step 输出。"""

    is_sufficient: bool = Field(description="当前证据是否足以回答用户问题")
    missing_information: str = Field(default="", description="若不足，说明缺少什么信息")
    new_queries: list[str] = Field(
        default_factory=list, max_length=3, description="建议的下一轮查询"
    )
    need_neighbor_expand: bool = Field(
        default=False,
        description="缺口来自已命中分片的局部上下文时，请求回到相邻分片选择",
    )
    neighbor_reason: str = Field(default="", description="请求相邻分片补召时说明具体上下文缺口")
    reason: str = Field(description="判断理由")


class NeighborToolCall(BaseModel):
    """相邻分片查询工具的单次调用参数。"""

    chunk_ids: list[str] = Field(
        min_length=1,
        max_length=2,
        description="本轮已检出、相关但上下文不完整的 chunk_id，最多 2 个",
    )
    span: int = Field(default=1, ge=1, le=2, description="向前后各扩展的分片数")
    reason: str = Field(default="", description="为什么需要补召相邻分片")


class NeighborToolSelection(BaseModel):
    """不支持原生工具调用时的 JSON 降级输出。"""

    tool_calls: list[NeighborToolCall] = Field(
        default_factory=list, max_length=1, description="最多一次相邻分片补召"
    )
    reason: str = Field(default="", description="不调用工具时说明原因")


class CitationInput(BaseModel):
    """模型给出的引用候选；quote 仅作参考，服务层会从原文重建。"""

    document_id: str = ""
    chunk_id: str
    filename: str = ""
    page: int | None = None
    section: str | None = None
    quote: str = ""


class SessionTitleOutput(BaseModel):
    """会话标题生成输出。"""

    title: str = Field(
        min_length=1,
        max_length=40,
        description="8~20 字左右的简洁中文会话标题，概括问题与回答",
    )


class FinalAnswerOutput(BaseModel):
    """NODE-5 final_answer 输出。"""

    answer: str = Field(description="最终回答，结构化、基于证据、含引用标记")
    confidence: Literal["high", "medium", "low"]
    citations: list[CitationInput] = Field(
        default_factory=list, description="引用的 chunk_id 与原文摘录"
    )
