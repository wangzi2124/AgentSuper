from __future__ import annotations

import json
from pathlib import Path

from config import settings
from models import deepseek_tokenizer
from storage import paths


def test_bundled_deepseek_tokenizer_and_chat_template(monkeypatch, tmp_path):
    backend_dir = Path(__file__).resolve().parents[2]
    monkeypatch.setattr(settings, "deepseek_tokenizer_dir", "")
    monkeypatch.setattr(
        paths,
        "global_paths",
        lambda: {"data": str(tmp_path / "empty-data")},
    )
    monkeypatch.setattr(deepseek_tokenizer, "_tokenizer", None)
    monkeypatch.setattr(deepseek_tokenizer, "_tokenizer_ready", False)
    monkeypatch.setattr(deepseek_tokenizer, "_chat_template", None)
    monkeypatch.setattr(deepseek_tokenizer, "_chat_template_ready", False)

    assert deepseek_tokenizer._tokenizer_dir() == backend_dir
    assert (backend_dir / "tokenizer_config.json").is_file()
    assert deepseek_tokenizer.tokenizer_available()

    with (backend_dir / "tokenizer_config.json").open(encoding="utf-8") as file:
        config = json.load(file)
    bos_token = config["bos_token"]
    if isinstance(bos_token, dict):
        bos_token = bos_token["content"]

    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Count a short message."},
    ]
    expected_prompt = (
        bos_token
        + "You are helpful."
        + deepseek_tokenizer._DS_USER
        + "Count a short message."
        + deepseek_tokenizer._DS_ASSIST
    )
    expected_tokens = len(
        deepseek_tokenizer.get_tokenizer()
        .encode(expected_prompt, add_special_tokens=False)
        .ids
    )

    assert deepseek_tokenizer.count_tokens("DeepSeek tokenizer check") > 0
    assert deepseek_tokenizer.count_messages_tokens(messages) == expected_tokens

    tool_messages = [
        {"role": "system", "content": "Use tools when needed."},
        {"role": "user", "content": "Look up a value."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "arguments": {"query": "ORION-42"},
                    },
                }
            ],
        },
        {"role": "tool", "content": "ORION-42", "tool_call_id": "call-1"},
        {"role": "assistant", "content": "Found it."},
    ]
    rendered = deepseek_tokenizer._render_chat_template(
        tool_messages, config["chat_template"], bos_token
    )
    expected_tool_tokens = len(
        deepseek_tokenizer.get_tokenizer()
        .encode(rendered, add_special_tokens=False)
        .ids
    )

    assert deepseek_tokenizer._DS_TOOL_CALLS_BEGIN in rendered
    assert '"query": "ORION-42"' in rendered
    assert deepseek_tokenizer._DS_TOOL_OUTPUTS_BEGIN in rendered
    assert deepseek_tokenizer.count_messages_tokens(tool_messages) == expected_tool_tokens
