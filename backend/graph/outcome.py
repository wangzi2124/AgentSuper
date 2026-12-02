"""带状态的任务执行结果（WorkerOutcome）。

把「工具循环返回的一段文本」升级为可被编排器消费的结构化结果：
``status``（completed / blocked / failed）+ ``error_class`` + ``evidence``。
编排器据此决定「推进 / 重新规划 / 收尾」，禁止对同一任务盲目重派。

可靠性不变量：
- file 类任务只有出现**成功的写/改/删工具证据**才算 completed；
- 未产生证据 → blocked（带 error_class），不再伪装成 completed；
- 重试由任务指纹 + 尝试次数约束，见 ``graph/nodes/execute.py``。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

STATUS_COMPLETED = "completed"
STATUS_BLOCKED = "blocked"
STATUS_FAILED = "failed"

# 只有这些 error_class 值得让规划器带着反馈重规划一次；其余直接收尾说明原因。
REPLANNABLE_ERRORS = frozenset({"missing_context"})

_ERROR_PREFIXES = ("错误", "已拒绝", "已阻止")

_ACTION_HINT = re.compile(
    r"(?:写入|写|保存|创建|新建|修改|编辑|更新|删除|移除|复制|拷贝|移动|重命名|覆盖|生成)"
    r".{0,40}(?:文件|目录|文件夹|路径|\.[\w]{1,8})"
    r"|(?:把|将).{0,60}(?:写入|写|保存|创建|新建|复制|移动|重命名|删除|编辑|修改|更新)"
    r"|(?:文件|目录|代码).{0,24}(?:写到|保存到|创建到|放到|写入到|生成到)",
    re.IGNORECASE,
)


def infer_task_kind(task: dict[str, Any]) -> str:
    """推断任务类型：显式 kind 优先，其次按描述/执行者推断。"""
    kind = str(task.get("kind") or "").strip().lower()
    if kind in ("file", "answer", "research"):
        return kind
    desc = str(task.get("desc") or task.get("title") or task.get("objective") or "")
    if _ACTION_HINT.search(desc):
        return "file"
    if str(task.get("agent") or "").lower() == "file" and desc:
        return "file"
    return "answer"


def task_fingerprint(task: dict[str, Any], *, kind: str) -> str:
    """任务指纹：描述 + 上下文 + 类型。用于「无新信息不重复执行」。"""
    desc = str(task.get("desc") or task.get("title") or task.get("objective") or "")
    context = str(task.get("context") or "")
    raw = f"{kind}\x00{desc}\x00{context}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def _tool_succeeded(trace: dict[str, Any]) -> bool:
    if trace.get("argument_error"):
        return False
    output = str(trace.get("output") or "")
    return not output.startswith(_ERROR_PREFIXES)


def evaluate_outcome(
    result: dict[str, Any],
    task: dict[str, Any],
    mutating_names: frozenset[str] | set[str],
) -> dict[str, Any]:
    """把工具循环结果归类为 completed / blocked / failed。

    返回 dict：``status`` / ``error_class`` / ``evidence`` / ``text`` / ``kind``。
    """
    kind = infer_task_kind(task)
    trace = result.get("tool_trace") or []
    text = str(result.get("text") or "").strip()
    finish = str(result.get("finish_reason") or "")
    blocked_action = bool(result.get("action_not_executed"))

    evidence = [
        str(t.get("name"))
        for t in trace
        if str(t.get("name") or "") in mutating_names and _tool_succeeded(t)
    ]
    if evidence:
        return {
            "status": STATUS_COMPLETED,
            "error_class": "",
            "evidence": evidence,
            "text": text,
            "kind": kind,
        }
    if blocked_action:
        return {
            "status": STATUS_BLOCKED,
            "error_class": "action_not_executed",
            "evidence": [],
            "text": text,
            "kind": kind,
        }

    if kind == "file" and mutating_names:
        return {
            "status": STATUS_BLOCKED,
            "error_class": "no_write_evidence",
            "evidence": [],
            "text": text,
            "kind": kind,
        }

    if finish in ("error", "budget-exceeded") or (not text and not trace):
        return {
            "status": STATUS_FAILED,
            "error_class": finish or "empty_answer",
            "evidence": [],
            "text": text,
            "kind": kind,
        }
    return {
        "status": STATUS_COMPLETED,
        "error_class": "",
        "evidence": [str(t.get("name")) for t in trace if _tool_succeeded(t)],
        "text": text,
        "kind": kind,
    }


def is_replannable(error_class: str) -> bool:
    return str(error_class or "") in REPLANNABLE_ERRORS


__all__ = [
    "STATUS_BLOCKED",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "REPLANNABLE_ERRORS",
    "evaluate_outcome",
    "infer_task_kind",
    "is_replannable",
    "task_fingerprint",
]
