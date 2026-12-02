"""单元测试：任务状态机 / 路由不重派 / Progress Guard。

覆盖这次修复的核心不变量：
- blocked/failed 任务不再被 supervisor 当 pending 重派；
- 只有显式 plan_feedback + 未超过重规划次数才走 plan；
- 同一任务（指纹不变、已达尝试上限）时 execute 直接阻塞，绝不调用模型。
"""

from __future__ import annotations

from langchain_core.messages import HumanMessage

from graph import routers
from graph.nodes import execute as execute_module
from graph.nodes.execute import make_execute_node
from graph.outcome import task_fingerprint
from models.router import ChatResult


def _state(**extra):
    base = {"messages": [HumanMessage(content="x")]}
    base.update(extra)
    return base


class _CaptureModel:
    tier = "fake"

    def __init__(self) -> None:
        self.calls = 0

    async def ainvoke(self, messages, *, tools=None, **kwargs):
        self.calls += 1
        return ChatResult(content="ok", finish_reason="stop")


def test_blocked_task_not_redispatched():
    state = _state(
        task_plan=[{"id": "t1", "desc": "创建文件", "status": "blocked"}],
        sub_results={"t1": "未能完成"},
    )
    assert routers.route_after_supervisor(state) == "synthesize"


def test_failed_task_not_redispatched():
    state = _state(task_plan=[{"id": "t1", "desc": "创建文件", "status": "failed"}])
    assert routers.route_after_supervisor(state) == "synthesize"


def test_blocked_with_feedback_replans_once():
    state = _state(
        task_plan=[{"id": "t1", "desc": "创建文件", "status": "blocked"}],
        plan_feedback="缺少技能正文",
        replan_count=0,
    )
    assert routers.route_after_supervisor(state) == "plan"


def test_replan_budget_exhausted_synthesizes():
    state = _state(
        task_plan=[{"id": "t1", "desc": "创建文件", "status": "blocked"}],
        plan_feedback="缺少技能正文",
        replan_count=1,
    )
    assert routers.route_after_supervisor(state) == "synthesize"


def test_pending_task_still_executes():
    state = _state(task_plan=[{"id": "t1", "desc": "创建文件", "status": "pending"}])
    assert routers.route_after_supervisor(state) == "execute"


async def test_attempt_guard_blocks_without_calling_model(monkeypatch):
    calls = {"n": 0}

    async def must_not_run(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("run_tool_loop 不应被再次调用")

    monkeypatch.setattr(execute_module, "run_tool_loop", must_not_run)
    task = {"id": "t1", "desc": "创建 a.md 并写入内容", "status": "pending"}
    state = _state(
        task_plan=[task],
        task_meta={
            "t1": {
                "kind": "file",
                "attempts": 1,
                "fingerprint": task_fingerprint(task, kind="file"),
            }
        },
    )
    node = make_execute_node(_CaptureModel(), None, system_prompt="SYS")
    out = await node(state)
    assert calls["n"] == 0
    assert out["task_plan"][0]["status"] == "blocked"
    assert out["task_meta"]["t1"]["error_class"] == "retry_blocked"
