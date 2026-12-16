"""API-7b 主动取消接口与跨 worker 取消信号测试。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import ask as ask_api
from app.db import redis as redis_db
from app.db.postgres import get_session
from app.main import app
from app.services import ask_service
from app.services.run_cancel_service import RunCancelService

USER_ID = "9f2c1a8e-3b4d-4f6a-8c21-0e5d7a9b1c34"
RUN_ID = "c5d6e7f8-9a0b-4c1d-2e3f-4a5b6c7d8e9f"
HEADERS = {"X-User-Id": USER_ID}


class DummyResult:
    def __init__(self, run):
        self._run = run

    def scalar_one_or_none(self):
        return self._run


class DummyDb:
    def __init__(self, state):
        self.state = state

    async def execute(self, stmt):
        return DummyResult(self.state["run"])

    async def get(self, model, key):
        return self.state["run"]

    async def commit(self):
        return None


class FakeCancelService:
    def __init__(self):
        self.requested: list[str] = []

    async def request_cancel(self, agent_run_id: str) -> None:
        self.requested.append(agent_run_id)


@pytest.fixture
def cancel_client(monkeypatch):
    state = {"run": SimpleNamespace(id=RUN_ID, user_id=USER_ID, status="running")}

    async def _override_session():
        yield DummyDb(state)

    app.dependency_overrides[get_session] = _override_session
    service = FakeCancelService()
    monkeypatch.setattr(ask_api, "get_cancel_service", lambda: service)

    @asynccontextmanager
    async def _session_scope():
        yield DummyDb(state)

    monkeypatch.setattr(ask_api.postgres_db, "session_scope", _session_scope)

    marked: list[dict] = []

    async def _mark(**kwargs):
        marked.append(kwargs)

    monkeypatch.setattr(ask_service, "mark_run_failed", _mark)
    state["marked"] = marked
    yield TestClient(app), state, service
    app.dependency_overrides.clear()


def test_cancel_requires_user_header(cancel_client):
    http, _, _ = cancel_client
    response = http.post(f"/api/v1/ask/{RUN_ID}/cancel")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "4010001"


def test_cancel_rejects_invalid_run_id(cancel_client):
    http, _, _ = cancel_client
    response = http.post("/api/v1/ask/not-a-uuid/cancel", headers=HEADERS)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "4004001"


def test_cancel_rejects_unknown_run(cancel_client):
    http, state, _ = cancel_client
    state["run"] = None
    response = http.post(f"/api/v1/ask/{RUN_ID}/cancel", headers=HEADERS)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "4043001"


def test_cancel_rejects_finished_run(cancel_client):
    http, state, _ = cancel_client
    state["run"] = SimpleNamespace(id=RUN_ID, user_id=USER_ID, status="done")
    response = http.post(f"/api/v1/ask/{RUN_ID}/cancel", headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "4093006"


def test_cancel_running_returns_accepted(cancel_client):
    http, state, service = cancel_client
    response = http.post(f"/api/v1/ask/{RUN_ID}/cancel", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {"agent_run_id": RUN_ID, "status": "cancelling"}
    assert service.requested == [RUN_ID]
    assert state["marked"][0]["agent_run_id"] == RUN_ID
    assert state["marked"][0]["stop_reason"] == "cancelled"


def test_cancel_normalizes_uppercase_run_id(cancel_client):
    http, state, service = cancel_client
    response = http.post(f"/api/v1/ask/{RUN_ID.upper()}/cancel", headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["agent_run_id"] == RUN_ID
    assert service.requested == [RUN_ID]
    assert state["marked"][0]["agent_run_id"] == RUN_ID
    assert state["marked"][0]["stop_reason"] == "cancelled"


class FakePubSub:
    def __init__(self, hub):
        self.hub = hub
        self.queue: asyncio.Queue[str] = asyncio.Queue()

    async def subscribe(self, channel: str) -> None:
        self.hub.subscribers.append(self.queue)

    async def get_message(self, ignore_subscribe_messages: bool = True, timeout: float = 1.0):
        try:
            run_id = await asyncio.wait_for(self.queue.get(), timeout)
        except TimeoutError:
            return None
        return {"type": "message", "data": run_id}

    async def aclose(self) -> None:
        if self.queue in self.hub.subscribers:
            self.hub.subscribers.remove(self.queue)


class FakeRedis:
    def __init__(self):
        self.flags: dict[str, str] = {}
        self.subscribers: list[asyncio.Queue[str]] = []
        self.set_gate: asyncio.Event | None = None

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        if self.set_gate is not None:
            await self.set_gate.wait()
        self.flags[key] = value

    async def exists(self, key: str) -> int:
        return int(key in self.flags)

    async def delete(self, key: str) -> None:
        self.flags.pop(key, None)

    async def publish(self, channel: str, message: str) -> None:
        for queue in list(self.subscribers):
            queue.put_nowait(message)

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self)


@pytest.mark.asyncio
async def test_cancel_signal_reaches_task_on_another_worker(monkeypatch):
    hub = FakeRedis()
    monkeypatch.setattr(redis_db, "get_redis", lambda: hub)

    requester = RunCancelService()
    owner = RunCancelService()
    gate = asyncio.Event()

    async def _long_run() -> None:
        await gate.wait()

    task = asyncio.create_task(_long_run())
    owner.register_task(RUN_ID, task)
    listeners = [asyncio.create_task(requester._listen()), asyncio.create_task(owner._listen())]
    try:
        await asyncio.sleep(0.05)
        await requester.request_cancel(RUN_ID)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert await owner.is_requested(RUN_ID)
        # 请求方 worker 未持有任务，不应留下本地显式取消状态。
        assert requester.is_cancelling(RUN_ID) is False

        async def _fail_exists(key: str) -> int:
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr(hub, "exists", _fail_exists)
        assert await owner.is_requested(RUN_ID)
    finally:
        gate.set()
        for listener in listeners:
            listener.cancel()
        await asyncio.gather(*listeners, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancel_local_is_idempotent():
    service = RunCancelService()
    gate = asyncio.Event()

    async def _long_run() -> None:
        await gate.wait()

    task = asyncio.create_task(_long_run())
    service.register_task(RUN_ID, task)
    try:
        assert service.cancel_local(RUN_ID) is True
        assert service.cancel_local(RUN_ID) is True
        assert service.is_cancelling(RUN_ID)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
    finally:
        gate.set()


@pytest.mark.asyncio
async def test_cancel_local_happens_before_redis_io(monkeypatch):
    hub = FakeRedis()
    hub.set_gate = asyncio.Event()
    monkeypatch.setattr(redis_db, "get_redis", lambda: hub)

    service = RunCancelService()
    gate = asyncio.Event()

    async def _long_run() -> None:
        await gate.wait()

    task = asyncio.create_task(_long_run())
    service.register_task(RUN_ID, task)
    request_task = asyncio.create_task(service.request_cancel(RUN_ID))
    try:
        # Redis SET 仍被阻塞时，本地任务应已被取消。
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
    finally:
        gate.set()
        hub.set_gate.set()
        await request_task


@pytest.mark.asyncio
async def test_cancel_signal_degrades_to_local_task(monkeypatch):
    def _unavailable():
        raise RuntimeError("redis unavailable")

    monkeypatch.setattr(redis_db, "get_redis", _unavailable)
    service = RunCancelService()
    gate = asyncio.Event()

    async def _long_run() -> None:
        await gate.wait()

    task = asyncio.create_task(_long_run())
    service.register_task(RUN_ID, task)
    try:
        await service.request_cancel(RUN_ID)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1)
        assert await service.is_requested(RUN_ID)
    finally:
        gate.set()
