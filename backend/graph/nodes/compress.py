"""上下文压缩节点（对齐 opencode compaction）。

- 触发由 `route_after_supervisor` 按可用窗口判断；
- tail 按最近 user 轮次 + token 预算保留（keep.tokens，默认 15k）；
- 摘要始终优先走模型，失败时用确定性兜底；
- 压缩检查点写入 state，并由 PlatformContext 同步到 session.db；
- 不物理删除历史，模型视角由 session.db 重建时过滤。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from langgraph.types import Overwrite

from cognition.compressor import normalize_compression_summary
from harness.compression import (
    CompactionPolicy,
    ContextCompactor,
    estimate_compacted_context,
    estimate_messages,
    split_latest_user,
    tail_start_id,
    tail_snapshot,
)

logger = logging.getLogger(__name__)


def _model_label(model: Any | None) -> str:
    value = getattr(model, "model_name", None)
    if callable(value):
        try:
            value = value()
        except Exception:  # noqa: BLE001
            value = None
    return str(value or getattr(model, "tier", "") or "")


def make_compress_node(
    model: Any | None = None,
    keep_recent: int | None = None,
    compressor: Any | None = None,
    model_factory: Callable[[], Any] | None = None,
    session_model_factory: Callable[[dict[str, Any]], Any] | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    async def compress_node(state: dict[str, Any]) -> dict[str, Any]:
        messages = list(state.get("messages") or [])
        existing = state.get("context_summary", "")

        from config import get_settings

        current = get_settings()
        active_model = model
        if model_factory is not None:
            try:
                active_model = model_factory()
            except Exception as exc:  # noqa: BLE001
                logger.warning("compress model resolve failed, rule-only: %s", exc)
                active_model = None
        # 未显式配置压缩模型时，按 opencode 行为回退到本回合主模型。
        if active_model is not None and not getattr(current, "compress_model", None):
            if session_model_factory is not None:
                try:
                    active_model = session_model_factory(state)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("session model resolve failed, keep compress model: %s", exc)

        active_keep = (
            max(0, int(current.compaction_keep_tokens or 0))
            if keep_recent is None
            else max(1, int(keep_recent))
        )
        tail_turns = None
        compression_messages = messages
        preserved_suffix: list[Any] = []
        if keep_recent is None:
            tail_turns = max(0, int(getattr(current, "compaction_tail_turns", 2) or 0))
            if tail_turns == 0:
                compression_messages, preserved_suffix = split_latest_user(messages)
        tokens_before = estimate_messages(messages)

        if compressor is not None:
            threshold = int(state.get("compress_threshold") or 0)
            keep_tokens = int(state.get("keep_recent_tokens") or 0)
            try:
                result = await compressor(
                    compression_messages, existing, active_model,
                    threshold=threshold, keep_tokens=keep_tokens,
                )
            except TypeError:
                try:
                    result = await compressor(
                        compression_messages, existing, active_model
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning("compressor failed, skip: %s", e)
                    return {"token_usage": {"compressed": False}, "context_compressed": True}
            except Exception as e:  # noqa: BLE001
                logger.warning("compressor failed, skip: %s", e)
                return {"token_usage": {"compressed": False}, "context_compressed": True}
            if not result.get("triggered"):
                return {"token_usage": {"compressed": False}, "context_compressed": True}
            summary = normalize_compression_summary(
                str(result.get("summary") or existing),
                compression_messages,
                existing,
            )
            result_recent = result.get("recent")
            recent = list(compression_messages if result_recent is None else result_recent)
            recent.extend(preserved_suffix)
            tail_id = tail_start_id(recent)
            return _compaction_payload(
                summary=summary,
                recent=recent,
                tail_id=tail_id,
                reason="auto",
                tokens_before=tokens_before,
                model_label=_model_label(active_model),
            )

        if keep_recent is not None and len(messages) <= active_keep:
            return {"token_usage": {"compressed": True}, "context_compressed": True}

        legacy_keep = keep_recent is not None
        threshold = int(state.get("compress_threshold") or 0)
        keep_tokens = (
            0 if legacy_keep else int(state.get("keep_recent_tokens") or 0)
        )
        policy = CompactionPolicy.for_auto(
            usable=threshold,
            keep_recent=active_keep,
            keep_tokens=keep_tokens,
            tail_turns=tail_turns,
            legacy=legacy_keep,
            compress_count=int(state.get("compress_count", 0) or 0),
        )
        result = await ContextCompactor().compress(
            compression_messages,
            existing_summary=existing,
            model=active_model,
            policy=policy,
        )
        if not getattr(result, "triggered", False):
            return {"token_usage": {"compressed": False}, "context_compressed": True}
        recent = list(result.recent)
        recent.extend(preserved_suffix)
        return _compaction_payload(
            summary=result.summary,
            recent=recent,
            tail_id=tail_start_id(recent),
            reason="auto",
            tokens_before=tokens_before,
            model_label=_model_label(active_model),
            compress_count=result.compress_count,
        )

    return compress_node


def _compaction_payload(
    *,
    summary: str,
    recent: list[Any],
    tail_id: str | None,
    reason: str,
    tokens_before: int,
    model_label: str = "",
    compress_count: int | None = None,
) -> dict[str, Any]:
    after = estimate_compacted_context(summary, recent)
    watermark = tail_snapshot(recent)
    resolved_tail_id = tail_id or watermark.get("tail_start_id")
    payload: dict[str, Any] = {
        "messages": Overwrite(list(recent)),
        "context_summary": summary,
        "context_tail_start_id": resolved_tail_id,
        "token_usage": {"compressed": True},
        "context_compressed": True,
        "compaction_event": {
            "summary": summary,
            "reason": reason,
            "tail_start_id": resolved_tail_id,
            "tokens_before": int(tokens_before),
            "tokens_after": after,
            "model": model_label,
        },
    }
    if "tail_start_seq" in watermark:
        payload["compaction_event"]["tail_start_seq"] = watermark["tail_start_seq"]
    if compress_count is not None:
        payload["compress_count"] = compress_count
    return payload
