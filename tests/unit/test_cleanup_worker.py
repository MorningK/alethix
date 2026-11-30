"""M5 清理与对账 worker 单元测试。"""

from __future__ import annotations

from contextlib import asynccontextmanager

from app.services import reconciliation_service as service


class FakeResult:
    def __init__(self, rows: list[tuple], rowcount: int = 0) -> None:
        self._rows = rows
        self.rowcount = rowcount

    def all(self) -> list[tuple]:
        return self._rows


class FakeSession:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows
        self.calls = 0

    async def execute(self, statement):  # noqa: ANN001
        self.calls += 1
        return FakeResult(self.rows, rowcount=len(self.rows))

    async def commit(self) -> None:
        return None


def _patch_scope(monkeypatch, rows: list[tuple]) -> None:
    session = FakeSession(rows)

    @asynccontextmanager
    async def fake_scope():
        yield session

    monkeypatch.setattr(service.postgres, "session_scope", fake_scope)
    monkeypatch.setattr(service.observability_service, "emit_metric", lambda *_a, **_k: None)
    monkeypatch.setattr(service.observability_service, "emit_alert", lambda *_a, **_k: None)


async def test_reconcile_rebuilds_mismatched_document(monkeypatch):
    _patch_scope(monkeypatch, [("doc-1", "user-1")])

    async def count_pg(document_id: str) -> int:
        return 3

    async def count_qdrant(document_id: str, user_id: str) -> int:
        return 2

    rebuilt: list[str] = []

    async def rebuild(document_id: str) -> None:
        rebuilt.append(document_id)

    result = await service.reconcile_documents(
        count_pg=count_pg,
        count_qdrant=count_qdrant,
        rebuild_document=rebuild,
    )
    assert result.checked == 1
    assert result.mismatched == ["doc-1"]
    assert result.rebuilt == ["doc-1"]
    assert rebuilt == ["doc-1"]


async def test_reconcile_skips_matching_documents(monkeypatch):
    _patch_scope(monkeypatch, [("doc-1", "user-1")])

    async def count_pg(document_id: str) -> int:
        return 3

    async def count_qdrant(document_id: str, user_id: str) -> int:
        return 3

    async def fail_rebuild(document_id: str) -> None:
        raise AssertionError("不应触发重建")

    result = await service.reconcile_documents(
        count_pg=count_pg,
        count_qdrant=count_qdrant,
        rebuild_document=fail_rebuild,
    )
    assert result.mismatched == []
    assert result.rebuilt == []


async def test_cleanup_soft_deleted(monkeypatch):
    _patch_scope(monkeypatch, [("doc-1",)])
    purged: list[str] = []

    async def purge(document_id: str) -> None:
        purged.append(document_id)

    cleaned = await service.cleanup_soft_deleted(purge=purge)
    assert cleaned == 1
    assert purged == ["doc-1"]


async def test_fix_stalled_documents(monkeypatch):
    session = FakeSession([("doc-1",)])

    @asynccontextmanager
    async def fake_scope():
        yield session

    monkeypatch.setattr(service.postgres, "session_scope", fake_scope)
    monkeypatch.setattr(service.observability_service, "emit_metric", lambda *_a, **_k: None)

    fixed = await service.fix_stalled_documents(timeout_seconds=60)
    assert fixed == 1
    assert session.calls == 2
