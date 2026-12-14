"""结构化任务对象（对齐 agent.md §3.4 / §5.2）。

任务在 Agent 间以结构化对象传递（而非自然语言），包含目标 / 执行者 /
上下文 / 交付物 / 状态，便于并行扇出与结果合并。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

KNOWN_AGENTS: tuple[str, ...] = ("research", "code", "file")
KNOWN_SKILLS: tuple[str, ...] = ("rag", "web_search", "memory")

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


@dataclass
class TaskSpec:
    """单个结构化子任务。"""

    id: str
    objective: str
    agent: str = ""
    context: str = ""
    deliverable: str = ""
    skills: list[str] = field(default_factory=list)
    status: str = "pending"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskSpec":
        return cls(
            id=str(data.get("id") or ""),
            objective=str(data.get("objective") or data.get("desc") or ""),
            agent=str(data.get("agent") or ""),
            context=str(data.get("context") or ""),
            deliverable=str(data.get("deliverable") or ""),
            skills=[s for s in (data.get("skills") or []) if s in KNOWN_SKILLS],
            status=str(data.get("status") or "pending"),
        )


def _extract_json_array(text: str) -> str | None:
    fenced = _JSON_FENCE.search(text or "")
    candidate = fenced.group(1) if fenced else (text or "")
    start = candidate.find("[")
    end = candidate.rfind("]")
    if start == -1 or end == -1 or end < start:
        return None
    return candidate[start : end + 1]


def parse_task_specs(text: str, *, default_agent: str = "") -> list[TaskSpec]:
    """从 LLM 输出中解析任务列表（容错：非 JSON 返回空列表）。"""
    raw = _extract_json_array(text)
    if raw is None:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    specs: list[TaskSpec] = []
    seen_content: set[tuple[str, str, str, str, tuple[str, ...]]] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        spec = TaskSpec.from_dict(item)
        spec.id = spec.id.strip()
        spec.agent = spec.agent.strip()
        spec.objective = spec.objective.strip()
        if not spec.objective:
            logger.warning("ignoring planned task without an objective")
            continue
        if spec.agent not in KNOWN_AGENTS:
            logger.warning(
                "unknown planned agent %r; falling back to %r",
                spec.agent,
                default_agent,
            )
            spec.agent = default_agent
        signature = (
            spec.objective,
            spec.agent,
            spec.context.strip(),
            spec.deliverable.strip(),
            tuple(sorted(spec.skills)),
        )
        if signature in seen_content:
            logger.warning("ignoring duplicate planned task: %s", spec.objective[:80])
            continue
        seen_content.add(signature)
        specs.append(spec)

    reserved_ids = {spec.id for spec in specs if spec.id}
    used_ids: set[str] = set()
    for index, spec in enumerate(specs):
        if not spec.id or spec.id in used_ids:
            original_id = spec.id
            suffix = index + 1
            candidate = f"t{suffix}"
            while candidate in reserved_ids or candidate in used_ids:
                suffix += 1
                candidate = f"t{suffix}"
            spec.id = candidate
            if original_id:
                logger.warning(
                    "duplicate planned task id %r reassigned to %r",
                    original_id,
                    spec.id,
                )
        used_ids.add(spec.id)
    return specs


def is_explicit_empty_plan(text: str) -> bool:
    """LLM 是否明确输出了空计划 `[]`（区别于解析失败/非 JSON）。

    plan.md 提示词要求寒暄输入输出空计划 `[]`。`parse_task_specs` 对
    显式 `[]` 与解析失败都返回空列表，调用方需用本函数区分二者：
    显式 `[]` → 寒暄短路；解析失败 → 回退单任务。
    """
    raw = _extract_json_array(text or "")
    if raw is None:
        return False
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return isinstance(data, list) and len(data) == 0
