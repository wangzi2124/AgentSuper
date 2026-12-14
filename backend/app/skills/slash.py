"""slash commands"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

_SLASH_RE = re.compile(r"^\s*/([\w./\-\u4e00-\u9fff]+)\s*(.*)$", re.DOTALL)
_EMPTY_HINT_SKILL = "（用户只输入了技能命令，未附带具体请求。请先按该技能的工作流，向用户确认必要信息。）"
_EMPTY_HINT_PLUGIN = "（用户只输入了插件命令，未附带具体请求。请根据插件说明，协助用户合理使用该插件提供的能力。）"


def parse_slash_command(question: str) -> Optional[str]:
    m = _SLASH_RE.match(question or "")
    return m.group(1) if m else None


def _skill_policy_block(name: str) -> str | None:
    """Return a hard-policy denial reason for direct skill injection.

    Direct ``/skill`` / ``@skill`` injection bypasses the tool loop, so it must
    honour the same ``skill`` / ``skill.use`` hard policies the ``load_skill_*``
    tool does. If policy evaluation fails, invocation is denied.
    """
    try:
        from execution.access import policy_block_for
    except Exception:
        logger.exception("skill policy check unavailable for %s", name)
        return "技能策略检查不可用，已拒绝调用"
    for action in ("skill.use", "skill"):
        try:
            reason = policy_block_for(action, name)
        except Exception:
            logger.exception("skill policy evaluation failed for %s (%s)", name, action)
            return "技能策略检查失败，已拒绝调用"
        if reason:
            return reason
    return None


def _blocked_skill_text(name: str, reason: str) -> str:
    return (
        "[技能指令：" + name + "]\n"
        "（该技能被配置策略禁止调用：" + reason + "）\n"
        "[技能指令结束]\n\n"
        "请告知用户该技能当前不可用，不要凭记忆臆造技能内容。"
    )


def _get_plugin_body(plugin: Any) -> str:
    parts = []
    name = getattr(plugin, "name", "") or ""
    desc = getattr(plugin, "description", "") or ""
    version = getattr(plugin, "version", "") or ""
    if name:
        header = "插件：" + str(name)
        if version:
            header = header + " (v" + str(version) + ")"
        parts.append(header)
    if desc:
        parts.append("说明：" + str(desc))
    funcs = getattr(plugin, "functions", None)
    if funcs:
        try:
            if isinstance(funcs, dict):
                names = list(funcs.keys())
            elif isinstance(funcs, (list, set, tuple)):
                names = list(funcs)
            else:
                names = []
            if names:
                parts.append("可用工具函数：" + ", ".join(sorted([str(x) for x in names])))
        except Exception:
            pass
    body = "\n".join([p for p in parts if p and str(p).strip()])
    return body


def apply_slash_skill(question: str, loader: Any = None, plugin_loader: Any = None, *args, **kwargs) -> Tuple[str, Optional[str]]:
    if plugin_loader is None and len(args) > 0:
        plugin_loader = args[0]
    if plugin_loader is None:
        plugin_loader = kwargs.get("plugin_loader")

    m = _SLASH_RE.match(question or "")
    if not m:
        direct = re.match(r"^\s*@([\w./\-\u4e00-\u9fff]+)\s+(.*)$", question or "", re.DOTALL)
        if direct and loader is not None:
            name = direct.group(1)
            rest = direct.group(2).strip()
            try:
                skill = loader.get(name)
                body = loader.get_skill_body(name) or ""
            except Exception as exc:  # noqa: BLE001
                logger.warning("direct skill lookup failed: %s", exc)
                skill, body = None, ""
            if skill is not None and getattr(skill, "enabled", True) and body.strip():
                blocked = _skill_policy_block(name)
                if blocked:
                    return _blocked_skill_text(name, blocked), name
                injected = "[技能指令：" + name + "]\n" + body.strip() + "\n[技能指令结束]\n\n用户请求：\n" + rest
                return injected, name
        return question, None
    name = m.group(1)
    rest = (m.group(2) or "").strip()

    # Commands are explicit user-defined workflows and are resolved before
    # skills/plugins so `/name` is never assumed to be a skill (G-02).
    workspace = kwargs.get("workspace")
    try:
        from app.commands import load_commands

        command = load_commands(workspace).get(name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("slash command lookup failed: %s", exc)
        command = None
    if command is not None:
        from app.commands.context import set_command_override

        set_command_override(
            command.agent,
            command.model,
            subtask=command.subtask,
        )
        shell_runner = kwargs.get("shell_runner")
        return command.render(rest, workspace, shell_runner=shell_runner), name

    if loader is not None:
        try:
            skill = loader.get(name)
        except Exception as exc:
            logger.warning("slash skill lookup failed: %s", exc)
            skill = None
        if skill is not None and getattr(skill, "enabled", True):
            try:
                body = loader.get_skill_body(name) or ""
            except Exception as exc:
                logger.warning("slash skill body failed: %s", exc)
                body = ""
            if body.strip():
                blocked = _skill_policy_block(name)
                if blocked:
                    return _blocked_skill_text(name, blocked), name
                out = rest or _EMPTY_HINT_SKILL
                injected = "[技能指令：" + name + "]\n" + body.strip() + "\n[技能指令结束]\n\n用户请求：\n" + out
                return injected, name

    if plugin_loader is not None:
        try:
            plugin = plugin_loader.get(name)
        except Exception as exc:
            logger.warning("slash plugin lookup failed: %s", exc)
            plugin = None
        if plugin is not None and getattr(plugin, "enabled", True):
            body = _get_plugin_body(plugin)
            if body.strip():
                out = rest or _EMPTY_HINT_PLUGIN
                injected = "[插件指令：" + name + "]\n" + body.strip() + "\n[插件指令结束]\n\n用户请求：\n" + out
                return injected, name

    return question, None
