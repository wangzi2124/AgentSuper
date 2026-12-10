"""L1 单元测试：结构化任务对象（agent.md §3.4）。"""

from graph.tasks import (
    KNOWN_AGENTS,
    TaskSpec,
    is_explicit_empty_plan,
    parse_task_specs,
)
from app.session.plan import merge_task_statuses


def test_roundtrip_dict():
    spec = TaskSpec(id="t1", objective="写函数", agent="code", skills=["rag"])
    d = spec.to_dict()
    assert d["agent"] == "code"
    assert TaskSpec.from_dict(d).objective == "写函数"


def test_parse_plain_json_array():
    text = '[{"id": "t1", "agent": "code", "objective": "实现排序"}]'
    specs = parse_task_specs(text)
    assert len(specs) == 1
    assert specs[0].agent == "code"
    assert specs[0].objective == "实现排序"


def test_parse_fenced_json():
    text = '说明如下：\n```json\n[{"agent": "research", "objective": "查资料"}]\n```\n以上。'
    specs = parse_task_specs(text)
    assert specs[0].agent == "research"
    assert specs[0].id == "t1"  # 自动补 id


def test_parse_duplicate_ids_are_reassigned_without_losing_tasks():
    text = (
        '[{"id":"t1","agent":"file","objective":"清空文件"},'
        '{"id":"t1","agent":"file","objective":"写入排序代码"},'
        '{"id":"t2","agent":"research","objective":"核实算法复杂度"}]'
    )
    specs = parse_task_specs(text)
    assert [spec.id for spec in specs] == ["t1", "t3", "t2"]
    assert [spec.objective for spec in specs] == [
        "清空文件",
        "写入排序代码",
        "核实算法复杂度",
    ]


def test_parse_ignores_empty_and_exact_duplicate_tasks():
    text = (
        '[{"id":"t1","agent":"file","objective":"写报告","deliverable":"out.md"},'
        '{"id":"t2","agent":"file","objective":"写报告","deliverable":"out.md"},'
        '{"id":"t3","agent":"file","objective":"   "}]'
    )
    specs = parse_task_specs(text)
    assert len(specs) == 1
    assert specs[0].id == "t1"


def test_unknown_agent_falls_back_to_default():
    text = '[{"agent": "hacker", "objective": "x"}]'
    specs = parse_task_specs(text, default_agent="file")
    assert specs[0].agent == "file"


def test_invalid_json_returns_empty():
    assert parse_task_specs("这不是 JSON") == []
    assert parse_task_specs("") == []


def test_known_agents_set():
    assert set(KNOWN_AGENTS) == {"research", "code", "file"}


def test_merge_task_statuses_preserves_execution_fields():
    tasks = [
        {
            "id": "t1",
            "desc": "创建报告",
            "context": "从源文件提取数据",
            "deliverable": "reports/summary.md",
            "status": "pending",
        }
    ]
    steps = [{"id": "t1", "title": "创建报告", "status": "in_progress", "agent": "file"}]
    merged = merge_task_statuses(tasks, steps)
    assert merged == [{**tasks[0], "status": "pending"}]
    assert merged[0]["context"] == "从源文件提取数据"
    assert merged[0]["deliverable"] == "reports/summary.md"


def test_is_explicit_empty_plan():
    # 寒暄：LLM 按 plan.md 输出空计划
    assert is_explicit_empty_plan("[]")
    assert is_explicit_empty_plan("```json\n[]\n```")
    assert is_explicit_empty_plan("输出如下：[]")
    # 解析失败 / 非空列表 → 不是显式空计划
    assert not is_explicit_empty_plan("")
    assert not is_explicit_empty_plan("这不是 JSON")
    assert not is_explicit_empty_plan('[{"agent": "code", "objective": "x"}]')
    assert not is_explicit_empty_plan("[1, 2, 3]")
