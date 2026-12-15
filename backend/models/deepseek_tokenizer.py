"""DeepSeek V4 官方 tokenizer 集成（费用/Token 统计口径）。

tokenizer 文件（LlamaTokenizerFast 的 tokenizer.json）优先读取
`backend/tokenizer.json`，也支持数据目录、`backend/deepseek-v4-tokenizer/`
以及环境变量 `DEEPSEEK_TOKENIZER_DIR` 覆盖。

- 直接经 `tokenizers` 库加载 tokenizer.json，无需 transformers/sentencepiece。
- 优先用同目录 tokenizer_config.json 的 chat_template 渲染完整对话。
- 文件缺失/加载失败时优雅降级：get_tokenizer() 返回 None，调用方回落
  token_counter 的 tiktoken/字符估算，绝不阻塞启动与在线调用。
- `count_messages_tokens` 对渲染后的完整 prompt 一次性编码，减少分段计数的边界偏差。
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Optional

from config import get_settings

logger = logging.getLogger(__name__)

# ── DeepSeek-V3/V4 对话模板标记（对齐 tokenizer_config.json chat_template）──
_DS_BOS = "<｜begin▁of▁sentence｜>"
_DS_USER = "<｜User｜>"
_DS_ASSIST = "<｜Assistant｜>"
_DS_EOS = "<｜end▁of▁sentence｜>"
_DS_TOOL_CALLS_BEGIN = "<｜tool▁calls▁begin｜>"
_DS_TOOL_CALL_BEGIN = "<｜tool▁call▁begin｜>"
_DS_TOOL_SEP = "<｜tool▁sep｜>"
_DS_TOOL_CALL_END = "<｜tool▁call▁end｜>"
_DS_TOOL_CALLS_END = "<｜tool▁calls▁end｜>"
_DS_TOOL_OUTPUTS_BEGIN = "<｜tool▁outputs▁begin｜>"
_DS_TOOL_OUTPUTS_END = "<｜tool▁outputs▁end｜>"
_DS_TOOL_OUTPUT_BEGIN = "<｜tool▁output▁begin｜>"
_DS_TOOL_OUTPUT_END = "<｜tool▁output▁end｜>"


_tokenizer: Optional[Any] = None
_tokenizer_ready = False
_chat_template: Optional[str] = None
_bos_token = _DS_BOS
_chat_template_ready = False
_lock = threading.Lock()


def _tokenizer_dir() -> Optional[Path]:
    """定位 tokenizer 目录：env 覆盖 → data/models → 仓库内置资源。"""
    env_dir = get_settings().deepseek_tokenizer_dir
    if env_dir:
        d = Path(env_dir)
        if (d / "tokenizer.json").is_file():
            return d
    try:
        from storage.paths import global_paths

        d = Path(global_paths()["data"]) / "models" / "deepseek-v4-tokenizer"
        if (d / "tokenizer.json").is_file():
            return d
    except Exception:
        pass
    backend_dir = Path(__file__).resolve().parent.parent
    for d in (backend_dir / "deepseek-v4-tokenizer", backend_dir):
        if (d / "tokenizer.json").is_file():
            return d
    return None


def get_tokenizer() -> Optional[Any]:
    """惰性加载官方 tokenizer（线程安全；失败返回 None 且只警告一次）。"""
    global _tokenizer, _tokenizer_ready
    if _tokenizer_ready:
        return _tokenizer
    with _lock:
        if _tokenizer_ready:
            return _tokenizer
        _tokenizer_ready = True
        try:
            d = _tokenizer_dir()
            if d is None:
                raise FileNotFoundError("tokenizer.json not found")
            from tokenizers import Tokenizer
            _tokenizer = Tokenizer.from_file(str(d / "tokenizer.json"))
            logger.info("DeepSeek V4 native tokenizer loaded: %s", d)
        except Exception as e:  # noqa: BLE001
            logger.warning("DeepSeek V4 native tokenizer unavailable, falling back to estimates: %s", e)
            _tokenizer = None
        return _tokenizer


def tokenizer_available() -> bool:
    return get_tokenizer() is not None


def _load_chat_template() -> tuple[Optional[str], str]:
    """Load chat rendering metadata from the tokenizer's sibling config file."""
    global _chat_template, _bos_token, _chat_template_ready
    if _chat_template_ready:
        return _chat_template, _bos_token
    with _lock:
        if _chat_template_ready:
            return _chat_template, _bos_token
        _chat_template_ready = True
        try:
            d = _tokenizer_dir()
            if d is None:
                raise FileNotFoundError("tokenizer directory not found")
            with (d / "tokenizer_config.json").open("r", encoding="utf-8") as config_file:
                config = json.load(config_file)
            template = config.get("chat_template")
            if not isinstance(template, str) or not template.strip():
                raise ValueError("tokenizer_config.json has no chat_template")
            bos_token = config.get("bos_token", _DS_BOS)
            if isinstance(bos_token, dict):
                bos_token = bos_token.get("content", _DS_BOS)
            _chat_template = template
            _bos_token = str(bos_token or _DS_BOS)
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(
                "DeepSeek chat template unavailable, using built-in renderer: %s",
                exc,
            )
        return _chat_template, _bos_token


def _flatten_list_content(content: Any) -> str:
    """OpenAI 风格 list content（多模态 text/image 块）→ 拼接文本。"""
    if isinstance(content, dict):
        if content.get("type") in {"image_url", "image", "input_image"}:
            return "<｜image｜>"
        return str(content.get("text") or "")
    parts: list[str] = []
    if isinstance(content, list):
        for p in content:
            if isinstance(p, dict):
                if p.get("type") in {"text", "input_text"} and isinstance(p.get("text"), str):
                    parts.append(p["text"])
                elif p.get("type") in {"image_url", "image", "input_image"}:
                    parts.append("<｜image｜>")
    return "\n".join(parts)


