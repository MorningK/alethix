"""LLM 服务。

对应 prd/02-architecture.md §5.1.1：LLM 与 Embedding 必须各自构造独立客户端，
分别使用 resolved_llm_* 与 resolved_embedding_*，禁止共享同一 client（AG-7.1）。

智能体结构化输出（invoke_structured）使用原始 JSON 模式调用 + 自写稳健解析，
兼容 DeepSeek 等 OpenAI 兼容端点返回 Markdown 围栏、前后解释文字与内容块的情况。
保留四级降级链：主模型 → 同模型重试 → 降级模型 → 节点保守默认值。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from time import perf_counter
from typing import Any, TypeVar

from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, get_settings
from app.core.logging import get_logger, safe_extra

T = TypeVar("T", bound=BaseModel)

logger = get_logger(__name__)

_RETRY_HINT = (
    "\n<format_reminder>\n"
    "再次强调：只输出一个符合给定 JSON Schema 的合法 JSON 对象，"
    "不要输出 Markdown 代码块或任何解释文字。\n"
    "</format_reminder>"
)

_FENCE_BLOCK = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)

_JSON_MODE_KWARGS = {"response_format": {"type": "json_object"}}


@dataclass(frozen=True)
class StructuredResult:
    """结构化调用结果与成本统计。"""

    payload: BaseModel | None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    fallback_count: int = 0
    duration_ms: int = 0

    @property
    def token_used(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class ToolInvocationResult:
    """工具选择调用结果与成本统计。"""

    payload: BaseModel | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    fallback_count: int = 0
    duration_ms: int = 0

    @property
    def token_used(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class LLMCall:
    """单次真实 LLM 调用的元数据，不包含 Prompt 或响应正文。"""

    response: Any
    prompt_tokens: int
    completion_tokens: int
    token_source: str
    duration_ms: int
    step: str
    model_role: str
    payload_type: str
    tool_call_count: int = 0


def build_llm(
    settings: Settings,
    *,
    structured: type[T] | None = None,
    temperature: float | None = None,
    model: str | None = None,
    json_mode: bool = False,
):
    """构造 LLM 客户端。

    Args:
        settings: 应用配置
        structured: 若传入 Pydantic 模型，则返回 with_structured_output 的链
        temperature: 覆盖配置中的默认温度（决策节点固定为 0）
        model: 覆盖模型名（用于降级模型）
        json_mode: 原始调用时请求 JSON 输出；structured 模式忽略该参数
    """
    kwargs: dict[str, Any] = {
        "model": model or settings.llm_model,
        "temperature": settings.llm_temperature if temperature is None else temperature,
        "timeout": settings.llm_timeout_seconds,
        "max_retries": settings.llm_max_retries,
        "max_completion_tokens": settings.llm_max_tokens,
        "api_key": settings.resolved_llm_api_key,
        "base_url": settings.resolved_llm_base_url,
        # 兼容 vLLM / DeepSeek / Qwen 等 OpenAI 兼容端点
        "use_responses_api": False,
    }
    if json_mode and structured is None:
        kwargs["model_kwargs"] = dict(_JSON_MODE_KWARGS)

    llm = ChatOpenAI(**kwargs)
    if structured is not None:
        return llm.with_structured_output(structured, method="json_mode")
    return llm


def build_fallback_llm(
    settings: Settings,
    *,
    temperature: float | None = None,
    json_mode: bool = False,
):
    """构造降级模型客户端（AG-4 第 3 级）。未配置时返回主模型。"""
    return build_llm(
        settings,
        model=settings.llm_fallback_model or settings.llm_model,
        temperature=temperature,
        json_mode=json_mode,
    )


def get_llm():
    return build_llm(get_settings())


@lru_cache(maxsize=1)
def _tokenizer():
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    try:
        return len(_tokenizer().encode(text))
    except Exception:  # noqa: BLE001
        return max(1, len(text) // 4)


def _extract_text(value: Any) -> str:
    """从字符串、内容块列表或内容块对象中提取纯文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(part for item in value if (part := _extract_text(item)))
    if isinstance(value, dict):
        for key in ("text", "content", "value"):
            item = value.get(key)
            if isinstance(item, str) and item:
                return item
        return ""
    for attr in ("text", "content"):
        item = getattr(value, attr, None)
        if isinstance(item, str) and item:
            return item
    return ""


