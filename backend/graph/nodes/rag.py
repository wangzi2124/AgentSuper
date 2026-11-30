"""RAG 检索节点（对齐 agent.md §4.1 / agent-2.md §13.4）。

M1 保持解耦：接受任意 `retrieve(query, top_k) -> list[dict]` 回调；
真正的混合检索管线在 M2 的 `cognition/` 中实现。

§13.4：检索后加 `grade_docs` 质量门禁节点 + `rewrite` 查询改写节点。
两者均用 `tier-simple` 模型（复用 §1.3 的 compress-model），
不相关则改写重试（`rewrite_count` 最多 2 次）。
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable

from ..events import push_event
from .base import content_text

logger = logging.getLogger(__name__)

DEFAULT_TOP_K = 5
# §13.4.2：改写重试上限（超过则带结果继续，避免检索死循环）
MAX_REWRITE = 2
# §13.4.2：grade 只看上下文前 2000 字符（成本约束）
GRADE_CONTEXT_CHARS = 2000
# UI 工具片段只展示紧凑摘要；完整证据仍交给模型。
RAG_DISPLAY_SNIPPET_CHARS = 140
RAG_CONTEXT_MAX_CHARS = 12000


def _last_user_text(state: dict[str, Any]) -> str:
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) in ("human", "user"):
            # 多模态 content 是分块数组（image_url 块含 base64）——必须走 content_text，
            # `str(content)` 会把整个 base64 灌进检索查询（base.py:123-128）。
            return content_text(getattr(msg, "content", ""))
    return ""


def _hit_text(hit: Any) -> str:
    if isinstance(hit, dict):
        return str(hit.get("content") or hit.get("text") or "")
    return str(hit)


def _hit_source(hit: Any) -> str:
    if not isinstance(hit, dict):
        return ""
    meta = hit.get("meta") or hit.get("metadata") or {}
    return str(meta.get("source") or meta.get("filename") or "")


def _clean_text(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _score_text(hit: Any) -> str:
    if not isinstance(hit, dict):
        return ""
    score = hit.get("score")
    if score is None:
        return ""
    try:
        return f"{float(score):.2f}"
    except (TypeError, ValueError):
        return str(score)


def _parent_text(hit: Any) -> str:
    if not isinstance(hit, dict):
        return ""
    meta = hit.get("meta") or hit.get("metadata") or {}
    return _clean_text(meta.get("parent_content") or "")


def _context_for_hits(hits: list[Any]) -> str:
    lines: list[str] = []
    for index, hit in enumerate(hits, 1):
        source = _hit_source(hit) or "未命名来源"
        header = f"[{index}] 来源：{source}"
        score = _score_text(hit)
        if score:
            header += f"；相关度：{score}"
        text = _clean_text(_hit_text(hit))
        parent = _parent_text(hit)
        block = [header]
        if text:
            block.append(text)
        if parent:
            block.append(f"同节上下文：{parent}")
        lines.append("\n".join(block))
    return "\n\n".join(lines)[:RAG_CONTEXT_MAX_CHARS]


def _display_for_hits(hits: list[Any]) -> str:
    lines = [f"命中 {len(hits)} 条："]
    for index, hit in enumerate(hits, 1):
        source = _hit_source(hit) or "未命名来源"
        score = _score_text(hit)
        label = f"{index}. {source}"
        if score:
            label += f" · 相关度 {score}"
        snippet = " ".join(_clean_text(_hit_text(hit)).split())
        if len(snippet) > RAG_DISPLAY_SNIPPET_CHARS:
            snippet = snippet[:RAG_DISPLAY_SNIPPET_CHARS] + "…"
        lines.append(f"{label} · {snippet or '无正文'}")
    return "\n".join(lines)


def _retrieve_query(state: dict[str, Any]) -> str:
    """§13.4.2：优先使用改写后的查询（`rewritten_query`），否则用原始用户消息。"""
    rewritten = str(state.get("rewritten_query") or "").strip()
    return rewritten or _last_user_text(state)


def make_rag_node(
    retrieve: Callable[..., list[dict[str, Any]]] | None = None,
    top_k: int = DEFAULT_TOP_K,
    reranker: Any | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def rag_node(state: dict[str, Any]) -> dict[str, Any]:
        query = _retrieve_query(state)
        started = time.perf_counter()
        step_id = f"tool-rag_{int(state.get('rewrite_count') or 0)}"
        agent_id = str(state.get("agent") or "rag")

        def _emit(status: str, result: str) -> None:
            push_event(
                {
                    "type": "tool_end" if status != "running" else "tool_start",
                    "step_id": step_id,
                    "agent_id": agent_id,
                    "name": "rag_search",
                    "tool_name": "rag_search",
                    "tool_args": {"query": query, "top_k": top_k},
                    "tool_result": result[:2000],
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                }
            )

        def _finish(
            context: str,
            message: str,
            status: str = "completed",
            display: str | None = None,
        ) -> dict[str, Any]:
            _emit(status, display if display is not None else message or context)
            return {
                "rag_context": context,
                "rag_done": True,
            }

        _emit("running", "")
        if retrieve is None or not query:
            return _finish("", "[RAG] 未配置检索器或无查询。", "failed")
        try:
            hits = retrieve(query, top_k)
        except TypeError:
            hits = retrieve(query)
        except Exception as e:  # noqa: BLE001
            return _finish("", f"[RAG] 检索失败：{e}", "failed")
        if not hits:
            return _finish("", "未检索到相关内容。")
        if reranker is not None:
            try:
                hits = reranker.rerank(query, hits, top_k=top_k)
            except Exception as e:  # noqa: BLE001
                logger.warning("rerank skipped: %s", e)
        context = _context_for_hits(hits)
        display = _display_for_hits(hits)
        return _finish(context, context, display=display)

    return rag_node


# ── §13.4 检索质量门禁（grade_docs）+ 查询改写（rewrite）────────────────────

GRADE_PROMPT = (
    "判断以下文档是否与用户问题相关。只输出 yes 或 no。\n\n"
    "文档：{context}\n"
    "问题：{question}"
)

REWRITE_FALLBACK_PROMPT = (
    "将用户问题改写为更利于检索的自包含查询，只输出改写后的查询文本，不要解释。\n"
    "用户问题：{question}"
)


def _model_text(resp: Any) -> str:
    """从模型响应中取出纯文本（兼容 str / {content} / LangChain AIMessage）。"""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, dict):
        return str(resp.get("content") or "")
    return str(getattr(resp, "content", "") or "")


def _invoke(model: Any, prompt: str) -> str:
    """调用 simple tier 模型，兼容 `.invoke` / 可调用对象两种契约。"""
    if hasattr(model, "invoke"):
        return _model_text(model.invoke(prompt))
    if callable(model):
        return _model_text(model(prompt))
    return ""


def make_grade_node(
    grade_model: Any | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """§13.4.2 grade_docs：用 tier-simple 判断检索结果是否与问题相关。

    - 检索为空（`rag_context` 为空）→ 视为不相关，但**不触发改写重试**
      （无结果时改写无意义），直接 `rag_relevant=True` 放行到 generate。
    - 模型不可用/失败 → 保守放行（`rag_relevant=True`），不阻塞主流程。
    """

    def grade_documents_node(state: dict[str, Any]) -> dict[str, Any]:
        context = str(state.get("rag_context") or "")
        if not context.strip():
            # 空结果：放行（改写也检不到），避免 2 轮无效 grade/rewrite
            return {"rag_relevant": True}
        if grade_model is None:
            return {"rag_relevant": True}
        question = _last_user_text(state)
        from agents.roles import role_prompt

        custom = role_prompt("rag", "")
        prompt = GRADE_PROMPT.format(
            context=context[:GRADE_CONTEXT_CHARS], question=question
        )
        if custom:
            prompt = f"{custom}\n\n{prompt}"
        try:
            verdict = _invoke(grade_model, prompt).strip().lower()
        except Exception as e:  # noqa: BLE001
            logger.warning("grade failed, pass through: %s", e)
            return {"rag_relevant": True}
        return {"rag_relevant": "yes" in verdict}

    return grade_documents_node


def make_rewrite_node(
    rewrite_model: Any | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """§13.4.2 rewrite：改写原始查询为自包含检索查询，写回 `rewritten_query`。

    优先复用 `prompts/nodes/rag_rewrite.md` 模板（含 JSON 输出格式），
    解析 `rewritten_query` 字段；无模板/模型时用内联兜底提示。
    """

    def _rewrite_prompt(question: str) -> str:
        try:
            from prompts.loader import PromptLoader
            from agents.roles import role_prompt

            custom = role_prompt("rag", "")
            # PromptLoader.load 自身会把 {{var}} 归一为 $var 并 safe_substitute，
            # 必须**通过 kwargs 传变量**；再手工 replace 是无效的（此时已是 $ 形式）。
            prompt = PromptLoader().load(
                "nodes/rag_rewrite.md",
                conversation_history="(无可用的历史上下文)",
                user_query=question,
            )
            return f"{custom}\n\n{prompt}" if custom else prompt
        except Exception:  # noqa: BLE001
            return REWRITE_FALLBACK_PROMPT.format(question=question)

    def _parse_rewritten(text: str, fallback: str) -> str:
        """从 JSON 输出里取 rewritten_query；无有效值则回退原始问题。"""
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group())
                rq = str(data.get("rewritten_query") or "").strip()
                # 模型判为非检索输入（is_retrieval=false）或未给出改写 → 保留原问题
                return rq or fallback
            except Exception:  # noqa: BLE001
                pass
        cleaned = text.strip()
        # 原样返回的文本若仍是 JSON 片段（解析失败），不可当作查询
        if not cleaned or cleaned.startswith("{"):
            return fallback
        return cleaned

    def rewrite_query_node(state: dict[str, Any]) -> dict[str, Any]:
        # 条件路由函数不能写状态 → `rewrite_count` 在此自增（§13.4.2 单轮生命周期）。
        next_count = int(state.get("rewrite_count", 0) or 0) + 1
        question = _last_user_text(state)
        if rewrite_model is None or not question:
            return {"rewritten_query": question, "rewrite_count": next_count}
        try:
            out = _invoke(rewrite_model, _rewrite_prompt(question))
        except Exception as e:  # noqa: BLE001
            logger.warning("rewrite failed, keep original: %s", e)
            out = ""
        return {
            "rewritten_query": _parse_rewritten(out, question),
            "rewrite_count": next_count,
        }

    return rewrite_query_node

