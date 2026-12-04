"""智能体可调用工具。

当前仅暴露“相邻分片补召”工具：LLM 自主决定是否调用，真正执行由 LangGraph
节点完成，避免把 user_id / doc_id 等鉴权参数交给模型。
"""

from __future__ import annotations

from langchain_core.tools import StructuredTool

from app.agents.schemas import NeighborToolCall

TOOL_NAME_FETCH_ADJACENT_CHUNKS = "fetch_adjacent_chunks"


def _noop_fetch_adjacent_chunks(chunk_ids: list[str], span: int = 1, reason: str = "") -> str:
    """工具调用的占位实现；执行发生在 expand_neighbors 节点。"""
    return ""


fetch_adjacent_chunks = StructuredTool.from_function(
    func=_noop_fetch_adjacent_chunks,
    name=TOOL_NAME_FETCH_ADJACENT_CHUNKS,
    description=(
        "当某个已检索分片与问题相关、但只覆盖局部上下文（结论缺依据、条款缺上下文、"
        "表格说明被切断等）时，按该分片在文档内的相邻位置补召前后片段。"
        "只能使用本轮已给出的 chunk_id；不得猜测 chunk_id，也不能指定 user_id 或 doc_id。"
        "若已有证据足够回答问题，则不要调用此工具。"
    ),
    args_schema=NeighborToolCall,
)

__all__ = ["TOOL_NAME_FETCH_ADJACENT_CHUNKS", "fetch_adjacent_chunks"]