def _messages_text(messages: Sequence[tuple[str, str]]) -> str:
    return "\n".join(f"{role}:\n{content}" for role, content in messages)


def _append_hint(messages: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    result = [tuple(message) for message in messages]  # type: ignore[misc]
    if result and result[0][0] == "system":
        result[0] = ("system", result[0][1] + _RETRY_HINT)
    else:
        result.insert(0, ("system", _RETRY_HINT.strip()))
    return result


def _response_text_for_tokens(response: Any) -> str:
    """把原生 tool_calls 的文本也纳入无 usage 时的 completion 估算。"""
    parts: list[str] = [_extract_text(getattr(response, "content", ""))]
    for item in getattr(response, "tool_calls", None) or []:
        if isinstance(item, dict):
            name = item.get("name")
            args = item.get("args") or {}
        else:
            name = getattr(item, "name", None)
            args = getattr(item, "args", {}) or {}
        parts.append(str(name or ""))
        if args:
            try:
                parts.append(json.dumps(args, ensure_ascii=False, default=str))
            except Exception:  # noqa: BLE001
                parts.append(str(args))
    return "\n".join(part for part in parts if part)


def _usage(response: Any) -> tuple[int, int]:
    metadata = getattr(response, "usage_metadata", None) or {}
    prompt = int(metadata.get("input_tokens") or metadata.get("prompt_tokens") or 0)
    completion = int(metadata.get("output_tokens") or metadata.get("completion_tokens") or 0)
    if prompt or completion:
        return prompt, completion
    return 0, _estimate_tokens(_response_text_for_tokens(response))


def _log_llm_call(
    *,
    node: str,
    step: str,
    attempt: int,
    status: str,
    model_role: str,
    duration_ms: int,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    token_source: str = "estimated",
    payload_type: str = "",
    tool_call_count: int = 0,
    error_type: str = "",
) -> None:
    """输出单次 LLM 调用的结构化元数据日志，严禁携带正文。"""
    fields: dict[str, Any] = {
        "node": node,
        "step": step,
        "attempt": attempt,
        "status": status,
        "model_role": model_role,
        "duration_ms": max(0, int(duration_ms)),
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "token_used": int(prompt_tokens) + int(completion_tokens),
        "token_source": token_source,
        "payload_type": payload_type,
        "tool_call_count": int(tool_call_count),
    }
    if error_type:
        fields["error_type"] = error_type
    log = logger.warning if status in {"error", "parse_failed"} else logger.info
    log("LLM 调用", extra=safe_extra(**fields))


async def _call_llm(
    client: Any,
    messages: Sequence[tuple[str, str]],
    *,
    node: str,
    step: str,
    attempt: int,
    model_role: str,
    payload_type: str,
    tool_call_count: int = 0,
) -> LLMCall:
    """执行一次真实 ainvoke，失败时记录日志并原样抛出。"""
    started = perf_counter()
    try:
        response = await client.ainvoke(list(messages))
    except Exception as exc:  # noqa: BLE001
        _log_llm_call(
            node=node,
            step=step,
            attempt=attempt,
            status="error",
            model_role=model_role,
            duration_ms=int((perf_counter() - started) * 1000),
            payload_type=payload_type,
            tool_call_count=tool_call_count,
            error_type=type(exc).__name__,
        )
        raise

    duration_ms = int((perf_counter() - started) * 1000)
    prompt_tokens, completion_tokens = _usage(response)
    token_source = "usage_metadata" if getattr(response, "usage_metadata", None) else "estimated"
    if not prompt_tokens:
        prompt_tokens = _estimate_tokens(_messages_text(messages))
    return LLMCall(
        response=response,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        token_source=token_source,
        duration_ms=duration_ms,
        step=step,
        model_role=model_role,
        payload_type=payload_type,
        tool_call_count=tool_call_count,
    )


def _strip_json_fences(text: str) -> tuple[str, bool]:
    blocks = list(_FENCE_BLOCK.finditer(text or ""))
    if not blocks:
        return text or "", False
    best = max(blocks, key=lambda match: len(match.group(1).strip()))
    return best.group(1).strip(), True


def _iter_json_candidates(text: str):
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            candidate, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            yield candidate


def _validation_error_details(exc: Exception) -> str:
    """把 Pydantic 校验错误压成简短、可诊断的一行文本。"""
    if isinstance(exc, ValidationError):
        details: list[str] = []
        for error in exc.errors()[:2]:
            location = ".".join(str(part) for part in error.get("loc", ())) or "<root>"
            message = str(error.get("msg", ""))[:120]
            details.append(f"{location}: {message}")
        return "; ".join(details) or str(exc)[:200]
    return str(exc)[:200]


def _parse_json_payload(
    text: str,
    schema: type[T],
    *,
    node: str = "unknown",
    attempt: int = 0,
) -> tuple[T | None, int, bool]:
    """清理围栏并逐个校验 JSON 候选，返回 (结果, 候选数量, 是否含围栏)。"""
    raw = _extract_text(text)
    cleaned, has_fence = _strip_json_fences(raw)
    candidates: list[dict] = []

    try:
        direct = json.loads(cleaned)
        if isinstance(direct, dict):
            candidates.append(direct)
    except json.JSONDecodeError:
        pass

    for candidate in _iter_json_candidates(cleaned):
        if candidate not in candidates:
            candidates.append(candidate)

    for index, candidate in enumerate(candidates, start=1):
        try:
            return schema.model_validate(candidate), len(candidates), has_fence
        except (ValidationError, TypeError, ValueError) as exc:
            if index <= 2:
                logger.warning(
                    "JSON Schema 校验失败",
                    extra=safe_extra(
                        node=node,
                        attempt=attempt,
                        schema=schema.__name__,
                        candidate=index,
                        candidates=len(candidates),
                        errors=_validation_error_details(exc),
                    ),
                )
            continue
    return None, len(candidates), has_fence


def _log_parse_failure(
    *,
    node: str,
    attempt: int,
    candidate_count: int,
    has_fence: bool,
) -> None:
    logger.warning(
        "结构化输出解析失败",
        extra=safe_extra(
            node=node,
            attempt=attempt,
            candidates=candidate_count,
            has_fence=has_fence,
        ),
    )


def _is_json_mode_unsupported(exc: Exception) -> bool:
    """判断错误是否因为端点不接受 response_format 参数。"""
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    if status != 400:
        return False
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("response_format", "json_object", "unsupported parameter", "not support")
    )


