"""单元测试：WorkerOutcome 归类（completed / blocked / failed）。"""

from __future__ import annotations

from graph.outcome import (
    STATUS_BLOCKED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    evaluate_outcome,
    infer_task_kind,
    is_replannable,
    task_fingerprint,
)

MUTATING = frozenset({"write_file", "edit_file", "delete_file", "shell_exec"})


def _ok(name: str, output: str = "ok") -> dict:
    return {"name": name, "args": {}, "output": output}


def test_infer_task_kind():
    assert infer_task_kind({"desc": "创建 novel-writing/SKILL.md 并写入内容"}) == "file"
    assert infer_task_kind({"desc": "总结这段文字"}) == "answer"
    assert infer_task_kind({"desc": "随便", "kind": "research"}) == "research"


def test_fingerprint_is_stable_and_context_sensitive():
    task = {"desc": "写文件", "context": "c1"}
    assert task_fingerprint(task, kind="file") == task_fingerprint(task, kind="file")
    other = {"desc": "写文件", "context": "c2"}
    assert task_fingerprint(task, kind="file") != task_fingerprint(other, kind="file")


def test_file_task_completed_with_write_evidence():
    result = {
        "text": "已创建",
        "finish_reason": "stop",
        "tool_trace": [_ok("write_file")],
        "action_not_executed": False,
    }
    out = evaluate_outcome(result, {"desc": "创建 a.md 并写入"}, MUTATING)
    assert out["status"] == STATUS_COMPLETED
    assert out["evidence"] == ["write_file"]


def test_file_task_blocked_when_only_read_or_promise():
    result = {
        "text": "好的，我将创建文件",
        "finish_reason": "stop",
        "tool_trace": [_ok("grep", "无匹配结果")],
        "action_not_executed": True,
    }
    out = evaluate_outcome(result, {"desc": "创建 a.md 并写入"}, MUTATING)
    assert out["status"] == STATUS_BLOCKED
    assert out["error_class"] == "action_not_executed"


def test_failed_tool_output_is_not_evidence():
    result = {
        "text": "写入被拒绝",
        "finish_reason": "stop",
        "tool_trace": [_ok("write_file", "已拒绝执行工具 write_file（用户未授权）")],
        "action_not_executed": False,
    }
    out = evaluate_outcome(result, {"desc": "创建 a.md 并写入"}, MUTATING)
    assert out["status"] == STATUS_BLOCKED
    assert out["error_class"] == "no_write_evidence"


def test_answer_task_completed_with_text():
    result = {
        "text": "这是一段回答",
        "finish_reason": "stop",
        "tool_trace": [],
        "action_not_executed": False,
    }
    out = evaluate_outcome(result, {"desc": "解释概念"}, MUTATING)
    assert out["status"] == STATUS_COMPLETED


def test_answer_task_failed_on_error_or_empty():
    result = {"text": "", "finish_reason": "error", "tool_trace": [], "action_not_executed": False}
    out = evaluate_outcome(result, {"desc": "解释概念"}, MUTATING)
    assert out["status"] == STATUS_FAILED
    assert out["error_class"] == "error"


def test_is_replannable_only_missing_context():
    assert is_replannable("missing_context") is True
    assert is_replannable("action_not_executed") is False
