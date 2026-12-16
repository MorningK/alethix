"""API-7 流式问答接口契约测试。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import ask as ask_api  # noqa: F401  # 确保路由模块已加载
from app.api.deps import get_settings_dep
from app.core.config import get_settings
from app.core.errors import ERR_ASK_BAD_QUESTION, ERR_SESSION_BUSY, ApiError
from app.db.postgres import get_session
from app.main import app
from app.schemas.ask import AskRequest
from app.services import agent_service, ask_service, sse_event_service
from app.services.agent_service import ResearchResult
from app.services.ask_service import AskLock, AskPrepared
from app.services.sse_event_service import InMemorySSEEventStore

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
SESSION_ID = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
RUN_ID = "c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f"
HEADERS = {"X-User-Id": USER_ID}
PAYLOAD = {"session_id": SESSION_ID, "question": "主要风险有哪些？", "document_ids": []}


class FakeCancelService:
    def __init__(self):
        self.requested = False
        self._cancelling: set[str] = set()
        self.tasks: dict = {}
        self.registered: list[str] = []
        self.unregistered: list[str] = []
        self.cleared: list[str] = []
        self.cancel_calls: list[str] = []

    async def is_requested(self, agent_run_id: str) -> bool:
        return self.requested or agent_run_id in self._cancelling

    async def request_cancel(self, agent_run_id: str) -> None:
        self.requested = True
        self._cancelling.add(agent_run_id)

    def register_task(self, agent_run_id: str, task) -> None:
        self.tasks[agent_run_id] = task
        self.registered.append(agent_run_id)

    def unregister_task(self, agent_run_id: str) -> None:
        self.tasks.pop(agent_run_id, None)
        self.unregistered.append(agent_run_id)

    def cancel_local(self, agent_run_id: str) -> bool:
        self.cancel_calls.append(agent_run_id)
        self._cancelling.add(agent_run_id)
        task = self.tasks.get(agent_run_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def is_cancelling(self, agent_run_id: str) -> bool:
        return agent_run_id in self._cancelling

    async def clear_request(self, agent_run_id: str) -> None:
        self.cleared.append(agent_run_id)
        self._cancelling.discard(agent_run_id)


class DummyDb:
    async def execute(self, stmt, params=None):
        return None

    async def get(self, model, key):
        return None

    def add(self, item):
        return None

    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.fixture(autouse=True)
def stream_env(monkeypatch):
    async def _override_session():
        yield DummyDb()

    app.dependency_overrides[get_session] = _override_session

    prepared = AskPrepared(
        payload=AskRequest(**PAYLOAD),
        chat_session=SimpleNamespace(id=SESSION_ID),
        scope_ids=["doc-1"],
        filename_map={"doc-1": "报告.pdf"},
        question="主要风险有哪些？",
        history_findings=[],
    )
    lock_calls: list[tuple[str, dict]] = []

    async def _prepare(**kwargs):
        return prepared

    async def _persist(**kwargs):
        return RUN_ID

    async def _acquire(**kwargs):
        lock_calls.append(("acquire", kwargs))
        return AskLock(token="token", degraded=False)

    async def _release(**kwargs):
        lock_calls.append(("release", kwargs))

    async def _title(**kwargs):
        return "文档风险概览"

    async def _apply_title(**kwargs):
        return True

    async def _apply_temporary(**kwargs):
        return True

    monkeypatch.setattr(ask_service, "prepare_ask", _prepare)
    monkeypatch.setattr(ask_service, "persist_research", _persist)
    monkeypatch.setattr(ask_service, "acquire_ask_lock", _acquire)
    monkeypatch.setattr(ask_service, "release_ask_lock", _release)
    monkeypatch.setattr(ask_service, "generate_session_title", _title, raising=False)
    monkeypatch.setattr(ask_service, "apply_generated_session_title", _apply_title, raising=False)
    monkeypatch.setattr(
        ask_service, "apply_temporary_session_title", _apply_temporary, raising=False
    )
    sse_event_service.set_event_store(InMemorySSEEventStore(max_events=100))
    cancel_service = FakeCancelService()
    monkeypatch.setattr(ask_api, "get_cancel_service", lambda: cancel_service)

    @asynccontextmanager
    async def _session_scope():
        yield DummyDb()

    monkeypatch.setattr(ask_api.postgres_db, "session_scope", _session_scope)

    yield {
        "monkeypatch": monkeypatch,
        "lock_calls": lock_calls,
        "cancel_service": cancel_service,
    }

    app.dependency_overrides.clear()
    sse_event_service.set_event_store(None)


def _research() -> ResearchResult:
    return ResearchResult(
        agent_run_id=RUN_ID,
        state={"max_score": 0.82},
        answer="根据文档，主要风险是数据合规风险。",
        confidence="medium",
        stop_reason="sufficient",
        iterations=[],
        citations=[],
        token_used=120,
        prompt_tokens=60,
        completion_tokens=60,
        llm_call_count=3,
        fallback_count=0,
        citation_filtered_count=0,
        duration_ms=1200,
    )


async def _fake_stream(**kwargs):
    sink = kwargs["event_sink"]
    await sink("iteration", {"iteration": 1, "queries": ["主要风险"], "searched_query_count": 1})
    await sink(
        "retrieved",
        {"iteration": 1, "retrieved_chunk_count": 4, "new_chunk_count": 4, "max_score": 0.82},
    )
    await sink(
        "reasoning",
        {
            "iteration": 1,
            "decision": "answer",
            "reason": "证据充分",
            "missing_information": "",
            "findings_count": 2,
            "conflicts_count": 0,
        },
    )
    return _research()


def test_stream_emits_full_event_sequence(stream_env):
    stream_env["monkeypatch"].setattr(agent_service, "stream_research", _fake_stream)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"

    body = response.text
    for event in (
        "started",
        "iteration",
        "retrieved",
        "reasoning",
        "final_answer",
        "session_title",
    ):
        assert f"event: {event}" in body
    assert body.index("event: final_answer") < body.index("event: session_title")
    assert "数据合规风险" in body
    assert "文档风险概览" in body
    assert "id: 1" in body
    assert "event: error" not in body
    assert [name for name, _ in stream_env["lock_calls"]] == ["acquire", "release", "release"]
    cancel_service = stream_env["cancel_service"]
    assert len(cancel_service.registered) == 1
    assert cancel_service.unregistered == cancel_service.registered
    assert cancel_service.cleared == cancel_service.registered


def test_cancelled_run_records_explicit_reason(stream_env):
    monkeypatch = stream_env["monkeypatch"]
    cancel_service = stream_env["cancel_service"]

    async def _cancel_stream(**kwargs):
        cancel_service.requested = True
        raise asyncio.CancelledError

    monkeypatch.setattr(agent_service, "stream_research", _cancel_stream)
    marked: list[dict] = []

    async def _mark(**kwargs):
        marked.append(kwargs)

    monkeypatch.setattr(ask_service, "mark_run_failed", _mark)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)

    assert response.status_code == 200
    assert marked
    assert marked[0]["stop_reason"] == "cancelled"


def test_heartbeat_cancellation_uses_idempotent_cancel_local(stream_env):
    monkeypatch = stream_env["monkeypatch"]
    cancel_service = stream_env["cancel_service"]
    fast_settings = get_settings().model_copy(update={"sse_heartbeat_seconds": 0.01})

    async def _settings():
        yield fast_settings

    app.dependency_overrides[get_settings_dep] = _settings

    async def _blocked_stream(**kwargs):
        async def _request_cancel():
            await asyncio.sleep(0.05)
            cancel_service.requested = True

        marker = asyncio.create_task(_request_cancel())
        try:
            await asyncio.Event().wait()
        finally:
            marker.cancel()

    monkeypatch.setattr(agent_service, "stream_research", _blocked_stream)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)

    assert response.status_code == 200
    assert cancel_service.cancel_calls
    assert cancel_service.cancel_calls[0] in cancel_service.registered


def test_title_generation_failure_does_not_emit_error(stream_env):
    monkeypatch = stream_env["monkeypatch"]
    monkeypatch.setattr(agent_service, "stream_research", _fake_stream)

    async def _fail_title(**kwargs):
        raise RuntimeError("title llm unavailable")

    monkeypatch.setattr(ask_service, "generate_session_title", _fail_title)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)

    assert response.status_code == 200
    assert "event: final_answer" in response.text
    assert "event: session_title" not in response.text
    assert "event: error" not in response.text


def test_pre_stream_validation_returns_json_error(stream_env):
    async def _fail(**kwargs):
        raise ApiError(ERR_ASK_BAD_QUESTION, "question 不能为空", status=400)

    stream_env["monkeypatch"].setattr(ask_service, "prepare_ask", _fail)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == ERR_ASK_BAD_QUESTION


def test_execution_error_is_pushed_as_sse_error_event(stream_env):
    calls: list[dict] = []

    async def _fail(**kwargs):
        raise ApiError("5003001", "智能体执行失败", status=500)

    async def _mark(**kwargs):
        calls.append(kwargs)

    stream_env["monkeypatch"].setattr(agent_service, "stream_research", _fail)
    stream_env["monkeypatch"].setattr(ask_service, "mark_run_failed", _mark)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 200
    assert "event: error" in response.text
    assert "5003001" in response.text
    assert len(calls) == 1


def test_stream_registers_run_before_start(stream_env):
    calls: list[dict] = []

    async def _register(**kwargs):
        calls.append(kwargs)

    stream_env["monkeypatch"].setattr(ask_service, "register_stream_run", _register, raising=False)
    stream_env["monkeypatch"].setattr(agent_service, "stream_research", _fake_stream)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0]["agent_run_id"] in response.text


class EmptyReplayStore:
    def __init__(self, terminal: bool = False) -> None:
        self.terminal = terminal

    async def after(self, agent_run_id, event_id):
        return []

    async def is_terminal(self, agent_run_id):
        return self.terminal


def test_reconnect_waits_when_terminal_event_not_published():
    async def _first_chunk():
        generator = ask_api._resume_events(
            agent_run_id=RUN_ID,
            store=EmptyReplayStore(terminal=False),
            replay_from=0,
            heartbeat_seconds=0,
        )
        return await anext(generator)

    assert asyncio.run(_first_chunk()) == ": ping\n\n"


def test_terminal_marker_with_no_replayable_events_closes_stream():
    async def _collect():
        return [
            chunk
            async for chunk in ask_api._resume_events(
                agent_run_id=RUN_ID,
                store=EmptyReplayStore(terminal=True),
                replay_from=0,
                heartbeat_seconds=0,
            )
        ]

    assert asyncio.run(_collect()) == []


def test_concurrent_stream_is_rejected_before_response(stream_env):
    async def _busy(**kwargs):
        raise ApiError(ERR_SESSION_BUSY, "该会话正在处理上一个问题", status=409)

    stream_env["monkeypatch"].setattr(ask_service, "acquire_ask_lock", _busy)

    response = TestClient(app).post("/api/v1/ask/stream", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == ERR_SESSION_BUSY


@pytest.mark.parametrize("run_status", ["running", "done", "failed"])
def test_resolve_existing_run_allows_all_lifecycle_statuses(monkeypatch, run_status):
    async def _execute(self, stmt, params=None):
        return SimpleNamespace(
            scalar_one_or_none=lambda: SimpleNamespace(id=RUN_ID, status=run_status)
        )

    monkeypatch.setattr(DummyDb, "execute", _execute)
    prepared = SimpleNamespace(chat_session=SimpleNamespace(id=SESSION_ID))

    resolved_id, resolved_status = asyncio.run(
        ask_api._resolve_existing_run(
            run_id=RUN_ID, user_id=USER_ID, db=DummyDb(), prepared=prepared
        )
    )
    assert resolved_id == RUN_ID
    assert resolved_status == run_status


def test_resume_replays_original_run_without_new_research(stream_env):
    monkeypatch = stream_env["monkeypatch"]
    store = sse_event_service.get_event_store()

    async def _seed():
        await store.append(RUN_ID, "started", {"agent_run_id": RUN_ID})
        await store.append(RUN_ID, "final_answer", {"agent_run_id": RUN_ID, "answer": "缓存答案"})
        await store.mark_terminal(RUN_ID)

    asyncio.run(_seed())

    async def _execute(self, stmt, params=None):
        return SimpleNamespace(scalar_one_or_none=lambda: SimpleNamespace(id=RUN_ID, status="done"))

    monkeypatch.setattr(DummyDb, "execute", _execute)

    async def _must_not_run(**kwargs):
        raise AssertionError("恢复运行不得启动新调研")

    monkeypatch.setattr(agent_service, "stream_research", _must_not_run)
    monkeypatch.setattr(ask_service, "persist_research", _must_not_run)

    response = TestClient(app).post(
        "/api/v1/ask/stream",
        headers={**HEADERS, "X-Agent-Run-Id": RUN_ID, "Last-Event-ID": "1"},
        json=PAYLOAD,
    )
    assert response.status_code == 200
    assert "event: final_answer" in response.text
    assert "缓存答案" in response.text
    assert "event: started" not in response.text
    assert stream_env["lock_calls"] == []
