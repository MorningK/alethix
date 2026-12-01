"""M5 评测指标纯函数。

指标定义来自 prd/06-roadmap-and-risks.md §4.3 / §4.4。
本模块不访问网络或数据库，便于单元测试与 runner 复用。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

DEFAULT_GATES: dict[str, float] = {
    "evidence_coverage_min": 0.85,
    "citation_accuracy_min": 0.95,
    "hallucination_rate_max": 0.03,
    "conflict_recognition_rate_min": 0.80,
    "refusal_accuracy_min": 0.90,
    "average_iterations_min": 1.5,
    "average_iterations_max": 2.5,
    "average_iterations_gate_max": 4.0,
    "p95_latency_ms_max": 25000.0,
    "eval_pass_rate_min": 0.80,
    "single_retrieval_p95_ms_max": 800.0,
}

_CONFLICT_MARKERS = ("冲突", "不一致", "差异", "矛盾", "conflict", "differ", "inconsist")
_REFUSAL_MARKERS = (
    "未找到",
    "没有足够",
    "没有找到",
    "不足",
    "无法回答",
    "无法确认",
    "not found",
    "insufficient",
    "no evidence",
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"[,，、]|并且|且|同时|以及|但是|但|而且")


@dataclass(frozen=True)
class EvalCase:
    """一条评测题；document_ids 为 corpus manifest 中的稳定逻辑 ID。"""

    id: str
    question: str
    document_ids: list[str]
    expected_points: list[str]
    expected_chunk_ids: list[str] = field(default_factory=list)
    has_conflict: bool = False
    answerable: bool = True


@dataclass(frozen=True)
class EvalResult:
    """单题评测结果。"""

    case_id: str
    answer: str
    citations: list[dict[str, Any]]
    iteration_count: int
    duration_ms: int
    stop_reason: str | None = None
    error: str | None = None
    evidence_coverage: float = 0.0
    citation_accuracy: float = 1.0
    supported_sentence_count: int = 0
    sentence_count: int = 0
    conflict_recognized: bool | None = None
    refusal_correct: bool | None = None
    manual_review: bool = False
    retrieval_duration_ms: list[int] = field(default_factory=list)
    retrieval_expected_count: int = 0


@dataclass(frozen=True)
class EvalReport:
    """汇总报告。"""

    total: int
    evidence_coverage: float
    citation_accuracy: float
    hallucination_rate: float
    conflict_recognition_rate: float
    refusal_accuracy: float
    average_iterations: float
    p95_latency_ms: int
    retrieval_p95_ms: int = 0
    retrieval_sample_count: int = 0
    retrieval_expected_count: int = 0
    retrieval_missing_cases: list[str] = field(default_factory=list)
    eval_pass_rate: float = 0.0
    manual_review_item_ids: list[str] = field(default_factory=list)
    gate_failures: list[str] = field(default_factory=list)
    baseline_evidence_coverage: float | None = None
    results: list[EvalResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["results"] = [asdict(result) for result in self.results]
        return payload


def load_cases(path: str | Path) -> list[EvalCase]:
    """读取 JSONL 评测集，缺失 id 时按行号生成稳定 ID。"""
    cases: list[EvalCase] = []
    for line_no, raw_line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        data = json.loads(line)
        missing = [
            key for key in ("question", "document_ids", "expected_points") if key not in data
        ]
        if missing:
            raise ValueError(f"{path}:{line_no} 缺少字段: {', '.join(missing)}")
        cases.append(
            EvalCase(
                id=str(data.get("id", f"case-{line_no:03d}")),
                question=str(data["question"]),
                document_ids=[str(item) for item in data["document_ids"]],
                expected_points=[str(item) for item in data["expected_points"]],
                expected_chunk_ids=[str(item) for item in data.get("expected_chunk_ids", [])],
                has_conflict=bool(data.get("has_conflict", False)),
                answerable=bool(data.get("answerable", True)),
            )
        )
    if not cases:
        raise ValueError(f"评测集为空: {path}")
    return cases


def load_gates(path: str | Path | None = None) -> dict[str, float]:
    """读取门禁阈值；文件不存在时返回 PRD 默认值。"""
    gates = dict(DEFAULT_GATES)
    if path is None:
        return gates
    gate_path = Path(path)
    if not gate_path.exists():
        return gates
    data = json.loads(gate_path.read_text(encoding="utf-8"))
    for key, value in data.items():
        if key in gates and isinstance(value, (int, float)):
            gates[key] = float(value)
    return gates


def _normalize(text: str | None) -> str:
    return (text or "").strip().lower()


def _contains_any(haystack: str, needles: Sequence[str]) -> bool:
    normalized = _normalize(haystack)
    return any(_normalize(needle) in normalized for needle in needles if _normalize(needle))


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if len(part.strip()) >= 2]


def _citation_quotes(citations: Sequence[Mapping[str, Any]]) -> str:
    return "\n".join(str(citation.get("quote", "")) for citation in citations)


def _coverage(case: EvalCase, answer: str, quotes: str) -> float:
    if not case.expected_points:
        return 1.0
    evidence = f"{answer}\n{quotes}"
    covered = sum(1 for point in case.expected_points if _contains_any(evidence, [point]))
    return covered / len(case.expected_points)


def _citation_accuracy(
    case: EvalCase, citations: Sequence[Mapping[str, Any]]
) -> tuple[float, list[str]]:
    markers = list(case.expected_chunk_ids) + list(case.expected_points)
    if not case.answerable:
        return (1.0 if not citations else 0.0), []
    if not citations:
        return 0.0, []
    valid = [
        citation for citation in citations if _contains_any(str(citation.get("quote", "")), markers)
    ]
    review = [case.id] if len(valid) != len(citations) else []
    return len(valid) / len(citations), review


def _hallucination(case: EvalCase, answer: str, quotes: str) -> tuple[int, int, bool]:
    """按独立断言逐条判定支撑，避免一个正确要点掩盖同句错误断言。"""
    clauses: list[str] = []
    for sentence in _split_sentences(answer):
        clauses.extend(part.strip() for part in _CLAUSE_SPLIT_RE.split(sentence))
    clauses = [clause for clause in clauses if len(clause) >= 2]
    if not clauses:
        return 0, 0, False
    markers = list(case.expected_points) + list(case.expected_chunk_ids)
    supported = 0
    for clause in clauses:
        refusal_supported = not case.answerable and _contains_any(clause, _REFUSAL_MARKERS)
        if (
            refusal_supported
            or _contains_any(clause, markers)
            or _contains_any(quotes, [clause[:24]])
        ):
            supported += 1
    unsupported = len(clauses) - supported
    return supported, len(clauses), unsupported > 0


def score_case(case: EvalCase, response: Mapping[str, Any]) -> tuple[EvalResult, bool]:
    """对单题响应打分，返回评测结果与是否需要人工复核。"""
    answer = str(response.get("answer", ""))
    citations = list(response.get("citations") or [])
    quotes = _citation_quotes(citations)
    coverage = _coverage(case, answer, quotes)
    citation_accuracy, citation_review = _citation_accuracy(case, citations)
    supported, sentence_count, hallucination_review = _hallucination(case, answer, quotes)
    conflict_recognized = None
    if case.has_conflict:
        conflict_recognized = _contains_any(answer, _CONFLICT_MARKERS)
    refusal_correct = None
    if not case.answerable:
        refusal_correct = _contains_any(answer, _REFUSAL_MARKERS)
    error = response.get("error")
    if not answer.strip() and not error:
        error = "empty_answer"
    manual_review = bool(error) or citation_review or hallucination_review

    raw_durations = response.get("retrieval_duration_ms")
    if not isinstance(raw_durations, list):
        raw_durations = [
            item.get("retrieval_duration_ms", 0)
            for item in response.get("iterations", [])
            if isinstance(item, Mapping)
        ]
    retrieval_durations: list[int] = []
    for value in raw_durations:
        try:
            retrieval_durations.append(max(0, int(value or 0)))
        except (TypeError, ValueError):
            continue

    iteration_count = int(response.get("iteration_count", 0) or 0)
    result = EvalResult(
        case_id=case.id,
        answer=answer,
        citations=citations,
        iteration_count=iteration_count,
        duration_ms=int(response.get("duration_ms", 0) or 0),
        stop_reason=response.get("stop_reason"),
        error=str(error) if error else None,
        evidence_coverage=coverage,
        citation_accuracy=citation_accuracy,
        supported_sentence_count=supported,
        sentence_count=sentence_count,
        conflict_recognized=conflict_recognized,
        refusal_correct=refusal_correct,
        manual_review=manual_review,
        retrieval_duration_ms=retrieval_durations,
        retrieval_expected_count=max(1, iteration_count),
    )
    return result, manual_review


def _percentile(values: Sequence[int], percentile: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower))


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _case_passed(result: EvalResult) -> bool:
    if result.error or result.evidence_coverage < 0.6 or result.manual_review:
        return False
    if result.conflict_recognized is False or result.refusal_correct is False:
        return False
    return True


def compute_report(
    results: Sequence[EvalResult],
    *,
    gates: Mapping[str, float] | None = None,
    baseline_evidence_coverage: float | None = None,
) -> EvalReport:
    """汇总单题结果；gates 传入时同时计算 gate_failures。"""
    conflict_results = [r for r in results if r.conflict_recognized is not None]
    refusal_results = [r for r in results if r.refusal_correct is not None]
    total_sentences = sum(r.sentence_count for r in results)
    unsupported = sum(r.sentence_count - r.supported_sentence_count for r in results)
    retrieval_samples = [value for r in results for value in r.retrieval_duration_ms if value > 0]
    retrieval_expected = 0
    retrieval_missing_cases: list[str] = []
    for result in results:
        expected = result.retrieval_expected_count or max(1, result.iteration_count)
        retrieval_expected += expected
        actual = sum(1 for value in result.retrieval_duration_ms if value > 0)
        if actual < expected:
            retrieval_missing_cases.append(result.case_id)
    report = EvalReport(
        total=len(results),
        evidence_coverage=_mean([r.evidence_coverage for r in results]),
        citation_accuracy=_mean([r.citation_accuracy for r in results]),
        hallucination_rate=unsupported / total_sentences if total_sentences else 0.0,
        conflict_recognition_rate=(
            _mean([1.0 if r.conflict_recognized else 0.0 for r in conflict_results])
            if conflict_results
            else 1.0
        ),
        refusal_accuracy=(
            _mean([1.0 if r.refusal_correct else 0.0 for r in refusal_results])
            if refusal_results
            else 1.0
        ),
        average_iterations=_mean([float(r.iteration_count) for r in results]),
        p95_latency_ms=_percentile([r.duration_ms for r in results], 0.95),
        retrieval_p95_ms=_percentile(retrieval_samples, 0.95),
        retrieval_sample_count=len(retrieval_samples),
        retrieval_expected_count=retrieval_expected,
        retrieval_missing_cases=retrieval_missing_cases,
        eval_pass_rate=_mean([1.0 if _case_passed(r) else 0.0 for r in results]),
        manual_review_item_ids=[r.case_id for r in results if r.manual_review],
        baseline_evidence_coverage=baseline_evidence_coverage,
        results=list(results),
    )
    if gates is not None:
        report = replace(report, gate_failures=evaluate_gates(report, gates))
    return report


def evaluate_gates(report: EvalReport, gates: Mapping[str, float]) -> list[str]:
    """返回未通过的门禁描述，空列表表示全部通过。"""
    failures: list[str] = []
    if report.evidence_coverage < gates.get("evidence_coverage_min", 0.85):
        failures.append("证据覆盖率低于阈值")
    if report.citation_accuracy < gates.get("citation_accuracy_min", 0.95):
        failures.append("引用准确率低于阈值")
    if report.hallucination_rate > gates.get("hallucination_rate_max", 0.03):
        failures.append("幻觉率高于阈值")
    if report.conflict_recognition_rate < gates.get("conflict_recognition_rate_min", 0.80):
        failures.append("冲突识别率低于阈值")
    if report.refusal_accuracy < gates.get("refusal_accuracy_min", 0.90):
        failures.append("拒答准确率低于阈值")
    average_iterations = report.average_iterations
    if average_iterations > gates.get("average_iterations_gate_max", 4.0):
        failures.append("平均轮次超过发版门禁")
    elif average_iterations < gates.get("average_iterations_min", 1.5):
        failures.append("平均轮次低于目标区间")
    elif average_iterations > gates.get("average_iterations_max", 2.5):
        failures.append("平均轮次高于目标区间")
    if report.p95_latency_ms > gates.get("p95_latency_ms_max", 25000.0):
        failures.append("端到端 P95 超过阈值")
    if report.retrieval_missing_cases:
        failures.append(
            "缺少单轮检索耗时数据"
            if report.retrieval_sample_count == 0
            else "部分评测题缺少单轮检索耗时数据"
        )
    elif report.retrieval_p95_ms > gates.get("single_retrieval_p95_ms_max", 800.0):
        failures.append("单轮检索 P95 超过阈值")
    if report.eval_pass_rate < gates.get("eval_pass_rate_min", 0.80):
        failures.append("评测集通过率低于阈值")
    if (
        report.baseline_evidence_coverage is not None
        and report.baseline_evidence_coverage - report.evidence_coverage > 0.05
    ):
        failures.append("证据覆盖率相对基线下降超过 5 个百分点")
    return failures


def format_report_markdown(report: EvalReport) -> str:
    """生成人工复核清单。"""
    lines = [
        "# M5 评测人工复核清单",
        "",
        f"- 总题数：{report.total}",
        f"- 证据覆盖率：{report.evidence_coverage:.1%}",
        f"- 引用准确率：{report.citation_accuracy:.1%}",
        f"- 幻觉率：{report.hallucination_rate:.1%}",
        f"- 平均轮次：{report.average_iterations:.2f}",
        f"- P95 耗时：{report.p95_latency_ms} ms",
        f"- 单轮检索 P95：{report.retrieval_p95_ms} ms（样本 {report.retrieval_sample_count}/{report.retrieval_expected_count}）",
        f"- 缺失检索耗时样本：{', '.join(report.retrieval_missing_cases) or '无'}",
        f"- 门禁失败：{', '.join(report.gate_failures) or '无'}",
        "",
        "## 需要人工复核",
        "",
    ]
    if report.manual_review_item_ids:
        lines.extend(f"- `{case_id}`" for case_id in report.manual_review_item_ids)
    else:
        lines.append("- 无")
    return "\n".join(lines) + "\n"
