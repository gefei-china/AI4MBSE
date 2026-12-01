#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_fts_evidence.py — OCR P2 第一批：检索证据链正确性（10 项）。

覆盖（全部是 medium/low，未与已闭环的 critical/high 重复）：
  A  fts_search：实体改名/删除后 relations 的冗余标题同步
  B  fts_search：LIKE 兜底转义 % / _，total 是命中总数而非 LIMIT 后行数
  C  fts_search：ensure_fts / fts_rebuild 不替调用方提交事务
  D  transcript_fts：部分源表存在时也建索引（不再整表 skipped）
  E  transcript_fts：query_raw 为空串时回退 query
  F  transcript_fts：LIKE 转义、片段含命中词、两条路径 title 同格式
  G  transcript_fts：ensure / rebuild 不替调用方提交事务

每条判据配变异自证：变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import os
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def fs_db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT,
            entity_type TEXT, properties TEXT, status TEXT DEFAULT 'reviewed',
            branch TEXT DEFAULT 'dev');
        CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id INT,
            target_id INT, relation_type TEXT, properties TEXT,
            status TEXT DEFAULT 'reviewed');
        CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_name TEXT,
            predicate TEXT, object_value TEXT, status TEXT DEFAULT 'reviewed');
    """)
    return c


def tf_db(partial=False):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id INTEGER,
            role TEXT, content TEXT);
        CREATE TABLE query_trace (id INTEGER PRIMARY KEY, query TEXT, query_raw TEXT,
            normalized TEXT, route TEXT);
    """)
    if not partial:
        c.execute("CREATE TABLE tool_call_logs (id INTEGER PRIMARY KEY, tool_name TEXT, "
                  "arguments TEXT, result TEXT)")
    return c


FS = load_mod("adapters/fts_search.py", "_fs_p2")
TF = load_mod("adapters/transcript_fts.py", "_tf_p2")

# ═════════════════ A. 实体改名 ⇒ 关系标题同步 ═════════════════
print("=== A. fts_search relations 冗余标题 ===")
_c = fs_db()
FS.ensure_fts(_c)
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (1,'泵A','部件','{}')")
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (2,'阀B','部件','{}')")
_c.execute("INSERT INTO relations (id, source_id, target_id, relation_type, properties) VALUES (1,1,2,'连接','{}')")
_c.commit()
_titles = [r[0] for r in _c.execute(
    "SELECT title FROM knowledge_fts WHERE kind='relations'")]
check("A1 前置：关系索引标题带旧实体名", any("泵A" in t for t in _titles), _titles)
_c.execute("UPDATE entities SET name='泵新' WHERE id=1")
_c.commit()
_titles2 = [r[0] for r in _c.execute(
    "SELECT title FROM knowledge_fts WHERE kind='relations'")]
check("A2 实体改名后关系索引标题同步（无旧名残留、无重复行）",
      len(_titles2) == 1 and "泵新" in _titles2[0] and "泵A" not in _titles2[0],
      _titles2)
# 删除实体后不应继续留着引用已删实体的关系标题
_c.execute("DELETE FROM entities WHERE id=1")
_c.commit()
check("A3 实体删除后关系索引行被清理",
      _c.execute("SELECT COUNT(*) FROM knowledge_fts WHERE kind='relations'").fetchone()[0] == 0)
_c.close()

# ═════════════════ B. LIKE 转义与 total 口径 ═════════════════
print("=== B. fts_search LIKE / total ===")
_c = fs_db()
FS.ensure_fts(_c)
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (1,'100%_完成','部件','{}')")
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (2,'普通部件','部件','{}')")
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (3,'另一个部件','部件','{}')")
_c.commit()
_r = FS.fts_query(_c, "%", kinds=["entities"], limit=10)
check("B1 查询里的 % 按字面量匹配（不把全索引当结果）",
      len(_r["results"]) == 1 and _r["results"][0]["ref_id"] == 1,
      "ids=%s mode=%s" % ([x["ref_id"] for x in _r["results"]], _r["mode"]))
_r = FS.fts_query(_c, "部件", kinds=["entities"], limit=1)
check("B2 total 是命中总数，truncated 告诉调用方还有更多",
      _r["total"] == 3 and _r["truncated"] is True and len(_r["results"]) == 1,
      "total=%s truncated=%s" % (_r["total"], _r["truncated"]))
