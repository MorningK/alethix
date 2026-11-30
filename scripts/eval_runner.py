"""M5 评测集批量跑分 CLI。

读取 tests/eval/questions.jsonl，上传语料、调用真实问答接口，输出质量报告与人工复核清单。
实现依据：prd/06-roadmap-and-risks.md §4。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from scripts import eval_metrics  # noqa: E402
from scripts.eval_metrics import EvalCase, EvalReport  # noqa: E402

_DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1/"
_DEFAULT_USER_ID = "00000000-0000-0000-0000-000000000001"


def _normalize_base_url(url: str) -> str:
    return url.rstrip("/") + "/"


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
    except ValueError:
        pass
    return response.text[:200] or f"HTTP {response.status_code}"


class EvalClient:
    """评测专用 HTTP 客户端，只依赖公开 API。"""

    def __init__(self, base_url: str, user_id: str, timeout_seconds: float) -> None:
        self._client = httpx.Client(
            base_url=_normalize_base_url(base_url),
            headers={"X-User-Id": user_id},
            timeout=timeout_seconds,
        )

    def close(self) -> None:
        self._client.close()

    def upload(self, path: Path) -> dict[str, Any]:
        response = self._client.post(
            "documents/upload",
            files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        )
        if response.status_code >= 400:
            raise RuntimeError(f"上传 {path.name} 失败: {_error_message(response)}")
        return response.json()

    def status(self, document_id: str) -> dict[str, Any]:
        response = self._client.get(f"documents/{document_id}/status")
        if response.status_code >= 400:
            raise RuntimeError(f"查询文档状态失败: {_error_message(response)}")
        return response.json()

    def create_session(self, document_ids: list[str]) -> str:
        response = self._client.post(
            "sessions",
            json={"title": "M5 评测", "default_document_ids": document_ids},
        )
        if response.status_code >= 400:
            raise RuntimeError(f"创建评测会话失败: {_error_message(response)}")
        return str(response.json()["session_id"])

    def ask(self, case: EvalCase, session_id: str, document_ids: list[str]) -> dict[str, Any]:
        response = self._client.post(
            "ask",
            json={
                "session_id": session_id,
                "question": case.question,
                "document_ids": document_ids,
                "max_iterations": 3,
            },
        )
        if response.status_code >= 400:
            raise RuntimeError(f"{case.id} 请求失败: {_error_message(response)}")
        return response.json()


def load_manifest(path: Path) -> dict[str, str]:
    """读取逻辑文档 ID → 语料文件名的映射。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError(f"语料 manifest 为空或格式错误: {path}")
    return {str(key): str(value) for key, value in data.items()}


