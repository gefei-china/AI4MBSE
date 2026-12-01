# -*- coding: utf-8 -*-
"""P1-5：FTS5 全文检索（2026-09-06）。

设计：
1. knowledge_fts —— FTS5 虚表（tokenize='trigram'），中英文**子串**匹配
   （trigram 最短 3 字符；2 字符以下查询走 LIKE 兜底）。
   列：kind(entities|relations|triples) / ref_id(UNINDEXED) / title / body。
2. 同步方式：SQLite 触发器（AFTER INSERT/UPDATE/DELETE）挂在
   entities / relations / triples 上——不改任何写路径，写入自动入索引。
3. fts_query：MATCH 查询（短语引号包裹防语法注入）；
   查询串 <3 字符或零命中时回退 LIKE 兜底，保证短中文词（如"卫星"）可查。
4. fts_rebuild：全量重建（初始化 / 索引损坏修复 / 大批导入后手动触发）。

索引范围：
- entities：name + entity_type + properties 文本（属性内容可检索）
- relations：source 名 + 关系类型 + target 名 + properties
- triples：subject_name + predicate + object_value（知识原子层）
"""
import logging

logger = logging.getLogger(__name__)

_FTS_TABLE = "knowledge_fts"

# 触发器定义：kind / ref 源列 / title 表达式 / body 表达式
_TRIGGERS = {
    "entities": {
        "kind": "entities",
        "ref": "NEW.id",
        "title": "NEW.name",
        "body": "NEW.entity_type || ' ' || COALESCE(NEW.properties, '')",
        "rows": """SELECT id,
                 name AS title,
                 entity_type || ' ' || COALESCE(properties, '') AS body
                 FROM entities""",
    },
    "relations": {
        "kind": "relations",
        "ref": "NEW.id",
        "title": "(SELECT name FROM entities WHERE id=NEW.source_id) || ' —' || NEW.relation_type || '→ ' || (SELECT name FROM entities WHERE id=NEW.target_id)",
        "body": "NEW.relation_type || ' ' || COALESCE(NEW.properties, '')",
        "rows": """SELECT r.id,
                 (SELECT name FROM entities WHERE id=r.source_id) || ' —' || r.relation_type || '→ ' || (SELECT name FROM entities WHERE id=r.target_id) AS title,
                 r.relation_type || ' ' || COALESCE(r.properties, '') AS body
                 FROM relations r""",
    },
    "triples": {
        "kind": "triples",
        "ref": "NEW.id",
        "title": "NEW.subject_name || ' —' || NEW.predicate || '→ ' || NEW.object_value",
        "body": "NEW.subject_name || ' ' || NEW.predicate || ' ' || NEW.object_value",
        "rows": """SELECT id,
                 subject_name || ' —' || predicate || '→ ' || object_value AS title,
                 subject_name || ' ' || predicate || ' ' || object_value AS body
                 FROM triples""",
    },
}


def _fts_exists(conn) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_FTS_TABLE,)).fetchone() is not None


