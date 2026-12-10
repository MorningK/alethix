"""会话服务参数校验单测。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.errors import ERR_SESSION_NOT_FOUND, ERR_SESSION_PARAM, ApiError
from app.models.agent import AgentRun, Answer
from app.models.agent import Citation as CitationORM
from app.models.agent import Iteration as IterationORM
from app.models.session import Message, Session
from app.schemas.session import SessionCreateRequest
from app.services import session_service

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
SESSION_ID = "7d4e5f60-8a9b-4c1d-2e3f-4a5b6c7d8e9f"
DOC_ID = "3a71b0c2-5e6f-4a8b-9c1d-2e3f4a5b6c7d"


class DummySession:
    async def execute(self, stmt, params=None):
        return None

    async def commit(self) -> None:
        return None


async def test_title_with_nul_is_rejected():
    payload = SessionCreateRequest(title="报告\x00说明", default_document_ids=[])
    with pytest.raises(ApiError) as exc:
        await session_service.create_session(payload=payload, user_id=USER_ID, db=DummySession())
    assert exc.value.code == ERR_SESSION_PARAM
    assert exc.value.status == 400


def test_equivalent_uuid_spellings_are_deduplicated():
    variants = [
        DOC_ID,
        DOC_ID.upper(),
        f"{{{DOC_ID}}}",
    ]
    assert session_service._normalize_document_ids(variants) == [DOC_ID]


def test_21st_distinct_document_is_rejected_immediately():
    document_ids = [f"00000000-0000-4000-8000-{index:012d}" for index in range(21)]
    with pytest.raises(ApiError) as exc:
        session_service._normalize_document_ids(document_ids)
    assert exc.value.code == ERR_SESSION_PARAM
    assert "20" in exc.value.message


class FakeDb:
    """按查询顺序返回归属、总数、消息、运行、答案、迭代与引用结果。"""

    def __init__(self, results: list[SimpleNamespace]) -> None:
        self.results = list(results)
        self.index = 0
        self.statements: list[str] = []

    async def execute(self, stmt, params=None):
        self.statements.append(str(stmt))
        result = self.results[min(self.index, len(self.results) - 1)]
        self.index += 1
        return result

    async def scalar(self, stmt, params=None):
        self.statements.append(str(stmt))
        result = self.results[min(self.index, len(self.results) - 1)]
        self.index += 1
        return result.scalar_one()

    async def commit(self) -> None:
        return None


def _result(*, rows=None, scalar=None, count=None):
    return SimpleNamespace(
        scalar_one_or_none=lambda: scalar,
        scalar_one=lambda: count,
        scalars=lambda: SimpleNamespace(all=lambda: rows or []),
    )


async def test_list_messages_assembles_citations_in_order():
    run_id = "c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f"
    answer_id = "b1e2d3c4-5f6a-7b8c-9d0e-1f2a3b4c5d6e"
    message = Message(
        id=9,
        session_id=SESSION_ID,
        role="assistant",
        content="根据文档，主要风险包括数据合规风险。",
        agent_run_id=run_id,
        seq=2,
        created_at=datetime(2026, 9, 4, 10, 5, tzinfo=UTC),
    )
    answer = Answer(
        id=answer_id,
        agent_run_id=run_id,
        session_id=SESSION_ID,
        content=message.content,
        confidence="medium",
        stop_reason="sufficient",
    )
    agent_run = AgentRun(
        id=run_id,
        session_id=SESSION_ID,
        user_id=USER_ID,
        question="主要风险有哪些？",
        document_ids=[DOC_ID],
        status="done",
        stop_reason="no_new_evidence",
        iteration_count=3,
        token_used=1280,
        duration_ms=4200,
    )
    citation = CitationORM(
        id=1,
        answer_id=answer_id,
        agent_run_id=run_id,
        document_id=DOC_ID,
        chunk_id="3a71b0c2-5e6f-4a8b-9c1d-2e3f4a5b6c7d",
        filename="报告.pdf",
        page=3,
        section="风险分析",
        quote="数据合规风险",
        ordinal=1,
    )
    iteration = IterationORM(
        id=1,
        agent_run_id=run_id,
        iteration=1,
        queries=["主要风险有哪些？"],
        retrieved_chunk_count=4,
        new_chunk_count=3,
        max_score=0.82,
        neighbor_chunk_count=2,
        findings=["数据合规风险"],
        conflicts=["等级不一致"],
        decision="answer",
        reason="证据已覆盖",
        missing_information=None,
    )
    db = FakeDb(
        [
            _result(scalar=SESSION_ID),
            _result(count=2),
            _result(rows=[message]),
            _result(rows=[agent_run]),
            _result(rows=[answer]),
            _result(rows=[iteration]),
            _result(rows=[citation]),
        ]
    )

    page = await session_service.list_messages(
        session_id=SESSION_ID, user_id=USER_ID, db=db, page=1, page_size=20
    )
    assert page.total == 2
    assert page.items[0].message_id == "9"
    assert page.items[0].confidence == "medium"
    assert page.items[0].citations[0].quote == "数据合规风险"
    assert page.items[0].stop_reason == "no_new_evidence"
    assert page.items[0].iteration_count == 3
    assert page.items[0].iterations[0].max_score == 0.82
    assert page.items[0].iterations[0].neighbor_chunk_count == 2
    assert page.items[0].iterations[0].decision == "answer"
    assert page.items[0].iterations[0].reason == "证据已覆盖"
    assert page.items[0].iterations[0].findings == ["数据合规风险"]
    assert page.items[0].iterations[0].conflicts == ["等级不一致"]
    assert page.items[0].duration_ms == 4200
    assert page.items[0].token_used == 1280


async def test_list_messages_falls_back_to_answer_stop_reason():
    run_id = "d6e7f8a9-0b1c-4d2e-3f40-5a6b7c8d9e0f"
    answer_id = "c2f3e4d5-6a7b-8c9d-0e1f-2a3b4c5d6e7f"
    message = Message(
        id=10,
        session_id=SESSION_ID,
        role="assistant",
        content="根据文档，结论已足够。",
        agent_run_id=run_id,
        seq=4,
        created_at=datetime(2026, 9, 4, 10, 10, tzinfo=UTC),
    )
    answer = Answer(
        id=answer_id,
        agent_run_id=run_id,
        session_id=SESSION_ID,
        content=message.content,
        confidence="high",
        stop_reason="sufficient",
    )
    agent_run = AgentRun(
        id=run_id,
        session_id=SESSION_ID,
        user_id=USER_ID,
        question="结论是否充分？",
        document_ids=[DOC_ID],
        status="done",
        stop_reason=None,
        iteration_count=2,
        token_used=640,
        duration_ms=2100,
    )
    db = FakeDb(
        [
            _result(scalar=SESSION_ID),
            _result(count=4),
            _result(rows=[message]),
            _result(rows=[agent_run]),
            _result(rows=[answer]),
            _result(rows=[]),
            _result(rows=[]),
        ]
    )

    page = await session_service.list_messages(
        session_id=SESSION_ID, user_id=USER_ID, db=db, page=1, page_size=20
    )
    assert page.items[0].stop_reason == "sufficient"
    assert page.items[0].iteration_count == 2
    assert page.items[0].duration_ms == 2100
    assert page.items[0].token_used == 640


async def test_list_messages_rejects_unowned_session():
    db = FakeDb([_result(scalar=None)])

    with pytest.raises(ApiError) as exc:
        await session_service.list_messages(session_id=SESSION_ID, user_id=USER_ID, db=db)
    assert exc.value.code == ERR_SESSION_NOT_FOUND
    assert exc.value.status == 404


def _session_row() -> Session:
    return Session(
        id=SESSION_ID,
        user_id=USER_ID,
        title="研读报告",
        default_document_ids=[DOC_ID],
        message_count=2,
        created_at=datetime(2026, 9, 4, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 9, 4, 10, 5, tzinfo=UTC),
    )


async def test_list_sessions_returns_summaries():
    rows = SimpleNamespace(all=lambda: [(_session_row(), "主要风险包括数据合规风险")])
    db = FakeDb([_result(count=1), rows])

    page = await session_service.list_sessions(user_id=USER_ID, db=db, page=1, page_size=20)
    assert page.total == 1
    assert page.items[0].session_id == SESSION_ID
    assert page.items[0].last_message == "主要风险包括数据合规风险"


def test_like_pattern_escapes_wildcards():
    assert session_service._like_pattern("50%_\\报告") == "%50\\%\\_\\\\报告%"


async def test_list_sessions_search_matches_title_and_messages():
    rows = SimpleNamespace(all=lambda: [(_session_row(), "主要风险包括数据合规风险")])
    db = FakeDb([_result(count=1), rows])

    page = await session_service.list_sessions(
        user_id=USER_ID, db=db, page=1, page_size=20, q="风险"
    )

    assert page.total == 1
    assert len(db.statements) == 2
    for sql in db.statements:
        upper = sql.upper()
        assert "LIKE" in upper
        assert "ESCAPE" in upper
        assert "EXISTS" in upper
        assert "MESSAGES" in upper


async def test_list_sessions_without_query_does_not_filter_messages():
    rows = SimpleNamespace(all=lambda: [(_session_row(), "摘要")])
    db = FakeDb([_result(count=1), rows])

    await session_service.list_sessions(user_id=USER_ID, db=db, page=1, page_size=20)

    assert "EXISTS" not in db.statements[0].upper()


async def test_delete_session_soft_deletes_owned_session():
    chat_session = _session_row()
    db = FakeDb([_result(scalar=chat_session)])

    response = await session_service.delete_session(session_id=SESSION_ID, user_id=USER_ID, db=db)
    assert response.session_id == SESSION_ID
    assert response.status == "deleted"
    assert chat_session.deleted_at is not None


async def test_delete_session_rejects_unowned_session():
    db = FakeDb([_result(scalar=None)])
    with pytest.raises(ApiError) as exc:
        await session_service.delete_session(session_id=SESSION_ID, user_id=USER_ID, db=db)
    assert exc.value.code == ERR_SESSION_NOT_FOUND
    assert exc.value.status == 404
