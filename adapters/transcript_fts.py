# -*- coding: utf-8 -*-
"""流水层 FTS5 全文检索（2026-11-11，Claude 四层记忆架构对标 P0-2）。

## 为什么必须有这一层
Anthropic《The components of agent memory》把 `transcripts (a searchable event log)`
定为**唯一 ground truth**，Dreaming 的全部纠错能力都建立在"能拿流水去查笔记"上。
本仓此前 FTS5 只覆盖图谱三表（`fts_search.py`），`messages` / `tool_call_logs` /
`query_trace` 只能靠 `LIKE`——在 1.5 万行流水上既慢又无法做短语/子串检索。
缺了它，即使写了 `core/memory_dream.py` 也拿不到证据。

## 设计
- 一张虚表 `transcript_fts`：kind / ref_id UNINDEXED / title / body，
  `tokenize='trigram'`（中文子串友好，<3 字符走 LIKE 兜底）；
- 三张源表各挂 AFTER INSERT / UPDATE / DELETE 触发器，**不改任何写路径**；
  UPDATE 触发器先删旧再插新（避免既有 `knowledge_fts` 那种重复累积）；
- 长文本截断到 4000 字符：trigram 对 8000 字符工具结果建索引会显著膨胀，
  而证据检索只需要命中位置，不需要全文入索引（原文仍在 `tool_result_offloads`）；
- `ensure_transcript_fts` 幂等；`rebuild` 默认按规模决定是否全量重建。

## 不做什么
不索引 embedding / 二进制 / `card_data`：那些不是可判读的流水文本。
不自动改任何写路径，触发器是唯一同步机制。
"""
from __future__ import annotations

import logging

logger = logging.getLogger("mbse.adapters.transcript_fts")

_FTS = "transcript_fts"
_BODY_CAP = 4000

# 最近一次 MATCH 失败的原因（空串=没失败）。索引损坏与「确实没有证据」在返回值上
# 长得一样，调用方（core/memory_dream.py 的笔记纠错）据此区分，避免把坏索引当成
# 「查不到反证」而继续保留未验证笔记。
LAST_MATCH_ERROR = ""

