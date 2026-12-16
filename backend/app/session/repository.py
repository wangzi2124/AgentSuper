"""Session 数据访问层。

对齐 opencode：
- session.ts / index.ts 的 CRUD 与查询（list 按 project/workspace 过滤）
- sql.ts 的归一化表
- 级联删除子会话（session.ts:remove）
- SessionProjector 的追加写语义（append-only 日志）
"""

import json
import sqlite3
import time
import uuid
from typing import Any, Optional

from .db import _get_db
from .ids import new_id, validate_session_id
from .models import ContextEpoch, Message, Part, ProjectInfo, SessionInfo

_DEFAULT_USER = "anonymous"

# SQLite 变量上限默认 999；`IN (...)` 一次拼接超过会报 too many SQL variables。
# 长会话（含大量工具消息）的 message_id 集合可能超限，统一按批分片。
_SQLITE_MAX_VARS = 500


def _serialize_model(value: Any) -> Optional[str]:
    """模型引用序列化为 JSON 文本：接受 dict 或 pydantic 模型（ModelRef）。

    service.fork 会把源会话的 `SessionInfo.model`（pydantic ModelRef）直接透传，
    若此处只做 json.dumps 会抛 TypeError（BaseModel 不可 JSON 序列化）→ fork 500。
    """
    if not value:
        return None
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    return json.dumps(value)


def _row_to_session(row: sqlite3.Row) -> SessionInfo:
    data = dict(row)
    model = json.loads(data["model"]) if data["model"] else None
    if isinstance(model, str):
        # 兼容历史 str 序列化（json.dumps("id") → "id"）：SessionInfo.model 是 ModelRef，
        # 直接传 str 会 pydantic ValidationError —— 统一归一成 {id: ...} 形状。
        model = {"id": model}
    return SessionInfo(
        id=data["id"],
        slug=data["slug"],
        user_id=data["user_id"],
        project_id=data["project_id"],
        workspace_id=data["workspace_id"],
        parent_id=data["parent_id"],
        directory=data["directory"],
        path=data["path"],
        title=data["title"],
        agent=data["agent"],
        model=model,
        kind=data["kind"],
        status=data["status"],
        cost=data["cost"],
        tokens_input=data["tokens_input"],
        tokens_output=data["tokens_output"],
        tokens_cache_read=data["tokens_cache_read"],
        tokens_cache_write=data["tokens_cache_write"],
        tokens_reasoning=data["tokens_reasoning"],
        time_created=data["time_created"],
        time_updated=data["time_updated"],
        time_busy=data.get("time_busy"),
        time_idle=data.get("time_idle"),
        time_viewed=data.get("time_viewed"),
        time_compacted=data["time_compacted"],
        time_archived=data["time_archived"],
        outcome=data.get("outcome"),
        metadata=json.loads(data.get("metadata") or "{}"),
        revert_state=json.loads(data.get("revert_state") or "null"),
        hidden_ids=json.loads(data.get("hidden_ids") or "[]"),
        compact_baseline_seq=int(data.get("compact_baseline_seq") or 0),
    )


class SessionNotFound(Exception):
    pass


class MessageNotFound(Exception):
    pass


class Forbidden(Exception):
    pass


def resolve_project(root: str, name: str = "", vcs: str = "") -> ProjectInfo:
    """按目录解析项目（对齐 opencode ProjectV2.resolve：git root 探测）。

    当前简化实现：root 的 sha1 即 project_id，root 由调用方（deps.py）探测。
    """
    import hashlib

    pid = hashlib.sha1(root.encode("utf-8")).hexdigest()[:16]
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO projects (id, name, root, vcs, time_created, time_updated) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, vcs=excluded.vcs, time_updated=excluded.time_updated",
            (pid, name, root, vcs, int(time.time()), int(time.time())),
        )
        conn.commit()
    finally:
        conn.close()
    return ProjectInfo(id=pid, name=name, root=root, vcs=vcs)


def get_project(project_id: str) -> Optional[ProjectInfo]:
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            return None
        return ProjectInfo(id=row["id"], name=row["name"], root=row["root"], vcs=row["vcs"])
    finally:
        conn.close()


def create_session(
    user_id: str,
    project_id: str,
    directory: str,
    *,
    path: str = "",
    parent_id: Optional[str] = None,
    agent: Optional[str] = None,
    model: Optional[Any] = None,
    kind: str = "multi-agent",
    title: Optional[str] = None,
    session_id: Optional[str] = None,
) -> SessionInfo:
    now = int(time.time() * 1000)
    sid = validate_session_id(session_id) if session_id else new_id("ses_")
    slug = uuid.uuid4().hex[:8]
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO sessions (id, slug, version, user_id, project_id, parent_id, directory, path,"
            " title, agent, model, kind, status, cost, tokens_input, tokens_output,"
            " tokens_cache_read, tokens_cache_write, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid, slug, "1", user_id, project_id, parent_id, directory, path,
                title or f"新会话 - {time.strftime('%Y-%m-%d %H:%M:%S')}",
                agent, _serialize_model(model), kind, "idle",
                0, 0, 0, 0, 0, now, now,
            ),
        )
        conn.commit()
        return get_session(sid)
    finally:
        conn.close()


def get_session(session_id: str) -> Optional[SessionInfo]:
    conn = _get_db()
    try:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _row_to_session(row) if row else None
    finally:
        conn.close()


def require_session(session_id: str) -> SessionInfo:
    session = get_session(session_id)
    if not session:
        raise SessionNotFound(session_id)
    return session


