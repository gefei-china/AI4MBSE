# -*- coding: utf-8 -*-
"""P1-4 工具结果 offload（Tier1：大响应落库 + 引用 + 按需重读）—— 2026-10-02。

评估报告 §2.1 P1：此前模型侧工具结果 `_TOOL_MODEL_CAP=3000` **纯截断，剪掉即丢失**；
且 execute.py 工具循环**根本没有模型侧封顶**（全量回填，长结果被每轮重发）。

本模块提供单一真源 `model_side_content`：>cap 的工具结果全文落库 `tool_result_offloads` 表，
回填给模型的换成**引用块**（头部摘要 + offload id + 重读指引），模型可调用
`tool_result_fetch`（进程内直通，读类无副作用）按 id 取回全文——可寻址召回，非破坏性。

纪律：
· stream / execute 两条路径共用本 helper（此前各写一份截断逻辑 → execute 漏封顶正是漂移后果）；
· offload 自身故障不阻断主链路（回退为旧式截断 + 留痕）；
· 弱相关 hint 等路径特有叠加由调用方负责，本模块只管 result 字段的封顶/offload。
"""
import json

#: 引用块头部摘要长度（字符）——足够模型判断"值不值得重读"
_HEAD_CHARS = 600


def save_offload(tool_name: str, content: str, conversation_id: int = 0) -> int:
    """全文落库，返回 offload id。失败抛异常（调用方回退截断）。"""
    from database import db_conn
    with db_conn() as conn:
        cur = conn.execute(
            "INSERT INTO tool_result_offloads (conversation_id, tool_name, content) VALUES (?,?,?)",
            (int(conversation_id or 0), tool_name or "", content))
        conn.commit()
        return int(cur.lastrowid)


def fetch_offload(offload_id: int, conversation_id: int = None) -> str:
    """按 id 取回全文；不存在返回空串。

    `conversation_id` 给了就**限本会话**（`conversation_id=0` 视为未归属、一并放行）。
    2026-11-29 修复（ocr scan high）：原实现只按主键取内容，而 offload id 是自增整数、
    且模型可以通过 `tool_result_fetch` 的 `id` 参数任意指定 ⇒ 换个会话按顺序枚举
    就能读到别人的工具结果（正文常是记忆/附件/技能全文）。调用方（tools.py）现在会传当前会话。
    """
    if not offload_id or int(offload_id) <= 0:
        return ""
    from database import get_db
    conn = get_db()
    try:
        if conversation_id is None:
            row = conn.execute(
                "SELECT content FROM tool_result_offloads WHERE id=?",
                (int(offload_id),)).fetchone()
        else:
            row = conn.execute(
                "SELECT content FROM tool_result_offloads WHERE id=? "
                "AND (conversation_id=? OR COALESCE(conversation_id,0)=0)",
                (int(offload_id), int(conversation_id))).fetchone()
        return (row["content"] or "") if row else ""
    finally:
        conn.close()


def offload_exists(offload_id: int, conversation_id: int = None) -> bool:
    """该编号**是否有行**（与"内容是否为空"分开）。

    为什么单独一个函数（2026-10-30）：`fetch_offload` 返回空串时无法区分
    「编号不存在」与「行在但内容为空」，而这两者对模型意味着完全不同的下一步 ——
    前者要"别再猜编号、重新调用工具"，后者要"这就是空结果、照此继续"。
    把判据摊成两个函数，比让调用方靠 `if _off` 猜要诚实。
    """
    if not offload_id or int(offload_id) <= 0:
        return False
    from database import db_conn
    try:
        with db_conn() as conn:
            if conversation_id is None:
                return conn.execute(
                    "SELECT 1 FROM tool_result_offloads WHERE id=?", (int(offload_id),)
                ).fetchone() is not None
            return conn.execute(
                "SELECT 1 FROM tool_result_offloads WHERE id=? "
                "AND (conversation_id=? OR COALESCE(conversation_id,0)=0)",
                (int(offload_id), int(conversation_id))
            ).fetchone() is not None
    except Exception:            # noqa: BLE001  表缺失/库异常 ⇒ 保守判"不知道有"，不阻断
        return False