async def _invoke_raw(
    builder: Callable[..., Any],
    messages: Sequence[tuple[str, str]],
    *,
    node: str,
    attempt: int,
    step: str,
    model_role: str,
    payload_type: str = "structured_json",
) -> LLMCall:
    """原始 JSON 模式调用；端点拒绝该参数时同级别去掉参数重试一次。"""
    try:
        return await _call_llm(
            builder(json_mode=True),
            messages,
            node=node,
            step=step,
            attempt=attempt,
            model_role=model_role,
            payload_type=payload_type,
        )
    except Exception as exc:  # noqa: BLE001
        if not _is_json_mode_unsupported(exc):
            raise
        logger.warning(
            "端点不支持 JSON 模式参数，去掉 response_format 重试",
            extra=safe_extra(node=node, attempt=attempt, step=step, reason=type(exc).__name__),
        )
        return await _call_llm(
            builder(json_mode=False),
            messages,
            node=node,
            step=f"{step}_no_json",
            attempt=attempt,
            model_role=model_role,
            payload_type=payload_type,
        )


async def invoke_structured(
    schema: type[T],
    *,
    messages: Sequence[tuple[str, str]],
    settings: Settings | None = None,
    node: str = "unknown",
    temperature: float | None = None,
) -> StructuredResult:
    """四级降级的结构化调用；任何失败都返回 payload=None，不抛给节点。"""
    s = settings or get_settings()
    prompt_tokens = 0
    completion_tokens = 0
    total_duration_ms = 0

    def _primary_builder(*, json_mode: bool):
        return build_llm(s, temperature=temperature, json_mode=json_mode)

    def _fallback_builder(*, json_mode: bool):
        return build_fallback_llm(s, temperature=temperature, json_mode=json_mode)

    attempts: list[tuple[Callable[..., Any], Sequence[tuple[str, str]], int, str, str]] = [
        (_primary_builder, messages, 0, "primary_json_mode", "primary"),
        (_primary_builder, _append_hint(messages), 1, "primary_retry", "primary"),
        (_fallback_builder, messages, 2, "fallback_model", "fallback"),
    ]

    for builder, current_messages, attempt, step, model_role in attempts:
        attempt_started = perf_counter()
        try:
            call = await _invoke_raw(
                builder,
                current_messages,
                node=node,
                attempt=attempt,
                step=step,
                model_role=model_role,
                payload_type=schema.__name__,
            )
        except Exception as exc:  # noqa: BLE001
            total_duration_ms += max(0, int((perf_counter() - attempt_started) * 1000))
            logger.warning(
                "结构化输出调用失败",
                extra=safe_extra(
                    node=node,
                    attempt=attempt,
                    step=step,
                    model_role=model_role,
                    reason=type(exc).__name__,
                ),
            )
            continue

        total_duration_ms += max(0, int((perf_counter() - attempt_started) * 1000))
        response = call.response
        prompt_tokens += call.prompt_tokens
        completion_tokens += call.completion_tokens
        call_log = {
            "node": node,
            "step": call.step,
            "attempt": attempt,
            "model_role": call.model_role,
            "duration_ms": call.duration_ms,
            "prompt_tokens": call.prompt_tokens,
            "completion_tokens": call.completion_tokens,
            "token_source": call.token_source,
            "payload_type": schema.__name__,
            "tool_call_count": call.tool_call_count,
        }

        if isinstance(response, schema):
            _log_llm_call(status="success", **call_log)
            return StructuredResult(
                payload=response,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                fallback_count=attempt,
                duration_ms=total_duration_ms,
            )

        raw_text = getattr(response, "content", response)
        payload, candidate_count, has_fence = _parse_json_payload(
            raw_text, schema, node=node, attempt=attempt
        )
        if payload is not None:
            _log_llm_call(status="success", **call_log)
            return StructuredResult(
                payload=payload,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                fallback_count=attempt,
                duration_ms=total_duration_ms,
            )

        _log_llm_call(status="parse_failed", **call_log)
        _log_parse_failure(
            node=node,
            attempt=attempt,
            candidate_count=candidate_count,
            has_fence=has_fence,
        )

    logger.warning("结构化输出四级降级均未成功", extra=safe_extra(node=node))
    return StructuredResult(
        payload=None,
        prompt_tokens=prompt_tokens or _estimate_tokens(_messages_text(messages)),
        completion_tokens=completion_tokens,
        fallback_count=3,
        duration_ms=total_duration_ms,
    )