def list_sessions(
    user_id: str,
    *,
    project_id: Optional[str] = None,
    workspace_id: Optional[str] = None,
    roots_only: bool = False,
    search: Optional[str] = None,
    archived: Optional[bool] = False,
    kind: Optional[str] = None,
    limit: int = 100,
) -> list[SessionInfo]:
    """列出用户可见的会话（对齐 opencode Session.list 的 project 过滤）。"""
    sql = "SELECT * FROM sessions WHERE user_id = ?"
    params: list[Any] = [user_id]
    if project_id:
        sql += " AND project_id = ?"
        params.append(project_id)
    if workspace_id:
        sql += " AND workspace_id = ?"
        params.append(workspace_id)
    if roots_only:
        sql += " AND parent_id IS NULL"
    if search:
        sql += " AND title LIKE ?"
        params.append(f"%{search}%")
    if archived is False:
        sql += " AND time_archived IS NULL"
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY time_updated DESC LIMIT ?"
    params.append(limit)
    conn = _get_db()
    try:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_session(r) for r in rows]
    finally:
        conn.close()


def list_non_idle_sessions() -> list[SessionInfo]:
    """启动对账：找出处于 busy / retry 的会话（需要收尾为 interrupted）。"""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM sessions WHERE status IN ('busy', 'retry')"
        ).fetchall()
        return [_row_to_session(r) for r in rows]
    finally:
        conn.close()


def list_pending_session_ids() -> list[str]:
    """启动恢复：仍有 durable pending 输入的会话（需要重新唤醒 coordinator）。"""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT DISTINCT session_id FROM session_inputs WHERE status = 'pending'"
        ).fetchall()
        return [str(r["session_id"]) for r in rows]
    finally:
        conn.close()


def update_session(session_id: str, **fields: Any) -> SessionInfo:
    allowed = {"title", "archived", "agent", "model", "status", "cost", "directory",
               "tokens_input", "tokens_output", "tokens_cache_read", "tokens_cache_write",
               "time_compacted", "time_archived", "hidden_ids", "compact_baseline_seq",
               "outcome", "metadata", "revert_state", "time_busy", "time_idle",
               "time_viewed"}
    sets, params = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key == "model":
            value = _serialize_model(value)
        if key in ("metadata", "revert_state") and not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False) if value is not None else None
        if key == "hidden_ids" and not isinstance(value, str):
            value = json.dumps(sorted(str(x) for x in value))
        if key == "archived":
            # sessions 表只有 time_archived（无 archived 列）：把布尔归档标识
            # 映射为归档时间戳（true→当前时间，false→清除归档）
            key = "time_archived"
            value = int(time.time() * 1000) if value else None
        sets.append(f"{key} = ?")
        params.append(value)
    if not sets:
        return require_session(session_id)
    sets.append("time_updated = ?")
    params.append(int(time.time() * 1000))
    params.append(session_id)
    conn = _get_db()
    try:
        conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()
    finally:
        conn.close()
    return require_session(session_id)


def set_session_status(
    session_id: str,
    status: str,
    *,
    outcome: Optional[str] = None,
    busy: Optional[int] = None,
    idle: Optional[int] = None,
) -> SessionInfo:
    """更新会话状态与时间戳（v2 execution coordinator 用）。"""
    fields: dict[str, Any] = {"status": status}
    if outcome is not None or status == "idle":
        fields["outcome"] = outcome
    if busy is not None:
        fields["time_busy"] = busy
    if idle is not None:
        fields["time_idle"] = idle
    if status == "busy" and busy is None:
        fields["time_busy"] = int(time.time() * 1000)
    if status == "idle" and idle is None:
        fields["time_idle"] = int(time.time() * 1000)
    return update_session(session_id, **fields)


def list_children(parent_id: str) -> list[SessionInfo]:
    conn = _get_db()
    try:
        rows = conn.execute("SELECT * FROM sessions WHERE parent_id = ?", (parent_id,)).fetchall()
        return [_row_to_session(r) for r in rows]
    finally:
        conn.close()


def remove_session(session_id: str) -> None:
    """递归删除子会话；外键 ON DELETE CASCADE 兜底清理消息/部件/纪元。"""
    conn = _get_db()
    try:
        stack = [session_id]
        while stack:
            current = stack.pop()
            for child in conn.execute("SELECT id FROM sessions WHERE parent_id = ?", (current,)).fetchall():
                stack.append(child["id"])
            conn.execute("DELETE FROM sessions WHERE id = ?", (current,))
        conn.commit()
    finally:
        conn.close()


# ── 消息日志（append-only）───────────────────────────────────────────────

def append_message(session_id: str, msg_type: str, data: dict[str, Any]) -> Message:
    """追加一条消息到事件日志并返回（对齐 SessionProjector 的追加写）。

    seq 在单条 INSERT..SELECT 内原子计算（MAX(seq)+1），跨 SQLite/MySQL/PostgreSQL
    同一条语句语义一致；sqlite 下 BEGIN IMMEDIATE 额外持有写锁（经统一后端门面
    翻译，非 sqlite 时该语句被跳过，依赖应用层 write_lock 串行化）。并发写者
    （coordinator 执行体 + multi-agent 直写 + compact/revert/fork 等）不会
    算出相同 seq 造成主键冲突或乱序。
    """
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        mid = new_id("msg_")
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO session_messages (seq, id, session_id, type, data, time_created)"
            " SELECT COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?"
            " FROM session_messages WHERE session_id = ?",
            (mid, session_id, msg_type, json.dumps(data, ensure_ascii=False), now, session_id),
        )
        seq = conn.execute(
            "SELECT seq FROM session_messages WHERE session_id = ? AND id = ?", (session_id, mid)
        ).fetchone()["seq"]
        conn.execute(
            "UPDATE sessions SET time_updated = ? WHERE id = ?", (now, session_id)
        )
        conn.commit()
        return Message(id=mid, session_id=session_id, type=msg_type, data=data, seq=int(seq), time_created=now)
    finally:
        conn.close()


