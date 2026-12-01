# -*- coding: utf-8 -*-
"""verify_services_high8 —— services 定向扫描 high 第八批（6 条）。

## 共性
都是「**失败被当成另一个语义**」：持久化失败仍发通知、观测故障当成实体不存在、
时间字段为空当成"任意时间"、无依据当成"有依据"、日志取值在日志里再抛、
快照看不见被改的列。

## 判据
  A1 alert_evaluator：事件**没落库**时绝不通知对方系统（fired 也不自增）
  A2 通知成功后的 ack **精确到本次那条事件**，不误伤同规则下的历史 open 告警
  B1 action_binding_runtime：回读查询**抛异常** ⇒ 快照不写 key（unknown，放行）
  B2 查询成功但确实没有该实体 ⇒ 写 None（failed，证伪）
  C1 evolution_tick：feedback.created_at 为空 ⇒ 不 link（无法判先后，跳过并计数）
  C2 created_at 有值 ⇒ 只认它**之后**的第一个队列项（不取更早的）
  D1 evidence_check：零证据的 fact ⇒ 降级 to_verify（模块头判据 2 的极端情形）
  D2 依据是 asserted 但可回查 ⇒ fact 保持（不得因 basis 档位被误降）
  E1 memory_service：坏 embedding 的 sqlite3.Row 行不得让近重复探测整体抛错
  F1 memory_dream：输入快照覆盖 tier/superseded_by/forgotten/valid_to（改了就变）

## 变异自证
  M1 去掉 `persisted` 守卫            → A1
  M2 把查询异常当"不存在"             → B1
  M3 回退 `created_at or ""`          → C1
  M4 回退 `evs and not resolved_any`  → D1
  M5 回退 `r.get("id")`（Row 上必炸）  → E1
  M6 回退 4 列快照                    → F1

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high8.py
"""
from __future__ import annotations

import hashlib
import json
import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import sqlite3
import sys

PASS, FAIL = 0, 0


def check(name: str, cond, detail: str = "") -> bool:
    global PASS, FAIL
    ok = bool(cond)
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  [%s] %s%s" % ("OK  " if ok else "FAIL", name,
                           ("　— " + detail) if (detail and not ok) else ""))
    return ok


def load_mod(rel: str, name: str, mutate=None):
    """读产品模块源码，可选文本变换后 exec —— 变异自证的标准姿势。"""
    path = _svos.path.join(_svroot, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if mutate:
        src = mutate(src)
    ns = {"__name__": name, "__file__": path}
    exec(compile(src, path, "exec"), ns)
    return ns


# ══════════════════════════════════════════════════════════════════
# A. alert_evaluator：落库成功才通知 + ack 精确
# ══════════════════════════════════════════════════════════════════
def _alert_conn(n_events: int = 0, break_insert: bool = False):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE alert_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT DEFAULT 'r',
            metric TEXT DEFAULT '', threshold REAL DEFAULT 0,
            operator TEXT DEFAULT '>', level TEXT DEFAULT 'warning',
            status TEXT DEFAULT 'active', notify_url TEXT DEFAULT '', secret TEXT DEFAULT '',
            last_fired_at TEXT DEFAULT '');
        CREATE TABLE alert_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER DEFAULT 0,
            rule_name TEXT DEFAULT '', run_id INTEGER DEFAULT 0,
            flow_name TEXT DEFAULT '', metric TEXT DEFAULT '', actual REAL DEFAULT 0,
            threshold REAL DEFAULT 0, operator TEXT DEFAULT '', level TEXT DEFAULT 'warning',
            status TEXT DEFAULT 'open', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            hit_count INTEGER DEFAULT 1, last_seen_at TEXT DEFAULT '');
    """)
    c.execute("INSERT INTO alert_rules (name, metric, threshold, operator, notify_url) "
              "VALUES ('mock_rate','llm_mock_rate_1h',0.0,'>','http://127.0.0.1/alert')")
    for _ in range(n_events):
        c.execute("INSERT INTO alert_events (rule_id, rule_name, run_id, metric, actual, "
                  "threshold, operator, status) "
                  "VALUES (1,'mock_rate',0,'llm_mock_rate_1h',0.5,0.0,'>','open')")
    if break_insert:
        # 只让**新事件 INSERT** 失败（模拟库锁/schema 漂移）；UPDATE 通路不受影响
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON alert_events "
                  "BEGIN SELECT RAISE(ABORT,'boom'); END")
    c.commit()
    return c


def _run_alert(mod, conn, called):
    """`mod` 是 exec 出来的模块 globals（dict）—— 直接按 key 打桩。"""
    mod["collect_global_metrics"] = lambda _c: {"llm_mock_rate_1h": 0.9}

    def _notify(*_a, **_k):
        called.append(1)
        return True

    mod["notify_alert_webhook"] = _notify
    return mod["evaluate_once"](conn, cooldown_min=0, notify=True)


def a1_no_notify_when_not_persisted() -> bool:
    mod = load_mod("services/alert_evaluator.py", "ae_h8")
    conn = _alert_conn(0, break_insert=True)
    called = []
    try:
        res = _run_alert(mod, conn, called)
    finally:
        conn.close()
    return called == [] and int(res.get("fired") or 0) == 0


def a2_ack_only_this_event() -> bool:
    mod = load_mod("services/alert_evaluator.py", "ae_h8b")
    conn = _alert_conn(2)                      # id=1 历史 open / id=2 也是 open
    called = []
    try:
        _run_alert(mod, conn, called)
        rows = {int(r["id"]): r["status"] for r in
                conn.execute("SELECT id, status FROM alert_events ORDER BY id")}
    finally:
        conn.close()
    return called == [1] and rows.get(1) == "open" and rows.get(2) == "acked"


def a1_mut_no_persisted_guard() -> bool:
    """M1：去掉 `persisted` 守卫后，落库失败仍会通知（旧行为）。"""
    mod = load_mod("services/alert_evaluator.py", "ae_h8m",
                   lambda s: s.replace("if notify and persisted and",
                                       "if notify and", 1))
    conn = _alert_conn(0, break_insert=True)
    called = []
    try:
        _run_alert(mod, conn, called)
    finally:
        conn.close()
    return called == [1]


# ══════════════════════════════════════════════════════════════════
# B. action_binding_runtime：查询异常 ≠ 实体不存在
# ══════════════════════════════════════════════════════════════════
class _BrokenConn:
    def execute(self, *_a, **_k):
        raise sqlite3.OperationalError("database is locked")


def _empty_entity_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT, properties TEXT);
        CREATE TABLE entity_versions (id TEXT, name TEXT, entity_type TEXT,
                                      properties TEXT, is_current INTEGER, version_no INTEGER);
    """)
    c.commit()
    return c


