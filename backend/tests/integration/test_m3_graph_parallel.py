"""L2 集成测试：M3 多 Agent（并行扇出 + task 工具委派）。"""

import pytest
from langchain_core.messages import HumanMessage

from execution.filesystem import VirtualFileSystem
from graph.main_graph import build_main_graph, run_agent
from models.router import ChatResult


class DummyPlanModel:
    def __init__(self):
        self.tier = "fake"

    async def ainvoke(self, messages, *, tools=None, **kwargs):
        # 返回并行子任务：code + research
        content = (
            "[\n"
            '  {"id": "t1", "agent": "code", "objective": "编写独立代码片段"},\n'
            '  {"id": "t2", "agent": "research", "objective": "简要说明 RAG 的用途"}\n'
            "]"
        )
        return ChatResult(content=content, finish_reason="stop")


class SubagentResultModel:
    def __init__(self, text="完成", *, usage=None):
        self.tier = "fake"
        self._text = text
        self._usage = usage or {}

    async def ainvoke(self, messages, *, tools=None, **kwargs):
        return ChatResult(content=self._text, finish_reason="stop", usage=self._usage)


class DelegatingMainModel:
    def __init__(self, script):
        self.tier = "fake"
        self._script = list(script)
        self.calls = []

    async def ainvoke(self, messages, *, tools=None, **kwargs):
        self.calls.append({"messages": messages, "tools": tools or []})
        if self._script:
            return self._script.pop(0)
        return ChatResult(content="done", finish_reason="stop")


def _tool_call(name, args, usage=None):
    import json

    from models.router import ToolCall

    return ChatResult(
        content="",
        tool_calls=[ToolCall(id=f"c_{name}", name=name, arguments=json.dumps(args))],
        finish_reason="tool-calls",
        usage=usage or {},
    )


@pytest.mark.asyncio
async def test_parallel_plan_decomposes_and_merges(tmp_path, monkeypatch):
    from config import settings

    monkeypatch.setattr(settings, "plan_parallel_enabled", True)
    monkeypatch.setattr(settings, "plan_max_fanout_calls", 2)
    monkeypatch.setattr(settings, "plan_fanout_min_budget", 0.0)

    def subagent_models(spec):
        return SubagentResultModel(f"{spec.name} 输出")

    graph = build_main_graph(
        vfs=VirtualFileSystem(root=str(tmp_path)),
        plan_model=DummyPlanModel(),
        subagent_models=subagent_models,
        enable_task_tool=True,
    )
    out = await run_agent(
        "分别处理并汇总这几个独立子任务",
        graph=graph,
        thread_id="m3p1",
        budget_total=10.0,
    )
    assert "sub_results" in out and "t1" in out["sub_results"] and "t2" in out["sub_results"]
    assert "code 输出" in out["final_output"]
    assert "research 输出" in out["final_output"]
    assert {task["id"]: task["status"] for task in out["task_plan"]} == {
        "t1": "done",
        "t2": "done",
    }, out["sub_results"]
    assert out["task_statuses"] == {"t1": "completed", "t2": "completed"}
    assert out["iteration_count"] == 1  # plan → parallel_worker(×N) → synthesize → memory_store(END)


@pytest.mark.asyncio
async def test_main_graph_respects_subagent_max_concurrency(tmp_path, monkeypatch):
    import asyncio

    from config import settings

    monkeypatch.setattr(settings, "plan_parallel_enabled", True)
    monkeypatch.setattr(settings, "plan_max_fanout_calls", 2)
    monkeypatch.setattr(settings, "plan_fanout_min_budget", 0.0)

    class PlanModel:
        tier = "fake"

        async def ainvoke(self, messages, *, tools=None, **kwargs):
            return ChatResult(
                content=(
                    '[{"id":"t1","agent":"code","objective":"解释第一项"},'
                    '{"id":"t2","agent":"research","objective":"解释第二项"},'
                    '{"id":"t3","agent":"code","objective":"解释第三项"}]'
                ),
                finish_reason="stop",
            )

    active = 0
    max_active = 0

    class TrackingModel:
        tier = "fake"

        async def ainvoke(self, messages, *, tools=None, **kwargs):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            return ChatResult(content="已完成", finish_reason="stop")

    graph = build_main_graph(
        model=TrackingModel(),
        plan_model=PlanModel(),
        subagent_models=lambda spec: TrackingModel(),
        vfs=VirtualFileSystem(root=str(tmp_path)),
        enable_task_tool=False,
        max_concurrency=1,
    )
    await run_agent(
        "分别完成这三个独立说明",
        graph=graph,
        thread_id="m3-concurrency",
        budget_total=10.0,
    )

    assert max_active == 1


@pytest.mark.asyncio
async def test_task_tool_includes_child_usage_and_shares_budget(tmp_path, monkeypatch):
    from graph import usage as usage_module

    monkeypatch.setattr(usage_module, "estimate_cost", lambda *args: 0.1)

    def subagent_models(spec):
        return SubagentResultModel(
            f"{spec.name} 已处理",
            usage={"input": 7, "output": 3, "total": 10},
        )

    main = DelegatingMainModel(
        [
            _tool_call(
                "task",
                {"agent": "code", "instruction": "生成代码片段"},
                usage={"input": 10, "output": 2, "total": 12},
            ),
            ChatResult(
                content="委派完成",
                finish_reason="stop",
                usage={"input": 5, "output": 1, "total": 6},
            ),
        ]
    )
    graph = build_main_graph(
        model=main,
        vfs=VirtualFileSystem(root=str(tmp_path)),
        enable_task_tool=True,
        subagent_models=subagent_models,
    )
    out = await run_agent(
        "让代码专家处理",
        graph=graph,
        thread_id="m3d1",
        budget_total=0.15,
    )
    assert "会话预算已用尽" in out["final_output"]
    assert len(main.calls) == 1
    assert out["token_usage"]["input"] == 17
    assert out["token_usage"]["output"] == 5
    assert out["token_usage"]["total"] == 22
    assert out["token_usage"]["calls"] == 2
    assert out["token_usage"]["cost"] == 0.2
    # 回退模式下首轮把工具定义注入提示词（task 必须可用）
    prompt = "\n".join(
        str(m.get("content", "")) for m in main.calls[0]["messages"]
    )
    assert "task" in prompt