def record_compaction(
    session_id: str,
    data: dict[str, Any],
    snapshot: dict[str, Any],
    baseline: str,
) -> Message:
    """Atomically append a compaction row and refresh the context epoch.

    The compaction row is the authoritative watermark; the epoch row is a
    query cache.  Writing both in one transaction means a crash can never
    leave a checkpoint whose epoch points at a different generation.
    """
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        mid = new_id("msg_")
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO session_messages (seq, id, session_id, type, data, time_created)"
            " SELECT COALESCE(MAX(seq), 0) + 1, ?, ?, 'compaction', ?, ?"
            " FROM session_messages WHERE session_id = ?",
            (mid, session_id, json.dumps(data, ensure_ascii=False), now, session_id),
        )
        row = conn.execute(
            "SELECT seq FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, mid),
        ).fetchone()
        seq = int(row["seq"])
        conn.execute(
            "INSERT INTO session_context_epoch (session_id, baseline, baseline_seq, snapshot, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(session_id) DO UPDATE SET baseline=excluded.baseline,"
            " baseline_seq=excluded.baseline_seq, snapshot=excluded.snapshot,"
            " time_updated=excluded.time_updated",
            (
                session_id,
                baseline,
                seq,
                json.dumps(snapshot, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.execute(
            "UPDATE sessions SET time_updated = ?, time_compacted = ? WHERE id = ?",
            (now, now, session_id),
        )
        conn.commit()
        return Message(
            id=mid,
            session_id=session_id,
            type="compaction",
            data=data,
            seq=seq,
            time_created=now,
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_tool_pruned(
    session_id: str, message_id: str, path: str, tokens: int
) -> bool:
    """Record that a tool output was pruned (original content is kept)."""
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT type, data FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        ).fetchone()
        if row is None or row["type"] != "tool":
            conn.rollback()
            return False
        data = json.loads(row["data"] or "{}")
        data["prune"] = {"path": str(path or ""), "tokens": int(tokens or 0)}
        conn.execute(
            "UPDATE session_messages SET data = ? WHERE session_id = ? AND id = ?",
            (json.dumps(data, ensure_ascii=False), session_id, message_id),
        )
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _messages_from_rows(rows: list[Any]) -> list[Message]:
    return [
        Message(
            id=row["id"], session_id=row["session_id"], type=row["type"],
            data=json.loads(row["data"]), seq=row["seq"], time_created=row["time_created"],
        )
        for row in rows
    ]


def list_messages(session_id: str, after_seq: int = 0, limit: Optional[int] = None) -> list[Message]:
    conn = _get_db()
    try:
        sql = ("SELECT * FROM session_messages WHERE session_id = ? AND seq > ? ORDER BY seq")
        params: list[Any] = [session_id, after_seq]
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        return _messages_from_rows(rows)
    finally:
        conn.close()


def list_messages_page(
    session_id: str, *, before_seq: Optional[int] = None, limit: int
) -> list[Message]:
    """Return the newest page, or the page immediately older than ``before_seq``."""
    conn = _get_db()
    try:
        if before_seq is None:
            sql = "SELECT * FROM session_messages WHERE session_id = ? ORDER BY seq DESC LIMIT ?"
            params: tuple[Any, ...] = (session_id, limit)
        else:
            sql = (
                "SELECT * FROM session_messages WHERE session_id = ? AND seq < ? "
                "ORDER BY seq DESC LIMIT ?"
            )
            params = (session_id, before_seq, limit)
        rows = conn.execute(sql, params).fetchall()
        return _messages_from_rows(rows)
    finally:
        conn.close()


def latest_seq(session_id: str) -> int:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS n FROM session_messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def seq_of_message(session_id: str, message_id: str) -> Optional[int]:
    """按消息 id 查 seq（tail 起点水位定位用；id 为 UNIQUE(session_id, id)）。

    压缩时 epoch.snapshot 只落 tail_start_id（旧格式）时，用此函数反查 seq。
    """
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT seq FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        ).fetchone()
        return int(row["seq"]) if row else None
    finally:
        conn.close()


def get_message(session_id: str, message_id: str) -> Optional[Message]:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        ).fetchone()
        if not row:
            return None
        return Message(
            id=row["id"], session_id=row["session_id"], type=row["type"],
            data=json.loads(row["data"]), seq=row["seq"], time_created=row["time_created"],
        )
    finally:
        conn.close()


def upsert_message(
    session_id: str, message_id: str, msg_type: str, data: dict[str, Any]
) -> Message:
    """按稳定 id 幂等写入一条会话消息（投影用）。

    已存在时只更新 type/data；seq 与 time_created 保持不变，避免 UI 顺序漂移。
    """
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = int(time.time() * 1000)
        existing = conn.execute(
            "SELECT seq, time_created, data FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        ).fetchone()
        if existing:
            try:
                old = json.loads(existing["data"] or "{}")
            except Exception:  # noqa: BLE001
                old = {}
            # Keep projection-independent extras (voice/uploads/prune) when a
            # later checkpoint projection rewrites the row.
            merged = dict(old) if isinstance(old, dict) else {}
            merged.update(data)
            if isinstance(old, dict) and isinstance(old.get("prune"), dict):
                merged.setdefault("prune", old["prune"])
            conn.execute(
                "UPDATE session_messages SET type = ?, data = ? WHERE session_id = ? AND id = ?",
                (msg_type, json.dumps(merged, ensure_ascii=False), session_id, message_id),
            )
            seq, created = int(existing["seq"]), int(existing["time_created"])
        else:
            conn.execute(
                "INSERT INTO session_messages (seq, id, session_id, type, data, time_created)"
                " SELECT COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?"
                " FROM session_messages WHERE session_id = ?",
                (message_id, session_id, msg_type, json.dumps(data, ensure_ascii=False), now, session_id),
            )
            row = conn.execute(
                "SELECT seq, time_created FROM session_messages WHERE session_id = ? AND id = ?",
                (session_id, message_id),
            ).fetchone()
            seq, created = int(row["seq"]), int(row["time_created"])
        conn.execute("UPDATE sessions SET time_updated = ? WHERE id = ?", (now, session_id))
        conn.commit()
        return Message(
            id=message_id, session_id=session_id, type=msg_type, data=data,
            seq=seq, time_created=created,
        )
    finally:
        conn.close()


def list_conversation_messages(session_id: str) -> list[Message]:
    """会话正文消息（排除 compaction/epoch 等控制事件），按 seq 升序。"""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM session_messages WHERE session_id = ?"
            " AND type IN ('user', 'assistant', 'tool', 'system') ORDER BY seq",
            (session_id,),
        ).fetchall()
        return [
            Message(
                id=r["id"], session_id=r["session_id"], type=r["type"],
                data=json.loads(r["data"]), seq=r["seq"], time_created=r["time_created"],
            )
            for r in rows
        ]
    finally:
        conn.close()


def latest_compaction(
    session_id: str, *, hidden_ids: Optional[set[str]] = None
) -> Optional[Message]:
    hidden = hidden_ids or set()
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM session_messages WHERE session_id = ? AND type = 'compaction'"
            " ORDER BY seq DESC",
            (session_id,),
        ).fetchall()
        for row in rows:
            if row["id"] in hidden:
                continue
            return Message(
                id=row["id"], session_id=row["session_id"], type=row["type"],
                data=json.loads(row["data"]), seq=row["seq"], time_created=row["time_created"],
            )
        return None
    finally:
        conn.close()


