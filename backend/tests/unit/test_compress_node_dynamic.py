"""压缩节点按调用时配置解析 keep_messages / model（支持 API 热更新）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from config import settings
from graph.nodes import compress as compress_mod
from graph.state import AgentState
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph


class _FakeCompactor:
    captured: dict = {}

    async def compress(self, messages, *, existing_summary="", model=None, policy=None, plan=None):
        type(self).captured.update(
            model=model,
            keep_recent=policy.keep_recent,
            compress_count=policy.compress_count,
            keep_tokens=policy.keep_tokens,
        )
        return SimpleNamespace(
            summary="s",
            compress_count=policy.compress_count,
            tail_start_id=None,
            recent=[],
            triggered=True,
        )


def test_keep_recent_reads_settings_at_call_time(monkeypatch):
    _FakeCompactor.captured = {}
    monkeypatch.setattr(compress_mod, "ContextCompactor", _FakeCompactor)
    monkeypatch.setattr(settings, "compaction_keep_tokens", 3)

    node = compress_mod.make_compress_node(None)
    asyncio.run(node({"messages": [object() for _ in range(10)]}))

    assert _FakeCompactor.captured["keep_recent"] == 3


def test_model_factory_is_called_per_invocation(monkeypatch):
    captured = []
    sentinel = object()

    class _CapturingCompactor(_FakeCompactor):
        async def compress(self, messages, *, existing_summary="", model=None, policy=None, plan=None):
            captured.append(model)
            return await super().compress(
                messages,
                existing_summary=existing_summary,
                model=model,
                policy=policy,
                plan=plan,
            )

    monkeypatch.setattr(compress_mod, "ContextCompactor", _CapturingCompactor)
    monkeypatch.setattr(settings, "compaction_keep_tokens", 1)

    node = compress_mod.make_compress_node(None, model_factory=lambda: sentinel)
    asyncio.run(node({"messages": [object() for _ in range(4)]}))

    assert captured == [sentinel]


def test_token_keep_budget_is_not_treated_as_message_count(monkeypatch):
    _FakeCompactor.captured = {}
    monkeypatch.setattr(compress_mod, "ContextCompactor", _FakeCompactor)
    monkeypatch.setattr(settings, "compaction_keep_tokens", 10_000)

    node = compress_mod.make_compress_node(None)
    result = asyncio.run(
        node({"messages": [HumanMessage(content="x" * 10_000) for _ in range(3)]})
    )

    assert _FakeCompactor.captured
    assert "compaction_event" in result


def test_zero_tail_replaces_history_but_keeps_current_user(monkeypatch):
    captured = {}

    class _ZeroTailCompactor:
        async def compress(self, messages, *, existing_summary="", model=None, policy=None, plan=None):
            captured["ids"] = [getattr(message, "id", None) for message in messages]
            return SimpleNamespace(
                summary="older history summary",
                compress_count=policy.compress_count + 1,
                tail_start_id=None,
                recent=[],
                triggered=True,
            )

    monkeypatch.setattr(compress_mod, "ContextCompactor", _ZeroTailCompactor)
    monkeypatch.setattr(settings, "compaction_tail_turns", 0)
    messages = [
        HumanMessage(content="old request", id="old-user"),
        AIMessage(content="old answer", id="old-answer"),
        HumanMessage(content="current request", id="current-user"),
    ]

    result = asyncio.run(compress_mod.make_compress_node(None)({"messages": messages}))

    assert captured["ids"] == ["old-user", "old-answer"]
    assert [message.id for message in result["messages"].value] == ["current-user"]
    graph = StateGraph(AgentState)
    graph.add_node("compress", lambda state: result)
    graph.add_edge(START, "compress")
    graph.add_edge("compress", END)
    merged = graph.compile().invoke({"messages": messages})
    assert [message.id for message in merged["messages"]] == ["current-user"]
    assert result["context_tail_start_id"] == "current-user"
    assert result["compaction_event"]["tail_start_id"] == "current-user"