def save_offload_by_key(tool_name: str, content: str, conversation_id: int = 0,
                        key: str = "") -> int:
    """**幂等**落库：同 (conversation_id, tool_name, key) 已存在则复用其 id。

    为什么需要（2026-10-08 实测）：skill 正文在一次会话里会被**反复注入**
    （多轮对话每轮都装配技能块）⇒ 同一份正文会重复落库几十行，
    既浪费存储，也让"取回哪个 id"变得不确定。

    实现要点：**不加列**——key 复用 `tool_name` 前缀拼进参数，
    靠 `content` 的哈希做等值判断（避免依赖 sqlite 的 hash 函数）。
    """
    key = key or ""
    marker = f"{tool_name}#{key}" if key else tool_name
    existing = fetch_offload_by_key(conversation_id, tool_name, content, key)
    if existing:
        return existing                 # 查重失败时返回 0 → 退化为「每次新建」，不阻断
    return save_offload(marker, content, conversation_id)


def fetch_offload_by_key(conversation_id: int, tool_name: str, content: str,
                         key: str = "") -> int:
    """按 key 查已存在的 offload id；没有则返回 0。与 save_offload_by_key 配对使用。"""
    marker = f"{tool_name}#{key}" if key else tool_name
    try:
        from database import get_db
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT id FROM tool_result_offloads "
                "WHERE conversation_id=? AND tool_name=? AND content=? "
                "ORDER BY id DESC LIMIT 1",
                (int(conversation_id or 0), marker, content)).fetchone()
            return int(row["id"]) if row else 0
        finally:
            conn.close()
    except Exception:
        return 0


def build_reference_block(offload_id: int, tool_name: str, full_len: int, full_text: str) -> str:
    """引用块：头部摘要（可判断是否值得重读）+ offload 编号 + 重读指引。"""
    head = (full_text or "")[:_HEAD_CHARS]
    return (
        f"[工具结果已 offload #{offload_id}（原 {full_len} 字符，工具 {tool_name}）]\n"
        f"头部摘要：\n{head}\n…\n"
        f"（如需完整内容，请调用工具 tool_result_fetch，参数 {{\"id\": {offload_id}}}）"
    )


def model_side_content(tool_name: str, result: dict, conversation_id: int = 0,
                       cap: int = 8000) -> tuple:
    """构造回填给模型的 tool 消息 content（stream/execute 两路径唯一真源）。

    返回 (content_dict, offloaded_bool)：
    · ≤cap      → 全量（与旧行为一致）
    · >cap      → 全文落库 + 引用块 + 重读指引（offloaded=True，调用方须注入
                  tool_result_fetch 工具定义与白名单）
    · offload 故障 → 回退旧式截断（不阻断主链路）
    """
    content = {"ok": bool(result.get("ok"))}
    full = str(result.get("result") or "")
    if len(full) <= cap:
        content["result"] = full
        return content, False
    # ★ 2026-11-13（#56 端到端实证）：**offload 自循环熔断**。
    #   `tool_result_fetch` 是"把已 offload 的全文取回来"的通道，它的返回值**本身**
    #   常常超 cap（实测取回 20000 字符）⇒ 若对它再做一次 offload：
    #       fetch → 结果超 cap → 再次 offload 成新 id → 提示模型再 fetch → …
    #   ⇒ **自我喂养的无限循环**。实测一轮里 fetch 被调 30 次、offload 表连涨 30 行，
    #   每轮耗时 1 秒、token 与落库双爆。
    #   熔断：`tool_result_fetch` 的结果**永不 offload**（它已是终态全文）。
    #   代价：一次最多给模型 20000 字符（调用侧已按 20000 截断），可接受。
    if tool_name == "tool_result_fetch":
        content["result"] = full
        content["truncated"] = False
        content["note"] = "（offload 重读通道：已返回完整内容，不再二次 offload）"
        return content, False
    try:
        oid = save_offload(tool_name, full, conversation_id)
        content["result"] = build_reference_block(oid, tool_name, len(full), full)
        content["truncated"] = True
        content["note"] = (f"工具结果过长（原 {len(full)} 字符）已 offload 为 #{oid}；"
                           f"如需完整内容请调用 tool_result_fetch（参数 id={oid}）")
        return content, True
    except Exception:
        content["result"] = full[:cap]
        content["truncated"] = True
        content["note"] = "工具结果过长已截断，请基于以上内容作答"
        return content, False


#: tool_result_fetch 的 OpenAI function 定义（offload 发生时动态注入 tools_def）
TOOL_FETCH_DEF = {
    "type": "function",
    "function": {
        "name": "tool_result_fetch",
        "description": "读取此前被 offload 的完整工具结果（当某条工具结果提示已 offload 且需要全文时使用）",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "integer", "description": "offload 编号（见结果提示）"}},
            "required": ["id"],
        },
    },
}


