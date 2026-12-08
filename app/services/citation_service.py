"""引用构造与白名单校验。

quote 只从命中切片的 payload 截取，chunk_id 只接受检索命中集合中的值，
杜绝模型编造引用（AG-1.21 ~ AG-1.23）。模型给出的 quote 仅用于定位相关窗口，
最终展示文本仍逐字来自切片正文。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.core.config import Settings, get_settings
from app.schemas.document import Citation
from app.services.retrieval_service import RetrievedChunk

DEFAULT_QUOTE_CHARS = 300
_SENTENCE_BOUNDARIES = "。！？；.!?;\n"


def _find_hint_span(content: str, hint: str | None) -> tuple[int, int] | None:
    """在切片正文中定位模型摘录，返回原文中的字符区间。"""
    if not hint:
        return None
    needle = hint.strip()
    if not needle:
        return None

    exact = content.find(needle)
    if exact >= 0:
        return exact, exact + len(needle)

    pattern = r"\s+".join(re.escape(part) for part in needle.split())
    if not pattern:
        return None
    match = re.search(pattern, content, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.span()


def _previous_boundary(content: str, start: int, floor: int) -> int:
    candidates = [start]
    paragraph = content.rfind("\n\n", floor, start)
    if paragraph >= 0:
        candidates.append(paragraph + 2)
    for char in _SENTENCE_BOUNDARIES:
        index = content.rfind(char, floor, start)
        if index >= 0:
            candidates.append(index + 1)
    return max(candidates)


def _next_boundary(content: str, end: int, ceiling: int) -> int:
    candidates = [end]
    paragraph = content.find("\n\n", end, ceiling)
    if paragraph >= 0:
        candidates.append(paragraph)
    for char in _SENTENCE_BOUNDARIES:
        index = content.find(char, end, ceiling)
        if index >= 0:
            candidates.append(index + 1)
    return min(candidates)


def _quote_window(content: str, max_chars: int, hint: str | None) -> tuple[str, bool]:
    """按相关窗口截取原文；找不到 hint 时回退到头部截取。"""
    if max_chars <= 0:
        return content, False
    if len(content) <= max_chars:
        return content, False

    hint_span = _find_hint_span(content, hint)
    if hint_span is None:
        start, end = 0, max_chars
    else:
        hint_start, hint_end = hint_span
        if hint_end - hint_start > max_chars:
            start, end = hint_start, hint_start + max_chars
        else:
            center = (hint_start + hint_end) // 2
            start = max(0, center - max_chars // 2)
            end = min(len(content), start + max_chars)
            start = max(0, end - max_chars)
            start = min(start, hint_start)
            end = max(end, hint_end)
            if end - start > max_chars:
                start = max(0, min(hint_start, len(content) - max_chars))
                end = start + max_chars

            floor = max(0, start - max_chars // 3)
            ceiling = min(len(content), end + max_chars // 3)
            boundary_start = _previous_boundary(content, start, floor)
            boundary_end = _next_boundary(content, end, ceiling)
            if boundary_end - boundary_start <= max_chars and (
                hint_span is None or (boundary_start <= hint_start and boundary_end >= hint_end)
            ):
                start, end = boundary_start, boundary_end

    excerpt = content[start:end]
    return excerpt, start > 0 or end < len(content)


def build_citations(
    hits: Sequence[RetrievedChunk],
    filename_by_document: Mapping[str, str],
    used_chunk_ids: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    quote_hints: Mapping[str, str] | None = None,
) -> tuple[list[Citation], int]:
    """返回白名单引用与被剔除的伪造 chunk_id 数量。"""
    s = settings or get_settings()
    quote_chars = getattr(s, "citation_quote_chars", DEFAULT_QUOTE_CHARS) or DEFAULT_QUOTE_CHARS

    hit_by_id = {hit.chunk_id: hit for hit in hits}
    declared = list(dict.fromkeys(used_chunk_ids or []))
    ordered_ids = [chunk_id for chunk_id in declared if chunk_id in hit_by_id]
    filtered_count = len(declared) - len(ordered_ids)

    if not declared:
        ordered_ids = [hit.chunk_id for hit in hits]

    hints = quote_hints or {}
    citations: list[Citation] = []
    for ordinal, chunk_id in enumerate(ordered_ids, start=1):
        hit = hit_by_id[chunk_id]
        content = hit.content.strip()
        quote, truncated = _quote_window(content, quote_chars, hints.get(chunk_id))
        if truncated:
            quote = f"{quote}…"
        citations.append(
            Citation(
                document_id=hit.document_id,
                chunk_id=hit.chunk_id,
                filename=(filename_by_document.get(hit.document_id) or hit.title or "未知文档"),
                page=hit.page,
                section=hit.section,
                quote=quote,
                score=hit.score,
            )
        )
    return citations, filtered_count


__all__ = ["build_citations"]
