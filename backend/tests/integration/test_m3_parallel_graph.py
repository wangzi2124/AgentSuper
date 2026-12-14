"""L2 集成测试：并行扇出图（agent.md §6.2）。"""

import asyncio

import pytest

from graph.parallel import (
    WORKER_AGENTS,
    build_parallel_graph,
    make_dispatch_node,
    make_merge_node,
    split_by_agent,
)


def test_split_by_agent_buckets_and_skips_done():
    tasks = [
        {"id": "t1", "agent": "file"},
        {"id": "t2", "agent": "code"},
        {"id": "t3", "agent": "research"},
        {"id": "t4", "agent": "done", "status": "done"},
        {"id": "t5", "agent": "ghost"},
    ]
    buckets = split_by_agent(tasks)
    assert [t["id"] for t in buckets["file"]] == ["t1", "t5"]  # 未知 agent 归 file
    assert [t["id"] for t in buckets["code"]] == ["t2"]
    assert [t["id"] for t in buckets["research"]] == ["t3"]
    assert set(buckets) == set(WORKER_AGENTS)


def test_dispatch_falls_back_to_message():
    from langchain_core.messages import HumanMessage

    node = make_dispatch_node()
    payload = node({"messages": [HumanMessage(content="列目录")]})
    buckets = payload["dispatch_plan"]
    assert [t["objective"] for t in buckets["file"]] == ["列目录"]


def test_merge_marks_plan_done_and_builds_draft():
    node = make_merge_node()
    state = {
        "task_plan": [{"id": "t1", "agent": "file"}, {"id": "t2", "agent": "code"}],
        "sub_results": {"t1": "A", "t2": "B"},
        "dispatch_plan": {"file": [{"id": "t1"}], "code": [{"id": "t2"}]},
    }
    payload = node(state)
    assert all(t["status"] == "done" for t in payload["task_plan"])
    assert "A" in payload["draft_output"] and "B" in payload["draft_output"]


@pytest.mark.asyncio
async def test_build_parallel_graph_runs_all_workers():
    async def runner(agent, task, context=""):
        await asyncio.sleep(0.01)
        return {"text": f"{agent}:{task}"}

    graph = build_parallel_graph(runner=runner)
    state = {
        "task_plan": [
            {"id": "t1", "agent": "file", "objective": "写 a"},
            {"id": "t2", "agent": "code", "objective": "写 b"},
            {"id": "t3", "agent": "research", "objective": "查 c"},
        ]
    }
    out = await graph.ainvoke(state, config={"configurable": {"thread_id": "pg1"}})
    assert out["sub_results"]["t1"] == "file:写 a"
    assert out["sub_results"]["t2"] == "code:写 b"
    assert out["sub_results"]["t3"] == "research:查 c"
    assert all(t["status"] == "done" for t in out["task_plan"])
    assert "file:写 a" in out["draft_output"]


@pytest.mark.asyncio
async def test_parallel_graph_captures_worker_exception():
    async def runner(agent, task, context=""):
        if agent == "code":
            raise RuntimeError("boom")
        return {"text": f"{agent}:ok"}

    graph = build_parallel_graph(runner=runner)
    state = {"task_plan": [{"id": "t1", "agent": "code", "objective": "x"}]}
    out = await graph.ainvoke(state, config={"configurable": {"thread_id": "pg2"}})
    assert "失败：boom" in out["sub_results"]["t1"]


@pytest.mark.asyncio
async def test_dynamic_parallel_worker_passes_deliverable_and_reports_failure():
    from graph.nodes.parallel import make_parallel_worker_node

    seen = {}

    async def runner(agent, task, context):
        seen["context"] = context
        raise RuntimeError("boom")

    node = make_parallel_worker_node(runner)
    out = await node(
        {
            "task_id": "t1",
            "agent": "file",
            "desc": "创建报告",
            "context": "使用现有数据",
            "deliverable": "reports/out.md",
        }
    )
    assert "交付物要求：\nreports/out.md" in seen["context"]
    assert out["task_statuses"] == {"t1": "failed"}


@pytest.mark.asyncio
async def test_dynamic_parallel_worker_requires_file_write_evidence():
    from graph.nodes.parallel import make_parallel_worker_node

    async def runner(agent, task, context):
        return {"text": "已创建报告"}

    node = make_parallel_worker_node(runner)
    out = await node(
        {"task_id": "t1", "agent": "file", "desc": "创建报告文件"}
    )

    assert out["task_statuses"] == {"t1": "failed"}
    assert "no_write_evidence" in out["sub_results"]["t1"]


@pytest.mark.asyncio
async def test_dynamic_parallel_worker_completes_file_task_with_write_evidence():
    from graph.nodes.parallel import make_parallel_worker_node

    async def runner(agent, task, context):
        return {
            "text": "已创建报告",
            "tool_trace": [{"name": "write_file", "output": "写入成功"}],
        }

    node = make_parallel_worker_node(runner)
    out = await node(
        {"task_id": "t1", "agent": "file", "desc": "创建报告文件"}
    )

    assert out["task_statuses"] == {"t1": "completed"}
    assert out["sub_results"]["t1"] == "已创建报告"


@pytest.mark.asyncio
async def test_dynamic_parallel_worker_respects_concurrency_limit():
    from graph.nodes.parallel import make_parallel_worker_node

    active = 0
    max_active = 0

    async def runner(agent, task, context):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"text": "已完成"}

    node = make_parallel_worker_node(runner, max_concurrency=1)
    await asyncio.gather(
        *(
            node({"task_id": f"t{index}", "agent": "research", "desc": "调研"})
            for index in range(3)
        )
    )

    assert max_active == 1
