"""结构化记录「发给模型的完整请求」（messages / tools / params）。

LiteLLM 自带的 debug 日志是带 ANSI 的整段 Python repr，难以机读；排障需要直接看到
「到底把哪些消息、哪些工具、哪些参数发给了模型」。本模块在传输层唯一落点
（`models/stream.py` 与 `models/runtime.py`）追加记录，供事后逐调用回放：

- `logs/model-requests_YYYYMMDD.jsonl`：机器可读（一行一条，完整字段，脱敏）。
- `logs/model-requests_YYYYMMDD.log`：人读友好（分块、逐条消息、超长内容折叠）。

由 `model_request_log` 开关控制，默认开启；任何失败静默忽略，不影响主流程。
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_lock = threading.Lock()

# 单条记录上限：防止图片/超长历史把 JSONL 写爆（超限截断并标注）。
_MAX_RECORD_CHARS = 4_000_000

_SENSITIVE_KEYS = {
    "api_key",
    "api_token",
    "authorization",
    "x-auth-token",
    "token",
    "secret",
    "password",
}

# 只保留 data URI 头部，避免把整段 base64 写盘。
_DATA_URI_RE = re.compile(r"(data:[^;,]+;base64,)([A-Za-z0-9+/=\s]{80,})")


def _shrink_str(value: str) -> str:
    if "base64," not in value:
        return value
    return _DATA_URI_RE.sub(
        lambda m: f"{m.group(1)}<{len(m.group(2))} chars base64 elided>", value
    )


def _scrub(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return "[max-depth]"
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for key, val in value.items():
            if str(key).lower() in _SENSITIVE_KEYS:
                out[key] = "[REDACTED]"
            else:
                out[key] = _scrub(val, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub(item, depth + 1) for item in value]
    if isinstance(value, str):
        return _shrink_str(value)
    return value


def _log_dir() -> Path:
    from config import settings
    from storage.paths import data_path, global_paths

    override = (getattr(settings, "agentsuper_log_dir", "") or "").strip()
    directory = data_path(override, "logs") if override else global_paths()["log"]
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _stamp() -> str:
    return time.strftime("%Y%m%d")


def _jsonl_path(directory: Path) -> Path:
    return directory / f"model-requests_{_stamp()}.jsonl"


def _text_path(directory: Path) -> Path:
    return directory / f"model-requests_{_stamp()}.log"


def _iso(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return str(ts)


def _render_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or block))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _collapse(text: str, limit: int = 2500, head: int = 1500, tail: int = 700) -> str:
    if len(text) <= limit:
        return text
    return (
        f"{text[:head]}\n…… <{len(text)} chars, middle elided> ……\n{text[-tail:]}"
    )


def _render_text(record: dict[str, Any]) -> str:
    """把一条记录渲染成易读的文本块。"""
    lines: list[str] = ["=" * 100]
    lines.append(
        f"{record['ts_iso']}  model={record['model']}  where={record['where']}  "
        f"stream={record['stream']}  msgs={record['n_messages']}  tools={record['n_tools']}"
    )
    params = record.get("params") or {}
    if params:
        lines.append(
            "params: " + json.dumps(params, ensure_ascii=False, default=str, sort_keys=True)
        )
    if record.get("tool_names"):
        lines.append("tools: " + ", ".join(str(name) for name in record["tool_names"]))
    for index, message in enumerate(record.get("messages") or []):
        role = message.get("role") or "?"
        header = f"[{index}] {role}"
        if message.get("name"):
            header += f" name={message['name']}"
        if message.get("tool_call_id"):
            header += f" tool_call_id={message['tool_call_id']}"
        text = _render_content(message.get("content"))
        if role != "system" and not text and not message.get("tool_calls"):
            header += " (empty)"
        lines.append(header)
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            lines.append(
                f"    -> {function.get('name') or call.get('name')}"
                f"({function.get('arguments') or ''})"
            )
        if text.strip():
            for line in _collapse(text).splitlines():
                lines.append("    " + line)
    lines.append("")
    return "\n".join(lines)


def _write(path: Path, payload: str) -> None:
    with _lock:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(payload)


def log_model_request(
    *,
    model: str,
    messages: Any,
    tools: Any = None,
    params: Any = None,
    stream: bool = False,
    where: str = "",
) -> None:
    """追加一条结构化请求记录；关闭或任何异常都静默返回。"""
    try:
        from config import settings

        if not bool(getattr(settings, "model_request_log", True)):
            return

        from harness.security import redact_secrets

        msgs = messages if isinstance(messages, list) else []
        tool_list = tools if isinstance(tools, list) else []
        param_dict = params if isinstance(params, dict) else {}
        # params 里通常也带 messages/tools，避免重复；只留其余传输参数。
        extra_params = {
            key: val for key, val in param_dict.items() if key not in ("messages", "tools")
        }
        ts = time.time()
        record = {
            "ts": round(ts, 3),
            "ts_iso": _iso(ts),
            "model": model,
            "stream": bool(stream),
            "where": where,
            "n_messages": len(msgs),
            "n_tools": len(tool_list),
            "tool_names": [
                (tool.get("function") or {}).get("name")
                for tool in tool_list
                if isinstance(tool, dict)
            ],
            "messages": _scrub(msgs),
            "tools": _scrub(tool_list),
            "params": _scrub(extra_params),
        }
        line = json.dumps(record, ensure_ascii=False, default=str)
        if len(line) > _MAX_RECORD_CHARS:
            record["messages"] = "[truncated: record too large]"
            record["tools"] = "[truncated: record too large]"
            line = json.dumps(record, ensure_ascii=False, default=str)
        line = redact_secrets(line)

        directory = _log_dir()
        _write(_jsonl_path(directory), line + "\n")
        _write(_text_path(directory), redact_secrets(_render_text(record)))
    except Exception:  # noqa: BLE001 - 排障日志绝不能影响主流程
        return


__all__ = ["log_model_request"]
