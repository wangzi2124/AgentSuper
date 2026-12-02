"""单元测试：结构化出站请求日志（JSONL + 可读 .log + 脱敏）。"""

from __future__ import annotations

import json

from config import settings
from observability import request_log


def _messages() -> list[dict]:
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "写个 skill"},
        {"role": "user", "content": "data:image/png;base64," + "A" * 2000},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": '{"path": "a.md"}'},
                }
            ],
        },
    ]


def test_writes_jsonl_and_readable_log(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "model_request_log", True)
    monkeypatch.setattr(request_log, "_log_dir", lambda: tmp_path)

    tools = [{"type": "function", "function": {"name": "write_file"}}]
    params = {
        "model": "deepseek-v4-flash",
        "messages": _messages(),
        "tools": tools,
        "api_key": "sk-supersecret123456",
        "temperature": 0.0,
    }

    request_log.log_model_request(
        model="deepseek-v4-flash",
        messages=_messages(),
        tools=tools,
        params=params,
        stream=True,
        where="test",
    )

    jsonl = request_log._jsonl_path(tmp_path)
    lines = jsonl.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["model"] == "deepseek-v4-flash"
    assert rec["stream"] is True
    assert rec["where"] == "test"
    assert rec["n_messages"] == 4
    assert rec["n_tools"] == 1
    assert rec["tool_names"] == ["write_file"]
    assert rec["messages"][0]["content"] == "sys"
    assert "base64 elided" in rec["messages"][2]["content"]
    assert rec["params"]["api_key"] == "[REDACTED]"
    assert "messages" not in rec["params"]
    assert "sk-supersecret" not in lines[0]

    text = request_log._text_path(tmp_path).read_text(encoding="utf-8")
    assert "model=deepseek-v4-flash" in text
    assert "where=test" in text
    assert "[1] user" in text
    assert "-> write_file" in text
    assert "sk-supersecret" not in text


def test_disabled_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "model_request_log", False)
    monkeypatch.setattr(request_log, "_log_dir", lambda: tmp_path)

    request_log.log_model_request(
        model="m", messages=[{"role": "user", "content": "hi"}], stream=False
    )
    assert not (tmp_path / "model-requests_").exists()
    assert not any(tmp_path.iterdir())