def _to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return _flatten_list_content(content)


def count_tokens(text: Any) -> int:
    """按官方 tokenizer 精确计数；tokenizer 不可用返回 0（调用方回落估算）。"""
    if text is None:
        return 0
    tok = get_tokenizer()
    if tok is None:
        return 0
    s = str(text)
    if not s:
        return 0
    try:
        return len(tok.encode(s).ids)
    except Exception:  # noqa: BLE001
        return 0


def _count_chunks(texts: list[str]) -> int:
    tok = get_tokenizer()
    if tok is None:
        return 0
    total = 0
    try:
        for t in texts:
            if t:
                total += len(tok.encode(t).ids)
    except Exception:  # noqa: BLE001
        return 0
    return total


def _count_messages_tokens_builtin(messages: list[dict]) -> int:
    """Compatibility renderer for tokenizer directories without a chat template."""
    system_parts = [m.get("content") for m in messages if m.get("role") == "system"]
    chunks: list[str] = []
    is_first_output = True
    for m in messages:
        role = m.get("role")
        content = m.get("content")
        if role == "system":
            continue
        if role == "user":
            chunks.append(_DS_USER + _to_text(content or ""))
            continue
        if role == "assistant":
            tcs = m.get("tool_calls") or []
            if content is None and tcs:
                chunks.append(_DS_ASSIST + _DS_TOOL_CALLS_BEGIN)
                for tc in tcs:
                    fn = tc.get("function") or {}
                    args = fn.get("arguments", "")
                    if isinstance(args, (dict, list)):
                        args = json.dumps(args, ensure_ascii=False)
                    chunks.append(
                        _DS_TOOL_CALL_BEGIN + "function" + _DS_TOOL_SEP
                        + str(fn.get("name", "")) + "\n```json\n" + str(args) + "\n```"
                        + _DS_TOOL_CALL_END
                    )
                chunks.append(_DS_TOOL_CALLS_END + _DS_EOS)
            elif content is not None:
                chunks.append(_DS_ASSIST + _to_text(content) + _DS_EOS)
            elif tcs:
                chunks.append(_DS_ASSIST + _DS_TOOL_CALLS_BEGIN + _DS_TOOL_CALLS_END + _DS_EOS)
            continue
        if role == "tool":
            marker = (
                _DS_TOOL_OUTPUTS_BEGIN + _DS_TOOL_OUTPUT_BEGIN
                if is_first_output
                else "\n" + _DS_TOOL_OUTPUT_BEGIN
            )
            is_first_output = False
            chunks.append(marker + _to_text(content or "") + _DS_TOOL_OUTPUT_END)
            continue

    if is_first_output:
        chunks.append(_DS_BOS + "\n\n".join(system_parts))
    else:
        chunks.append(_DS_TOOL_OUTPUTS_END)
    chunks.append(_DS_ASSIST)
    return _count_chunks(chunks)


def _normalize_chat_messages(messages: list[dict]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        content = message.get("content")
        raw_tool_calls = message.get("tool_calls") or []
        tool_calls = []
        for call in raw_tool_calls:
            if not isinstance(call, dict):
                continue
            function = call.get("function")
            function = function if isinstance(function, dict) else {}
            arguments = function.get("arguments", call.get("args", ""))
            if isinstance(arguments, (dict, list)):
                arguments = json.dumps(arguments, ensure_ascii=False)
            tool_calls.append(
                {
                    "type": str(call.get("type") or "function"),
                    "function": {
                        "name": str(function.get("name") or call.get("name") or ""),
                        "arguments": str(arguments if arguments is not None else ""),
                    },
                }
            )
        if content is None and role != "assistant":
            content = ""
        elif content is not None:
            content = _to_text(content)
        if role == "assistant" and tool_calls and not content:
            content = None
        normalized.append(
            {
                "role": role,
                "content": content,
                "tool_calls": tool_calls,
            }
        )
    return normalized


def _render_chat_template(messages: list[dict], template: str, bos_token: str) -> str:
    from jinja2 import StrictUndefined
    from jinja2.sandbox import SandboxedEnvironment

    environment = SandboxedEnvironment(autoescape=False, undefined=StrictUndefined)
    return environment.from_string(template).render(
        messages=_normalize_chat_messages(messages),
        bos_token=bos_token,
        add_generation_prompt=True,
    )


def count_messages_tokens(messages: list[dict]) -> int:
    """Render the official chat template and count the complete prompt."""
    if not messages:
        return 0
    tok = get_tokenizer()
    if tok is None:
        return 0
    template, bos_token = _load_chat_template()
    if template:
        try:
            rendered = _render_chat_template(messages, template, bos_token)
            return len(tok.encode(rendered, add_special_tokens=False).ids)
        except Exception as exc:  # noqa: BLE001 - malformed local template must not break calls
            logger.warning(
                "DeepSeek chat template render failed, using built-in renderer: %s",
                exc,
            )
    return _count_messages_tokens_builtin(messages)


def count_or_estimate(text: Any) -> int:
    """优先官方计数，失败回落字符估算（前端上下文条保证返回非零值）。"""
    n = count_tokens(text)
    if n > 0:
        return n
    s = str(text or "")
    if not s:
        return 0
    return max(1, round(len(s) / 4))