check("B3 每类 live 状态只补一次（批量查询仍正确）",
      all("entity" in x for x in _r["results"]), _r["results"])
_c.close()

# ═════════════════ C. 事务归属 ═════════════════
print("=== C. fts_search 事务归属 ===")
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = sqlite3.connect(_fp)
_c.executescript("""
    CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT, entity_type TEXT, properties TEXT);
    CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id INT, target_id INT,
        relation_type TEXT, properties TEXT);
    CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_name TEXT, predicate TEXT, object_value TEXT);
    CREATE TABLE marker (x INTEGER);
""")
_c.commit()
_c.execute("INSERT INTO marker VALUES (1)")   # 调用方未提交
FS.ensure_fts(_c)
_obs = sqlite3.connect(_fp)
check("C1 ensure_fts 不替调用方提交未提交写入",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_c.rollback()
check("C2 rollback 后调用方写入确实消失",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp)

# ═════════════════ D. 部分源表 ═════════════════
print("=== D. transcript_fts 部分源表 ===")
_c = tf_db(partial=True)
_c.execute("INSERT INTO messages VALUES (1,1,'user','需要被索引的消息')")
_c.commit()
_out = TF.ensure_transcript_fts(_c)
check("D1 缺失 tool_call_logs 时仍为已有源表建索引",
      _out["skipped"] == ["tool_call_logs"] and _out["rebuilt"] is True, _out)
_st = TF.fts_status(_c)
check("D2 fts_status 在部分源表口径下对齐",
      _st["aligned"] and _st["by_kind"].get("messages") == 1, _st)
_c.execute("INSERT INTO messages VALUES (2,1,'user','后写的一条流水')")
_c.commit()
check("D3 部分源表下 INSERT 触发器仍工作",
      TF.fts_status(_c)["by_kind"].get("messages") == 2)
_c.close()

# ═════════════════ E. query_raw 空串回退 ═════════════════
print("=== E. transcript_fts query_raw ===")
_c = tf_db()
_c.execute("INSERT INTO query_trace VALUES (1,'原始问题文本','','规范问题文本','vector')")
_c.commit()
TF.ensure_transcript_fts(_c)
_hits = TF.search_transcripts(_c, "原始问题文本", kind="query_trace")
check("E1 query_raw 为空串时 FTS 仍能命中 query 原文",
      any(h["ref_id"] == 1 for h in _hits), _hits)
_idx_body = _c.execute(
    "SELECT body FROM transcript_fts WHERE kind='query_trace' AND ref_id=1").fetchone()[0]
check("E1b 索引正文真的含 query 原文（不是靠 LIKE 兜底蒙混）",
      "原始问题文本" in _idx_body, _idx_body)
_c.close()

# ═════════════════ F. LIKE 转义 / 片段 / title ═════════════════
print("=== F. transcript_fts LIKE 与证据片段 ===")
_c = tf_db()
_c.execute("INSERT INTO messages VALUES (1,1,'user','开头' || '%s' || '命中词甲乙丙' || '%s' || '结尾')" % ("甲" * 300, "乙" * 300))
_c.execute("INSERT INTO messages VALUES (2,1,'user','a_b 字面量')")
_c.execute("INSERT INTO messages VALUES (3,1,'user','axb 通配符不该命中')")
_c.commit()
TF.ensure_transcript_fts(_c)
_hits = TF.search_transcripts(_c, "甲乙丙", kind="messages")
check("F1 FTS 片段含命中词（不再固定取前 200 字）",
      bool(_hits) and "甲乙丙" in _hits[0]["snippet"],
      [h["snippet"][-40:] for h in _hits])
_h = TF.search_transcripts(_c, "a_", kind="messages")
check("F2 LIKE 兜底转义 _（不把 axb 当命中）",
      len(_h) == 1 and _h[0]["ref_id"] == 2, _h)
check("F3 LIKE 兜底 title 与 FTS 同格式（message#，不是 messages#）",
      bool(_h) and _h[0]["title"].startswith("message#"), [_x["title"] for _x in _h])
_c.close()

# ═════════════════ G. transcript 事务归属 ═════════════════
print("=== G. transcript_fts 事务归属 ===")
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = sqlite3.connect(_fp)
_c.executescript("""
    CREATE TABLE messages (id INTEGER PRIMARY KEY, content TEXT);
    CREATE TABLE tool_call_logs (id INTEGER PRIMARY KEY, result TEXT);
    CREATE TABLE query_trace (id INTEGER PRIMARY KEY, query TEXT);
    CREATE TABLE marker (x INTEGER);
""")
_c.commit()
_c.execute("INSERT INTO marker VALUES (1)")
TF.ensure_transcript_fts(_c)
_obs = sqlite3.connect(_fp)
check("G1 ensure_transcript_fts 不替调用方提交未提交写入",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp)

# ═════════════════ 变异自证 ═════════════════
print("=== 变异自证 ===")


def _m_fs_no_rel_trigger(s):
    a = '        ("fts_entities_rel_au", "UPDATE", f"{_rel_del}; {_rel_ins}"),'
    assert a in s, "MA1 锚点失效"
    return s.replace(a, '        ("fts_entities_rel_au", "UPDATE", "SELECT 1"),', 1)


def _m_fs_no_like_escape(s):
    a = '    return (q or "").replace("\\\\", "\\\\\\\\").replace("%", "\\\\%").replace("_", "\\\\_")'
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '    return q or ""', 1)