def compactions_after(session_id: str, seq: int) -> list[Message]:
    """seq 之后（含）的压缩检查点；撤销到压缩点之前时用于作废摘要卡。"""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM session_messages WHERE session_id = ? AND type = 'compaction'"
            " AND seq >= ? ORDER BY seq",
            (session_id, int(seq)),
        ).fetchall()
        return [
            Message(
                id=r["id"], session_id=r["session_id"], type=r["type"],
                data=json.loads(r["data"]), seq=r["seq"], time_created=r["time_created"],
            )
            for r in rows
        ]
    finally:
        conn.close()


def _part_from_row(row: sqlite3.Row) -> Part:
    return Part(
        id=row["id"],
        session_id=row["session_id"],
        message_id=row["message_id"],
        type=row["type"],
        ordinal=int(row["ordinal"] or 0),
        data=json.loads(row["data"]),
        time_created=int(row["time_created"]),
        time_updated=row["time_updated"],
    )


def _next_part_ordinal(conn: Any, session_id: str, message_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(ordinal), -1) + 1 AS n FROM message_parts"
        " WHERE session_id = ? AND message_id = ?",
        (session_id, message_id),
    ).fetchone()
    return int(row["n"])


def find_tool_part(session_id: str, message_id: str, tool_call_id: str) -> Optional[Part]:
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM message_parts WHERE session_id = ? AND message_id = ?"
            " AND type = 'tool' ORDER BY ordinal, time_created, id",
            (session_id, message_id),
        ).fetchall()
        for r in rows:
            data = json.loads(r["data"])
            if str(data.get("tool_call_id") or "") == str(tool_call_id):
                return _part_from_row(r)
        return None
    finally:
        conn.close()


def append_part(session_id: str, message_id: str, part_type: str, data: dict[str, Any]) -> Part:
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        pid = new_id("prt_")
        now = int(time.time() * 1000)
        ordinal = _next_part_ordinal(conn, session_id, message_id)
        conn.execute(
            "INSERT INTO message_parts (id, session_id, message_id, type, ordinal, data, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (pid, session_id, message_id, part_type, ordinal,
             json.dumps(data, ensure_ascii=False), now, now),
        )
        conn.commit()
        return Part(
            id=pid, session_id=session_id, message_id=message_id, type=part_type,
            ordinal=ordinal, data=data, time_created=now, time_updated=now,
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def upsert_part(
    session_id: str,
    message_id: str,
    part_id: str,
    part_type: str,
    data: dict[str, Any],
    *,
    ordinal: Optional[int] = None,
    time_created: Optional[int] = None,
) -> Part:
    """按稳定 part id 幂等写入（v2 projector 用）。"""
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = int(time.time() * 1000)
        row = conn.execute(
            "SELECT * FROM message_parts WHERE session_id = ? AND id = ?",
            (session_id, part_id),
        ).fetchone()
        if row is not None:
            conn.execute(
                "UPDATE message_parts SET type = ?, data = ?, time_updated = ?"
                " WHERE session_id = ? AND id = ?",
                (part_type, json.dumps(data, ensure_ascii=False), now, session_id, part_id),
            )
            conn.commit()
            return Part(
                id=row["id"], session_id=row["session_id"],
                message_id=row["message_id"], type=part_type,
                ordinal=int(row["ordinal"] or 0), data=data,
                time_created=int(row["time_created"]), time_updated=now,
            )
        final_ordinal = (
            int(ordinal) if ordinal is not None
            else _next_part_ordinal(conn, session_id, message_id)
        )
        created = int(time_created) if time_created is not None else now
        conn.execute(
            "INSERT INTO message_parts (id, session_id, message_id, type, ordinal, data, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (part_id, session_id, message_id, part_type, final_ordinal,
             json.dumps(data, ensure_ascii=False), created, now),
        )
        conn.commit()
        return Part(
            id=part_id, session_id=session_id, message_id=message_id, type=part_type,
            ordinal=final_ordinal, data=data, time_created=created, time_updated=now,
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_parts(message_id: str) -> list[Part]:
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM message_parts WHERE message_id = ?"
            " ORDER BY ordinal, time_created, id",
            (message_id,),
        ).fetchall()
        return [_part_from_row(r) for r in rows]
    finally:
        conn.close()