def _is_tools_unsupported(exc: Exception) -> bool:
    """判断错误是否因为端点不支持工具调用或 bind_tools。"""
    if isinstance(exc, (AttributeError, NotImplementedError)):
        return True
    response = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None) or getattr(response, "status_code", None)
    text = str(exc).lower()
    if status == 400:
        return any(
            marker in text
            for marker in (
                "tool",
                "function_call",
                "unsupported parameter",
                "not support",
            )
        )
    return "does not support bind_tools" in text


async def _invoke_tools_or_json(
    builder,
    tools,
    messages,
    *,
    node: str,
    attempt: int,
    step: str,
    model_role: str,
    fallback_schema_name: str,
) -> LLMCall:
    """优先尝试原生工具调用；端点不支持时退回原始 JSON 模式。"""
    try:
        return await _call_llm(
            builder(json_mode=False).bind_tools(list(tools)),
            messages,
            node=node,
            step=step,
            attempt=attempt,
            model_role=model_role,
            payload_type="tool_calls",
            tool_call_count=len(tools),
        )
    except Exception as exc:  # noqa: BLE001
        if not _is_tools_unsupported(exc):
            raise
        logger.warning(
            "端点不支持原生工具调用，改用结构化 JSON 降级",
            extra=safe_extra(node=node, attempt=attempt, step=step, reason=type(exc).__name__),
        )
        return await _invoke_raw(
            builder,
            messages,
            node=node,
            attempt=attempt,
            step=f"{step}_json",
            model_role=model_role,
            payload_type=fallback_schema_name,
        )