def ensure_fts(conn) -> None:
    """幂等初始化：虚表 + 全表触发器；虚表为空而主表有数据时自动重建。"""
    owned = not conn.in_transaction   # 事务归属在入口锁定，不能被自己的 DDL/DML 改写
    conn.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS {_FTS_TABLE} USING fts5(
        kind, ref_id UNINDEXED, title, body, tokenize='trigram')""")
    for table, spec in _TRIGGERS.items():
        # 触发器名带表前缀，幂等（DROP IF EXISTS + CREATE）
        for op, evt in (("ai", "INSERT"), ("au", "UPDATE"), ("ad", "DELETE")):
            tname = f"fts_{table}_{op}"
            conn.execute(f"DROP TRIGGER IF EXISTS {tname}")
            _del = f"DELETE FROM {_FTS_TABLE} WHERE kind='{spec['kind']}' AND ref_id=OLD.id"
            _ins = (f"INSERT INTO {_FTS_TABLE} (kind, ref_id, title, body) "
                    f"VALUES ('{spec['kind']}', {spec['ref']}, {spec['title']}, {spec['body']})")
            if op == "ad":
                body = _del
            elif op == "au":
                # UPDATE 必须「先删旧行再插新行」：旧实现 ai/au 共用同一 INSERT
                # body ⇒ 每次 UPDATE 追加一条同 ref_id 的索引行，索引无界增长，
                # 且旧标题/旧正文继续可命中（实体改名后搜旧名仍中）。
                body = f"{_del}; {_ins}"
            else:
                body = _ins
            conn.execute(f"""CREATE TRIGGER {tname} AFTER {evt} ON {table} BEGIN {body}; END""")
    # relations.title 是实体名的冗余副本：实体改名/删除时若不同步，旧名会一直
    # 可命中、新名查不到（索引与事实源脱节）。沿用同一套「先删旧行再插新行」。
    _rel = _TRIGGERS["relations"]
    _rel_rows = _relation_rows_sql("r.source_id=NEW.id OR r.target_id=NEW.id")
    _rel_ins = (f"INSERT INTO {_FTS_TABLE} (kind, ref_id, title, body) "
                f"SELECT '{_rel['kind']}', * FROM ({_rel_rows})")
    _rel_del = (f"DELETE FROM {_FTS_TABLE} WHERE kind='{_rel['kind']}' AND ref_id IN "
                f"(SELECT id FROM relations WHERE source_id=OLD.id OR target_id=OLD.id)")
    for tname, evt, body in (
        ("fts_entities_rel_au", "UPDATE", f"{_rel_del}; {_rel_ins}"),
        ("fts_entities_rel_ad", "DELETE", _rel_del),
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {tname}")
        conn.execute(f"CREATE TRIGGER {tname} AFTER {evt} ON entities BEGIN {body}; END")
    # 一次性清理历史重复行（旧触发器留下的），否则存量库仍带重复命中
    _dups = conn.execute(
        f"SELECT COUNT(*) FROM (SELECT 1 FROM {_FTS_TABLE} "
        f"GROUP BY kind, ref_id HAVING COUNT(*) > 1)").fetchone()[0]
    if _dups:
        conn.execute(
            f"DELETE FROM {_FTS_TABLE} WHERE rowid NOT IN "
            f"(SELECT MAX(rowid) FROM {_FTS_TABLE} GROUP BY kind, ref_id)")
        logger.info("FTS5 清理历史重复索引行：%d 组 (kind, ref_id)", _dups)
    # 调用方可能在同一连接上已有未提交写入：这里提交会把别人的半成品一起提交。
    if owned:
        conn.commit()
    # 主表有数据但索引为空 → 自动重建（首次启用）
    n_idx = conn.execute(f"SELECT COUNT(*) FROM {_FTS_TABLE}").fetchone()[0]
    if n_idx == 0:
        n_main = sum(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _TRIGGERS)
        if n_main > 0:
            logger.info("FTS5 索引为空而主表 %s 行，自动重建", n_main)
            fts_rebuild(conn)


def fts_rebuild(conn) -> int:
    """全量重建索引，返回索引行数。"""
    owned = not conn.in_transaction
    conn.execute(f"DELETE FROM {_FTS_TABLE}")
    total = 0
    for table, spec in _TRIGGERS.items():
        conn.execute(
            f"INSERT INTO {_FTS_TABLE} (kind, ref_id, title, body) "
            f"SELECT '{spec['kind']}', * FROM ({spec['rows']})")
        total += conn.execute(f"SELECT COUNT(*) FROM {_FTS_TABLE} WHERE kind='{spec['kind']}'").fetchone()[0]
    if owned:
        conn.commit()
    return total


def _fts_escape(q: str) -> str:
    """MATCH 短语包裹：防 FTS5 语法字符注入（- ^ : 等按字面处理）。"""
    return '"' + q.replace('"', '""') + '"'


def _like_escape(q: str) -> str:
    """LIKE 兜底：把查询里的 % / _ / \\ 当字面量，不让用户输入变成通配符。

    SQL 侧统一写 `LIKE ? ESCAPE '\\'`；不转义时 `%` 会把整个索引当结果返回，
    `_` 会命中任意单字符 —— 检索结果直接喂给上层做证据，属于错误证据。
    """
    return (q or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _relation_rows_sql(where: str) -> str:
    """取 relations 的索引 SELECT，仅替换 WHERE（供实体改名/删除触发器复用）。"""
    prefix = _TRIGGERS["relations"]["rows"].split("FROM relations r", 1)[0]
    return prefix + "FROM relations r WHERE " + where


def _attach_live(conn, rows: list) -> None:
    """一次查询补一类 live 状态，避免逐行 SELECT（结果最多 limit 条）。"""
    by_kind = {}
    for d in rows:
        by_kind.setdefault(d["kind"], []).append(d)
    specs = {
        "entities": ("SELECT id, name, entity_type, status, branch FROM entities WHERE id IN (%s)", "id", "entity"),
        "relations": ("SELECT id, relation_type, status, source_id, target_id FROM relations WHERE id IN (%s)", "id", "relation"),
        "triples": ("SELECT id AS triple_id, status FROM triples WHERE id IN (%s)", "triple_id", "triple"),
    }
    for kind, group in by_kind.items():
        spec = specs.get(kind)
        if not spec:
            continue
        sql, key, field = spec
        ids = list({d["ref_id"] for d in group if d["ref_id"] is not None})
        if not ids:
            continue
        ph = ",".join("?" * len(ids))
        try:
            live = {str(r[key]): dict(r)
                    for r in conn.execute(sql % ph, tuple(ids)).fetchall()}
        except Exception as exc:  # noqa: BLE001  实时状态缺失不否定索引命中
            logger.warning("fts_query 实时状态补全失败 kind=%s: %s", kind, exc)
            continue
        for d in group:
            hit = live.get(str(d["ref_id"]))
            if hit:
                d[field] = hit


def fts_query(conn, q: str, kinds: list | None = None, limit: int = 50) -> dict:
    """全文检索：返回 {results, mode, total, truncated}。

    - mode=fts：trigram MATCH（q ≥3 字符）
    - mode=like：LIKE 兜底（q <3 字符或 FTS 零命中——覆盖 2 字中文词）
    - kinds 过滤（可选）：['entities','relations','triples'] 子集
    - total 是命中总数（不是 LIMIT 后的行数）；truncated 表示被 LIMIT 截断
    """
    q = (q or "").strip()
    if not q:
        return {"results": [], "mode": "empty", "total": 0}
    kinds = kinds or list(_TRIGGERS)
    ph = ",".join("?" * len(kinds))
    rows = []
    mode = "fts"
    like_q = "%" + _like_escape(q) + "%"
    if len(q) >= 3:
        try:
            rows = conn.execute(
                f"SELECT kind, ref_id, title, body FROM {_FTS_TABLE} "
                f"WHERE {_FTS_TABLE} MATCH ? AND kind IN ({ph}) "
                f"ORDER BY rank LIMIT ?",
                (_fts_escape(q), *kinds, limit)).fetchall()
        except Exception as e:  # noqa: BLE001  MATCH 语法异常 → LIKE 兜底
            logger.warning("FTS MATCH 异常，LIKE 兜底: %s", e)
            rows = []
    if not rows:
        # FTS 零命中或查询串 <3 字符（trigram 最短边界）→ LIKE 兜底
        mode = "like"
        rows = conn.execute(
            f"SELECT kind, ref_id, title, body FROM {_FTS_TABLE} "
            f"WHERE (title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\') "
            f"AND kind IN ({ph}) LIMIT ?",
            (like_q, like_q, *kinds, limit)).fetchall()
    results = [dict(r) for r in rows]
    _attach_live(conn, results)
    # total 必须是**命中总数**，不是 LIMIT 后的行数；否则调用方无法区分
    # 「恰好 limit 条」与「还有更多」，分页/截断判断会静默失真。
    try:
        if mode == "fts":
            total = conn.execute(
                f"SELECT COUNT(*) FROM {_FTS_TABLE} "
                f"WHERE {_FTS_TABLE} MATCH ? AND kind IN ({ph})",
                (_fts_escape(q), *kinds)).fetchone()[0]
        else:
            total = conn.execute(
                f"SELECT COUNT(*) FROM {_FTS_TABLE} "
                f"WHERE (title LIKE ? ESCAPE '\\' OR body LIKE ? ESCAPE '\\') "
                f"AND kind IN ({ph})",
                (like_q, like_q, *kinds)).fetchone()[0]
    except Exception as exc:  # noqa: BLE001  统计失败不否定已拿到的结果
        logger.warning("fts_query 总数统计失败，回退为返回行数: %s", exc)
        total = len(results)
    return {"results": results, "mode": mode, "total": total,
            "truncated": int(total) > len(results)}


def fts_stats(conn) -> dict:
    """索引统计（供治理面板 / 诊断）。"""
    if not _fts_exists(conn):
        return {"enabled": False}
    out = {"enabled": True, "total": conn.execute(f"SELECT COUNT(*) FROM {_FTS_TABLE}").fetchone()[0]}
    for kind in _TRIGGERS:
        out[kind] = conn.execute(
            f"SELECT COUNT(*) FROM {_FTS_TABLE} WHERE kind=?", (kind,)).fetchone()[0]
    return out
