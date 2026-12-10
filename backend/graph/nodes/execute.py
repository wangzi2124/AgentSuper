"""执行节点（对齐 agent.md §3.2 / §6.1）。

取出计划中下一个待办子任务，交给带工具的 LLM 循环执行；
结果写入 sub_results，并把任务标记为 done。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from app.session import repository as repo
from app.session.plan import merge_task_statuses, plan_event_data, steps_from_tasks
from execution.tool_registry import ToolRegistry
from harness.budget import BudgetLedger
from models.router import TierModel, resolve_model
from prompts.assembly import compose_system
from prompts.loader import model_id_of

from ..events import push_event
from ..outcome import (
    STATUS_COMPLETED,
    evaluate_outcome,
    infer_task_kind,
    is_replannable,
    task_fingerprint,
)
from .base import _MUTATING_TOOL_NAMES, build_tool_defs, run_tool_loop

TOOL_SCOPE = "location"

VISION_SYSTEM_PREFIX = (
    "本回合用户消息中包含内联图片（image_url 分块），图片像素已真实随消息送达，你能直接看到它。\n"
    "- 直接依据图片内容作答，不要声称看不到图片、图片未提供或只有占位符。\n"
    "- 不要在工作区磁盘中搜索附件文件，附件是内联数据，不存在于文件系统。\n"
    "- 先给出对图像的直接观察，再回答用户问题。"
)


def _has_image_block(blocks: list[dict[str, Any]]) -> bool:
    return any(isinstance(b, dict) and b.get("type") == "image_url" for b in blocks)


def _msg_to_provider_dict(msg: Any) -> dict[str, Any] | None:
    """把 LangChain 消息还原成 provider 结构（保留原生 tool_calls / tool 结果）。"""
    role = getattr(msg, "type", None) or getattr(msg, "role", None) or ""
    content = getattr(msg, "content", "")
    ident = getattr(msg, "id", None)
    if role in ("human", "user"):
        out = {"role": "user", "content": content}
        if ident:
            out["_id"] = str(ident)
        return out
    if role in ("ai", "assistant"):
        out: dict[str, Any] = {"role": "assistant", "content": content}
        if ident:
            out["_id"] = str(ident)
        calls = getattr(msg, "tool_calls", None) or []
        if calls:
            out["tool_calls"] = [
                {
                    "id": c.get("id"),
                    "type": "function",
                    "function": {
                        "name": c.get("name"),
                        "arguments": c.get("args")
                        if isinstance(c.get("args"), str)
                        else json.dumps(c.get("args") or {}, ensure_ascii=False),
                    },
                }
                for c in calls
                if isinstance(c, dict)
            ]
        return out
    if role == "tool":
        out = {
            "role": "tool",
            "content": content,
            "tool_call_id": getattr(msg, "tool_call_id", ""),
            "name": getattr(msg, "name", "") or "",
        }
        if ident:
            out["_id"] = str(ident)
        return out
    if role == "system":
        out = {"role": "system", "content": content}
        if ident:
            out["_id"] = str(ident)
        return out
    return None


def _tool_history_to_lc(history: list[dict[str, Any]]) -> list[Any]:
    """把工具轮还原成原生 LangChain 消息，写回 state 供下一轮重建。"""
    from langchain_core.messages import AIMessage, ToolMessage

    out: list[Any] = []
    for msg in history:
        role = msg.get("role")
        if role == "assistant":
            calls = []
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                raw = fn.get("arguments")
                try:
                    args = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except Exception:  # noqa: BLE001
                    args = {}
                calls.append(
                    {
                        "id": call.get("id"),
                        "name": fn.get("name") or call.get("name"),
                        "args": args if isinstance(args, dict) else {},
                        "type": "tool_call",
                    }
                )
            out.append(
                AIMessage(content=str(msg.get("content") or ""), tool_calls=calls)
            )
        elif role == "tool":
            out.append(
                ToolMessage(
                    content=str(msg.get("content") or ""),
                    tool_call_id=str(msg.get("tool_call_id") or ""),
                    name=str(msg.get("name") or ""),
                )
            )
    return out


def _conversation_history(
    state: dict[str, Any], budget_chars: int | None = None
) -> list[dict[str, Any]]:
    """直接使用本轮已由 session.db 重建的 state.messages（含摘要 + tail）。"""
    raw = list(state.get("messages") or [])
    cut = len(raw)
    for i in range(len(raw) - 1, -1, -1):
        role = getattr(raw[i], "type", None) or getattr(raw[i], "role", None)
        if role in ("human", "user"):
            cut = i
            break
    summary = str(state.get("context_summary") or "").strip()
    out: list[dict[str, Any]] = []
    for msg in raw[:cut]:
        item = _msg_to_provider_dict(msg)
        if item is None:
            continue
        if (
            summary
            and item["role"] == "system"
            and str(item.get("content") or "").startswith("[历史摘要]")
        ):
            continue
        out.append(item)
    if summary:
        out.insert(0, {"role": "system", "content": f"[历史摘要]\n{summary}"})
    if budget_chars is not None and budget_chars > 0:
        systems = [m for m in out if m["role"] == "system"]
        convo = [m for m in out if m["role"] != "system"]
        total = sum(len(str(m.get("content") or "")) for m in convo)
        while convo and total > budget_chars:
            total -= len(str(convo[0].get("content") or ""))
            convo.pop(0)
        out = systems + convo
    return out


def _current_user_id(state: dict[str, Any]) -> str | None:
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) in ("human", "user"):
            value = getattr(msg, "id", None)
            return str(value) if value else None
    return None


def _multimodal_user_content(state: dict[str, Any]) -> list[dict[str, Any]] | None:
    """最近一条 human 消息的多模态 content（分块列表）；无图片则为 None。

    执行节点原本只把 `task.desc` 交给 LLM，用户原消息（含图片分块）会被丢弃 ——
    图片任务因此「看不见图」。这里把带图的原消息作为上下文补回。
    """
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) in ("human", "user"):
            content = getattr(msg, "content", "")
            return content if isinstance(content, list) else None
    return None


_SKILL_BLOCK_RE = re.compile(
    r"\[(?:技能指令|插件指令)[：:].*?\[(?:技能指令|插件指令)结束\]",
    re.DOTALL,
)


def _plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text") or "") if isinstance(block, dict) else str(block)
            for block in content
        )
    return ""


def _instruction_context(state: dict[str, Any]) -> str:
    """从当前用户消息里抽出技能/插件指令正文，作为子 Agent 的上下文信封。

    子 Agent 只收到 `task.desc`，其中可能出现「遵循 writing-great-skills 规范」
    这类引用，但指令正文只存在于父会话的当前 human 消息里 —— 不补回就会让子
    Agent 反复 grep 找不到规范。这里把注入的指令块原样传给子 Agent。
    """
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) in ("human", "user"):
            text = _plain_text(getattr(msg, "content", ""))
            blocks = _SKILL_BLOCK_RE.findall(text)
            if blocks:
                return "\n\n".join(dict.fromkeys(blocks))
    return ""


def make_execute_node(
    model: TierModel | None = None,
    registry: ToolRegistry | None = None,
    system_prompt: str | None = None,
    scope: str | None = TOOL_SCOPE,
    extra_system: str = "",
) -> Callable[[dict[str, Any]], Any]:
    from models.router import resolve_model

    _model = model
    _registry = registry
    _system_prompt = system_prompt
    _extra_system = extra_system

    async def execute_node(state: dict[str, Any]) -> dict[str, Any]:
        agent_def = None
        agent_registry = None
        try:
            from agents.registry import QUESTION_TOOL_NAME, load_registry, question_allowed
            from agents.resolver import AgentResolver

            agent_registry = load_registry(state.get("workspace") or None)
            agent_def = AgentResolver(agent_registry).primary(
                str(state.get("agent") or "") or None
            )
        except Exception:  # noqa: BLE001 - agent resolution is advisory
            agent_def = None
        agent_id = agent_def.name if agent_def is not None else "build"
        allowed_tools = set(agent_def.tools) if agent_def is not None and agent_def.tools else None
        from agents.registry import request_kwargs

        request_params = request_kwargs(agent_def.request) if agent_def is not None else None
        loop_kwargs: dict[str, Any] = {}
        if agent_def is not None and agent_def.max_rounds > 0:
            loop_kwargs["max_rounds"] = agent_def.max_rounds
        if request_params:
            loop_kwargs["request_params"] = request_params

        model = _model
        if model is None and state.get("model_override"):
            model = TierModel(tier="auto", model_override=str(state.get("model_override")))
        if model is None and agent_def is not None and agent_def.model:
            model = TierModel(tier=agent_def.tier, model_override=agent_def.model)
        if model is None:
            model = resolve_model(state, default_tier="medium")
        registry = _registry
        if registry is not None and agent_def is not None and not question_allowed(agent_def.question):
            allowed_tools = (
                set(registry.names()) if allowed_tools is None else set(allowed_tools)
            ) - {QUESTION_TOOL_NAME}
        session_id = str(state.get("session_id") or "")
        plan_id = str(state.get("plan_id") or "")
        stored = repo.get_plan(session_id, plan_id) if session_id and plan_id else None
        plan = [dict(t) for t in (state.get("task_plan") or [])]
        revision = int(state.get("plan_revision") or 0)
        tier = str(state.get("plan_tier") or "")
        if stored is not None and stored.get("steps"):
            plan = merge_task_statuses(plan, stored["steps"])
            revision = int(stored["revision"])
            tier = str(stored.get("tier") or "") or tier
        pending = [
            t
            for t in plan
            if str(t.get("status") or "pending")
            in ("pending", "in_progress", "running")
        ]
        if not pending:
            return {}

        task = pending[0]
        task_id = str(task.get("id") or "t?")
        task_meta = dict(state.get("task_meta") or {})
        meta = dict(task_meta.get(task_id) or {})
        kind = str(meta.get("kind") or infer_task_kind(task))
        fingerprint = str(meta.get("fingerprint") or task_fingerprint(task, kind=kind))
        attempts = int(meta.get("attempts") or 0)
        max_attempts = 1

        def _emit_plan_status(status: str) -> None:
            nonlocal revision, tier
            if not session_id or not plan_id:
                return
            latest = repo.get_plan(session_id, plan_id)
            if latest is not None:
                base_steps = [dict(step) for step in (latest.get("steps") or [])]
                base_revision = int(latest.get("revision") or 0)
                tier = str(latest.get("tier") or "") or tier
            else:
                base_steps = steps_from_tasks(plan)
                base_revision = revision
            matched = False
            for step in base_steps:
                if step.get("id") == task_id:
                    step["status"] = status
                    matched = True
            if not matched:
                base_steps.extend(steps_from_tasks([task for task in plan if task.get("id") == task_id]))
                for step in base_steps:
                    if step.get("id") == task_id:
                        step["status"] = status
            revision = base_revision + 1
            if not repo.save_plan(session_id, plan_id, revision, base_steps, tier):
                return
            push_event(
                {
                    "type": "plan_updated",
                    "plan": plan_event_data(session_id, plan_id, revision, base_steps, tier),
                }
            )

        if attempts >= max_attempts:
            # Progress Guard：同一任务（指纹不变）已执行过，禁止无新信息地再跑一次。
            for t in plan:
                if t.get("id") == task_id:
                    t["status"] = "blocked"
            meta.update(error_class="retry_blocked")
            task_meta[task_id] = meta
            _emit_plan_status("failed")
            return {
                "task_plan": plan,
                "plan_id": plan_id,
                "plan_revision": revision,
                "current_task_id": task_id,
                "task_meta": task_meta,
                "sub_results": dict(state.get("sub_results") or {}),
                "draft_output": str(meta.get("last_text") or ""),
                "action_not_executed": True,
                "plan_feedback": "",
            }

        attempts += 1
        meta["attempts"] = attempts
        task_meta[task_id] = meta
        _emit_plan_status("in_progress")
        user_blocks = _multimodal_user_content(state)
        image_turn = bool(user_blocks) and _has_image_block(user_blocks)
        extra_system = _extra_system
        if agent_def is not None and agent_def.prompt_body.strip():
            extra_system = f"{extra_system}\n\n{agent_def.prompt_body.strip()}".strip()
        if (
            registry is not None
            and registry.get("task") is not None
            and agent_registry is not None
        ):
            try:
                subagent_names = sorted(agent_registry.subagents())
            except Exception:  # noqa: BLE001 - catalog is advisory
                subagent_names = []
            if subagent_names:
                catalog = (
                    "可用子 Agent（通过 task 工具委派，名称以本清单为准）："
                    + ", ".join(subagent_names)
                )
                extra_system = f"{extra_system}\n\n{catalog}".strip()
        # Stable head first; vision/memory/RAG/skills are turn-specific and stay
        # after it so provider prefix caching is not invalidated by volatile text.
        sys_text = compose_system(
            "file_agent",
            model_id_of(model),
            head_override=_system_prompt,
            vision_prefix=VISION_SYSTEM_PREFIX if image_turn else "",
            memory=(state.get("memory_context") or "").strip(),
            rag=(state.get("rag_context") or "").strip(),
            extra=extra_system,
            instructions=(state.get("instructions") or "").strip(),
        )
        tool_defs = build_tool_defs(registry, scope) if registry is not None else []
        if allowed_tools is not None:
            tool_defs = [
                spec
                for spec in tool_defs
                if spec.get("function", {}).get("name") in allowed_tools
            ]
        try:
            from cognition.context_meter import get_meter

            context_estimate = get_meter().estimate(
                [],
                system=sys_text,
                tools=tool_defs or None,
                model_id=model_id_of(model) or "",
            )
            context_system_tokens = int(context_estimate.system)
            context_tool_tokens = int(context_estimate.tools)
        except Exception:  # noqa: BLE001 - accounting must not break execute
            context_system_tokens = 0
            context_tool_tokens = 0
        messages: list[dict[str, Any]] = []
        if sys_text:
            messages.append({"role": "system", "content": sys_text})
        # 会话内短期记忆（工作记忆，§4.2）：回灌同一 thread 的既有对话，使模型记得
        # 前几轮说过的内容（此前 execute 只送 task.desc → 追问「我上次说的代号是什么」
        # 完全失忆）。
        messages.extend(_conversation_history(state))
        current_user_id = _current_user_id(state)
        if user_blocks is not None:
            item = {"role": "user", "content": user_blocks}
            if current_user_id:
                item["_id"] = current_user_id
            messages.append(item)
        # 当前轮 human 消息被历史装配排除；附件正文需单独补回，否则模型看不到文件内容。
        attachment_ctx = str(state.get("attachment_context") or "").strip()
        if attachment_ctx:
            messages.append({"role": "user", "content": attachment_ctx})
        # Context Envelope：子 Agent 只拿 task.desc，技能/插件指令正文只存在于
        # 父会话当前 human 消息里。不补回会让子 Agent 反复检索「找不到规范」。
        instruction_ctx = _instruction_context(state)
        if instruction_ctx and instruction_ctx not in str(task.get("desc") or ""):
            messages.append(
                {"role": "user", "content": f"【本轮适用的技能/插件指令】\n{instruction_ctx}"}
            )
        task_context = str(task.get("context") or "").strip()
        deliverable = str(task.get("deliverable") or "").strip()
        if task_context or deliverable:
            envelope = []
            if task_context:
                envelope.append(f"任务上下文：\n{task_context}")
            if deliverable:
                envelope.append(f"交付物要求：\n{deliverable}")
            messages.append({"role": "user", "content": "\n\n".join(envelope)})
        if kind == "file":
            workspace = str(
                state.get("workspace") or state.get("directory") or ""
            ).strip()
            directive = (
                "【执行要求】直接在会话工作区内创建/写入目标文件并确认结果；"
                "不要为查找规范而反复检索代码库。若任务未给出路径，使用工作区内合理路径。"
            )
            if workspace:
                directive += f"\n会话工作区根目录：{workspace}"
            messages.append({"role": "user", "content": directive})
        task_user: dict[str, Any] = {"role": "user", "content": task.get("desc", "")}
        if current_user_id:
            task_user["_id"] = current_user_id
        messages.append(task_user)

        compaction_events: list[dict[str, Any]] = []

        async def _on_compaction(event: dict[str, Any]) -> None:
            compaction_events.append(event)

        from execution.access import reset_agent_policy, set_agent_policy, statements_from_permission

        policy_token = set_agent_policy(
            statements_from_permission(agent_def.permission if agent_def is not None else None)
        )
        try:
            result = await run_tool_loop(
                model,
                messages,
                registry,
                scope=scope,
                agent_id=agent_id,
                budget=BudgetLedger.from_state(state),
                stream=True,
                context_usable_tokens=int(state.get("compress_threshold") or 0),
                on_compaction=_on_compaction,
                session_id=str(state.get("session_id") or ""),
                allowed_tools=allowed_tools,
                **loop_kwargs,
            )
        finally:
            reset_agent_policy(policy_token)

        outcome = evaluate_outcome(
            result, {**task, "kind": kind}, _MUTATING_TOOL_NAMES
        )
        status = str(outcome.get("status") or "")
        error_class = str(outcome.get("error_class") or "")
        text = str(outcome.get("text") or result.get("text") or "")
        action_not_executed = status != STATUS_COMPLETED and error_class == "action_not_executed"
        if status == STATUS_COMPLETED:
            for t in plan:
                if t.get("id") == task_id:
                    t["status"] = "done"
            _emit_plan_status("completed")
        else:
            internal = "blocked" if status == "blocked" else "failed"
            for t in plan:
                if t.get("id") == task_id:
                    t["status"] = internal
            _emit_plan_status("failed")
        meta.update(
            attempts=attempts,
            kind=kind,
            fingerprint=fingerprint,
            error_class=error_class,
            last_text=text,
        )
        task_meta[task_id] = meta
        plan_feedback = ""
        replan_count = int(state.get("replan_count", 0) or 0)
        if status != STATUS_COMPLETED and is_replannable(error_class) and replan_count < 1:
            plan_feedback = (
                f"子任务「{task.get('desc') or task_id}」未能完成（{error_class}）："
                f"{(text or '无输出').strip()[:400]}"
            )
        sub_results = dict(state.get("sub_results") or {})
        sub_results[task_id] = text
        return {
            "task_plan": plan,
            "plan_id": plan_id,
            "plan_revision": revision,
            "current_task_id": task_id,
            "task_meta": task_meta,
            "sub_results": sub_results,
            "draft_output": text,
            "action_not_executed": action_not_executed,
            "plan_feedback": plan_feedback,
            "tool_rounds": state.get("tool_rounds", 0) + result["rounds"],
            "token_usage": result.get("usage") or {},
            "messages": _tool_history_to_lc(result.get("tool_history") or []),
            "compaction_event": compaction_events[-1] if compaction_events else {},
            "context_system_tokens": context_system_tokens,
            "context_tool_tokens": context_tool_tokens,
        }

    return execute_node