def _extract_tool_calls(response: Any, tools: Sequence[Any]) -> list[dict[str, Any]]:
    """只保留已注册工具的调用，并归一为可序列化字典。"""
    allowed = {
        getattr(tool, "name", None) for tool in tools if getattr(tool, "name", None) is not None
    }
    calls: list[dict[str, Any]] = []
    for item in getattr(response, "tool_calls", None) or []:
        if isinstance(item, dict):
            name = item.get("name")
            args = item.get("args") or {}
            call_id = item.get("id") or ""
        else:
            name = getattr(item, "name", None)
            args = getattr(item, "args", {}) or {}
            call_id = getattr(item, "id", "") or ""
        if name not in allowed:
            logger.warning("忽略未注册的工具调用", extra=safe_extra(reason="unregistered"))
            continue
        calls.append(
            {
                "name": str(name),
                "args": dict(args) if isinstance(args, dict) else {},
                "id": str(call_id),
            }
        )
    return calls


async def invoke_with_tools(
    tools: Sequence[Any],
    *,
    fallback_schema: type[T],
    messages: Sequence[tuple[str, str]],
    settings: Settings | None = None,
    node: str = "unknown",
    temperature: float | None = None,
) -> ToolInvocationResult:
    """工具选择调用：原生 tool_calls 优先，失败时降级为结构化 JSON 意图。"""
    s = settings or get_settings()
    prompt_tokens = 0
    completion_tokens = 0
    total_duration_ms = 0

    def _primary_builder(*, json_mode: bool):
        return build_llm(s, temperature=temperature, json_mode=json_mode)

    def _fallback_builder(*, json_mode: bool):
        return build_fallback_llm(s, temperature=temperature, json_mode=json_mode)

    attempts: list[tuple[Callable[..., Any], Sequence[tuple[str, str]], int, str, str]] = [
        (_primary_builder, messages, 0, "native_tools", "primary"),
        (_primary_builder, _append_hint(messages), 1, "native_tools_retry", "primary"),
        (_fallback_builder, messages, 2, "tools_fallback_model", "fallback"),
    ]

    for builder, current_messages, attempt, step, model_role in attempts:
        attempt_started = perf_counter()
        try:
            call = await _invoke_tools_or_json(
                builder,
                tools,
                current_messages,
                node=node,
                attempt=attempt,
                step=step,
                model_role=model_role,
                fallback_schema_name=fallback_schema.__name__,
            )
        except Exception as exc:  # noqa: BLE001
            total_duration_ms += max(0, int((perf_counter() - attempt_started) * 1000))
            logger.warning(
                "工具选择调用失败",
                extra=safe_extra(
                    node=node,
                    attempt=attempt,
                    step=step,
                    model_role=model_role,
                    reason=type(exc).__name__,
                ),
            )
            continue

        total_duration_ms += max(0, int((perf_counter() - attempt_started) * 1000))
        response = call.response
        prompt_tokens += call.prompt_tokens
        completion_tokens += call.completion_tokens
        call_log = {
            "node": node,
            "step": call.step,
            "attempt": attempt,
            "model_role": call.model_role,
            "duration_ms": call.duration_ms,
            "prompt_tokens": call.prompt_tokens,
            "completion_tokens": call.completion_tokens,
            "token_source": call.token_source,
            "payload_type": call.payload_type,
            "tool_call_count": call.tool_call_count,
        }

        tool_calls = _extract_tool_calls(response, tools)
        if tool_calls:
            _log_llm_call(status="success", **{**call_log, "tool_call_count": len(tool_calls)})
            return ToolInvocationResult(
                tool_calls=tool_calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                fallback_count=attempt,
                duration_ms=total_duration_ms,
            )

        raw_text = getattr(response, "content", response)
        payload, _, _ = _parse_json_payload(raw_text, fallback_schema, node=node, attempt=attempt)
        if payload is not None:
            _log_llm_call(
                status="success",
                **{
                    **call_log,
                    "payload_type": fallback_schema.__name__,
                    "tool_call_count": len(payload.tool_calls),
                },
            )
            return ToolInvocationResult(
                payload=payload,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                fallback_count=attempt,
                duration_ms=total_duration_ms,
            )

        _log_llm_call(status="parse_failed", **call_log)

    logger.warning("工具选择所有降级路径均未成功", extra=safe_extra(node=node))
    return ToolInvocationResult(
        prompt_tokens=prompt_tokens or _estimate_tokens(_messages_text(messages)),
        completion_tokens=completion_tokens,
        fallback_count=3,
        duration_ms=total_duration_ms,
    )


__all__ = [
    "StructuredResult",
    "ToolInvocationResult",
    "build_fallback_llm",
    "build_llm",
    "get_llm",
    "invoke_structured",
    "invoke_with_tools",
]
