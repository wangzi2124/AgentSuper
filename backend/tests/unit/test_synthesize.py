"""Focused tests for multi-task synthesis and durable parallel task status."""

from graph.nodes import synthesize as synthesize_module
from graph.nodes.synthesize import make_synthesize_node
from models.router import ChatResult


async def test_synthesize_persists_parallel_statuses_and_orders_fallback(monkeypatch):
    stored = {
        "revision": 4,
        "tier": "parallel",
        "steps": [
            {"id": "t1", "title": "写报告", "status": "pending", "agent": "file"},
            {"id": "t2", "title": "查资料", "status": "pending", "agent": "research"},
        ],
    }
    saved = []
    events = []
    monkeypatch.setattr(synthesize_module, "current_session_id", lambda: "")
    monkeypatch.setattr(
        synthesize_module.repo, "get_plan", lambda session_id, plan_id: stored
    )
    monkeypatch.setattr(
        synthesize_module.repo,
        "save_plan",
        lambda session_id, plan_id, revision, steps, tier=None: (
            saved.append((revision, steps, tier)) or True
        ),
    )
    monkeypatch.setattr(synthesize_module, "push_event", events.append)

    node = make_synthesize_node()
    out = await node(
        {
            "session_id": "s1",
            "plan_id": "plan_1",
            "plan_revision": 4,
            "plan_tier": "parallel",
            "task_plan": [
                {"id": "t1", "desc": "写报告", "status": "pending"},
                {"id": "t2", "desc": "查资料", "status": "pending"},
            ],
            "task_statuses": {"t1": "completed", "t2": "failed"},
            "sub_results": {"t2": "查找失败", "t1": "报告已写入"},
        }
    )

    assert [task["status"] for task in out["task_plan"]] == ["done", "failed"]
    assert saved[0][0] == 5
    assert [step["status"] for step in saved[0][1]] == ["completed", "failed"]
    assert events[0]["plan"]["revision"] == 5
    assert out["final_output"].index("写报告") < out["final_output"].index("查资料")
    assert "未能自动综合" in out["final_output"]


async def test_synthesize_uses_model_for_multiple_results():
    class Model:
        tier = "fake"

        def __init__(self):
            self.messages = None

        async def ainvoke(self, messages):
            self.messages = messages
            return ChatResult(content="已汇总", finish_reason="stop")

    model = Model()
    node = make_synthesize_node(model)
    out = await node(
        {
            "task_plan": [
                {"id": "t1", "desc": "第一项"},
                {"id": "t2", "desc": "第二项"},
            ],
            "sub_results": {"t2": "结果二", "t1": "结果一"},
        }
    )

    assert out["final_output"] == "已汇总"
    prompt = "\n".join(str(message["content"]) for message in model.messages)
    assert prompt.index("第一项") < prompt.index("第二项")
    assert "必须明确说明" in prompt


async def test_synthesize_skips_model_when_budget_is_exhausted():
    class Model:
        async def ainvoke(self, messages):
            raise AssertionError("synthesis should be skipped")

    node = make_synthesize_node(Model())
    out = await node(
        {
            "budget_total": 1.0,
            "token_usage": {"cost": 1.0},
            "task_plan": [{"id": "t1"}, {"id": "t2"}],
            "sub_results": {"t1": "A", "t2": "B"},
        }
    )

    assert "A" in out["final_output"]
    assert "B" in out["final_output"]


async def test_synthesize_reports_planned_tasks_without_results():
    node = make_synthesize_node()
    out = await node(
        {
            "task_plan": [
                {"id": "t1", "desc": "已完成任务", "status": "done"},
                {"id": "t2", "desc": "缺失结果的任务", "status": "failed"},
            ],
            "sub_results": {"t1": "结果"},
        }
    )

    assert "缺失结果的任务" in out["final_output"]
    assert "未收到执行结果" in out["final_output"]
