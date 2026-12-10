"""API-1 创建会话接口测试。

以依赖覆盖 + 服务打桩验证 201 / 401 / 业务错误码，不连接真实数据库。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.api import sessions as sessions_api  # noqa: F401  # 确保路由模块已加载
from app.core.errors import ERR_SESSION_NOT_FOUND, ERR_SESSION_PARAM, ApiError
from app.db.postgres import get_session
from app.main import app
from app.schemas.ask import IterationRecord
from app.schemas.common import Page
from app.schemas.session import DeleteSessionResponse, MessageItem, SessionResponse, SessionSummary
from app.services import session_service

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
HEADERS = {"X-User-Id": USER_ID}


class DummySession:
    async def execute(self, stmt, params=None):
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


@pytest.fixture
def client(monkeypatch):
    dummy = DummySession()

    async def _override_session():
        yield dummy

    app.dependency_overrides[get_session] = _override_session
    calls: dict = {}

    async def _create_session(*, payload, user_id, db):
        calls["payload"] = payload
        calls["user_id"] = user_id
        return SessionResponse(
            session_id="7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f",
            title=payload.title,
            default_document_ids=payload.default_document_ids,
            message_count=0,
        )

    monkeypatch.setattr(session_service, "create_session", _create_session)
    yield TestClient(app), calls
    app.dependency_overrides.clear()


def test_create_session_success(client):
    http, calls = client
    response = http.post(
        "/api/v1/sessions",
        headers=HEADERS,
        json={"title": "研读报告", "default_document_ids": []},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["session_id"] == "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
    assert body["title"] == "研读报告"
    assert body["message_count"] == 0
    assert calls["user_id"] == USER_ID


def test_create_session_requires_user_header(client):
    http, _ = client
    response = http.post("/api/v1/sessions", json={"title": "研读报告"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "4010001"


def test_create_session_maps_service_error(client, monkeypatch):
    http, _ = client

    async def _fail(*, payload, user_id, db):
        raise ApiError(ERR_SESSION_PARAM, "默认文档范围无效", status=400)

    monkeypatch.setattr(session_service, "create_session", _fail)
    response = http.post("/api/v1/sessions", headers=HEADERS, json={"title": "研读报告"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == ERR_SESSION_PARAM


def test_create_session_invalid_body_uses_session_error_code(client):
    http, _ = client
    response = http.post(
        "/api/v1/sessions",
        headers=HEADERS,
        json={"default_document_ids": None},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == ERR_SESSION_PARAM


def test_list_messages_returns_paginated_history(client, monkeypatch):
    http, _ = client
    calls: dict = {}

    async def _list(*, session_id, user_id, db, page, page_size):
        calls.update(session_id=session_id, user_id=user_id, page=page, page_size=page_size)
        return Page[MessageItem](
            items=[
                MessageItem(
                    message_id="1024",
                    role="assistant",
                    content="根据文档，主要风险包括数据合规风险。",
                    created_at=datetime(2026, 9, 4, 10, 5, tzinfo=UTC),
                    agent_run_id="c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f",
                    stop_reason="sufficient",
                    iteration_count=3,
                    iterations=[
                        IterationRecord(
                            iteration=1,
                            queries=["风险"],
                            retrieved_chunk_count=2,
                            new_chunk_count=1,
                            max_score=0.82,
                            neighbor_chunk_count=2,
                            findings=["数据合规风险"],
                            conflicts=[],
                            decision="answer",
                            reason="证据充分",
                        )
                    ],
                    duration_ms=4200,
                    token_used=1280,
                )
            ],
            total=1,
            page=page,
            page_size=page_size,
        )

    monkeypatch.setattr(session_service, "list_messages", _list)
    session_id = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
    response = http.get(
        f"/api/v1/sessions/{session_id}/messages?page=1&page_size=5", headers=HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["message_id"] == "1024"
    assert body["items"][0]["stop_reason"] == "sufficient"
    assert body["items"][0]["iteration_count"] == 3
    assert body["items"][0]["iterations"][0]["max_score"] == 0.82
    assert body["items"][0]["iterations"][0]["neighbor_chunk_count"] == 2
    assert body["items"][0]["duration_ms"] == 4200
    assert body["items"][0]["token_used"] == 1280
    assert calls == {
        "session_id": session_id,
        "user_id": USER_ID,
        "page": 1,
        "page_size": 5,
    }


def test_list_messages_requires_user_header(client):
    http, _ = client
    session_id = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
    response = http.get(f"/api/v1/sessions/{session_id}/messages")
    assert response.status_code == 401


def test_list_sessions_returns_paginated_summaries(client, monkeypatch):
    http, _ = client
    calls: dict = {}

    async def _list(*, user_id, db, page, page_size, q=None):
        calls.update(user_id=user_id, page=page, page_size=page_size, q=q)
        return Page[SessionSummary](
            items=[
                SessionSummary(
                    session_id="7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f",
                    title="研读报告",
                    message_count=2,
                    last_message="主要风险包括数据合规风险",
                )
            ],
            total=1,
            page=page,
            page_size=page_size,
        )

    monkeypatch.setattr(session_service, "list_sessions", _list)
    response = http.get("/api/v1/sessions?page=1&page_size=5&q=风险", headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["last_message"] == "主要风险包括数据合规风险"
    assert calls == {"user_id": USER_ID, "page": 1, "page_size": 5, "q": "风险"}


def test_list_sessions_requires_user_header(client):
    http, _ = client
    assert http.get("/api/v1/sessions").status_code == 401


def test_delete_session_success(client, monkeypatch):
    http, _ = client
    calls: dict = {}
    session_id = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"

    async def _delete(*, session_id, user_id, db):
        calls.update(session_id=session_id, user_id=user_id)
        return DeleteSessionResponse(session_id=session_id)

    monkeypatch.setattr(session_service, "delete_session", _delete)
    response = http.delete(f"/api/v1/sessions/{session_id}", headers=HEADERS)
    assert response.status_code == 202
    assert response.json()["status"] == "deleted"
    assert calls == {"session_id": session_id, "user_id": USER_ID}


def test_delete_session_maps_not_found(client, monkeypatch):
    http, _ = client
    session_id = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"

    async def _fail(*, session_id, user_id, db):
        raise ApiError(ERR_SESSION_NOT_FOUND, "会话不存在", status=404)

    monkeypatch.setattr(session_service, "delete_session", _fail)
    response = http.delete(f"/api/v1/sessions/{session_id}", headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == ERR_SESSION_NOT_FOUND
