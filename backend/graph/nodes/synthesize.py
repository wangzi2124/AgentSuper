"""结果综合节点（对齐 agent.md §3.2 / §7.3）。

把各子任务结果合成为最终输出。单子任务时直接采用；多子任务时可选 LLM 汇总。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from app.session import repository as repo
from app.session.context import current_session_id
from app.session.plan import plan_event_data, steps_from_tasks
from ..events import push_event
from ..usage import usage_from_result

logger = logging.getLogger(__name__)


def _ordered_results(
    task_plan: list[dict[str, Any]], sub_results: dict[str, str]
) -> list[tuple[str, str, str]]:
    ordered: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for task in task_plan:
        task_id = str(task.get("id") or "")
        if not task_id or task_id in seen:
            continue
        title = str(task.get("desc") or task.get("objective") or "").strip()
        text = str(
            sub_results.get(
                task_id,
                f"未收到执行结果（当前任务状态：{task.get('status') or 'pending'}）。",
            )
        )
        ordered.append((task_id, title, text))
        seen.add(task_id)
    for task_id in sorted(set(sub_results) - seen):
        ordered.append((task_id, "", str(sub_results[task_id])))
    return ordered


def _fallback_output(results: list[tuple[str, str, str]]) -> str:
    sections = []
    for task_id, title, text in results:
        heading = f"### 子任务 {task_id}"
        if title:
            heading += f"：{title}"
        sections.append(f"{heading}\n{text}")
    return (
        "以下为各子任务的原始结果（未能自动综合）：\n\n"
        + "\n\n".join(sections)
    )


def _apply_task_statuses(state: dict[str, Any]) -> dict[str, Any]:
    statuses = state.get("task_statuses") or {}
    if not statuses:
        return {}

    plan = [dict(task) for task in (state.get("task_plan") or [])]
    changed = False
    for task in plan:
        task_id = str(task.get("id") or "")
        status = statuses.get(task_id)
        if status == "completed":
            task["status"] = "done"
            changed = True
        elif status == "failed":
            task["status"] = "failed"
            changed = True
    if not changed:
        return {}

    update: dict[str, Any] = {"task_plan": plan}
    session_id = current_session_id() or str(state.get("session_id") or "")
    plan_id = str(state.get("plan_id") or "")
    if not session_id or not plan_id:
        return update

    stored = repo.get_plan(session_id, plan_id)
    steps = steps_from_tasks(plan)
    tier = str(state.get("plan_tier") or "")
    revision = int(state.get("plan_revision") or 0)
    if stored is not None:
        revision = int(stored.get("revision") or revision)
        tier = str(stored.get("tier") or tier)
    revision += 1
    if not repo.save_plan(session_id, plan_id, revision, steps, tier):
        logger.warning(
            "failed to persist parallel task statuses for session %s plan %s",
            session_id,
            plan_id,
        )
        return update

    update["plan_revision"] = revision
    push_event(
        {
            "type": "plan_updated",
            "plan": plan_event_data(session_id, plan_id, revision, steps, tier),
        }
    )
    return update


def make_synthesize_node(
    model: Any | None = None,
) -> Callable[[dict[str, Any]], Any]:
    async def synthesize_node(state: dict[str, Any]) -> dict[str, Any]:
        status_update = _apply_task_statuses(state)
        if state.get("final_output"):
            return status_update

        sub_results = state.get("sub_results") or {}
        if not sub_results:
            return {
                **status_update,
                "final_output": state.get("draft_output") or "(无结果)",
            }

        task_plan = state.get("task_plan") or []
        if len(sub_results) == 1 and len(task_plan) <= 1:
            return {
                **status_update,
                "final_output": next(iter(sub_results.values())),
            }

        results = _ordered_results(status_update.get("task_plan", task_plan), sub_results)
        budget_total = float(state.get("budget_total") or 0)
        cost = float((state.get("token_usage") or {}).get("cost") or 0)
        budget_available = budget_total <= 0 or cost < budget_total
        if model is not None:
            if budget_available:
                joined = "\n\n".join(
                    f"### 子任务 {task_id}"
                    + (f"：{title}" if title else "")
                    + f"\n{text}"
                    for task_id, title, text in results
                )
                try:
                    res = await model.ainvoke(
                        [
                            {
                                "role": "system",
                                "content": (
                                    "综合子任务结果，给出连贯、简洁的最终回答。"
                                    "以结果中的事实为准；若有失败或未完成项，必须明确说明，"
                                    "不得声称该项已成功。"
                                ),
                            },
                            {"role": "user", "content": joined},
                        ]
                    )
                    if res.content:
                        return {
                            **status_update,
                            "final_output": res.content,
                            "token_usage": usage_from_result(
                                res, getattr(model, "tier", None)
                            ),
                        }
                    logger.warning("synthesis model returned empty content")
                except Exception:  # noqa: BLE001
                    logger.warning(
                        "synthesis model failed; returning task results",
                        exc_info=True,
                    )
            else:
                logger.warning(
                    "synthesis skipped because the turn budget is exhausted "
                    "(cost=%s, budget=%s)",
                    cost,
                    budget_total,
                )

        return {**status_update, "final_output": _fallback_output(results)}

    return synthesize_node
