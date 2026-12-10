"""API-6 同步问答接口与编排服务测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.schemas import SessionTitleOutput
from app.api import ask as ask_api  # noqa: F401  # 确保路由模块已加载
from app.core.errors import (
    ERR_ASK_BAD_MAX_ITER,
    ERR_ASK_BAD_QUESTION,
    ERR_SESSION_PARAM,
    ERR_VECTORDB_UNAVAILABLE,
    ApiError,
)
from app.db.postgres import get_session
from app.main import app
from app.models.agent import AgentRun, Iteration
from app.models.session import Session
from app.schemas.ask import AskRequest, AskResponse
from app.services import (
    agent_service,
    ask_service,
    llm_service,
    retrieval_service,
)

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
SESSION_ID = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
HEADERS = {"X-User-Id": USER_ID}
PAYLOAD = {"session_id": SESSION_ID, "question": "主要风险有哪些？", "document_ids": []}


def _response(**overrides) -> AskResponse:
    base = dict(
        agent_run_id="c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f",
        session_id=SESSION_ID,
        question=PAYLOAD["question"],
        answer="根据文档，主要风险包括数据合规风险。",
        confidence="medium",
        stop_reason="sufficient",
        iteration_count=1,
        duration_ms=120,
        token_used=0,
        iterations=[],
        citations=[],
    )
    base.update(overrides)
    return AskResponse(**base)


class DummySession:
    async def execute(self, stmt, params=None):
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class NoopTransaction:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *args):
        return False


@pytest.fixture
def client(monkeypatch):
    async def _override_session():
        yield DummySession()

    app.dependency_overrides[get_session] = _override_session
    calls: dict = {}

    async def _run(*, payload, user_id, settings, db):
        calls["payload"] = payload
        calls["user_id"] = user_id
        return _response()

    monkeypatch.setattr(ask_service, "run_single_ask", _run)
    yield TestClient(app), calls
    app.dependency_overrides.clear()


def test_ask_success(client):
    http, calls = client
    response = http.post("/api/v1/ask", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == SESSION_ID
    assert body["iteration_count"] == 1
    assert calls["user_id"] == USER_ID


def test_ask_requires_user_header(client):
    http, _ = client
    response = http.post("/api/v1/ask", json=PAYLOAD)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "4010001"


def test_ask_propagates_llm_error(client, monkeypatch):
    http, _ = client

    async def _fail(*, payload, user_id, settings, db):
        raise ApiError("5032001", "大模型服务不可用", status=503)

    monkeypatch.setattr(ask_service, "run_single_ask", _fail)
    response = http.post("/api/v1/ask", headers=HEADERS, json=PAYLOAD)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "5032001"


def test_validate_payload_rejects_bad_question():
    with pytest.raises(ApiError) as exc:
        ask_service._validate_payload(AskRequest(session_id=SESSION_ID, question="   "))
    assert exc.value.code == ERR_ASK_BAD_QUESTION


def test_validate_payload_rejects_bad_max_iterations():
    with pytest.raises(ApiError) as exc:
        ask_service._validate_payload(
            AskRequest(session_id=SESSION_ID, question="问题", max_iterations=0)
        )
    assert exc.value.code == ERR_ASK_BAD_MAX_ITER


async def test_run_single_ask_maps_vector_error(monkeypatch):
    payload = AskRequest(session_id=SESSION_ID, question="风险？", document_ids=[])

    async def _scope(*, payload, user_id, db):
        return SimpleNamespace(id=SESSION_ID, default_document_ids=[]), [SESSION_ID], {}

    async def _research(**kwargs):
        raise ApiError(ERR_VECTORDB_UNAVAILABLE, "向量检索不可用", status=503)

    monkeypatch.setattr(ask_service, "_resolve_scope", _scope)
    monkeypatch.setattr(agent_service, "run_research", _research)

    with pytest.raises(ApiError) as exc:
        await ask_service.run_single_ask(
            payload=payload, user_id=USER_ID, db=DummySession(), settings=None
        )
    assert exc.value.code == ERR_VECTORDB_UNAVAILABLE
    assert exc.value.status == 503


def test_other_route_validation_keeps_doc_error_code(client):
    http, _ = client
    response = http.post(
        "/api/v1/ask",
        headers=HEADERS,
        json={**PAYLOAD, "question": 123},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "4001001"


def test_validate_payload_rejects_bad_session_id():
    with pytest.raises(ApiError) as exc:
        ask_service._validate_payload(AskRequest(session_id="not-a-uuid", question="问题"))
    assert exc.value.code == ERR_SESSION_PARAM


async def test_empty_scope_skips_retrieval(monkeypatch):
    payload = AskRequest(session_id=SESSION_ID, question="风险？", document_ids=[])

    async def _scope(*, payload, user_id, db):
        return SimpleNamespace(id=SESSION_ID, default_document_ids=[]), [], {}

    async def _search(**kwargs):
        raise AssertionError("空范围不应调用向量检索")

    async def _persist(**kwargs):
        return "c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f"

    async def _no_title(**kwargs):
        return None

    monkeypatch.setattr(ask_service, "_resolve_scope", _scope)
    monkeypatch.setattr(retrieval_service, "search", _search)
    monkeypatch.setattr(ask_service, "_persist", _persist)
    monkeypatch.setattr(ask_service, "generate_session_title", _no_title)

    result = await ask_service.run_single_ask(
        payload=payload, user_id=USER_ID, db=DummySession(), settings=None
    )
    assert result.stop_reason == "low_relevance"
    assert result.citations == []


async def test_persist_locks_session_and_keeps_title():
    question = "这份文档提到的主要风险有哪些？"
    locked = Session(
        id=SESSION_ID,
        user_id=USER_ID,
        title="临时标题",
        default_document_ids=[],
        message_count=0,
    )

    class LockedDb:
        def __init__(self) -> None:
            self.statement = ""
            self.execution_options: dict = {}
            self.rows: list = []

        async def execute(self, stmt, params=None):
            self.statement = str(stmt)
            self.execution_options = dict(stmt.get_execution_options())
            return SimpleNamespace(scalar_one_or_none=lambda: locked)

        async def get(self, model, key):
            return None

        def add(self, row) -> None:
            self.rows.append(row)

        def add_all(self, rows) -> None:
            self.rows = list(rows)

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    db = LockedDb()
    generated = SimpleNamespace(findings=[], conflicts=[], reason=None)
    iteration = SimpleNamespace(
        iteration=1,
        queries=[question],
        retrieved_chunk_count=2,
        new_chunk_count=1,
        max_score=0.75,
        neighbor_chunk_count=2,
        findings=["风险"],
        conflicts=[],
        decision="answer",
        reason="证据充分",
        missing_information=None,
    )

    run_id = await ask_service._persist(
        db=db,
        chat_session=locked,
        user_id=USER_ID,
        payload=AskRequest(session_id=SESSION_ID, question=question, document_ids=[]),
        scope_ids=[],
        answer_text="答案",
        confidence="low",
        stop_reason="low_relevance",
        generated=generated,
        hits=[],
        citations=[],
        citation_filtered_count=0,
        duration_ms=1,
        iterations=[iteration],
    )

    assert run_id
    assert "FOR UPDATE" in db.statement
    assert db.execution_options.get("populate_existing") is True
    assert locked.title == "临时标题"
    assert locked.message_count == 2
    assert [row.seq for row in db.rows[:2]] == [1, 2]
    persisted_iteration = next(row for row in db.rows if isinstance(row, Iteration))
    assert persisted_iteration.max_score == 0.75
    assert persisted_iteration.neighbor_chunk_count == 2


async def test_apply_temporary_session_title_only_when_first_turn():
    class TitleDb:
        def __init__(self, rowcount: int) -> None:
            self.rowcount = rowcount
            self.statement = ""
            self.params: dict = {}
            self.committed = False

        async def execute(self, stmt, params=None):
            self.statement = str(stmt)
            self.params = dict(stmt.compile().params)
            return SimpleNamespace(rowcount=self.rowcount)

        async def commit(self) -> None:
            self.committed = True

        async def rollback(self) -> None:
            return None

        def begin_nested(self):
            return NoopTransaction()

    question = "这份文档提到的主要风险有哪些？后续内容不应进入标题"
    expected_title = question.strip()[:20]
    db = TitleDb(1)

    updated = await ask_service.apply_temporary_session_title(
        session_id=SESSION_ID, user_id=USER_ID, question=question, db=db
    )

    assert updated is True
    assert db.committed is True
    assert "MESSAGE_COUNT" in db.statement.upper()
    assert expected_title in str(db.params)

    skipped = await ask_service.apply_temporary_session_title(
        session_id=SESSION_ID, user_id=USER_ID, question=question, db=TitleDb(0)
    )
    assert skipped is False


async def test_generate_session_title_uses_structured_output(monkeypatch):
    calls: dict = {}

    async def _invoke(schema, *, messages, settings, node, temperature):
        calls.update(schema=schema, messages=messages, node=node, temperature=temperature)
        return SimpleNamespace(payload=SessionTitleOutput(title="  风险概览  "))

    monkeypatch.setattr(llm_service, "invoke_structured", _invoke)

    title = await ask_service.generate_session_title(
        question="风险？", answer="答案", settings=None
    )

    assert title == "风险概览"
    assert calls["schema"] is SessionTitleOutput
    assert calls["node"] == "session_title"
    assert "风险？" in calls["messages"][0][1]


async def test_generate_session_title_returns_none_without_payload(monkeypatch):
    async def _invoke(*args, **kwargs):
        return SimpleNamespace(payload=None)

    monkeypatch.setattr(llm_service, "invoke_structured", _invoke)

    title = await ask_service.generate_session_title(
        question="风险？", answer="答案", settings=None
    )
    assert title is None


async def test_apply_generated_session_title_uses_expected_title():
    class TitleDb:
        def __init__(self, rowcount: int) -> None:
            self.rowcount = rowcount
            self.statement = ""
            self.params: dict = {}
            self.committed = False

        async def execute(self, stmt, params=None):
            self.statement = str(stmt)
            self.params = dict(stmt.compile().params)
            return SimpleNamespace(rowcount=self.rowcount)

        async def commit(self) -> None:
            self.committed = True

        async def rollback(self) -> None:
            return None

        def begin_nested(self):
            return NoopTransaction()

    updated_db = TitleDb(1)
    updated = await ask_service.apply_generated_session_title(
        session_id=SESSION_ID,
        user_id=USER_ID,
        title="风险概览",
        expected_title="临时标题",
        db=updated_db,
    )
    assert updated is True
    assert updated_db.committed is True
    assert "SESSIONS" in updated_db.statement.upper()
    assert "MESSAGE_COUNT" not in updated_db.statement.upper()
    assert "临时标题" in str(updated_db.params)

    skipped_db = TitleDb(0)
    skipped = await ask_service.apply_generated_session_title(
        session_id=SESSION_ID,
        user_id=USER_ID,
        title="风险概览",
        expected_title="临时标题",
        db=skipped_db,
    )
    assert skipped is False


async def test_mark_run_failed_does_not_overwrite_completed_run():
    run = AgentRun(
        id="c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f",
        session_id=SESSION_ID,
        user_id=USER_ID,
        question="主要风险有哪些？",
        document_ids=[],
        max_iterations=3,
        status="done",
    )
    commits: list[bool] = []

    class DoneDb:
        async def get(self, model, key):
            return run

        async def commit(self):
            commits.append(True)

        async def rollback(self):
            return None

    await ask_service.mark_run_failed(agent_run_id=run.id, user_id=USER_ID, db=DoneDb())
    assert run.status == "done"
    assert commits == []
