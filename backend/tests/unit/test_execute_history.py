"""L1 单元测试：execute 节点注入会话历史 + 长期记忆（graph/nodes/execute.py）。

真实故障：execute 节点只把 `task.desc` 交给 LLM，从不回灌 `state["messages"]`，
导致同一会话内跨轮追问完全失忆（用户第 1 轮说「项目代号 Falcon-7」，第 2 轮问
「代号是什么」→ 答「我还没看过任何文件，无法确认」）。memory_recall 写入的
`memory_context` 也无人消费。

覆盖：
- 既有对话（human/ai）出现在发给 LLM 的消息里。
- 本回合用户消息不重复注入（避免与 task.desc 重复）。
- 工具角色消息被丢弃（噪音）；压缩摘要以 system 保留。
- `memory_context` 并入 system 段落。
- 预算裁剪：超长历史从最旧处丢弃。
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.session import repository as session_repo
from execution.tool_registry import ToolDefinition, ToolRegistry
from graph.events import reset_event_queue, set_event_queue
from graph.nodes import execute as execute_module
from graph.nodes.execute import _conversation_history, make_execute_node
from models.router import ChatResult


class _CaptureModel:
    """记录每次 ainvoke 收到的消息；首轮即返回纯文本答案。"""

    def __init__(self) -> None:
        self.tier = "fake"
        self.calls: list[list[dict]] = []

    async def ainvoke(self, messages, *, tools=None, **kwargs):
        self.calls.append([dict(m) for m in messages])
        return ChatResult(content="ok", finish_reason="stop")


def _state(messages, **extra):
    base = {"messages": messages, "task_plan": [{"id": "t1", "desc": "当前任务", "status": "pending"}]}
    base.update(extra)
    return base


async def test_history_conversation_injected():
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state(
        [
            HumanMessage(content="我的项目代号是 Falcon-7"),
            AIMessage(content="已记住 Falcon-7"),
            HumanMessage(content="我的项目代号是什么？"),
        ]
    )
    await node(state)
    sent = model.calls[0]
    roles = [m["role"] for m in sent]
    contents = [m.get("content") for m in sent]
    # system 在最前，历史 human/ai 在中间，当前任务在最后
    assert roles[0] == "system"
    assert "Falcon-7" in contents[1]
    assert "已记住 Falcon-7" in contents[2]
    # 末尾是当前任务，且未把「当前用户消息」重复注入
    assert contents[-1] == "当前任务"
    assert contents.count("我的项目代号是什么？") == 0


async def test_tool_messages_kept_summary_kept():
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state(
        [
            SystemMessage(content="[历史摘要]\n早前对话摘要"),
            HumanMessage(content="读文件"),
            AIMessage(
                content="好的",
                tool_calls=[
                    {"id": "c1", "name": "read_file", "args": {}, "type": "tool_call"}
                ],
            ),
            ToolMessage(content="工具输出事实", tool_call_id="c1"),
            HumanMessage(content="继续"),
        ]
    )
    await node(state)
    sent = model.calls[0]
    joined = "\n".join(str(m.get("content")) for m in sent)
    assert "早前对话摘要" in joined
    # 原生工具结果属于 tail 原文，要保留给下一轮（回退模型会转成文本）。
    assert "工具输出事实" in joined


async def test_execute_reports_system_and_tool_tokens():
    model = _CaptureModel()
    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="read_file",
            description="read a file",
            fn=lambda: "ok",
            scope="location",
        )
    )
    node = make_execute_node(model, registry, system_prompt="SYS")
    out = await node(_state([HumanMessage(content="hi")]))
    assert out["context_system_tokens"] > 0
    assert out["context_tool_tokens"] > 0


async def test_action_not_executed_is_not_carried_over_between_turns():
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state([HumanMessage(content="你好")], action_not_executed=True)
    out = await node(state)
    assert out["action_not_executed"] is False


async def test_action_not_executed_from_current_turn_is_preserved(monkeypatch):
    async def failing_loop(*_args, **_kwargs):
        return {
            "text": "未执行",
            "rounds": 0,
            "tool_trace": [],
            "tool_history": [],
            "usage": {},
            "action_not_executed": True,
        }

    monkeypatch.setattr(execute_module, "run_tool_loop", failing_loop)
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    out = await node(_state([HumanMessage(content="写入文件")]))
    assert out["action_not_executed"] is True


async def test_memory_context_merged_into_system():
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state([HumanMessage(content="问题")], memory_context="- [task_result] 用户偏好中文")
    await node(state)
    sent = model.calls[0]
    assert sent[0]["role"] == "system"
    assert "用户偏好中文" in sent[0]["content"]


async def test_rag_context_merged_into_system():
    """RAG 检索结果（rag_context）此前无人消费，现并入 execute 的 system 段落。"""
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state([HumanMessage(content="退款政策是什么？")], rag_context="[来源 1] policy.md\n7天内可退")
    await node(state)
    sent = model.calls[0]
    assert sent[0]["role"] == "system"
    assert "知识库检索结果" in sent[0]["content"]
    assert "7天内可退" in sent[0]["content"]


def test_summary_preferred_when_tail_starts_after_old_summary():
    msgs = [
        SystemMessage(id="s0", content="[历史摘要]\nOLD SUMMARY"),
        HumanMessage(id="h1", content="recent question"),
        AIMessage(id="a1", content="recent answer"),
        HumanMessage(id="h2", content="current question"),
    ]
    hist = _conversation_history(
        {
            "messages": msgs,
            "context_summary": "NEW SUMMARY",
            "context_tail_start_id": "h1",
            "context_bound": True,
        }
    )
    assert hist[0] == {"role": "system", "content": "[历史摘要]\nNEW SUMMARY"}
    joined = "\n".join(h["content"] for h in hist)
    assert "OLD SUMMARY" not in joined
    assert "recent question" in joined
    assert "recent answer" in joined
    assert "current question" not in joined


def test_auto_compressed_summary_kept_with_tail():
    msgs = [
        SystemMessage(id="s0", content="[历史摘要]\nAUTO SUMMARY"),
        HumanMessage(id="h1", content="kept question"),
        AIMessage(id="a1", content="kept answer"),
        HumanMessage(id="h2", content="current question"),
    ]
    hist = _conversation_history(
        {
            "messages": msgs,
            "context_summary": "AUTO SUMMARY",
            "context_tail_start_id": "h1",
            "context_bound": False,
        }
    )
    assert [h for h in hist if h["role"] == "system"] == [
        {"role": "system", "content": "[历史摘要]\nAUTO SUMMARY"}
    ]
    joined = "\n".join(h["content"] for h in hist)
    assert "kept question" in joined
    assert "kept answer" in joined


def test_history_budget_trims_oldest():
    msgs = []
    for i in range(50):
        msgs.append(HumanMessage(content=f"h{i}-" + "x" * 200))
        msgs.append(AIMessage(content=f"a{i}-" + "y" * 200))
    msgs.append(HumanMessage(content="当前"))
    hist = _conversation_history({"messages": msgs}, budget_chars=1000)
    total = sum(len(h["content"]) for h in hist)
    assert total <= 1000 + 400  # 至少丢弃了大部分旧内容
    # 最近的内容保留
    assert any(c["content"].startswith("a49") for c in hist)


async def test_attachment_context_injected_into_messages():
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state(
        [HumanMessage(content="对比这两个文件")],
        attachment_context="【附件：a.txt】\n苹果 10 元\n\n【附件：b.txt】\n香蕉 20 元",
    )
    await node(state)
    joined = "\n".join(str(m.get("content")) for m in model.calls[0])
    assert "苹果 10 元" in joined
    assert "香蕉 20 元" in joined


async def test_skill_instruction_context_injected_into_subagent():
    """子 Agent 只拿 task.desc；技能/插件指令正文必须作为上下文补回。"""
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    state = _state(
        [
            HumanMessage(
                content=(
                    "[技能指令：writing-great-skills]\n# 技能正文\n步骤 A：先读规范\n"
                    "[技能指令结束]\n\n用户请求：\n帮我写个小说 skill"
                )
            )
        ]
    )
    await node(state)
    joined = "\n".join(str(m.get("content")) for m in model.calls[0])
    assert "技能正文" in joined
    assert "步骤 A：先读规范" in joined


class _EventQueue:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def put_nowait(self, event: dict) -> None:
        self.events.append(event)


def _plan_state(**extra):
    state = _state(
        [HumanMessage(content="执行任务")],
        session_id="s1",
        plan_id="plan_1",
        plan_revision=1,
        plan_tier="serial",
    )
    state.update(extra)
    return state


async def test_execute_emits_plan_progress_events(monkeypatch):
    stored = {
        "session_id": "s1",
        "plan_id": "plan_1",
        "revision": 1,
        "tier": "serial",
        "steps": [
            {"id": "t1", "title": "读取文件", "status": "pending", "agent": None},
            {"id": "t2", "title": "总结结果", "status": "pending", "agent": None},
        ],
    }
    monkeypatch.setattr(execute_module.repo, "get_plan", lambda sid, pid=None: stored)
    monkeypatch.setattr(
        execute_module.repo,
        "save_plan",
        lambda sid, pid, revision, steps, tier=None: (
            stored.update(revision=revision, steps=steps, tier=tier) or True
        ),
    )
    queue = _EventQueue()
    token = set_event_queue(queue)
    try:
        model = _CaptureModel()
        node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
        out = await node(_plan_state())
    finally:
        reset_event_queue(token)

    events = [event for event in queue.events if event.get("type") == "plan_updated"]
    assert [event["plan"]["revision"] for event in events] == [2, 3]
    assert [event["plan"]["steps"][0]["status"] for event in events] == [
        "in_progress",
        "completed",
    ]
    assert events[1]["plan"]["steps"][1]["status"] == "pending"
    assert out["plan_id"] == "plan_1"
    assert out["plan_revision"] == 3


async def test_execute_restores_status_without_dropping_task_context(monkeypatch):
    stored = {
        "session_id": "s1",
        "plan_id": "plan_1",
        "revision": 1,
        "tier": "serial",
        "steps": [
            {"id": "t1", "title": "创建报告", "status": "pending", "agent": "file"},
        ],
    }
    monkeypatch.setattr(execute_module.repo, "get_plan", lambda sid, pid=None: stored)
    monkeypatch.setattr(execute_module.repo, "save_plan", lambda *args, **kwargs: True)
    model = _CaptureModel()
    node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
    task = {
        "id": "t1",
        "desc": "创建报告",
        "agent": "file",
        "context": "从源文件提取数据",
        "deliverable": "reports/summary.md",
        "status": "pending",
    }
    out = await node(_plan_state(task_plan=[task]))

    sent = "\n".join(str(message.get("content")) for message in model.calls[0])
    assert "从源文件提取数据" in sent
    assert "reports/summary.md" in sent
    assert out["task_plan"][0]["context"] == "从源文件提取数据"
    assert out["task_plan"][0]["deliverable"] == "reports/summary.md"


async def test_execute_progress_uses_latest_todo_revision(monkeypatch):
    stored = {
        "session_id": "s1",
        "plan_id": "plan_1",
        "revision": 1,
        "tier": "serial",
        "steps": [
            {"id": "t1", "title": "读取文件", "status": "pending", "agent": None},
            {"id": "t2", "title": "写入报告", "status": "pending", "agent": None},
        ],
    }
    monkeypatch.setattr(execute_module.repo, "get_plan", lambda sid, pid=None: stored)
    monkeypatch.setattr(
        execute_module.repo,
        "save_plan",
        lambda sid, pid, revision, steps, tier=None: (
            stored.update(revision=revision, steps=steps, tier=tier) or True
        ),
    )

    original_loop = execute_module.run_tool_loop

    async def loop_with_todo_update(*args, **kwargs):
        result = await original_loop(*args, **kwargs)
        stored["revision"] = 9
        stored["steps"] = [
            {"id": "t1", "title": "读取文件", "status": "in_progress", "agent": None},
            {"id": "t2", "title": "写入报告", "status": "pending", "agent": None},
            {"id": "t3", "title": "补充校验", "status": "pending", "agent": "review"},
        ]
        return result

    monkeypatch.setattr(execute_module, "run_tool_loop", loop_with_todo_update)
    queue = _EventQueue()
    token = set_event_queue(queue)
    try:
        model = _CaptureModel()
        node = make_execute_node(model, ToolRegistry(), system_prompt="SYS")
        out = await node(_plan_state(plan_revision=20))
    finally:
        reset_event_queue(token)

    events = [event for event in queue.events if event.get("type") == "plan_updated"]
    assert [event["plan"]["revision"] for event in events] == [2, 10]
    assert [step["title"] for step in events[-1]["plan"]["steps"]] == [
        "读取文件",
        "写入报告",
        "补充校验",
    ]
    assert events[-1]["plan"]["steps"][0]["status"] == "completed"
    assert out["plan_revision"] == 10
    assert session_repo.get_plan is execute_module.repo.get_plan


async def test_execute_marks_task_failed_when_action_not_executed(monkeypatch):
    stored = {
        "session_id": "s1",
        "plan_id": "plan_1",
        "revision": 1,
        "tier": "serial",
        "steps": [
            {"id": "t1", "title": "写入报告", "status": "pending", "agent": None},
            {"id": "t2", "title": "校验结果", "status": "pending", "agent": None},
        ],
    }
    monkeypatch.setattr(execute_module.repo, "get_plan", lambda sid, pid=None: stored)
    monkeypatch.setattr(
        execute_module.repo,
        "save_plan",
        lambda sid, pid, revision, steps, tier=None: (
            stored.update(revision=revision, steps=steps, tier=tier) or True
        ),
    )

    async def loop_without_action(*args, **kwargs):
        return {
            "text": "我还没有实际执行写入/修改/删除等工具调用，无法确认操作已完成。",
            "rounds": 1,
            "tool_trace": [],
            "tool_history": [],
            "usage": {},
            "finish_reason": "stop",
            "action_not_executed": True,
        }

    monkeypatch.setattr(execute_module, "run_tool_loop", loop_without_action)
    queue = _EventQueue()
    token = set_event_queue(queue)
    try:
        node = make_execute_node(_CaptureModel(), ToolRegistry(), system_prompt="SYS")
        out = await node(_plan_state())
    finally:
        reset_event_queue(token)

    events = [event for event in queue.events if event.get("type") == "plan_updated"]
    # 先 in_progress，再 failed；不再把未执行的任务留在 pending 里被反复重派。
    assert [event["plan"]["revision"] for event in events] == [2, 3]
    assert [event["plan"]["steps"][0]["status"] for event in events] == [
        "in_progress",
        "failed",
    ]
    assert out["action_not_executed"] is True
    assert out["plan_revision"] == 3
    assert out["task_plan"][0]["status"] == "blocked"