def list_parts_for_messages(message_ids: list[str]) -> dict[str, list[Part]]:
    """按消息批量加载 parts（保持每消息内 ordinal 排序）。

    分批查询：message_id 集合可能超过 SQLite 变量上限，按 _SQLITE_MAX_VARS 分片，
    避免长会话加载历史时报 too many SQL variables。
    """
    if not message_ids:
        return {}
    conn = _get_db()
    try:
        out: dict[str, list[Part]] = {}
        for i in range(0, len(message_ids), _SQLITE_MAX_VARS):
            batch = message_ids[i:i + _SQLITE_MAX_VARS]
            placeholders = ",".join("?" * len(batch))
            rows = conn.execute(
                f"SELECT * FROM message_parts WHERE message_id IN ({placeholders})"
                " ORDER BY message_id, ordinal, time_created, id",
                batch,
            ).fetchall()
            for r in rows:
                out.setdefault(r["message_id"], []).append(_part_from_row(r))
        return out
    finally:
        conn.close()


def update_part(session_id: str, part_id: str, data: dict[str, Any]) -> Optional[Part]:
    """就地更新一条 part 的 data（如 tool 从 running → completed）。"""
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM message_parts WHERE session_id = ? AND id = ?",
            (session_id, part_id),
        ).fetchone()
        if not row:
            return None
        now = int(time.time() * 1000)
        conn.execute(
            "UPDATE message_parts SET data = ?, time_updated = ? WHERE session_id = ? AND id = ?",
            (json.dumps(data, ensure_ascii=False), now, session_id, part_id),
        )
        conn.commit()
        return Part(
            id=row["id"], session_id=row["session_id"], message_id=row["message_id"],
            type=row["type"], ordinal=int(row["ordinal"] or 0), data=data,
            time_created=int(row["time_created"]), time_updated=now,
        )
    finally:
        conn.close()