# kind / 源表 / title 表达式 / body 表达式 / 全量重建 SELECT
_SOURCES = {
    "messages": {
        "kind": "messages",
        "table": "messages",
        "title": "'message#' || NEW.id || ' ' || COALESCE(NEW.role,'')",
        "body": "SUBSTR(COALESCE(NEW.content,''),1,%d)" % _BODY_CAP,
        "rows": ("SELECT id, 'message#' || id || ' ' || COALESCE(role,'') AS title, "
                 "SUBSTR(COALESCE(content,''),1,%d) AS body FROM messages" % _BODY_CAP),
        "like_cols": ("content",),
        # LIKE 兜底与 FTS 分支必须给同一种 title，且片段要足够长才能截到命中位置
        "like_title": "'message#' || id || ' ' || COALESCE(role,'')",
        # LIKE 兜底要回的**真实片段**（原实现返回占位符 ⇒ 上层拿不到正文）
        "like_body": "SUBSTR(COALESCE(content,''),1,%d)" % _BODY_CAP,
    },
    "tool_logs": {
        "kind": "tool_logs",
        "table": "tool_call_logs",
        "title": "'tool#' || NEW.id || ' ' || COALESCE(NEW.tool_name,'')",
        "body": ("COALESCE(NEW.tool_name,'') || ' ' || "
                 "SUBSTR(COALESCE(NEW.arguments,''),1,800) || ' ' || "
                 "SUBSTR(COALESCE(NEW.result,''),1,%d)" % _BODY_CAP),
        "rows": ("SELECT id, 'tool#' || id || ' ' || COALESCE(tool_name,'') AS title, "
                 "COALESCE(tool_name,'') || ' ' || SUBSTR(COALESCE(arguments,''),1,800) "
                 "|| ' ' || SUBSTR(COALESCE(result,''),1,%d) AS body "
                 "FROM tool_call_logs" % _BODY_CAP),
        "like_cols": ("tool_name", "arguments", "result"),
        "like_title": "'tool#' || id || ' ' || COALESCE(tool_name,'')",
        "like_body": ("SUBSTR(COALESCE(tool_name,'') || ' ' || COALESCE(arguments,'') "
                      "|| ' ' || COALESCE(result,''),1,%d)" % _BODY_CAP),
    },
    "query_trace": {
        "kind": "query_trace",
        "table": "query_trace",
        "title": "'trace#' || NEW.id || ' ' || COALESCE(NEW.route,'')",
        # query_raw 常被写成空串（首次落库只有规范化 query），COALESCE 不管空串 ⇒
        # body 只剩 normalized，原始查询在 FTS 里检索不到（LIKE 兜底却能命中）。
        "body": ("SUBSTR(COALESCE(NULLIF(NEW.query_raw,''), NEW.query, ''),1,600) || ' ' || "
                 "SUBSTR(COALESCE(NEW.normalized,''),1,%d)" % _BODY_CAP),
        "rows": ("SELECT id, 'trace#' || id || ' ' || COALESCE(route,'') AS title, "
                 "SUBSTR(COALESCE(NULLIF(query_raw,''), query, ''),1,600) || ' ' || "
                 "SUBSTR(COALESCE(normalized,''),1,%d) AS body "
                 "FROM query_trace" % _BODY_CAP),
        "like_cols": ("query", "query_raw", "normalized"),
        "like_title": "'trace#' || id || ' ' || COALESCE(route,'')",
        "like_body": ("SUBSTR(COALESCE(NULLIF(query_raw,''), query, '') || ' ' || "
                      "COALESCE(normalized,''),1,%d)" % _BODY_CAP),
    },
}


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _like_escape(q: str) -> str:
    """LIKE 兜底转义：% / _ / \\ 按字面量匹配，防止错误证据灌给 Dreaming。"""
    return (q or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _snippet(text, q: str, width: int = 200) -> str:
    """截取**含命中词**的片段；旧实现固定取前 200 字，后半段命中永远看不到。"""
    s = str(text or "")
    if len(s) <= width:
        return s
    pos = s.lower().find((q or "").lower())
    if pos < 0:
        return s[:width]
    start = max(0, pos - width // 4)
    return s[start:start + width]


def ensure_transcript_fts(conn, rebuild=None) -> dict:
    """幂等建虚表 + 触发器。返回可机读的状态（不静默）。

    :param rebuild: True 强制全量重建；False 只建结构；None 按规模自动
                    （索引为空且三表总行数 ≤ 50000 时重建）。
    """
    out = {"created": False, "rebuilt": False, "rows": 0,
           "needs_rebuild": False, "skipped": []}
    owned = not conn.in_transaction   # 入口锁定事务归属，不被自己的 DDL/DML 改写
    present = [s for s in _SOURCES.values() if _table_exists(conn, s["table"])]
    out["skipped"] = [s["table"] for s in _SOURCES.values() if s not in present]
    if not present:
        return out

    before = _table_exists(conn, _FTS)
    conn.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS {_FTS} USING fts5(
        kind, ref_id UNINDEXED, title, body, tokenize='trigram')""")
    out["created"] = not before

    for spec in present:
        kind, table = spec["kind"], spec["table"]
        for op, evt in (("ai", "INSERT"), ("au", "UPDATE"), ("ad", "DELETE")):
            tname = f"tfts_{table}_{op}"
            conn.execute(f"DROP TRIGGER IF EXISTS {tname}")
            if op == "ad":
                body = (f"DELETE FROM {_FTS} WHERE kind='{kind}' "
                        f"AND ref_id=OLD.id;")
            elif op == "au":
                body = (f"DELETE FROM {_FTS} WHERE kind='{kind}' AND ref_id=OLD.id; "
                        f"INSERT INTO {_FTS} (kind, ref_id, title, body) VALUES "
                        f"('{kind}', NEW.id, {spec['title']}, {spec['body']});")
            else:
                body = (f"INSERT INTO {_FTS} (kind, ref_id, title, body) VALUES "
                        f"('{kind}', NEW.id, {spec['title']}, {spec['body']});")
            conn.execute(f"CREATE TRIGGER {tname} AFTER {evt} ON {table} "
                         f"BEGIN {body} END")

    n_idx = conn.execute(f"SELECT COUNT(*) FROM {_FTS} WHERE kind IN (%s)" %
                         ",".join("?" * len(present)),
                         tuple(s["kind"] for s in present)).fetchone()[0]
    n_src = sum(conn.execute(f"SELECT COUNT(*) FROM {s['table']}").fetchone()[0]
                for s in present)
    do_rebuild = (rebuild is True) or (rebuild is None and n_idx == 0 and 0 < n_src <= 50000)
    if do_rebuild:
        rebuild_transcript_fts(conn, specs=present)
        out["rebuilt"] = True
    elif n_idx != n_src:
        out["needs_rebuild"] = True
    out["rows"] = conn.execute(f"SELECT COUNT(*) FROM {_FTS}").fetchone()[0]
    if owned:
        conn.commit()
    return out


def rebuild_transcript_fts(conn, specs=None) -> int:
    """全量重建（初始化 / 索引损坏 / 触发器曾缺失后的补齐）。

    specs 缺省为全部来源；ensure 在部分源表缺失时只重建存在的那些，
    不再因为一张老表没迁移就让已有源表长期没有索引。
    """
    owned = not conn.in_transaction
    targets = list(specs) if specs is not None else list(_SOURCES.values())
    conn.execute(f"DELETE FROM {_FTS}")
    n = 0
    for spec in targets:
        conn.execute(
            f"INSERT INTO {_FTS} (kind, ref_id, title, body) "
            f"SELECT '{spec['kind']}', id, title, body FROM ({spec['rows']})")
        n += conn.execute(
            f"SELECT COUNT(*) FROM {_FTS} WHERE kind='{spec['kind']}'").fetchone()[0]
    if owned:
        conn.commit()
    return n


def search_transcripts(conn, query: str, limit: int = 20, kind: str = "") -> list:
    """按短语检索流水。短词/零命中回退 LIKE（与 fts_search.py 同款口径）。

    ## `kind` 参数（2026-11-11 真机修正）
    原实现全局 `ORDER BY rank LIMIT n`：高频词在某一类流水里命中很多时，
    **其他类会被整体挤出结果**。实测 `转发器` 命中 query_trace 6 条，
    `messages` 里那条明确否定笔记的记录一条都没返回 ⇒ 离线对账拿不到反证、
    该被证伪的笔记被标成 verified。调用方按 kind 分查即可保证各类都有位置。

    ## LIKE 兜底必须回正文（同日修正）
    原兜底返回 `snippet="(LIKE 兜底)"` **占位符**，没有任何正文 ⇒ 上层判定
    「证据里有没有否定词」永远拿不到文本，等于假绿。现在按源表拼真实片段。
    """
    global LAST_MATCH_ERROR
    LAST_MATCH_ERROR = ""
    q = (query or "").strip()
    if not q:
        return []
    rows = []
    _k = (kind or "").strip()
    if len(q) >= 3 and _table_exists(conn, _FTS):
        phrase = '"' + q.replace('"', '""') + '"'
        try:
            sql = (f"SELECT kind, ref_id, title, body "
                   f"FROM {_FTS} WHERE {_FTS} MATCH ?")
            args = [phrase]
            if _k:
                sql += " AND kind=?"
                args.append(_k)
            sql += " ORDER BY rank LIMIT ?"
            args.append(int(limit))
            rows = []
            for r in conn.execute(sql, tuple(args)).fetchall():
                d = dict(r)
                d["snippet"] = _snippet(d.pop("body"), q)
                rows.append(d)
        except Exception as e:
            # FTS 索引损坏/虚表结构漂移：不能当成「没有证据」静默返回空。
            # 留日志 + 全局标记，让上层能区分「查不到」与「查不了」。
            LAST_MATCH_ERROR = "%s: %s" % (type(e).__name__, str(e)[:200])
            logger.warning("transcript FTS MATCH 失败（降级 LIKE 兜底）q=%r kind=%r: %s",
                           q[:40], _k, LAST_MATCH_ERROR)
            rows = []
    if rows:
        return rows
    # ── LIKE 兜底：按源表拼**真实片段**（不再返回占位符）──
    pat = "%" + _like_escape(q) + "%"
    like_suffix = " LIKE ? ESCAPE '\\'"
    for spec in _SOURCES.values():
        if _k and spec["kind"] != _k:
            continue
        if not _table_exists(conn, spec["table"]):
            continue
        if len(rows) >= int(limit):
            break
        cond = " OR ".join("COALESCE(%s,'')%s" % (c, like_suffix) for c in spec["like_cols"])
        n = int(limit) - len(rows)
        args = [pat] * len(spec["like_cols"]) + [n]
        try:
            got = conn.execute(
                "SELECT id, %s AS title, %s AS body FROM %s WHERE (%s) LIMIT ?" %
                (spec["like_title"], spec["like_body"], spec["table"], cond),
                tuple(args)).fetchall()
        except Exception:
            # 兜底查询失败：只给 id + 空片段，**绝不编造正文**
            try:
                got = conn.execute(
                    "SELECT id, %s AS title, '' AS body FROM %s WHERE (%s) LIMIT ?" %
                    (spec["like_title"], spec["table"], cond), tuple(args)).fetchall()
            except Exception:
                continue
        for r in got:
            rows.append({"kind": spec["kind"], "ref_id": r[0],
                         "title": str(r[1] or ""),
                         "snippet": _snippet(r[2], q)})
    return rows[:int(limit)]


def fts_status(conn) -> dict:
    """供门禁/监控对账：索引行数必须等于三张源表行数之和。"""
    if not _table_exists(conn, _FTS):
        return {"exists": False}
    by_kind = {r[0]: r[1] for r in conn.execute(
        f"SELECT kind, COUNT(*) FROM {_FTS} GROUP BY kind")}
    src = {s["kind"]: conn.execute(
        f"SELECT COUNT(*) FROM {s['table']}").fetchone()[0] for s in _SOURCES.values()
        if _table_exists(conn, s["table"])}
    return {"exists": True, "by_kind": by_kind, "sources": src,
            "aligned": all(by_kind.get(k, 0) == v for k, v in src.items())}