def _m_fs_total_len(s):
    a = '    return {"results": results, "mode": mode, "total": total,\n            "truncated": int(total) > len(results)}'
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '    return {"results": results, "mode": mode, "total": len(results), "truncated": False}', 1)


def _m_fs_commit(s):
    a = '    if owned:\n        conn.commit()\n    # 主表有数据但索引为空'
    assert a in s, "MA4 锚点失效"
    return s.replace(a, '    conn.commit()\n    # 主表有数据但索引为空', 1)


def _m_tf_raw(s):
    a = "COALESCE(NULLIF(NEW.query_raw,''), NEW.query, '')"
    b = "COALESCE(NULLIF(query_raw,''), query, '')"
    assert a in s and b in s, "MB1 锚点失效"
    return (s.replace(a, "COALESCE(NEW.query_raw, NEW.query, '')")
             .replace(b, "COALESCE(query_raw, query, '')"))


def _m_tf_no_like_escape(s):
    a = '    return (q or "").replace("\\\\", "\\\\\\\\").replace("%", "\\\\%").replace("_", "\\\\_")'
    assert a in s, "MB2 锚点失效"
    return s.replace(a, '    return q or ""', 1)


def _m_tf_no_snippet(s):
    a = '    pos = s.lower().find((q or "").lower())'
    assert a in s, "MB3 锚点失效"
    return s.replace(a, '    pos = -1', 1)


def _m_tf_early_return(s):
    a = '    if not present:\n        return out'
    assert a in s, "MB4 锚点失效"
    return s.replace(a, '    if out["skipped"]:\n        return out', 1)


def _m_tf_commit(s):
    a = '    if owned:\n        conn.commit()\n    return out'
    assert a in s, "MB5 锚点失效"
    return s.replace(a, '    conn.commit()\n    return out', 1)


# MA1 关系标题变异
_m = load_mod("adapters/fts_search.py", "_fs_p2_m1", _m_fs_no_rel_trigger)
_c = fs_db()
_m.ensure_fts(_c)
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (1,'泵A','部件','{}')")
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (2,'阀B','部件','{}')")
_c.execute("INSERT INTO relations (id, source_id, target_id, relation_type, properties) VALUES (1,1,2,'连接','{}')")
_c.commit()
_c.execute("UPDATE entities SET name='泵新' WHERE id=1")
_c.commit()
_t = [r[0] for r in _c.execute("SELECT title FROM knowledge_fts WHERE kind='relations'")]
check("MA1 去掉关系标题同步 ⇒ A2 判红", any("泵A" in x for x in _t), _t)
_c.close()

# MA2 LIKE 通配符变异
_m = load_mod("adapters/fts_search.py", "_fs_p2_m2", _m_fs_no_like_escape)
_c = fs_db()
_m.ensure_fts(_c)
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (1,'100%_完成','部件','{}')")
_c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (2,'普通部件','部件','{}')")
_c.commit()
check("MA2 恢复裸 LIKE 输入 ⇒ B1 判红",
      len(_m.fts_query(_c, "%", kinds=["entities"], limit=10)["results"]) == 2)
_c.close()

