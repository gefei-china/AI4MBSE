"""P2 语义缓存：高频相似查询 embedding 命中直返（LLM 不参与）。

对齐行业 Semantic Caching：查询向量化 → 与缓存 query 向量余弦 > threshold（默认 0.95）
→ 直接返回缓存答案（100% 省 token）。仅用于纯问答类意图（chat/knowledge_qa），
不涉及工具调用/写操作；真向量不可用时自动跳过（bigram 易误命中，不做语义缓存）。
"""
import json
import logging
import math
import sqlite3

logger = logging.getLogger(__name__)

#: 「库缺 scope 列」只告警一次 —— 否则每次问答都刷一行，日志反而没人看。
_NOSCOPE_WARNED = [False]


def _warn_missing_scope():
    """老库/自建夹具表没有 scope 列时的**显式降级**。

    为什么不在缺列时退回全表比对：那等于**把刚修掉的跨用户泄漏又装回去** ——
    "能跑" 优先于 "隔离" 在这里是反的，宁可缓存整体不可用（只是慢，不会错）。
    为什么要告警而不是照原样 `except Exception: pass`：静默降级 = 缓存悄悄全 miss，
    表现为"语义缓存没生效"却查不出原因（本仓栽过：加列后夹具表 no such column，
    门禁全绿而功能已死）。
    """
    if not _NOSCOPE_WARNED[0]:
        _NOSCOPE_WARNED[0] = True
        logger.warning(
            "semantic_cache 缺 scope 列 ⇒ 按『缓存不可用』降级（不退回全表比对，"
            "否则跨用户泄漏会复现）。请执行一次 init_db() 让 _migrate_columns 补列。")


def cache_scope(user) -> str:
    """把请求方归一成**稳定的缓存作用域键**（纯函数，确定性）。

    2026-11-29 OCR 审查（medium/安全）配套：语义缓存必须按用户隔离。

    为什么不用 display_name：显示名可改（"王工"→"王工程师"），换了名就换域，
    等于旧缓存全部失效、且改名前后互不可见。优先用不可变的 id / username。
    为什么 None 与 "" 都归到 "u:"：匿名请求之间可以互相命中（都是公开问答，
    无私有数据），但**永远**不会命中已登录用户的域（前缀后仍有 id）。

    形态：``"u:<key>"``；无法识别身份 ⇒ ``"u:"``（匿名域）。
    """
    # sqlite3.Row / 自定义用户模型都可能有 keys()，但它们不是 dict：
    # 直接 str(user) 得到 <User object at 0x...> ⇒ 每轮都是新域、缓存永不命中。
    if isinstance(user, dict) or hasattr(user, "keys"):
        data = user if isinstance(user, dict) else dict(user)
        for k in ("id", "user_id", "uid", "username", "email"):
            v = data.get(k)
            if v not in (None, ""):
                return "u:" + str(v).strip()
        return "u:"
    if isinstance(user, (str, int)) and str(user).strip():
        return "u:" + str(user).strip()
    return "u:"