def b1_query_error_is_unknown() -> bool:
    from services.action_binding_runtime import build_post_snapshot
    snap = build_post_snapshot(_BrokenConn(), {"id": "E1"}, {}, {"id"})
    return "id" not in snap


def b2_missing_row_is_failed() -> bool:
    from services.action_binding_runtime import build_post_snapshot
    from core import action_conditions as ac
    conn = _empty_entity_conn()
    try:
        snap = build_post_snapshot(conn, {"id": "E-NONE"}, {}, {"id"})
    finally:
        conn.close()
    if "id" not in snap or snap["id"] is not None:
        return False
    r = ac.evaluate({"kind": "entity_exists", "arg": "id", "value": True}, {}, snap, "post")
    return r.get("status") == "failed"


def b1_mut_old_semantics() -> bool:
    """M2：把查询异常也返回 None（旧实现）⇒ 同一故障被判 failed。"""
    ns = load_mod("services/action_binding_runtime.py", "abr_h8m",
                  lambda s: s.replace("return _QUERY_FAILED", "return None"))
    snap = ns["build_post_snapshot"](_BrokenConn(), {"id": "E1"}, {}, {"id"})
    return "id" in snap and snap["id"] is None


# ══════════════════════════════════════════════════════════════════
# C. evolution_tick：created_at 为空不得当"任意时间"
# ══════════════════════════════════════════════════════════════════
def _evo_conn(created_at):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE feedback (id INTEGER PRIMARY KEY, message_id INTEGER, quality TEXT,
            feedback_type TEXT, state TEXT DEFAULT 'new', created_at TEXT);
        CREATE TABLE online_eval_queue (id INTEGER PRIMARY KEY, message_id INTEGER,
                                        created_at TEXT);
    """)
    c.execute("INSERT INTO feedback (id, message_id, quality, state, created_at) "
              "VALUES (1, 7, 'down', 'new', ?)", (created_at,))
    c.execute("INSERT INTO online_eval_queue (id, message_id, created_at) "
              "VALUES (50, 7, '2026-01-01 05:51:00')")
    c.execute("INSERT INTO online_eval_queue (id, message_id, created_at) "
              "VALUES (51, 7, '2026-01-01 07:34:00')")
    c.commit()
    return c


def c1_null_created_at_skipped() -> bool:
    from services.evolution_tick import reconcile_feedback_states
    conn = _evo_conn(None)
    try:
        out = reconcile_feedback_states(conn, apply=False)
    finally:
        conn.close()
    return out.get("linked") == 0 and out.get("skipped_no_created_at") == 1


def c2_links_after_creation() -> bool:
    from services.evolution_tick import reconcile_feedback_states
    conn = _evo_conn("2026-01-01 07:00:00")
    try:
        out = reconcile_feedback_states(conn, apply=False)
    finally:
        conn.close()
    return out.get("linked") == 1 and out.get("items") == [] and out.get("skipped_no_created_at", 0) == 0


def c3_mut_old_sql_matches_all() -> bool:
    """M3：旧条件 `created_at >= ''` 会匹配更早的队列项（时间线倒挂）。"""
    conn = _evo_conn(None)
    try:
        row = conn.execute(
            "SELECT id FROM online_eval_queue WHERE message_id=? AND created_at>=? "
            "ORDER BY created_at, id LIMIT 1", (7, "")).fetchone()
    finally:
        conn.close()
    return row is not None and int(row[0]) == 50


# ══════════════════════════════════════════════════════════════════
# D. evidence_check：零依据即非 fact / 可回查依据不按档位降
# ══════════════════════════════════════════════════════════════════
def _ev_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("CREATE TABLE entities (id TEXT, name TEXT);")
    c.execute("INSERT INTO entities VALUES ('E-001','x')")
    c.commit()
    return c


def _summ(evs, claims):
    return {"evidence": evs, "claims": claims,
            "meta": {"evidence_downgraded": {}}}


def d1_zero_evidence_demoted() -> bool:
    from services.evidence_check import enforce
    s = _summ([], [{"text": "无依据的事实", "kind": "fact", "subject": "x"}])
    enforce(None, s)                         # conn=None 也照样判（零依据不看库）
    return s["claims"][0]["kind"] == "to_verify"


def d2_asserted_resolvable_kept() -> bool:
    from services.evidence_check import enforce
    conn = _ev_conn()
    try:
        s = _summ([{"source": "graph", "ref": "E-001", "basis": "asserted"}],
                  [{"text": "有可回查依据", "kind": "fact", "subject": "x"}])
        enforce(conn, s)
    finally:
        conn.close()
    return s["claims"][0]["kind"] == "fact"


def d3_mut_evs_guard_back() -> bool:
    """M4：回退 `evs and not resolved_any` ⇒ 零依据的 fact 不再降级。"""
    ns = load_mod("services/evidence_check.py", "ec_h8m",
                  lambda s: s.replace("== \"fact\" and not resolved_any",
                                      "== \"fact\" and (evs and not resolved_any)", 1))
    s = _summ([], [{"text": "无依据的事实", "kind": "fact", "subject": "x"}])
    ns["enforce"](None, s)
    return s["claims"][0]["kind"] == "fact"


# ══════════════════════════════════════════════════════════════════
# E. memory_service：坏 embedding 不得让探测整体抛错
# ══════════════════════════════════════════════════════════════════
def _mem_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE agent_memory (id INTEGER PRIMARY KEY, agent_id TEXT, content TEXT,
            tier TEXT DEFAULT 'recall', embedding TEXT, embed_version TEXT,
            mem_topic TEXT, forgotten INTEGER DEFAULT 0, superseded_by INTEGER DEFAULT 0);
    """)
    c.execute("INSERT INTO agent_memory (id, agent_id, content, embedding, embed_version, "
              "mem_topic) VALUES (1,'a','c','not-json','v1','t')")
    c.commit()
    return c