# MA3 total 口径变异
_m = load_mod("adapters/fts_search.py", "_fs_p2_m3", _m_fs_total_len)
_c = fs_db()
_m.ensure_fts(_c)
for i in range(3):
    _c.execute("INSERT INTO entities (id, name, entity_type, properties) VALUES (?,?,?,?)", (i + 1, "部件%d" % i, "部件", "{}"))
_c.commit()
check("MA3 total 退回行数 ⇒ B2 判红",
      _m.fts_query(_c, "部件", kinds=["entities"], limit=1)["total"] == 1)
_c.close()

# MA4 事务归属变异
_m = load_mod("adapters/fts_search.py", "_fs_p2_m4", _m_fs_commit)
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = sqlite3.connect(_fp)
_c.executescript("""
    CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT, entity_type TEXT, properties TEXT);
    CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id INT, target_id INT,
        relation_type TEXT, properties TEXT);
    CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_name TEXT, predicate TEXT, object_value TEXT);
    CREATE TABLE marker (x INTEGER);
""")
_c.commit()
_c.execute("INSERT INTO marker VALUES (1)")
_m.ensure_fts(_c)
_obs = sqlite3.connect(_fp)
check("MA4 无条件 commit ⇒ C1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

# MB1 query_raw 变异
_m = load_mod("adapters/transcript_fts.py", "_tf_p2_m1", _m_tf_raw)
_c = tf_db()
_c.execute("INSERT INTO query_trace VALUES (1,'原始问题文本','','规范问题文本','vector')")
_c.commit()
_m.ensure_transcript_fts(_c)
_mb1_body = _c.execute(
    "SELECT body FROM transcript_fts WHERE kind='query_trace' AND ref_id=1").fetchone()[0]
check("MB1 query_raw 退回 COALESCE ⇒ E1b 判红",
      "原始问题文本" not in _mb1_body, _mb1_body)
_c.close()

# MB2 LIKE 变异
_m = load_mod("adapters/transcript_fts.py", "_tf_p2_m2", _m_tf_no_like_escape)
_c = tf_db()
_c.execute("INSERT INTO messages VALUES (1,1,'user','a_b 字面量')")
_c.execute("INSERT INTO messages VALUES (2,1,'user','axb 通配符不该命中')")
_c.commit()
_m.ensure_transcript_fts(_c)
check("MB2 恢复裸 LIKE 输入 ⇒ F2 判红",
      len(_m.search_transcripts(_c, "a_", kind="messages")) == 2)
_c.close()

# MB3 片段变异
_m = load_mod("adapters/transcript_fts.py", "_tf_p2_m3", _m_tf_no_snippet)
_c = tf_db()
_c.execute("INSERT INTO messages VALUES (1,1,'user','开头' || '%s' || '命中词甲乙丙' || '%s')" % ("甲" * 300, "乙" * 300))
_c.commit()
_m.ensure_transcript_fts(_c)
_h = _m.search_transcripts(_c, "甲乙丙", kind="messages")
check("MB3 片段退回前 200 字 ⇒ F1 判红", bool(_h) and "甲乙丙" not in _h[0]["snippet"])
_c.close()

# MB4 部分源表变异
_m = load_mod("adapters/transcript_fts.py", "_tf_p2_m4", _m_tf_early_return)
_c = tf_db(partial=True)
_c.execute("INSERT INTO messages VALUES (1,1,'user','需要被索引的消息')")
_c.commit()
_out = _m.ensure_transcript_fts(_c)
check("MB4 缺一张表就整表跳过 ⇒ D1 判红",
      not _m.fts_status(_c).get("exists") and _out["skipped"] == ["tool_call_logs"])
_c.close()

# MB5 事务归属变异
_m = load_mod("adapters/transcript_fts.py", "_tf_p2_m5", _m_tf_commit)
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = sqlite3.connect(_fp)
_c.executescript("""
    CREATE TABLE messages (id INTEGER PRIMARY KEY, content TEXT);
    CREATE TABLE tool_call_logs (id INTEGER PRIMARY KEY, result TEXT);
    CREATE TABLE query_trace (id INTEGER PRIMARY KEY, query TEXT);
    CREATE TABLE marker (x INTEGER);
""")
_c.commit()
_c.execute("INSERT INTO marker VALUES (1)")
_m.ensure_transcript_fts(_c)
_obs = sqlite3.connect(_fp)
check("MB5 无条件 commit ⇒ G1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