def prepare_corpus(
    client: EvalClient,
    manifest: dict[str, str],
    corpus_dir: Path,
    *,
    ready_timeout_seconds: float = 180,
    poll_interval_seconds: float = 2,
) -> dict[str, str]:
    """上传语料并等待 ready，返回逻辑 ID → 运行时 document_id。"""
    resolved: dict[str, str] = {}
    for logical_id, filename in manifest.items():
        path = corpus_dir / filename
        if not path.exists():
            raise FileNotFoundError(f"语料缺失: {path}")
        upload = client.upload(path)
        document_id = str(upload["document_id"])
        deadline = time.monotonic() + ready_timeout_seconds
        while True:
            status_payload = client.status(document_id)
            status = str(status_payload.get("status", ""))
            if status == "ready":
                resolved[logical_id] = document_id
                break
            if status == "failed":
                error = status_payload.get("error") or {}
                raise RuntimeError(f"语料 {filename} 处理失败: {error.get('message', '未知错误')}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"语料 {filename} 等待 ready 超时")
            time.sleep(poll_interval_seconds)
    return resolved


def resolve_case_documents(case: EvalCase, document_map: dict[str, str]) -> list[str]:
    missing = [doc_id for doc_id in case.document_ids if doc_id not in document_map]
    if missing:
        raise KeyError(f"{case.id} 引用了未准备的文档: {', '.join(missing)}")
    return [document_map[doc_id] for doc_id in case.document_ids]


def run_eval(
    client: EvalClient,
    cases: list[EvalCase],
    document_map: dict[str, str],
    session_id: str,
    *,
    gates: dict[str, float],
    workers: int = 1,
    baseline_evidence_coverage: float | None = None,
) -> EvalReport:
    """并发执行评测题并汇总报告。"""

    def run_one(case: EvalCase) -> tuple[Any, Any]:
        started = time.perf_counter()
        try:
            document_ids = resolve_case_documents(case, document_map)
            response = client.ask(case, session_id, document_ids)
            response.setdefault("duration_ms", int((time.perf_counter() - started) * 1000))
        except Exception as exc:  # 单题失败不阻断整批评测
            response = {
                "answer": "",
                "citations": [],
                "iteration_count": 0,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "error": str(exc),
            }
        return case, eval_metrics.score_case(case, response)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        scored = list(executor.map(run_one, cases))

    results = [result for _, (result, _) in scored]
    return eval_metrics.compute_report(
        results,
        gates=gates,
        baseline_evidence_coverage=baseline_evidence_coverage,
    )


def _load_baseline(path: Path | None) -> float | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    report = data.get("report", data)
    value = report.get("evidence_coverage")
    return float(value) if value is not None else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="运行 Alethix M5 质量评测")
    parser.add_argument("--base-url", default=_DEFAULT_BASE_URL, help="后端 API 基础路径")
    parser.add_argument("--user-id", default=_DEFAULT_USER_ID, help="评测用户 UUID")
    parser.add_argument("--cases", default="tests/eval/questions.jsonl", help="评测集 JSONL")
    parser.add_argument("--manifest", default="tests/eval/corpus/manifest.json", help="语料映射")
    parser.add_argument("--corpus-dir", default="tests/eval/corpus", help="语料目录")
    parser.add_argument("--gates", default="tests/eval/gates.json", help="门禁阈值配置")
    parser.add_argument("--output", default="tests/eval/last_report.json", help="JSON 报告路径")
    parser.add_argument("--review-output", default="tests/eval/last_review.md", help="复核清单路径")
    parser.add_argument("--baseline", help="上一版报告 JSON，用于覆盖率下降门禁")
    parser.add_argument("--limit", type=int, help="只跑前 N 题")
    parser.add_argument("--workers", type=int, default=1, help="并发评测线程数")
    parser.add_argument("--timeout", type=float, default=120, help="单请求超时秒数")
    parser.add_argument("--ready-timeout", type=float, default=180, help="等待语料 ready 秒数")
    parser.add_argument(
        "--allow-gate-failure",
        action="store_true",
        help="门禁失败时仍返回 0（默认返回 1）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cases = eval_metrics.load_cases(args.cases)
    if args.limit is not None:
        cases = cases[: max(0, args.limit)]
    if not cases:
        raise ValueError("评测集为空或 --limit 过滤后为空")

    gates = eval_metrics.load_gates(args.gates)
    manifest = load_manifest(Path(args.manifest))
    baseline = _load_baseline(Path(args.baseline)) if args.baseline else None

    client = EvalClient(args.base_url, args.user_id, args.timeout)
    try:
        document_map = prepare_corpus(
            client,
            manifest,
            Path(args.corpus_dir),
            ready_timeout_seconds=args.ready_timeout,
        )
        all_documents = list(document_map.values())
        session_id = client.create_session(all_documents)
        report = run_eval(
            client,
            cases,
            document_map,
            session_id,
            gates=gates,
            workers=args.workers,
            baseline_evidence_coverage=baseline,
        )
    finally:
        client.close()

    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "base_url": _normalize_base_url(args.base_url),
        "cases_file": str(args.cases),
        "report": report.to_dict(),
        "case_questions": [case.question for case in cases],
    }
    output = Path(args.output)
    review_output = Path(args.review_output)
    output.parent.mkdir(parents=True, exist_ok=True)
    review_output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    review_output.write_text(eval_metrics.format_report_markdown(report), encoding="utf-8")

    print(f"评测完成：{report.total} 题，报告 {output}，复核清单 {review_output}")
    if report.gate_failures:
        print("门禁未通过：" + "；".join(report.gate_failures), file=sys.stderr)
        return 0 if args.allow_gate_failure else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
