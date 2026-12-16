"""Web Chat v2 execution coordinator (Phase 2).

单会话串行执行：prompt admission 后唤醒；逐条投递 inbox item。
Phase 2 先复用 PlatformContext.run（TurnHarness + LangGraph），事件总线在 Phase 3。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import traceback
from typing import Any

from harness.security import redact_secrets
from observability import chainlog

logger = logging.getLogger(__name__)

_MAX_ERROR_LOG_CHARS = 12000


def _final_answer(final_state: dict[str, Any] | None, streamed: list[str]) -> str:
    """Return the turn's final answer, not the intermediate streamed commentary.

    ``text_delta`` events carry model text emitted during tool rounds. The final
    answer lives in graph state (``synthesize`` → ``final_output``); only fall
    back to streamed text when the graph produced nothing.
    """
    state = final_state or {}
    for key in ("final_output", "draft_output"):
        value = state.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return "".join(streamed)


class ExecutionCoordinator:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        # session_id -> "stop" | "resume"：只记录真正打断的回合。
        self._interrupt: dict[str, str] = {}
        # 每次 wake 自增；drain 退出前对比，避免「空队列检查 → 任务注销」窗口丢唤醒。
        self._wake_seq: dict[str, int] = {}
        self._closed = False
        self._lock = asyncio.Lock()
        self._session_operation_locks: dict[str, asyncio.Lock] = {}

    def is_running(self, session_id: str) -> bool:
        task = self._tasks.get(session_id)
        return bool(task and not task.done())

    def session_operation_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._session_operation_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_operation_locks[session_id] = lock
        return lock

    async def wake(self, session_id: str) -> None:
        async with self.session_operation_lock(session_id):
            async with self._lock:
                if self._closed:
                    return
                self._wake_seq[session_id] = self._wake_seq.get(session_id, 0) + 1
                task = self._tasks.get(session_id)
                if task is not None and not task.done():
                    return
                self._tasks[session_id] = asyncio.create_task(self._drain(session_id))

    def interrupt(self, session_id: str, resume: bool = False) -> bool:
        if not self.ctx.cancel_turn(session_id):
            return False
        # 空闲时 interrupt 不留下标记，否则下一次成功回合会被误报为 interrupted。
        self._interrupt[session_id] = "resume" if resume else "stop"
        return True

    async def wait(self, session_id: str) -> None:
        task = self._tasks.get(session_id)
        if task is not None:
            await asyncio.shield(task)

    async def close(self) -> None:
        self._closed = True
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def recover_on_startup(self) -> None:
        """启动对账（opencode 语义）：未完成执行给出明确 outcome，durable inbox 继续。

        - busy/retry 会话（进程重启前未收尾）：置 idle / outcome=interrupted，
          发出 durable interrupted 事件并清理待处理表单，避免永久悬挂；
        - 仍有 pending 输入的会话：重新唤醒 coordinator，排队任务不丢。
        """
        from . import repository as repo
        from app.events.emitter import emit_event

        try:
            stale = await asyncio.to_thread(repo.list_non_idle_sessions)
        except Exception:  # noqa: BLE001 - 启动对账失败不阻塞服务
            logger.warning("v2 recover: list_non_idle_sessions failed", exc_info=True)
            stale = []
        for info in stale:
            sid = info.id
            try:
                await asyncio.to_thread(
                    repo.set_session_status, sid, "idle", outcome="interrupted"
                )
                sessions = getattr(self.ctx, "sessions", None)
                if sessions is not None:
                    try:
                        sessions.get(sid)
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        sessions.update(sid, status="idle")
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    from app.session.form_cleanup import cancel_pending_forms

                    await cancel_pending_forms(self.ctx, sid)
                except Exception:  # noqa: BLE001
                    pass
                await emit_event(
                    self.ctx,
                    "session.execution.interrupted",
                    {"session_id": sid, "reason": "shutdown"},
                    session_id=sid,
                )
                await emit_event(
                    self.ctx,
                    "session.idle",
                    {"session_id": sid, "outcome": "interrupted"},
                    session_id=sid,
                )
                await emit_event(
                    self.ctx,
                    "session.status",
                    {"session_id": sid, "status": {"type": "idle"}},
                    session_id=sid,
                )
            except Exception:  # noqa: BLE001 - 单会话对账失败不影响其它会话
                logger.warning("v2 recover: session %s failed", sid, exc_info=True)
        try:
            pending = await asyncio.to_thread(repo.list_pending_session_ids)
        except Exception:  # noqa: BLE001
            logger.warning("v2 recover: list_pending_session_ids failed", exc_info=True)
            pending = []
        for sid in pending:
            try:
                await self.wake(sid)
            except Exception:  # noqa: BLE001
                logger.warning("v2 recover: wake %s failed", sid, exc_info=True)

    async def _drain(self, session_id: str) -> None:
        from . import repository as repo
        from app.events.emitter import emit_event

        seen = self._wake_seq.get(session_id, 0)
        interrupted = False
        action_not_executed = False
        try:
            while True:
                item = repo.promote_next(session_id)
                if item is None:
                    # 与 wake/任务注销共用一个临界区：若期间有新唤醒，继续 drain 而不是退出。
                    async with self._lock:
                        current = self._wake_seq.get(session_id, 0)
                        if current != seen:
                            seen = current
                            continue
                    break
                action_not_executed = bool(await self._run_item(session_id, item))
                mode = self._interrupt.get(session_id)
                if mode is None:
                    continue
                interrupted = True
                if mode == "stop":
                    break
                # resume=true 只继续 steer/control，queue 保持排队。
                if not any(
                    i.get("delivery") == "steer" for i in repo.list_inputs(session_id)
                ):
                    break
        except asyncio.CancelledError:
            await self._reset_idle(session_id)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("v2 execution failed: %s", session_id, exc_info=True)
            from models.catalog import normalize_llm_exception

            sess = self.ctx.sessions.get(session_id) if hasattr(self.ctx.sessions, "get") else None
            model_id = getattr(sess, "model", None) if sess is not None else None
            raw = str(exc)
            message = normalize_llm_exception(exc, model_id=model_id) or raw
            chainlog.set_fields(session_id=session_id)
            chainlog.error(
                "system",
                "coordinator",
                "execution.failed",
                message=redact_secrets(traceback.format_exc())[:_MAX_ERROR_LOG_CHARS],
                data={
                    "session_id": session_id,
                    "model_id": str(model_id or ""),
                    "error_type": type(exc).__name__,
                    "friendly_message": message,
                    "raw_error": raw[:500],
                },
            )
            await emit_event(
                self.ctx,
                "session.execution.failed",
                {"session_id": session_id, "error": {"type": "execution_error", "message": message}},
                session_id=session_id,
            )
            await self._finish(session_id, "interrupted" if interrupted else "failed")
        else:
            if interrupted:
                outcome = "interrupted"
                event_type = "session.execution.interrupted"
                payload = {"session_id": session_id, "reason": "user"}
            elif action_not_executed:
                outcome = "failed"
                event_type = "session.execution.failed"
                chainlog.set_fields(session_id=session_id)
                chainlog.error(
                    "system",
                    "coordinator",
                    "action_not_executed",
                    message="模型承诺执行但未产生工具调用，操作未完成。",
                    data={"session_id": session_id},
                )
                payload = {
                    "session_id": session_id,
                    "error": {
                        "type": "action_not_executed",
                        "message": "模型承诺执行但未产生工具调用，操作未完成。",
                    },
                }
            else:
                outcome = "succeeded"
                event_type = "session.execution.succeeded"
                payload = {"session_id": session_id}
            await emit_event(self.ctx, event_type, payload, session_id=session_id)
            await self._finish(session_id, outcome)
        finally:
            self._interrupt.pop(session_id, None)
            async with self._lock:
                current = self._tasks.get(session_id)
                if current is asyncio.current_task():
                    self._tasks.pop(session_id, None)
                    if (
                        not self._closed
                        and self._wake_seq.get(session_id, 0) != seen
                    ):
                        # 退出检查后又有新入队/唤醒：立刻接管，避免任务注销留下孤儿条目。
                        self._tasks[session_id] = asyncio.create_task(
                            self._drain(session_id)
                        )

    async def _reset_idle(self, session_id: str) -> None:
        """取消（shutdown/close）时把会话状态归零，避免永久卡在 busy。"""
        try:
            from . import repository as repo

            repo.set_session_status(session_id, "idle", outcome="interrupted")
            self.ctx.sessions.update(session_id, status="idle")
            from app.session.form_cleanup import cancel_pending_forms

            await cancel_pending_forms(self.ctx, session_id)
        except Exception:  # noqa: BLE001
            logger.warning("重置会话状态失败: %s", session_id, exc_info=True)

    async def _finish(self, session_id: str, outcome: str) -> None:
        from . import repository as repo
        from app.events.emitter import emit_event

        repo.set_session_status(session_id, "idle", outcome=outcome)
        self.ctx.sessions.update(session_id, status="idle")
        from app.session.form_cleanup import cancel_pending_forms

        await cancel_pending_forms(self.ctx, session_id)
        await emit_event(
            self.ctx,
            "session.idle",
            {"session_id": session_id, "outcome": outcome},
            session_id=session_id,
        )
        await emit_event(
            self.ctx,
            "session.status",
            {"session_id": session_id, "status": {"type": "idle"}},
            session_id=session_id,
        )

    async def _run_item(self, session_id: str, item: dict[str, Any]) -> bool:
        from . import repository as repo
        from app.events.emitter import emit_event
        from app.session.context import set_session_context

        set_session_context(session_id, self.ctx)

        repo.set_session_status(session_id, "busy")
        self.ctx.sessions.update(session_id, status="busy")
        await emit_event(
            self.ctx,
            "session.execution.started",
            {"session_id": session_id},
            session_id=session_id,
        )
        await emit_event(
            self.ctx,
            "session.status",
            {"session_id": session_id, "status": {"type": "busy"}},
            session_id=session_id,
        )
        payload = item.get("prompt") or {}
        if item.get("type") != "compaction":
            # 投递即落库 user 消息：deps.stream_turn_events 里还会用处理后的
            # question 幂等更新同一条；这里先落库关闭“delivered 后、投影前”
            # 刷新/断连导致用户消息丢失的窗口。
            from .projector import project_user_message

            message_id = str(item.get("id") or "")
            if message_id:
                raw_files = payload.get("files")
                raw_voice = (
                    payload.get("voice")
                    if isinstance(payload.get("voice"), dict)
                    else None
                )
                try:
                    await asyncio.to_thread(
                        project_user_message,
                        session_id,
                        message_id,
                        str(payload.get("message") or payload.get("text") or ""),
                        raw_files if isinstance(raw_files, list) else None,
                        raw_voice,
                        agents=(
                            payload.get("agents")
                            if isinstance(payload.get("agents"), list)
                            else None
                        ),
                        skills=(
                            payload.get("skills")
                            if isinstance(payload.get("skills"), list)
                            else None
                        ),
                        metadata=(
                            payload.get("metadata")
                            if isinstance(payload.get("metadata"), dict)
                            else None
                        ),
                    )
                except Exception:  # noqa: BLE001 - 落库失败不阻断执行
                    logger.debug("user message early projection failed", exc_info=True)
        await emit_event(
            self.ctx,
            "session.inbox.delivered",
            {"session_id": session_id, "inbox_id": item["id"]},
            session_id=session_id,
        )
        selected_model = payload.get("model")
        target_model = (
            str(selected_model.get("id") or "")
            if isinstance(selected_model, dict)
            else ""
        )
        sess = self.ctx.sessions.get(session_id)
        if target_model and sess is not None and target_model != str(sess.model or ""):
            await self.ctx.switch_model(session_id, target_model, force=True)
            await emit_event(
                self.ctx,
                "session.model.selected",
                {"session_id": session_id, "model": selected_model},
                session_id=session_id,
            )
            sess = self.ctx.sessions.get(session_id)
        if item.get("type") == "compaction":
            await emit_event(
                self.ctx,
                "session.compaction.started",
                {"session_id": session_id, "reason": "manual"},
                session_id=session_id,
            )
            try:
                result = await self.ctx.compact_session(session_id)
            except Exception as exc:  # noqa: BLE001
                await emit_event(
                    self.ctx,
                    "session.compaction.failed",
                    {
                        "session_id": session_id,
                        "reason": "manual",
                        "error": {"type": "compaction_error", "message": str(exc)},
                    },
                    session_id=session_id,
                )
                raise
            await emit_event(
                self.ctx,
                "session.compaction.ended",
                {
                    "session_id": session_id,
                    "reason": "manual",
                    "text": str((result or {}).get("summary") or ""),
                },
                session_id=session_id,
            )
            return
        question = str(payload.get("message") or payload.get("text") or "")
        files = payload.get("files")
        user_id = "anonymous"
        sess = self.ctx.sessions.get(session_id)
        if sess is not None:
            user_id = sess.user_id or "anonymous"
        assistant_id = f"{item.get('id') or 'assistant'}_assistant"
        from app.snapshot.vfs import snapshot_begin, snapshot_end
        from .projector import project_assistant_message

        assistant_tools: dict[str, dict[str, Any]] = {}
        snapshot_text = ""
        last_persist = 0.0

        async def _persist_assistant(
            text_value: str | None = None, *, force: bool = False
        ) -> None:
            nonlocal snapshot_text, last_persist
            if text_value is not None:
                snapshot_text = text_value
            now = time.monotonic()
            if not force and (now - last_persist) < 0.25:
                return
            last_persist = now
            try:
                await asyncio.to_thread(
                    project_assistant_message,
                    session_id,
                    assistant_id,
                    text=snapshot_text,
                    tools=list(assistant_tools.values()),
                )
            except Exception:  # noqa: BLE001 - 投影失败不阻断回合
                logger.debug("assistant snapshot persist failed", exc_info=True)

        assistant_initialized = False
        snap_begin = snapshot_begin(self.ctx.vfs)
        await emit_event(
            self.ctx,
            "session.step.started",
            {
                "session_id": session_id,
                "assistant_message_id": assistant_id,
                "agent": None,
                "model": (
                    {"id": sess.model, "provider_id": "", "variant": None}
                    if sess is not None and sess.model
                    else None
                ),
                "started": int(time.time() * 1000),
            },
            session_id=session_id,
        )
        text_chunks: list[str] = []
        text_started = False
        before_usage = dict(getattr(sess, "tokens", None) or {})
        async for legacy in self.ctx.stream_turn_events(
            question,
            session_id=session_id,
            user_id=user_id,
            files=files if isinstance(files, list) else None,
            message_id=str(item.get("id") or ""),
            voice=payload.get("voice") if isinstance(payload.get("voice"), dict) else None,
            agents=payload.get("agents") if isinstance(payload.get("agents"), list) else None,
            skills=payload.get("skills") if isinstance(payload.get("skills"), list) else None,
            metadata=payload.get("metadata") if isinstance(payload.get("metadata"), dict) else None,
        ):
            if not assistant_initialized:
                # stream_turn_events 已先把本轮 user 消息投影进 session.db；
                # 此时再建 assistant 行，保证 seq 顺序是 user -> assistant。
                assistant_initialized = True
                await _persist_assistant(force=True)
            kind = legacy.get("type")
            if kind == "text_delta":
                delta = str(legacy.get("delta") or "")
                if not delta:
                    continue
                if not text_started:
                    text_started = True
                    await emit_event(
                        self.ctx,
                        "session.text.started",
                        {
                            "session_id": session_id,
                            "assistant_message_id": assistant_id,
                            "ordinal": 0,
                        },
                        session_id=session_id,
                    )
                text_chunks.append(delta)
                await _persist_assistant("".join(text_chunks))
                await emit_event(
                    self.ctx,
                    "session.text.delta",
                    {
                        "session_id": session_id,
                        "assistant_message_id": assistant_id,
                        "ordinal": 0,
                        "delta": delta,
                    },
                    session_id=session_id,
                )
            elif kind == "plan_updated":
                plan = legacy.get("plan")
                if isinstance(plan, dict):
                    await emit_event(
                        self.ctx,
                        "session.plan.updated",
                        {"session_id": session_id, **plan},
                        session_id=session_id,
                    )
            elif kind == "agent_step":
                step = legacy.get("step") or {}
                step_type = step.get("type")
                tool_name = str(step.get("tool_name") or step.get("name") or "tool")
                tool_id = str(step.get("step_id") or tool_name)
                if step_type == "tool_start":
                    raw_args = step.get("tool_args")
                    args = raw_args if isinstance(raw_args, dict) else {}
                    arguments = (
                        raw_args
                        if isinstance(raw_args, str)
                        else json.dumps(args, ensure_ascii=False)
                    )
                    if isinstance(raw_args, str):
                        try:
                            parsed = json.loads(raw_args)
                            if isinstance(parsed, dict):
                                args = parsed
                        except Exception:  # noqa: BLE001
                            pass
                    assistant_tools[tool_id] = {
                        "id": tool_id,
                        "name": tool_name,
                        "state": "running",
                        "args": args,
                        "arguments": str(arguments),
                        "output": "",
                    }
                    await _persist_assistant(force=True)
                    await emit_event(
                        self.ctx,
                        "session.tool.called",
                        {
                            "session_id": session_id,
                            "assistant_message_id": assistant_id,
                            "id": tool_id,
                            "name": tool_name,
                            "input": step.get("tool_args") or {},
                            "executed": True,
                        },
                        session_id=session_id,
                    )
                elif step_type == "tool_end":
                    status = str(step.get("status") or "completed").lower()
                    result = step.get("tool_result")
                    content = [{"type": "text", "text": str(result or "")}]
                    entry = assistant_tools.setdefault(
                        tool_id,
                        {
                            "id": tool_id,
                            "name": tool_name,
                            "state": "running",
                            "args": {},
                            "arguments": "",
                            "output": "",
                        },
                    )
                    entry["output"] = str(result or "")
                    if status in ("failed", "error"):
                        entry["state"] = "error"
                        entry["error"] = str(result or "tool failed")
                    else:
                        entry["state"] = "completed"
                    await _persist_assistant(force=True)
                    if status in ("failed", "error"):
                        await emit_event(
                            self.ctx,
                            "session.tool.failed",
                            {
                                "session_id": session_id,
                                "assistant_message_id": assistant_id,
                                "id": tool_id,
                                "name": tool_name,
                                "error": {"type": "tool_error", "message": str(result or "tool failed")},
                                "content": content,
                                "metadata": {},
                                "executed": True,
                            },
                            session_id=session_id,
                        )
                    else:
                        await emit_event(
                            self.ctx,
                            "session.tool.success",
                            {
                                "session_id": session_id,
                                "assistant_message_id": assistant_id,
                                "id": tool_id,
                                "name": tool_name,
                                "content": content,
                                "metadata": {},
                                "executed": True,
                            },
                            session_id=session_id,
                        )
        final_state = await self.ctx.state(session_id)
        _files_changed, descriptor = snapshot_end(self.ctx.vfs, snap_begin)
        self.ctx.save_snapshot(session_id, assistant_id, descriptor)
        final = _final_answer(final_state, text_chunks)
        await _persist_assistant(final or "".join(text_chunks), force=True)
        if final and not text_started:
            # 短路径（寒暄/固定回复/非流式模型）没有 text_delta，直接补发开始+结束，
            # 否则前端在回合期间看不到任何 assistant 记录，只能等 hydration。
            await emit_event(
                self.ctx,
                "session.text.started",
                {
                    "session_id": session_id,
                    "assistant_message_id": assistant_id,
                    "ordinal": 0,
                },
                session_id=session_id,
            )
            text_started = True
        if text_started:
            await emit_event(
                self.ctx,
                "session.text.ended",
                {
                    "session_id": session_id,
                    "assistant_message_id": assistant_id,
                    "ordinal": 0,
                    "text": final,
                },
                session_id=session_id,
            )
        await emit_event(
            self.ctx,
            "session.step.ended",
            {
                "session_id": session_id,
                "assistant_message_id": assistant_id,
                "finish": "stop",
            },
            session_id=session_id,
        )
        action_not_executed = bool((final_state or {}).get("action_not_executed"))
        if action_not_executed:
            warning_id = f"{assistant_id}_action_warning"
            warning_text = final or "我还没有实际执行写入/修改/删除等工具调用，无法确认操作已完成。"
            repo.upsert_message(
                session_id,
                warning_id,
                "synthetic",
                {
                    "text": warning_text,
                    "description": "action_not_executed",
                    "metadata": {
                        "assistant_message_id": assistant_id,
                        "warning_id": warning_id,
                    },
                },
            )

            await emit_event(
                self.ctx,
                "session.synthetic",
                {
                    "session_id": session_id,
                    "text": warning_text,
                    "description": "action_not_executed",
                    "metadata": {
                        "assistant_message_id": assistant_id,
                        "warning_id": warning_id,
                    },
                },
                session_id=session_id,
            )
        if final:
            from langchain_core.messages import AIMessage

            msg = AIMessage(content=final, id=assistant_id)
            await self.ctx.graph.aupdate_state(
                {"configurable": {"thread_id": session_id}}, {"messages": [msg]}
            )
            await self.ctx.ensure_conversation(session_id)
            await _persist_assistant(final, force=True)
        after_usage = (final_state or {}).get("token_usage") or {}
        from graph.usage import usage_delta

        usage = usage_delta(before_usage, after_usage)
        if usage:
            from graph.usage import merge_usage

            sess_row = self.ctx.sessions.get(session_id)
            if sess_row is not None:
                merged = merge_usage(sess_row.tokens or {}, usage)
                cost = float(sess_row.cost or 0.0) + float(usage.get("cost") or 0.0)
                self.ctx.sessions.update(session_id, tokens=merged, cost=round(cost, 8))
            await emit_event(
                self.ctx,
                "session.usage.updated",
                {
                    "session_id": session_id,
                    "cost": float(usage.get("cost") or 0.0),
                    "tokens": {
                        "input": int(usage.get("input") or 0),
                        "output": int(usage.get("output") or 0),
                        "reasoning": int(usage.get("reasoning") or 0),
                        "cache_read": int(usage.get("cache_read") or 0),
                        "cache_write": int(usage.get("cache_write") or 0),
                    },
                },
                session_id=session_id,
            )
        return action_not_executed
