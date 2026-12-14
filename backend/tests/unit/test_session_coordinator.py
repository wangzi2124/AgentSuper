"""ExecutionCoordinator: 唤醒不丢失与 interrupt 语义回归。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.session.coordinator import ExecutionCoordinator, _final_answer


class _Sessions:
    def __init__(self) -> None:
        self.updates: list[tuple[str, dict]] = []

    def update(self, session_id: str, **fields):  # noqa: ANN001
        self.updates.append((session_id, fields))


class _Ctx:
    def __init__(self) -> None:
        self.sessions = _Sessions()
        self.active: set[str] = set()

    def cancel_turn(self, session_id: str) -> bool:
        if session_id in self.active:
            self.active.discard(session_id)
            return True
        return False


class _Repo:
    def __init__(self) -> None:
        self.pending: list[dict] = []
        self.statuses: list[tuple[str, str, str | None]] = []

    def promote_next(self, session_id: str):  # noqa: ANN001
        if not self.pending:
            return None
        return self.pending.pop(0)

    def list_inputs(self, session_id: str):  # noqa: ANN001
        return list(self.pending)

    def set_session_status(self, session_id: str, status: str, outcome: str | None = None):
        self.statuses.append((session_id, status, outcome))


def _item(item_id: str, delivery: str = "queue") -> dict:
    return {"id": item_id, "delivery": delivery, "type": "user", "prompt": {}}


@pytest.fixture
def env(monkeypatch):
    import app.events.emitter as emitter
    import app.session.repository as repository

    repo = _Repo()
    ctx = _Ctx()
    events: list[str] = []
    payloads: list[tuple[str, dict, str | None]] = []

    monkeypatch.setattr(repository, "promote_next", lambda sid: repo.promote_next(sid))
    monkeypatch.setattr(repository, "list_inputs", lambda sid: repo.list_inputs(sid))
    monkeypatch.setattr(repository, "set_session_status", repo.set_session_status)

    async def fake_emit(_ctx, event_type, payload, session_id=None):  # noqa: ANN001
        events.append(event_type)
        payloads.append((event_type, payload, session_id))

    monkeypatch.setattr(emitter, "emit_event", fake_emit)
    return SimpleNamespace(repo=repo, ctx=ctx, events=events, payloads=payloads)


async def _wait_idle(coord: ExecutionCoordinator, session_id: str) -> None:
    for _ in range(200):
        if not coord.is_running(session_id):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("drain did not finish")


async def test_wake_during_finish_is_not_lost(env):
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_wake"
    runs: list[str] = []
    finish_calls = {"n": 0}

    async def run_item(_sid, item):  # noqa: ANN001
        runs.append(item["id"])

    async def finish(_sid, _outcome):  # noqa: ANN001
        finish_calls["n"] += 1
        if finish_calls["n"] == 1:
            # 让出事件循环：模拟「drain 仍存活时 wake 到达」的窗口。
            await asyncio.sleep(0)

    coord._run_item = run_item
    coord._finish = finish

    def promote(_sid):  # noqa: ANN001
        if env.repo.pending:
            return env.repo.pending.pop(0)
        if finish_calls["n"] == 0:
            # 空队列检查时新 prompt 入队并唤醒，此时 drain 任务尚未注销。
            env.repo.pending.append(_item("in_2", "steer"))
            asyncio.get_running_loop().call_soon(
                lambda: asyncio.ensure_future(coord.wake(sid))
            )
        return None

    env.repo.promote_next = promote
    env.repo.pending.append(_item("in_1"))

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    assert runs == ["in_1", "in_2"]


async def test_interrupt_while_idle_does_not_mark(env):
    coord = ExecutionCoordinator(env.ctx)
    assert coord.interrupt("ses_idle") is False
    assert "ses_idle" not in coord._interrupt


async def test_interrupt_while_active_records_mode(env):
    coord = ExecutionCoordinator(env.ctx)
    env.ctx.active.add("ses_active")

    assert coord.interrupt("ses_active", resume=True) is True
    assert coord._interrupt["ses_active"] == "resume"
    assert env.ctx.active == set()


async def test_interrupt_stop_leaves_queue_pending(env):
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_stop"
    runs: list[str] = []

    async def run_item(_sid, item):  # noqa: ANN001
        runs.append(item["id"])

    coord._run_item = run_item
    env.repo.pending = [_item("in_1"), _item("in_2")]
    env.ctx.active.add(sid)
    assert coord.interrupt(sid) is True

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    assert runs == ["in_1"]
    assert [item["id"] for item in env.repo.pending] == ["in_2"]
    assert "session.execution.interrupted" in env.events


def test_final_answer_prefers_graph_state_over_streamed_commentary():
    streamed = ["我先看看目录。", "这是最终答案。"]
    assert _final_answer({"final_output": "这是最终答案。"}, streamed) == "这是最终答案。"
    assert _final_answer({"draft_output": "草稿答案"}, streamed) == "草稿答案"
    assert _final_answer({}, streamed) == "我先看看目录。这是最终答案。"
    assert _final_answer(None, []) == ""


async def test_interrupt_resume_continues_steer_but_not_queue(env):
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_resume"
    runs: list[str] = []

    async def run_item(_sid, item):  # noqa: ANN001
        runs.append(item["id"])

    coord._run_item = run_item
    env.repo.pending = [
        _item("steer_1", "steer"),
        _item("steer_2", "steer"),
        _item("queue_3", "queue"),
    ]
    env.ctx.active.add(sid)
    assert coord.interrupt(sid, resume=True) is True

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    assert runs == ["steer_1", "steer_2"]
    assert [item["id"] for item in env.repo.pending] == ["queue_3"]


async def test_execution_failed_surfaces_friendly_provider_error(env):
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_quota"

    async def run_item(_sid, item):  # noqa: ANN001
        raise RuntimeError(
            'litellm.BadRequestError: Ollama_chatException - {"error":"Add usage credits '
            'or subscribe and save up to 66%: https://ollama.com/plans"}'
        )

    coord._run_item = run_item
    env.ctx.sessions.get = lambda _sid: SimpleNamespace(model="ollama-cloud/beam")
    env.repo.pending = [_item("in_1")]

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    from app.contracts.v2 import EventEnvelope

    failed = [p for event, p, _ in env.payloads if event == "session.execution.failed"]
    assert failed
    assert "额度不足" in failed[0]["error"]["message"]
    assert set(failed[0]["error"]) == {"type", "message"}
    EventEnvelope.model_validate({
        "id": "evt_test",
        "created": 1,
        "type": "session.execution.failed",
        "data": failed[0],
        "durable": {"aggregate_id": sid, "seq": 1, "version": 2},
    })


async def test_item_model_is_switched_before_its_turn_starts(env, monkeypatch):
    import app.snapshot.vfs as snapshots

    coord = ExecutionCoordinator(env.ctx)
    session = SimpleNamespace(model="provider/old", user_id="anonymous", tokens={})
    env.ctx.sessions.get = lambda _sid: session
    order: list[str] = []

    async def switch_model(_session_id, target, *, force=False):
        order.append("switch")
        assert target == "provider/new"
        assert force is True
        session.model = target

    async def stream_turn_events(*_args, **_kwargs):
        order.append("stream")
        raise RuntimeError("stop after verifying turn start")
        yield  # pragma: no cover

    env.ctx.switch_model = switch_model
    env.ctx.stream_turn_events = stream_turn_events
    env.ctx.vfs = object()
    monkeypatch.setattr(snapshots, "snapshot_begin", lambda _vfs: 0)

    with pytest.raises(RuntimeError, match="stop after verifying"):
        await coord._run_item("ses_model", {
            "id": "in_model",
            "type": "user",
            "prompt": {
                "text": "next turn",
                "model": {
                    "id": "provider/new",
                    "provider_id": "provider",
                    "variant": None,
                },
            },
        })

    assert order == ["switch", "stream"]
    assert "session.model.selected" in env.events


async def test_execution_failed_persists_raw_error_to_chainlog(env, monkeypatch):
    from observability import chainlog

    calls: list[tuple] = []
    monkeypatch.setattr(
        chainlog,
        "error",
        lambda stage, component, event, **kw: calls.append((stage, component, event, kw)),
    )
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_chainlog"

    async def run_item(_sid, item):  # noqa: ANN001
        raise RuntimeError('OpenAIException - api_key=sk-secretvalue123 You have no credits remaining.')

    coord._run_item = run_item
    env.ctx.sessions.get = lambda _sid: SimpleNamespace(model="openai/gpt-4.1")
    env.repo.pending = [_item("in_1")]

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    assert calls
    stage, component, event, payload = calls[0]
    assert (stage, component, event) == ("system", "coordinator", "execution.failed")
    assert "You have no credits remaining" in payload["message"]
    assert "[REDACTED]" in payload["message"]
    assert "sk-secretvalue123" not in payload["message"]
    assert payload["data"]["session_id"] == sid
    assert payload["data"]["model_id"] == "openai/gpt-4.1"
    assert payload["data"]["error_type"] == "RuntimeError"


async def test_action_not_executed_marks_execution_failed(env):
    coord = ExecutionCoordinator(env.ctx)
    sid = "ses_action"

    async def run_item(_sid, item):  # noqa: ANN001
        return True

    coord._run_item = run_item
    env.repo.pending = [_item("in_1")]

    await coord.wake(sid)
    await _wait_idle(coord, sid)

    assert "session.execution.failed" in env.events
    assert (sid, "idle", "failed") in env.repo.statuses


async def test_action_not_executed_persists_warning_without_duplicate_session_id(env, monkeypatch):
    import app.session.repository as repository

    written: list[tuple] = []

    def fake_upsert(session_id, message_id, msg_type, data):  # noqa: ANN001
        written.append((session_id, message_id, msg_type, data))

    monkeypatch.setattr(repository, "upsert_message", fake_upsert)

    sess = SimpleNamespace(
        user_id="user", model="ollama-local/qwen2.5:3b", tokens={}, cost=0.0
    )
    env.ctx.sessions.get = lambda _sid: sess
    env.ctx.vfs = SimpleNamespace(_history=[])
    env.ctx.graph = SimpleNamespace(aupdate_state=AsyncMock())
    env.ctx.save_snapshot = lambda *_args: None
    env.ctx.ensure_conversation = AsyncMock()

    async def state(_sid):
        return {"action_not_executed": True, "final_output": "未执行"}

    env.ctx.state = state

    async def no_events(*_args, **_kwargs):
        if False:
            yield

    env.ctx.stream_turn_events = no_events

    coord = ExecutionCoordinator(env.ctx)
    assert await coord._run_item("ses_warning", _item("in_1")) is True
    assert len(written) == 1
    assert written[0][:3] == (
        "ses_warning",
        "in_1_assistant_action_warning",
        "synthetic",
    )
    assert written[0][3]["description"] == "action_not_executed"


async def test_plan_updated_legacy_event_is_published_to_v2(env):
    sess = SimpleNamespace(user_id="user", model=None, tokens={}, cost=0.0)
    env.ctx.sessions.get = lambda _sid: sess
    env.ctx.vfs = SimpleNamespace(_history=[])
    env.ctx.graph = SimpleNamespace(aupdate_state=AsyncMock())
    env.ctx.save_snapshot = lambda *_args: None
    env.ctx.ensure_conversation = AsyncMock()

    async def state(_sid):
        return {"final_output": "已按计划完成"}

    env.ctx.state = state

    async def legacy_events(*_args, **_kwargs):
        yield {
            "type": "plan_updated",
            "plan": {
                "plan_id": "p1",
                "revision": 1,
                "tier": "serial",
                "steps": [
                    {"id": "t1", "title": "读取文件", "status": "pending"},
                    {"id": "t2", "title": "修改文件", "status": "pending"},
                ],
            },
        }

    env.ctx.stream_turn_events = legacy_events

    coord = ExecutionCoordinator(env.ctx)
    assert await coord._run_item("ses_plan", _item("in_1")) is False

    payload = next(
        data for event_type, data, _ in env.payloads if event_type == "session.plan.updated"
    )
    assert payload["session_id"] == "ses_plan"
    assert payload["plan_id"] == "p1"
    assert payload["revision"] == 1
    assert [step["title"] for step in payload["steps"]] == ["读取文件", "修改文件"]