class SemanticCache:

    @staticmethod
    def get(conn, query: str, threshold: float = 0.95, scope: str = "") -> str | None:
        """命中返回缓存答案（更新 hit_count）；未命中/不可用返回 None。

        2026-11-29 OCR 审查（medium/安全）：必须按 `scope` 隔离。原实现全表比对，
        用户 B 问同一句话会拿到用户 A 的答案（含 A 的项目数据）。scope 为空 =
        匿名域，只与匿名域互相命中；已登录用户永远读不到匿名域行（反之亦然）。
        """
        owned = not conn.in_transaction
        try:
            if not query:
                return None
            _scope = str(scope or "")
            try:
                rows = conn.execute(
                    "SELECT id, query_embedding, embed_version, answer FROM semantic_cache "
                    "WHERE COALESCE(scope,'')=?", (_scope,)).fetchall()
            except sqlite3.OperationalError as e:
                if "no such column" in str(e).lower():
                    _warn_missing_scope()
                    return None
                raise
            if not rows:
                return None
            from knowledge_pipeline import Embedder
            qvec, qver = Embedder(conn).embed_with_version([query], batch_size=0)
            if qver == "bigram-tf" or not qvec:
                return None
            qvec = qvec[0]  # embed_with_version 返回外层列表，取单向量
            qn = math.sqrt(sum(x * x for x in qvec)) or 1.0
            best, best_id, best_s = None, None, 0.0
            for r in rows:
                if r["embed_version"] != qver:
                    continue
                try:
                    sv = json.loads(r["query_embedding"] or "[]")
                except Exception:
                    continue
                if not sv or len(sv) != len(qvec):
                    continue
                vn = math.sqrt(sum(x * x for x in sv)) or 1.0
                s = sum(a * b for a, b in zip(qvec, sv)) / (qn * vn)
                if s > best_s:
                    best_s, best, best_id = s, r["answer"], r["id"]
            if best is not None and best_s >= threshold:
                conn.execute(
                    "UPDATE semantic_cache SET hit_count=hit_count+1, "
                    "last_hit_at=datetime('now','localtime') WHERE id=?", (best_id,))
                if owned:
                    conn.commit()
                return best
        except Exception as e:
            # 命中失败要可见：否则缓存整体悄悄全 miss，看起来只是「没生效」。
            logger.warning("semantic_cache.get 失败（按未命中处理）: %s", e)
        return None

    @staticmethod
    def put(conn, query: str, answer: str, max_entries: int = 2000, scope: str = "") -> None:
        """写入缓存（真向量化；超上限按 id 淘汰最旧）。失败静默，不影响主流程。

        2026-11-29 OCR 审查（medium/安全）：写入必须带 `scope`，且淘汰计数也按域统计
        —— 否则一个域把缓存塞满会把别的域的条目淘汰掉（跨域互相挤占）。
        """
        owned = not conn.in_transaction
        try:
            if not query or not answer:
                return
            from knowledge_pipeline import Embedder
            qvec, qver = Embedder(conn).embed_with_version([query], batch_size=0)
            if qver == "bigram-tf" or not qvec:
                return
            _scope = str(scope or "")
            # 高频重复问题原本每次 INSERT 新行，N 份副本迅速占满 max_entries
            # 并把别的问题挤掉。同 scope + 同版本 + 同 query 覆盖已有行。
            _q = str(query)[:300]
            _old = conn.execute(
                "SELECT id FROM semantic_cache WHERE query=? AND embed_version=? "
                "AND COALESCE(scope,'')=? ORDER BY id DESC LIMIT 1",
                (_q, qver, _scope)).fetchone()
            try:
                if _old is not None:
                    _old_id = _old["id"] if hasattr(_old, "keys") else _old[0]
                    conn.execute(
                        "UPDATE semantic_cache SET query_embedding=?, answer=?, "
                        "last_hit_at=datetime('now','localtime') WHERE id=?",
                        (json.dumps(qvec[0]), str(answer)[:4000], _old_id))
                else:
                    conn.execute(
                        "INSERT INTO semantic_cache (query, query_embedding, embed_version, answer, scope) "
                        "VALUES (?,?,?,?,?)",
                        (_q, json.dumps(qvec[0]), qver, str(answer)[:4000], _scope))
            except sqlite3.OperationalError as e:
                if "no such column" in str(e).lower():
                    _warn_missing_scope()
                    return
                raise
            try:
                cnt = conn.execute(
                    "SELECT COUNT(*) c FROM semantic_cache WHERE COALESCE(scope,'')=?",
                    (_scope,)).fetchone()["c"]
                if cnt > max_entries:
                    conn.execute(
                        "DELETE FROM semantic_cache WHERE id IN "
                        "(SELECT id FROM semantic_cache WHERE COALESCE(scope,'')=? "
                        "ORDER BY id LIMIT ?)", (_scope, cnt - max_entries))
            except Exception as e:
                logger.warning("semantic_cache 淘汰失败（缓存可能超限）: %s", e)
            if owned:
                conn.commit()
        except Exception as e:
            logger.warning("semantic_cache.put 失败（按未写入处理）: %s", e)


# 便捷入口
semantic_cache = SemanticCache()
