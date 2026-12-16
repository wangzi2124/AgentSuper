from __future__ import annotations

import asyncio
import time

from app.session import repository as repo


def test_startup_recovery_closes_busy_and_resumes_pending_inbox(client) -> None:
    created = client.post("/api/v2/session", json={"title": "v2 recovery"})
    session_id = created.json()["data"]["id"]
    repo.set_session_status(session_id, "busy")
    repo.admit_input(
        session_id,
        {"type": "user", "message": "恢复排队任务", "text": "恢复排队任务"},
        delivery="queue",
        input_id="msg_recover_pending",
    )

    ctx = client.app.state.platform
    client.portal.call(ctx.v2_coordinator.recover_on_startup)

    deadline = time.time() + 8.0
    session = None
    while time.time() < deadline:
        session = client.get(f"/api/v2/session/{session_id}").json()["data"]
        if session["status"] == "idle" and session["outcome"] == "succeeded":
            break
        time.sleep(0.05)
    assert session is not None
    assert session["status"] == "idle"
    assert session["outcome"] == "succeeded"

    events = repo.list_events(session_id)
    assert any(
        event["type"] == "session.execution.interrupted"
        and event["data"]["reason"] == "shutdown"
        for event in events
    )
    assert any(
        event["type"] == "session.inbox.delivered"
        and event["data"]["inbox_id"] == "msg_recover_pending"
        for event in events
    )
    messages = client.get(f"/api/v2/session/{session_id}/message").json()["data"]
    assert messages[0]["type"] == "user"
    assert messages[0]["text"].startswith("恢复排队任务")


def test_user_message_is_persisted_immediately_after_delivery(client, monkeypatch) -> None:
    created = client.post("/api/v2/session", json={"title": "v2 early user persist"})
    session_id = created.json()["data"]["id"]
    ctx = client.app.state.platform

    async def _slow_stream(*_args, **_kwargs):
        # 模拟执行开始后、首个图事件之前的长耗时（早期投影已发生，助手尚未落库）。
        await asyncio.sleep(1.0)
        if False:  # pragma: no cover - async generator syntax
            yield {}

    monkeypatch.setattr(ctx, "stream_turn_events", _slow_stream)
    admitted = client.post(
        f"/api/v2/session/{session_id}/prompt",
        json={"id": "msg_early_user", "text": "立即恢复的用户消息", "resume": True},
    )
    assert admitted.status_code == 200
    time.sleep(0.1)

    deadline = time.time() + 2.0
    seen_while_busy = False
    while time.time() < deadline:
        session = client.get(f"/api/v2/session/{session_id}").json()["data"]
        messages = client.get(f"/api/v2/session/{session_id}/message").json()["data"]
        if (
            session["status"] == "busy"
            and any(m["id"] == "msg_early_user" for m in messages)
        ):
            seen_while_busy = True
            break
        time.sleep(0.02)
    assert seen_while_busy is True


def test_startup_recovery_marks_busy_session_interrupted(client) -> None:
    created = client.post("/api/v2/session", json={"title": "v2 recovery idle"})
    session_id = created.json()["data"]["id"]
    repo.set_session_status(session_id, "retry")

    ctx = client.app.state.platform
    client.portal.call(ctx.v2_coordinator.recover_on_startup)

    session = client.get(f"/api/v2/session/{session_id}").json()["data"]
    assert session["status"] == "idle"
    assert session["outcome"] == "interrupted"
    events = repo.list_events(session_id)
    assert any(
        event["type"] == "session.execution.interrupted"
        and event["data"]["reason"] == "shutdown"
        for event in events
    )
