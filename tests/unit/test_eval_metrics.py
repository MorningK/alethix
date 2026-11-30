"""M5 指标模块单元测试。"""

from __future__ import annotations

import json

from scripts import eval_metrics


def test_load_cases_reads_required_fields(tmp_path):
    path = tmp_path / "cases.jsonl"
    path.write_text(
        json.dumps(
            {
                "id": "C-1",
                "question": "问题？",
                "document_ids": ["doc-1"],
                "expected_points": ["要点"],
                "expected_chunk_ids": ["chunk-1"],
                "has_conflict": True,
                "answerable": False,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    cases = eval_metrics.load_cases(path)
    assert len(cases) == 1
    assert cases[0].id == "C-1"
    assert cases[0].has_conflict is True
    assert cases[0].answerable is False


def test_score_case_covers_points_and_citations():
    case = eval_metrics.EvalCase(
        id="C-2",
        question="保留期？",
        document_ids=["doc-1"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    result, review = eval_metrics.score_case(
        case,
        {
            "answer": "数据保留期为 90 天。",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
        },
    )
    assert review is False
    assert result.evidence_coverage == 1.0
    assert result.citation_accuracy == 1.0
    assert result.supported_sentence_count == result.sentence_count


def test_refusal_case_is_not_hallucination():
    case = eval_metrics.EvalCase(
        id="C-3",
        question="价格？",
        document_ids=["doc-1"],
        expected_points=[],
        answerable=False,
    )
    result, review = eval_metrics.score_case(
        case,
        {"answer": "未找到相关信息。", "citations": [], "iteration_count": 1, "duration_ms": 80},
    )
    assert review is False
    assert result.refusal_correct is True
    assert result.supported_sentence_count == result.sentence_count


def test_conflict_recognition_and_gate_failures():
    case = eval_metrics.EvalCase(
        id="C-4",
        question="差异？",
        document_ids=["doc-1", "doc-2"],
        expected_points=["不满足"],
        has_conflict=True,
    )
    result, _ = eval_metrics.score_case(
        case,
        {
            "answer": "两份文档存在冲突。",
            "citations": [],
            "iteration_count": 5,
            "duration_ms": 30000,
        },
    )
    report = eval_metrics.compute_report([result], gates=eval_metrics.DEFAULT_GATES)
    assert result.conflict_recognized is True
    assert "证据覆盖率低于阈值" in report.gate_failures
    assert "平均轮次超过发版门禁" in report.gate_failures
    assert "端到端 P95 超过阈值" in report.gate_failures


def test_compute_report_p95_and_manual_review_markdown(tmp_path):
    results = [
        eval_metrics.EvalResult(
            case_id="A",
            answer="ok",
            citations=[],
            iteration_count=2,
            duration_ms=100,
            evidence_coverage=0.9,
            citation_accuracy=1.0,
            supported_sentence_count=1,
            sentence_count=1,
        ),
        eval_metrics.EvalResult(
            case_id="B",
            answer="ok",
            citations=[],
            iteration_count=2,
            duration_ms=300,
            evidence_coverage=0.9,
            citation_accuracy=1.0,
            supported_sentence_count=1,
            sentence_count=1,
            manual_review=True,
        ),
    ]
    report = eval_metrics.compute_report(results)
    assert report.p95_latency_ms == 290
    assert report.manual_review_item_ids == ["B"]
    markdown = eval_metrics.format_report_markdown(report)
    assert "`B`" in markdown
    assert "门禁失败" in markdown