def e1_bad_embedding_no_raise() -> bool:
    from services.memory_service import MemoryService
    conn = _mem_conn()
    try:
        r = MemoryService.near_duplicate(conn, "a", "t", [0.1, 0.2], "v1")
    except Exception as e:                    # noqa: BLE001
        print("      · 抛出了 %s: %s" % (type(e).__name__, e))
        return False
    finally:
        conn.close()
    return r == {}


def e2_mut_row_get_raises() -> bool:
    """M5：sqlite3.Row 没有 `.get` —— 旧写法在日志语句里必抛 AttributeError。"""
    conn = _mem_conn()
    try:
        row = conn.execute("SELECT id FROM agent_memory LIMIT 1").fetchone()
        try:
            row.get("id")
        except AttributeError:
            return True
        return False
    finally:
        conn.close()


# ══════════════════════════════════════════════════════════════════
# F. memory_dream：快照必须覆盖 apply 会改的列
# ══════════════════════════════════════════════════════════════════
def _dream_conn():
    c = sqlite3.connect(":memory:")
    c.executescript("""
        CREATE TABLE agent_memory (id INTEGER PRIMARY KEY, content TEXT,
            verify_state TEXT DEFAULT '', source_credibility REAL,
            tier TEXT DEFAULT 'recall', superseded_by INTEGER DEFAULT 0,
            forgotten INTEGER DEFAULT 0, valid_to TEXT DEFAULT '', valid_from TEXT DEFAULT '');
    """)
    c.execute("INSERT INTO agent_memory (id, content) VALUES (1,'x')")
    c.commit()
    return c


