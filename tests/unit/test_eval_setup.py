"""CI 评测配置自检单元测试。"""

from __future__ import annotations

from pathlib import Path

from scripts import check_eval_setup
from scripts.eval_metrics import EvalCase

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_validate_cases_detects_missing_categories():
    cases = [
        EvalCase(id="KP-001", question="q", document_ids=["d"], expected_points=["p"]),
        EvalCase(
            id="NA-001", question="q", document_ids=["d"], expected_points=[], answerable=False
        ),
    ]
    issues = check_eval_setup.validate_cases(cases, minimum=2)
    assert any("DT" in issue for issue in issues)
    assert any("CMP" in issue for issue in issues)
    assert any("XD" in issue for issue in issues)


def test_check_with_real_dataset(tmp_path):
    issues = check_eval_setup.check(
        _PROJECT_ROOT / "tests" / "eval" / "questions.jsonl",
        _PROJECT_ROOT / "tests" / "eval" / "corpus" / "manifest.json",
        _PROJECT_ROOT / "tests" / "eval" / "corpus",
        _PROJECT_ROOT / "tests" / "eval" / "gates.json",
    )
    assert issues == []


def test_self_check_gates_reports_bad_threshold():
    gates = dict(check_eval_setup.eval_metrics.DEFAULT_GATES)
    gates["evidence_coverage_min"] = 1.01
    issues = check_eval_setup.self_check_gates(gates)
    assert issues


def test_manifest_validation(tmp_path):
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    cases = [EvalCase(id="C-1", question="q", document_ids=["doc-a"], expected_points=[])]
    issues = check_eval_setup.validate_manifest({"doc-a": "a.md"}, tmp_path, cases)
    assert issues == []
