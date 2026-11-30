"""M5 评测 runner 单元测试。"""

from __future__ import annotations

import json

import pytest

from scripts import eval_runner
from scripts.eval_metrics import EvalCase


class FakeClient:
    def __init__(self, base_url: str, user_id: str, timeout: float) -> None:
        self.base_url = base_url
        self.closed = False
        self.asked: list[tuple[str, list[str]]] = []
        self.sessions_created: list[list[str]] = []

    def close(self) -> None:
        self.closed = True

    def upload(self, path):
        return {"document_id": f"real-{path.stem}"}

    def status(self, document_id: str):
        return {"status": "ready"}

    def create_session(self, document_ids: list[str]) -> str:
        self.sessions_created.append(list(document_ids))
        return f"session-{len(self.sessions_created)}"

    def ask(self, case: EvalCase, session_id: str, document_ids: list[str]):
        self.asked.append((case.id, document_ids))
        return {
            "answer": "数据保留期为 90 天。",
            "citations": [{"quote": "[chunk:kp_001] 数据保留期为 90 天"}],
            "iteration_count": 2,
            "duration_ms": 100,
            "stop_reason": "sufficient",
            "iterations": [
                {"iteration": 1, "retrieval_duration_ms": 20},
                {"iteration": 2, "retrieval_duration_ms": 30},
            ],
        }


def test_prepare_corpus_and_resolve(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("x", encoding="utf-8")
    mapping = eval_runner.prepare_corpus(FakeClient("http://x", "u", 1), {"doc-a": "a.md"}, corpus)
    assert mapping == {"doc-a": "real-a"}
    case = EvalCase(id="C", question="q", document_ids=["doc-a"], expected_points=[])
    assert eval_runner.resolve_case_documents(case, mapping) == ["real-a"]


def test_resolve_missing_document_raises():
    case = EvalCase(id="C", question="q", document_ids=["missing"], expected_points=[])
    with pytest.raises(KeyError):
        eval_runner.resolve_case_documents(case, {})


def test_run_eval_aggregates_report():
    client = FakeClient("http://x", "u", 1)
    case = EvalCase(
        id="C-1",
        question="q",
        document_ids=["doc-a"],
        expected_points=["数据保留期为 90 天"],
        expected_chunk_ids=["kp_001"],
    )
    report = eval_runner.run_eval(
        client,
        [case],
        {"doc-a": "real-a"},
        gates=eval_runner.eval_metrics.DEFAULT_GATES,
    )
    assert report.total == 1
    assert report.evidence_coverage == 1.0
    assert report.gate_failures == []
    assert report.retrieval_sample_count == 2
    assert client.asked == [("C-1", ["real-a"])]
    assert client.sessions_created == [["real-a"]]


def test_main_writes_report_and_review(tmp_path, monkeypatch):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "a.md").write_text("x", encoding="utf-8")
    (corpus / "manifest.json").write_text(json.dumps({"doc-a": "a.md"}), encoding="utf-8")
    cases_path = tmp_path / "questions.jsonl"
    cases_path.write_text(
        json.dumps(
            {
                "id": "C-1",
                "question": "q",
                "document_ids": ["doc-a"],
                "expected_points": ["数据保留期为 90 天"],
                "expected_chunk_ids": ["kp_001"],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    gates_path = tmp_path / "gates.json"
    gates_path.write_text("{}", encoding="utf-8")
    report_path = tmp_path / "report.json"
    review_path = tmp_path / "review.md"

    monkeypatch.setattr(eval_runner, "EvalClient", FakeClient)
    exit_code = eval_runner.main(
        [
            "--cases",
            str(cases_path),
            "--manifest",
            str(corpus / "manifest.json"),
            "--corpus-dir",
            str(corpus),
            "--gates",
            str(gates_path),
            "--output",
            str(report_path),
            "--review-output",
            str(review_path),
        ]
    )
    assert exit_code == 0
    payload = json.loads(report_path.read_text(encoding="utf-8"))
    assert payload["report"]["total"] == 1
    assert "人工复核" in review_path.read_text(encoding="utf-8")