def ensure_fetch_tool(tools_def: list, whitelist=None) -> None:
    """offload 发生后调用：把 tool_result_fetch 注入本轮 tools_def（幂等）并放行白名单。

    · tools_def 为 None/空（纯问答）时跳过注入但**仍放行白名单**——引用块文本已引导模型调用；
    · whitelist 为 None 表示未启用最小权限（无需放行动作）。
    """
    if whitelist and "tool_result_fetch" not in whitelist:
        whitelist.append("tool_result_fetch")
    if tools_def and not any(
            (t.get("function") or {}).get("name") == "tool_result_fetch" for t in tools_def):
        tools_def.append(json.loads(json.dumps(TOOL_FETCH_DEF)))  # 深拷贝防调用方复用污染


def cleanup_expired(days: int = 30) -> int:
    """TTL 清理：删 created_at 早于 now-days 的 offload 行（main.py lifespan 启动钩子搭车调用）。

    ⚠️ SQLite 时间修饰符**不能带空格**：`'-30 days'` ✓ / `'- 30 days'` ✗（返回 NULL，
    2026-09-30 在 MEMORY 登记过同族坑——counts 恒 0 被误读成"没调用"）。

    ★ 2026-11-11：改为**先归档、再删**。此前是裸 `DELETE`，被删的工具结果永久消失；
    而 `core/memory_dream.py` 的离线对账要靠 L1 流水当证据 —— 删掉即等于把
    自愈抓手丢进黑洞。现在删除前把整行复制进 `transcript_archive`（`restore()` 可还原），
    行数、时机、阈值、调用点全部不变。
    归档失败 ⇒ 该批**不删**（宁可留着膨胀，也不丢证据），并回退到旧的直接删除语义？
    ——不：直接删除会重演丢证据。故失败时**一行都不删**，把原因打进返回值所在日志。
    """
    from database import db_conn
    import logging
    _log = logging.getLogger(__name__)
    with db_conn() as conn:
        try:
            from core.memory_retention import archive_then_delete_expired as _arch
        except Exception as exc:  # noqa: BLE001
            # 归档模块不可用（老库/夹具）⇒ **本轮不删**。
            # 2026-11-29 修复（ocr scan critical）：原实现此处只打一行 warning 就落到裸
            # DELETE —— 那正是本函数 2026-11-11 改造要消除的「丢证据」行为。
            _log.warning("offload TTL 归档模块不可用，本轮跳过清理（不裸删）：%s: %s",
                         type(exc).__name__, exc)
            return 0
        try:
            r = _arch(conn, table="tool_result_offloads", days=int(days))
        except Exception as exc:  # noqa: BLE001
            _log.warning("offload TTL 归档执行异常，本轮一行都不删：%s: %s",
                         type(exc).__name__, exc)
            return 0
        if r.get("ok"):
            return int(r.get("removed") or 0)
        # 归档没成功（SCAN_FAILED / FAILED_NO_DELETE 等）⇒ 一行都不删，把原因打进日志。
        _log.warning("offload TTL 归档未成功（%s），本轮一行都不删，避免无归档副本的永久丢失",
                     r.get("reason"))
        return 0


def cleanup_conversation(conversation_id: int, conn=None) -> int:
    """会话删除级联：清该会话的全部 offload（routers/conversations.py delete 端点调用）。

    ★ 2026-11-02（实测每次删除卡 30+ 秒的真因）：调用方（delete 端点）已在**请求连接**上
    执行了 DELETE（事务未提交、持有写锁），本函数原先又开**第二条连接**执行 DELETE
    ⇒ 自己等自己的锁，白等满 busy_timeout=30s 才以异常收场 —— 端点里 `except: pass`
    把超时吞掉，表面"删除成功"，实际每次都静默挂 30 秒（前端表现就是「点删除没反应」）。
    修法：端点把请求连接传入，同连接同事务执行（随请求收尾统一 commit），不再抢锁。
    conn=None 保持旧行为（独立连接），兼容既有调用（tools/verify/verify_tool_offload.py）。
    """
    if conn is not None:
        cur = conn.execute(
            "DELETE FROM tool_result_offloads WHERE conversation_id=?", (int(conversation_id),))
        return cur.rowcount
    from database import db_conn
    with db_conn() as _c:
        cur = _c.execute(
            "DELETE FROM tool_result_offloads WHERE conversation_id=?", (int(conversation_id),))
        _c.commit()
        return cur.rowcount