def delete_message(session_id: str, message_id: str) -> bool:
    """删除指定会话中的一条消息（对齐旧 delete_message 端点语义）。"""
    conn = _get_db()
    try:
        cur = conn.execute(
            "DELETE FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        )
        conn.execute("DELETE FROM message_parts WHERE session_id = ? AND message_id = ?",
                     (session_id, message_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def revert_to_message(session_id: str, message_id: str) -> int:
    """撤销到指定消息（对齐 opencode revert.ts）。

    删除该消息之后的所有消息及其 message_parts；若纪元水位越过撤销点则回滚，
    避免已被撤销的消息重新进入模型视角。

    Returns:
        deleted 的消息条数。
    """
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT seq FROM session_messages WHERE session_id = ? AND id = ?",
            (session_id, message_id),
        ).fetchone()
        if not row:
            raise MessageNotFound(message_id)
        target_seq = int(row["seq"])

        doomed = conn.execute(
            "SELECT id FROM session_messages WHERE session_id = ? AND seq > ?",
            (session_id, target_seq),
        ).fetchall()
        ids = [d["id"] for d in doomed]
        if ids:
            # 分批删除，避免 message_id 集合超过 SQLite 变量上限
            for i in range(0, len(ids), _SQLITE_MAX_VARS):
                batch = ids[i:i + _SQLITE_MAX_VARS]
                placeholders = ",".join("?" * len(batch))
                conn.execute(
                    f"DELETE FROM message_parts WHERE session_id = ? AND message_id IN ({placeholders})",
                    [session_id, *batch],
                )
            conn.execute(
                "DELETE FROM session_messages WHERE session_id = ? AND seq > ?",
                (session_id, target_seq),
            )

        # 回滚上下文纪元水位：baseline_seq 不得超过撤销后剩余的最新 compaction
        # 消息（无则归 0），保证被保留的历史仍对模型可见。
        rem_comp = conn.execute(
            "SELECT MAX(seq) AS n FROM session_messages"
            " WHERE session_id = ? AND type = 'compaction' AND seq <= ?",
            (session_id, target_seq),
        ).fetchone()
        new_base = int(rem_comp["n"]) if rem_comp and rem_comp["n"] is not None else 0
        epoch = conn.execute(
            "SELECT baseline_seq FROM session_context_epoch WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if epoch and int(epoch["baseline_seq"]) > new_base:
            conn.execute(
                "UPDATE session_context_epoch SET baseline_seq = ?, time_updated = ? WHERE session_id = ?",
                (new_base, int(time.time() * 1000), session_id),
            )
        now = int(time.time() * 1000)
        conn.execute("UPDATE sessions SET time_updated = ? WHERE id = ?", (now, session_id))
        conn.commit()
        return len(ids)
    finally:
        conn.close()


# ── 上下文纪元 ────────────────────────────────────────────────────────────

def get_epoch(session_id: str) -> Optional[ContextEpoch]:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM session_context_epoch WHERE session_id = ?", (session_id,)
        ).fetchone()
        if not row:
            return None
        return ContextEpoch(
            session_id=row["session_id"], baseline=row["baseline"],
            baseline_seq=row["baseline_seq"], snapshot=json.loads(row["snapshot"]),
        )
    finally:
        conn.close()


def upsert_epoch(session_id: str, baseline: str, baseline_seq: int, snapshot: dict[str, Any]) -> None:
    now = int(time.time() * 1000)
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO session_context_epoch (session_id, baseline, baseline_seq, snapshot, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET baseline=excluded.baseline,"
            " baseline_seq=excluded.baseline_seq, snapshot=excluded.snapshot, time_updated=excluded.time_updated",
            (session_id, baseline, baseline_seq, json.dumps(snapshot, ensure_ascii=False), now, now),
        )
        conn.commit()
    finally:
        conn.close()


# ── 输入队列（steer / queue）─────────────────────────────────────────────

def admit_input(session_id: str, prompt: dict[str, Any], delivery: str = "steer",
                input_id: Optional[str] = None) -> str:
    """投递输入：入队并返回 input id（对齐 opencode SessionInput.admit）。

    `admitted_seq` 是**入队票号**，在单条 INSERT 内原子计算，用于队列排序。
    票号取 session_messages.seq 与既有 session_inputs.admitted_seq 的共同上界 +1 —— 必须
    同时看两张表：只看 messages 会让「同一轮内连续投递的多条任务」拿到**同一个票号**
    （两条消息之间没有新 seq），LIFO 顺序退化成未定义的 rowid 顺序（实测按 FIFO 出队）。
    `input_id` 传入时按 (session_id, id) 主键幂等 —— 同一 client_msg_id 重复投递
    不会产生第二条待处理任务（前端重试/双击的安全网；主键冲突由 service 捕获回读）。
    """
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        iid = input_id or new_id("in_")
        now = int(time.time() * 1000)
        item_type = str(prompt.get("type") or "user")
        conn.execute(
            "INSERT INTO session_inputs (id, session_id, prompt, type, status, delivery, admitted_seq, time_created)"
            " VALUES (?,?,?,?, 'pending', ?,("
            "  SELECT COALESCE(MAX(v), 0) + 1 FROM ("
            "    SELECT COALESCE(MAX(seq), 0) AS v FROM session_messages WHERE session_id = ?"
            "    UNION ALL"
            "    SELECT COALESCE(MAX(admitted_seq), 0) AS v FROM session_inputs WHERE session_id = ?"
            "  )"
            "),?)",
            (iid, session_id, json.dumps(prompt, ensure_ascii=False), item_type, delivery,
             session_id, session_id, now),
        )
        conn.commit()
        return iid
    finally:
        conn.close()


def promote_next(session_id: str) -> Optional[dict[str, Any]]:
    """原子提升下一条待执行输入（steer 优先于 queue），返回其 prompt。"""
    conn = _get_db()
    try:
        # SELECT + UPDATE 必须在同一写事务内：并发 drain 不能取到同一条。
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM session_inputs WHERE session_id = ? AND status = 'pending'"
            " ORDER BY (delivery = 'steer') DESC, admitted_seq ASC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            conn.commit()
            return None
        now = int(time.time() * 1000)
        conn.execute(
            "UPDATE session_inputs SET promoted_seq = ?, status = 'delivered', time_delivered = ?"
            " WHERE session_id = ? AND id = ? AND status = 'pending'",
            (row["admitted_seq"], now, session_id, row["id"]),
        )
        conn.commit()
        return {
            "id": row["id"],
            "prompt": json.loads(row["prompt"]),
            "delivery": row["delivery"],
            "type": row["type"],
            "status": "delivered",
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_inputs(session_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """列出待执行输入，按「将要执行的顺序」返回（steer 优先、最新在前）。"""
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT id, prompt, delivery, type, status, admitted_seq, time_created FROM session_inputs"
            " WHERE session_id = ? AND status = 'pending'"
            " ORDER BY (delivery = 'steer') DESC, admitted_seq DESC LIMIT ?",
            (session_id, int(limit)),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "prompt": json.loads(r["prompt"]),
                "delivery": r["delivery"],
                "type": r["type"],
                "status": r["status"],
                "enqueued_at": int(r["time_created"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def remove_input(session_id: str, input_id: str) -> bool:
    """移除一条待执行输入（用户在待处理面板里删掉自己排队的任务）。"""
    conn = _get_db()
    try:
        cur = conn.execute("DELETE FROM session_inputs WHERE session_id = ? AND id = ?",
                           (session_id, input_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def cancel_input(session_id: str, input_id: str) -> bool:
    """v2：取消 inbox 项（保留行与状态，供事件审计）。"""
    conn = _get_db()
    try:
        cur = conn.execute(
            "UPDATE session_inputs SET status = 'cancelled'"
            " WHERE session_id = ? AND id = ? AND status = 'pending'",
            (session_id, input_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_inbox(session_id: str, *, include_resolved: bool = False) -> list[dict[str, Any]]:
    """v2：列出 inbox 项（默认只返回 pending）。"""
    conn = _get_db()
    try:
        sql = "SELECT * FROM session_inputs WHERE session_id = ?"
        params: list[Any] = [session_id]
        if not include_resolved:
            sql += " AND status = 'pending'"
        sql += " ORDER BY (delivery = 'steer') DESC, admitted_seq DESC"
        rows = conn.execute(sql, params).fetchall()
        return [
            {
                "id": r["id"],
                "session_id": r["session_id"],
                "type": r["type"],
                "status": r["status"],
                "delivery": r["delivery"],
                "prompt": json.loads(r["prompt"]),
                "admitted_seq": int(r["admitted_seq"]),
                "promoted_seq": int(r["promoted_seq"]) if r["promoted_seq"] is not None else None,
                "time_created": int(r["time_created"]),
                "time_delivered": int(r["time_delivered"]) if r["time_delivered"] is not None else None,
            }
            for r in rows
        ]
    finally:
        conn.close()


def get_input(session_id: str, input_id: str) -> Optional[dict[str, Any]]:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM session_inputs WHERE session_id = ? AND id = ?",
            (session_id, input_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "type": row["type"],
            "status": row["status"],
            "delivery": row["delivery"],
            "prompt": json.loads(row["prompt"]),
            "admitted_seq": int(row["admitted_seq"]),
            "promoted_seq": int(row["promoted_seq"]) if row["promoted_seq"] is not None else None,
            "time_created": int(row["time_created"]),
            "time_delivered": int(row["time_delivered"]) if row["time_delivered"] is not None else None,
        }
    finally:
        conn.close()


def update_input_delivery(session_id: str, input_id: str, delivery: str) -> bool:
    if delivery not in ("steer", "queue"):
        raise ValueError("invalid delivery")
    conn = _get_db()
    try:
        cur = conn.execute(
            "UPDATE session_inputs SET delivery = ?"
            " WHERE session_id = ? AND id = ? AND status = 'pending'",
            (delivery, session_id, input_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def count_pending(session_id: str) -> int:
    """当前会话队列中未执行的输入数（对齐 opencode queue depth）。"""
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM session_inputs WHERE session_id = ? AND status = 'pending'",
            (session_id,),
        ).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def clear_inputs(session_id: str) -> int:
    """清除该会话全部未执行/已入队输入（revert 撤销后防止内容复活）。"""
    conn = _get_db()
    try:
        cur = conn.execute("DELETE FROM session_inputs WHERE session_id = ?", (session_id,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ── v2：权限 / 表单 ────────────────────────────────────────────────────────

def _json_load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value) if isinstance(value, str) else value
    except Exception:
        return default


def _permission_from_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "action": row["action"],
        "resources": _json_load(row["resources"], []),
        "save": _json_load(row["save"], []),
        "metadata": _json_load(row["metadata"], {}),
        "source": _json_load(row["source"], None),
        "message": row["message"],
        "status": row["status"],
        "reply": row["reply"],
        "time_created": int(row["time_created"]),
        "time_resolved": int(row["time_resolved"]) if row["time_resolved"] is not None else None,
    }


def create_permission(
    session_id: str,
    request_id: str,
    action: str,
    resources: list[str],
    *,
    save: Optional[list[str]] = None,
    metadata: Optional[dict[str, Any]] = None,
    source: Optional[dict[str, Any]] = None,
    message: Optional[str] = None,
) -> dict[str, Any]:
    conn = _get_db()
    try:
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO session_permissions"
            " (id, session_id, action, resources, save, metadata, source, message, status, time_created)"
            " VALUES (?,?,?,?,?,?,?,?, 'pending', ?)"
            " ON CONFLICT(id) DO UPDATE SET"
            " action=excluded.action, resources=excluded.resources, save=excluded.save,"
            " metadata=excluded.metadata, source=excluded.source, message=excluded.message",
            (
                request_id, session_id, action,
                json.dumps(resources, ensure_ascii=False),
                json.dumps(save or [], ensure_ascii=False),
                json.dumps(metadata or {}, ensure_ascii=False),
                json.dumps(source, ensure_ascii=False) if source is not None else None,
                message, now,
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM session_permissions WHERE id = ? AND session_id = ?",
            (request_id, session_id),
        ).fetchone()
        return _permission_from_row(row)
    finally:
        conn.close()


def list_permissions(session_id: str, *, status: Optional[str] = "pending") -> list[dict[str, Any]]:
    conn = _get_db()
    try:
        sql = "SELECT * FROM session_permissions WHERE session_id = ?"
        params: list[Any] = [session_id]
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY time_created ASC"
        return [_permission_from_row(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def reply_permission(session_id: str, request_id: str, reply: str) -> bool:
    conn = _get_db()
    try:
        cur = conn.execute(
            "UPDATE session_permissions SET status = 'replied', reply = ?, time_resolved = ?"
            " WHERE session_id = ? AND id = ? AND status = 'pending'",
            (reply, int(time.time() * 1000), session_id, request_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def save_permission_rule(user_id: str, action: str, resource: str, effect: str = "allow") -> None:
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO session_permission_saved (id, user_id, action, resource, effect, time_created)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT(user_id, action, resource) DO UPDATE SET"
            " effect=excluded.effect, time_created=excluded.time_created",
            (new_id("psp_"), user_id, action, resource, effect, int(time.time() * 1000)),
        )
        conn.commit()
    finally:
        conn.close()


def list_saved_permissions(user_id: str) -> list[dict[str, Any]]:
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM session_permission_saved WHERE user_id = ? ORDER BY time_created",
            (user_id,),
        ).fetchall()
        return [
            {
                "id": r["id"], "user_id": r["user_id"], "action": r["action"],
                "resource": r["resource"], "effect": r["effect"],
                "time_created": int(r["time_created"]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def _form_from_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "session_id": row["session_id"],
        "title": row["title"],
        "fields": _json_load(row["fields"], []),
        "state": row["state"],
        "response": _json_load(row["response"], {}),
        "revision": int(row["revision"] or 0),
        "time_created": int(row["time_created"]),
        "time_updated": int(row["time_updated"]),
    }


def create_form(
    session_id: str,
    form_id: str,
    fields: list[dict[str, Any]],
    *,
    title: str = "",
) -> dict[str, Any]:
    conn = _get_db()
    try:
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO session_forms (id, session_id, title, fields, state, response, time_created, time_updated)"
            " VALUES (?,?,?,?, 'pending', '{}', ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET"
            " title=excluded.title, fields=excluded.fields, time_updated=excluded.time_updated",
            (form_id, session_id, title, json.dumps(fields, ensure_ascii=False), now, now),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM session_forms WHERE id = ? AND session_id = ?",
            (form_id, session_id),
        ).fetchone()
        return _form_from_row(row)
    finally:
        conn.close()


def get_form(session_id: str, form_id: str) -> Optional[dict[str, Any]]:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT * FROM session_forms WHERE session_id = ? AND id = ?",
            (session_id, form_id),
        ).fetchone()
        return _form_from_row(row) if row is not None else None
    finally:
        conn.close()


def list_forms(session_id: str, *, state: Optional[str] = None) -> list[dict[str, Any]]:
    conn = _get_db()
    try:
        sql = "SELECT * FROM session_forms WHERE session_id = ?"
        params: list[Any] = [session_id]
        if state:
            sql += " AND state = ?"
            params.append(state)
        sql += " ORDER BY time_created ASC"
        return [_form_from_row(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


def reply_form(
    session_id: str,
    form_id: str,
    response: dict[str, Any],
    *,
    expected_revision: Optional[int] = None,
) -> bool:
    conn = _get_db()
    try:
        sql = (
            "UPDATE session_forms SET state = 'replied', response = ?,"
            " revision = revision + 1, time_updated = ?"
            " WHERE session_id = ? AND id = ? AND state = 'pending'"
        )
        params: list[Any] = [
            json.dumps(response, ensure_ascii=False),
            int(time.time() * 1000),
            session_id,
            form_id,
        ]
        if expected_revision is not None:
            sql += " AND revision = ?"
            params.append(int(expected_revision))
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def cancel_form(
    session_id: str,
    form_id: str,
    *,
    expected_revision: Optional[int] = None,
) -> bool:
    conn = _get_db()
    try:
        sql = (
            "UPDATE session_forms SET state = 'cancelled', revision = revision + 1,"
            " time_updated = ?"
            " WHERE session_id = ? AND id = ? AND state = 'pending'"
        )
        params: list[Any] = [int(time.time() * 1000), session_id, form_id]
        if expected_revision is not None:
            sql += " AND revision = ?"
            params.append(int(expected_revision))
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def cancel_pending_forms(session_id: str) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    for form in list_forms(session_id, state="pending"):
        if not cancel_form(
            session_id, form["id"], expected_revision=int(form.get("revision", 0))
        ):
            continue
        row = get_form(session_id, form["id"])
        if row is not None:
            updated.append(row)
    return updated

# ── v2：durable event outbox ────────────────────────────────────────────────

def append_event(
    event_id: str,
    aggregate_id: str,
    event_type: str,
    data: dict[str, Any],
    created: int,
) -> int:
    """原子追加 durable 事件并返回会话内 seq。"""
    conn = _get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM event_outbox WHERE aggregate_id = ?",
            (aggregate_id,),
        ).fetchone()
        seq = int(row["n"])
        conn.execute(
            "INSERT INTO event_outbox (id, aggregate_id, seq, type, data, created)"
            " VALUES (?,?,?,?,?,?)",
            (event_id, aggregate_id, seq, event_type, json.dumps(data, ensure_ascii=False), created),
        )
        conn.commit()
        return seq
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_events(aggregate_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
    conn = _get_db()
    try:
        rows = conn.execute(
            "SELECT * FROM event_outbox WHERE aggregate_id = ? AND seq > ?"
            " ORDER BY seq LIMIT ?",
            (aggregate_id, int(after_seq), int(limit)),
        ).fetchall()
        return [
            {
                "id": r["id"], "aggregate_id": r["aggregate_id"], "seq": int(r["seq"]),
                "type": r["type"], "data": json.loads(r["data"]),
                "created": int(r["created"]),
            }
            for r in rows
        ]
    finally:
        conn.close()

# ── v2：会话轮次快照（持久化）────────────────────────────────────────────

def save_snapshot(session_id: str, message_id: str, descriptor: dict[str, Any]) -> None:
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO session_snapshots (session_id, message_id, descriptor, time_created)"
            " VALUES (?,?,?,?)"
            " ON CONFLICT(session_id, message_id) DO UPDATE SET"
            " descriptor=excluded.descriptor, time_created=excluded.time_created",
            (
                session_id,
                message_id,
                json.dumps(descriptor, ensure_ascii=False),
                int(time.time() * 1000),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_snapshot(session_id: str, message_id: str) -> Optional[dict[str, Any]]:
    conn = _get_db()
    try:
        row = conn.execute(
            "SELECT descriptor FROM session_snapshots WHERE session_id = ? AND message_id = ?",
            (session_id, message_id),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["descriptor"])
    finally:
        conn.close()


# ── v2：会话计划 / todo 快照（持久化）───────────────────────────────────────

def save_plan(
    session_id: str,
    plan_id: str,
    revision: int,
    steps: list[dict[str, Any]],
    tier: str | None = None,
) -> bool:
    conn = _get_db()
    now = int(time.time() * 1000)
    try:
        if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is None:
            return False
        cur = conn.execute(
            "INSERT INTO session_plans"
            " (session_id, plan_id, revision, tier, steps, time_created, time_updated)"
            " VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(session_id, plan_id) DO UPDATE SET"
            " revision=excluded.revision, tier=excluded.tier, steps=excluded.steps,"
            " time_updated=excluded.time_updated"
            " WHERE excluded.revision > session_plans.revision",
            (
                session_id,
                plan_id,
                int(revision),
                tier or None,
                json.dumps(steps, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        return cur.rowcount > 0
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_plan(session_id: str, plan_id: str | None = None) -> Optional[dict[str, Any]]:
    conn = _get_db()
    try:
        if plan_id:
            row = conn.execute(
                "SELECT plan_id, revision, tier, steps FROM session_plans"
                " WHERE session_id = ? AND plan_id = ?",
                (session_id, plan_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT plan_id, revision, tier, steps FROM session_plans"
                " WHERE session_id = ? ORDER BY revision DESC, time_updated DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "session_id": session_id,
            "plan_id": row["plan_id"],
            "revision": int(row["revision"]),
            "tier": row["tier"],
            "steps": json.loads(row["steps"]),
        }
    finally:
        conn.close()
