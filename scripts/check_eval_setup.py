"""CI 轻量自检：校验评测集、语料、门禁配置与指标函数。

不访问网络，不调用 LLM，可在每次 PR 中执行。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from scripts import eval_metrics  # noqa: E402
from scripts.eval_metrics import EvalCase, EvalResult  # noqa: E402


def validate_cases(cases: Sequence[EvalCase], minimum: int = 30) -> list[str]:
    issues: list[str] = []
    if len(cases) < minimum:
        issues.append(f"评测题不足：{len(cases)} < {minimum}")
    prefixes = {case.id.split("-")[0] for case in cases}
    for prefix in ("KP", "DT", "CMP", "XD", "NA"):
        if prefix not in prefixes:
            issues.append(f"评测集缺少 {prefix} 类题目")
    if not any(not case.answerable for case in cases):
        issues.append("评测集缺少无答案场景")
    if not any(case.has_conflict for case in cases):
        issues.append("评测集缺少冲突场景")
    return issues


def validate_manifest(
    manifest: Mapping[str, str], corpus_dir: Path, cases: Sequence[EvalCase]
) -> list[str]:
    issues: list[str] = []
    for logical_id, filename in manifest.items():
        if not (corpus_dir / filename).exists():
            issues.append(f"语料缺失：{logical_id} -> {filename}")
    for case in cases:
        missing = [doc_id for doc_id in case.document_ids if doc_id not in manifest]
        if missing:
            issues.append(f"{case.id} 引用未登记文档：{', '.join(missing)}")
    return issues


def validate_gates(gates: Mapping[str, float]) -> list[str]:
    return [f"门禁阈值缺失：{key}" for key in eval_metrics.DEFAULT_GATES if key not in gates]


def self_check_gates(gates: Mapping[str, float]) -> list[str]:
    """用一组合成通过样本验证门禁阈值不会误报。"""
    results = [
        EvalResult(
            case_id="self-check",
            answer="ok",
            citations=[{"quote": "ok"}],
            iteration_count=2,
            duration_ms=100,
            evidence_coverage=0.95,
            citation_accuracy=1.0,
            supported_sentence_count=1,
            sentence_count=1,
            conflict_recognized=True,
            refusal_correct=True,
            retrieval_duration_ms=[100],
            retrieval_expected_count=1,
        )
    ]
    report = eval_metrics.compute_report(results, gates=gates)
    return [f"门禁自检误报：{failure}" for failure in report.gate_failures]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验 M5 评测配置")
    parser.add_argument("--cases", default="tests/eval/questions.jsonl")
    parser.add_argument("--manifest", default="tests/eval/corpus/manifest.json")
    parser.add_argument("--corpus-dir", default="tests/eval/corpus")
    parser.add_argument("--gates", default="tests/eval/gates.json")
    return parser


def check(cases_path: Path, manifest_path: Path, corpus_dir: Path, gates_path: Path) -> list[str]:
    cases = eval_metrics.load_cases(cases_path)
    manifest = {
        str(key): str(value)
        for key, value in json.loads(manifest_path.read_text(encoding="utf-8")).items()
    }
    gates = eval_metrics.load_gates(gates_path)
    issues: list[str] = []
    issues.extend(validate_cases(cases))
    issues.extend(validate_manifest(manifest, corpus_dir, cases))
    issues.extend(validate_gates(gates))
    issues.extend(self_check_gates(gates))
    return issues


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    issues = check(Path(args.cases), Path(args.manifest), Path(args.corpus_dir), Path(args.gates))
    if issues:
        for issue in issues:
            print(issue, file=sys.stderr)
        return 1
    print("M5 评测配置自检通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