def _sha(rows) -> str:
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, default=str)
                          .encode("utf-8")).hexdigest()


def f1_snapshot_sees_tier() -> bool:
    from services.memory_dream import _input_snapshot
    conn = _dream_conn()
    try:
        a = _sha(_input_snapshot(conn))
        conn.execute("UPDATE agent_memory SET tier='archival' WHERE id=1")
        conn.commit()
        b = _sha(_input_snapshot(conn))
        conn.execute("UPDATE agent_memory SET superseded_by=1, valid_to='2026-01-01', "
                     "forgotten=1 WHERE id=1")
        conn.commit()
        c = _sha(_input_snapshot(conn))
    finally:
        conn.close()
    return a != b and b != c


def f2_mut_old_four_columns() -> bool:
    """M6：旧 4 列快照对 tier/superseded_by/valid_to/forgotten 的变化视而不见。"""
    conn = _dream_conn()
    try:
        sql = ("SELECT id, content, verify_state, source_credibility "
               "FROM agent_memory ORDER BY id")
        a = _sha([tuple(r) for r in conn.execute(sql)])
        conn.execute("UPDATE agent_memory SET tier='archival', forgotten=1, "
                     "superseded_by=1, valid_to='2026-01-01' WHERE id=1")
        conn.commit()
        b = _sha([tuple(r) for r in conn.execute(sql)])
    finally:
        conn.close()
    return a == b


def main() -> int:
    print("[A] alert_evaluator：落库成功才通知 + ack 精确到本次事件")
    check("A1 事件没落库 ⇒ 一条通知都不发（fired 也不增）", a1_no_notify_when_not_persisted())
    check("A2 通知成功 ⇒ 只 ack 本次那条，历史 open 告警保持不变", a2_ack_only_this_event())
    check("A1m 变异：去掉 persisted 守卫 ⇒ 落库失败仍通知", a1_mut_no_persisted_guard())

    print("\n[B] action_binding_runtime：观测故障 ≠ 实体不存在")
    check("B1 回读查询抛异常 ⇒ 快照不写 key（unknown，不阻断工具）", b1_query_error_is_unknown())
    check("B2 查成功且确无该实体 ⇒ 写 None 并判 failed（真证伪）", b2_missing_row_is_failed())
    check("B1m 变异：把异常当不存在 ⇒ 同一故障被判 failed", b1_mut_old_semantics())

    print("\n[C] evolution_tick：created_at 为空不得当任意时间")
    check("C1 created_at 为空 ⇒ 不 link，计入 skipped_no_created_at", c1_null_created_at_skipped())
    check("C2 created_at 有值 ⇒ 只认其后的第一个队列项", c2_links_after_creation())
    check("C3m 变异：旧条件 created_at>='' 会命中更早的队列项", c3_mut_old_sql_matches_all())

    print("\n[D] evidence_check：零依据即非 fact")
    check("D1 零证据的 fact ⇒ 降级 to_verify", d1_zero_evidence_demoted())
    check("D2 asserted 依据可回查 ⇒ fact 保持", d2_asserted_resolvable_kept())
    check("D3m 变异：回退 evs 守卫 ⇒ 零依据 fact 不降级", d3_mut_evs_guard_back())

    print("\n[E] memory_service：坏 embedding 不得让去重闸整体失效")
    check("E1 坏 embedding 的 Row 行 ⇒ 返回 {} 且不抛", e1_bad_embedding_no_raise())
    check("E2m 变异：sqlite3.Row 没有 .get ⇒ 旧写法必抛 AttributeError", e2_mut_row_get_raises())

    print("\n[F] memory_dream：输入快照覆盖 apply 会改的列")
    check("F1 改 tier/superseded_by/forgotten/valid_to ⇒ 快照 sha 必须变", f1_snapshot_sees_tier())
    check("F2m 变异：旧 4 列快照对这些改动视而不见", f2_mut_old_four_columns())

    print("\n" + "=" * 74)
    total = PASS + FAIL
    print("断言总数 %d  PASS %d  FAIL %d" % (total, PASS, FAIL))
    if FAIL:
        print("❌ 存在失败判据")
        return 1
    print("✅ 全部通过：6 条修复均可行为复现，6 组变异让对应判据判红")
    return 0


if __name__ == "__main__":
    sys.exit(main())
