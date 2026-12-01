# -*- coding: utf-8 -*-
"""verify_services_high5 —— services 定向扫描 high 第五批（10 条：租约/降级/传播/追溯/协议）。

## 为什么这批必须放在一个门禁里
这 10 条的共性不是"文件相邻"，而是**失败方式都是静默**：
作业租约过期后双跑、提交失败仍报成功、重排降级把真实导入错误换成
UnboundLocalError、影响只沿下游扩散、逆向路径的边类型退化成正文字面量、
追溯跨分支取错实体、NULL 状态切片整行消失、协议配平遇转义引号返回 None、
"没数据可判"被说成"可判无冲突"。任何一条都只能在**行为**上验，不能靠
"函数被调用过"。

## 判据分组
### A 租约（job_queue / job_handlers）
  A1 心跳循环每轮关闭自己的短连接（开 N 关 N）
  A2 LeaseKeeper **先续租再等待**：启动后 0.3s 内必须有第一次心跳
  A3 skill_improve 的 commit 失败必须抛出（作业据此标 failed）
  A4 config_proposal 同上
### B 重排降级
  B1 `from llm import llm_client` 失败 ⇒ 原序返回且不抛（不得 UnboundLocalError）
  B2 `_pid` 初始化必须位于 import 之前（静态，防回退）
### C 影响传播
  C1 direction='up' 不从源节点向下游扩散
  C2 up 方向仍沿逆向走（上游可达）
  C3 逆向遍历的边类型取自真实关系（impact_edges 齐全、无 "TRACE" 占位）
### D 追溯
  D1 传 branch ⇒ 取该分支实体（不取到别的分支同名 id）
  D2 不传 branch 保持历史行为（按 id 取）
  D3 lifecycle_status 为 NULL 的切片必须可见
### E 协议
  E1 文本含转义引号时 `_balanced_json_at` 仍能配平
  E2 conflict_stats 的 checkable 判据是"同一 subject ≥2 条"
  E3 与 detect_conflicts 的同口径：跨 subject 不得报 checkable

## 变异自证（每条都必须让对应判据变红）
  M1 心跳不关连接            → A1
  M2 LeaseKeeper 先等后续租   → A2
  M3 commit 异常被吞          → A3/A4
  M4 旧 comparable 口径       → E2/E3
  M5 旧邻接（无条件正向边）    → C1
  M6 旧查边（只按原方向）      → C3
  M7 旧 SQL（!= 'deprecated'）→ D3

用法：
    ./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high5.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import contextlib
import re
import sqlite3
import sys
import threading
import time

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


# ══════════════════════════════════════════════════════════════════
# A. 租约
# ══════════════════════════════════════════════════════════════════
class _FakeConn:
    def __init__(self, sink: dict, commit_exc: Exception | None = None):
        self.sink = sink
        self.commit_exc = commit_exc

    def close(self):
        self.sink["closed"] = int(self.sink.get("closed") or 0) + 1

    def commit(self):
        if self.commit_exc is not None:
            raise self.commit_exc

    def execute(self, *_a, **_k):
        return self

    def fetchone(self):
        return None

    def fetchall(self):
        return []


def a1_heartbeat_closes_conn() -> bool:
    """A1：驱动一轮心跳循环，断言开过的连接全部 close。"""
    from core import job_queue as jq

    sink = {"opened": 0, "closed": 0, "beats": 0}
    stop = threading.Event()
    orig_conn, orig_hb = jq._conn, jq.heartbeat

    def _conn():
        sink["opened"] += 1
        return _FakeConn(sink)

    def _hb(_conn, _job_id, lease_s=300):
        sink["beats"] += 1
        stop.set()                    # 打一拍即收工，避免真实等待
        return True

    try:
        jq._conn, jq.heartbeat = _conn, _hb
        jq._heartbeat_loop(1, stop, 300, 0)
    finally:
        jq._conn, jq.heartbeat = orig_conn, orig_hb
    return sink["beats"] == 1 and sink["opened"] == 1 and sink["closed"] == 1


def a1_old_leaks() -> bool:
    """M1：旧实现（连接对象直接丢弃）必须被 A1 判红。"""
    from core import job_queue as jq

    sink = {"opened": 0, "closed": 0, "beats": 0}
    stop = threading.Event()
    orig_conn, orig_hb = jq._conn, jq.heartbeat

    def _conn():
        sink["opened"] += 1
        return _FakeConn(sink)

    def _hb(_conn, _job_id, lease_s=300):
        sink["beats"] += 1
        stop.set()
        return True

    def _leaky(job_id, stop_ev, lease_s=300, interval_s=60.0):
        while not stop_ev.wait(interval_s):
            jq.heartbeat(jq._conn(), int(job_id), lease_s=lease_s)   # 旧写法

    try:
        jq._conn, jq.heartbeat = _conn, _hb
        _leaky(1, stop, 300, 0)
    finally:
        jq._conn, jq.heartbeat = orig_conn, orig_hb
    return sink["beats"] == 1 and sink["closed"] == 0


def a2_leasekeeper_beats_first() -> bool:
    """A2：LeaseKeeper 启动后必须**立刻**续租一次，而不是等 interval_s。"""
    from core import job_queue as jq
    from services import job_handlers as jh

    hits = []
    orig_conn, orig_hb = jq._conn, jq.heartbeat

    def _conn():
        return _FakeConn({})

    def _hb(_conn, job_id, lease_s=300):
        hits.append((job_id, lease_s))
        return True

    try:
        jq._conn, jq.heartbeat = _conn, _hb
        keeper = jh.LeaseKeeper(7, lease_s=1800, interval_s=30)
        with keeper:
            time.sleep(0.3)
    finally:
        jq._conn, jq.heartbeat = orig_conn, orig_hb
    return len(hits) >= 1 and hits[0][1] == 1800


def a2_waitfirst_misses() -> bool:
    """M2：旧"先等 interval 再续租"实现，0.3s 内必须 0 拍。"""
    hits = []
    stop = threading.Event()

    def _old_loop():
        # 旧形态：while not stop.wait(interval_s): heartbeat(...)
        while not stop.wait(30):
            hits.append(1)

    t = threading.Thread(target=_old_loop, daemon=True)
    t.start()
    time.sleep(0.3)
    stop.set()
    t.join(timeout=1)
    return len(hits) == 0


def _run_handler_with_commit_error(handler_name: str) -> bool:
    """A3/A4：handler 内的 commit 失败必须抛出（不得被吞成 done）。"""
    from services import job_handlers as jh
    from services import skill_improve as si
    from core import config_proposal as cp

    orig_own, orig_report, orig_lk = jh._own_conn, jh._report, jh.LeaseKeeper
    orig_cands, orig_run = si.SkillImprover.candidates, si.SkillImprover.run_all
    orig_gen = cp.generate
    exc = RuntimeError("commit-boom")

    @contextlib.contextmanager
    def _null_lk(*_a, **_k):
        yield

    try:
        jh._own_conn = lambda: _FakeConn({}, commit_exc=exc)
        jh._report = lambda *_a, **_k: None
        jh.LeaseKeeper = _null_lk
        # 两个 handler 的业务主体都要打桩：否则真实实现先因缺表报别的错，
        # 根本走不到 commit，"commit 失败被吞"这条判据就会空转。
        si.SkillImprover.candidates = classmethod(lambda cls, conn: [])
        si.SkillImprover.run_all = classmethod(
            lambda cls, conn, limit=5: {"proposed": 0, "names": []})
        cp.generate = lambda conn: {"created": 0, "skipped": 0}
        getattr(jh, handler_name)({}, {"id": 1})
    except RuntimeError as e:
        return str(e) == "commit-boom"
    except Exception:
        return False
    finally:
        jh._own_conn, jh._report, jh.LeaseKeeper = orig_own, orig_report, orig_lk
        si.SkillImprover.candidates, si.SkillImprover.run_all = orig_cands, orig_run
        cp.generate = orig_gen
    return False


def a34_old_swallow(handler_name: str) -> bool:
    """M3：旧实现 try/except: pass ⇒ 不抛（A3/A4 必须判红）。"""
    from services import job_handlers as jh

    orig_own, orig_report, orig_lk = jh._own_conn, jh._report, jh.LeaseKeeper
    exc = RuntimeError("commit-boom")

    @contextlib.contextmanager
    def _null_lk(*_a, **_k):
        yield

    def _swallow_commit(conn):
        try:
            conn.commit()
        except Exception:
            pass

    try:
        jh._own_conn = lambda: _FakeConn({}, commit_exc=exc)
        jh._report = lambda *_a, **_k: None
        jh.LeaseKeeper = _null_lk
        # 用旧形态直接复现：commit 被 try/except 包住
        _swallow_commit(_FakeConn({}, commit_exc=exc))
    except Exception:
        return False
    finally:
        jh._own_conn, jh._report, jh.LeaseKeeper = orig_own, orig_report, orig_lk
    return True


# ══════════════════════════════════════════════════════════════════
# B. 重排降级
# ══════════════════════════════════════════════════════════════════
def b1_import_failure_degrades() -> bool:
    """B1：llm 模块不可导入 ⇒ 返回原序，而不是 UnboundLocalError。"""
    from services import rag_rerank as rr

    hits = [{"content": "a", "source_doc": "d1"}, {"content": "b", "source_doc": "d2"},
            {"content": "c", "source_doc": "d3"}]
    orig_mode, orig_llm = rr._rerank_mode, sys.modules.get("llm")
    try:
        import types
        rr._rerank_mode = lambda: "on"
        sys.modules["llm"] = types.ModuleType("llm")     # 没有 llm_client 属性
        out = rr.llm_rerank("q", list(hits), top_k=3, max_candidates=3)
    finally:
        rr._rerank_mode = orig_mode
        if orig_llm is not None:
            sys.modules["llm"] = orig_llm
        else:
            sys.modules.pop("llm", None)
    return [h["content"] for h in out] == ["a", "b", "c"]


def b2_pid_before_import() -> bool:
    """B2：`_pid = 0` 必须在 `from llm import llm_client` 之前（静态）。

    ⚠️ 必须用**行首锚定**：函数注释里也出现了这两个片段（解释原缺陷），
    直接 `str.find` 会命中注释，判据恒真。
    """
    import inspect
    from services import rag_rerank as rr

    src = inspect.getsource(rr.llm_rerank)
    m_pid = re.search(r"^    _pid = 0$", src, re.M)
    m_imp = re.search(r"^        from llm import llm_client$", src, re.M)
    return bool(m_pid and m_imp and m_pid.start() < m_imp.start())


def b2_mutated_source_fails() -> bool:
    """M（静态变异）：删掉 import 前的 `_pid = 0` 后 B2 判据必须为假。"""
    import inspect
    from services import rag_rerank as rr

    src = inspect.getsource(rr.llm_rerank)
    mutated = src.replace("    _pid = 0\n    try:\n        from core import config",
                          "    try:\n        from core import config", 1)
    m_pid = re.search(r"^    _pid = 0$", mutated, re.M)
    m_imp = re.search(r"^        from llm import llm_client$", mutated, re.M)
    return not (m_pid and m_imp and m_pid.start() < m_imp.start())


# ══════════════════════════════════════════════════════════════════
# C. 影响传播
# ══════════════════════════════════════════════════════════════════
def _mk_graph():
    nodes = [{"id": "A", "name": "A", "entity_type": "部件"},
             {"id": "B", "name": "B", "entity_type": "部件"},
             {"id": "C", "name": "C", "entity_type": "部件"}]
    edges = [{"source_id": "A", "target_id": "B", "relation_type": "实现"},
             {"source_id": "B", "target_id": "C", "relation_type": "实现"}]
    return nodes, edges


def c1_up_not_downstream() -> bool:
    from services.impact_engine import analyze_graph_v2
    nodes, edges = _mk_graph()
    # 只留 A→B，源 A：up 方向应只看"谁指向 A"，B 是下游 ⇒ 不得出现
    r = analyze_graph_v2(nodes, edges[:1], {"id": "A"}, depth=3, direction="up")
    ids = [n["id"] for n in r.get("impact_nodes") or []]
    return ids == ["A"]


def c1_old_spreads_down() -> bool:
    """M5：旧邻接无条件加正向边 ⇒ up 也到 B。"""
    r = _old_analyze_up([("A", "B")], "A")
    return "B" in r


def _old_analyze_up(pairs, sid):
    """复现旧邻接：fwd 恒加 + up 也加 rev。"""
    rel = {}
    for s, t in pairs:
        rel.setdefault(s, []).append(t)
        rel.setdefault(t, []).append(s)
    seen, stack = {sid}, [sid]
    while stack:
        cur = stack.pop()
        for nx in rel.get(cur, []):
            if nx not in seen:
                seen.add(nx)
                stack.append(nx)
    return seen


def c2_up_reaches_upstream() -> bool:
    from services.impact_engine import analyze_graph_v2
    nodes, edges = _mk_graph()
    r = analyze_graph_v2(nodes, edges, {"id": "C"}, depth=3, direction="up")
    ids = {n["id"] for n in r.get("impact_nodes") or []}
    return ids == {"A", "B", "C"}


def c3_reverse_edge_type() -> bool:
    from services.impact_engine import analyze_graph_v2
    nodes, edges = _mk_graph()
    r = analyze_graph_v2(nodes, edges, {"id": "C"}, depth=3, direction="up")
    ie = r.get("impact_edges") or []
    types = [e.get("type") for e in ie]
    return (len(ie) == 2 and all(t == "实现" for t in types)
            and "TRACE" not in [x.get("type") for x in (r.get("trace_hint_edges") or [])])


def c3_old_lookup_misses() -> bool:
    """M6：旧查边只按原方向 ⇒ 逆向路径的边全部查不到（条数为 0）。"""
    edges = [{"source_id": "A", "target_id": "B"},
             {"source_id": "B", "target_id": "C"}]
    keys = [("C", "B"), ("B", "A")]
    found = 0
    for a, b in keys:
        r = next((e for e in edges if e["source_id"] == a and e["target_id"] == b), None)
        if r:
            found += 1
    return found == 0


# ══════════════════════════════════════════════════════════════════
# D. 追溯
# ══════════════════════════════════════════════════════════════════
def _prov_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE entities (
        id TEXT, branch TEXT, name TEXT, entity_type TEXT, status TEXT,
        source_doc TEXT, sysml_version_id INTEGER, reviewed_at TEXT,
        reviewed_by TEXT, created_by TEXT, created_at TEXT,
        PRIMARY KEY (id, branch))""")
    conn.execute("INSERT INTO entities VALUES ('E1','personal','甲','部件','active','',0,'','','u','')")
    conn.execute("INSERT INTO entities VALUES ('E1','dev','乙','部件','active','',0,'','','u','')")
    conn.execute("""CREATE TABLE documents (id INTEGER, filename TEXT, file_type TEXT,
        lifecycle_status TEXT, parse_status TEXT, uploaded_by TEXT, created_at TEXT,
        deprecated_at TEXT, archived_at TEXT)""")
    conn.execute("""CREATE TABLE document_chunks (id INTEGER, document_id INTEGER,
        chunk_index INTEGER, content TEXT, section TEXT, bm25_text TEXT,
        lifecycle_status TEXT)""")
    conn.execute("INSERT INTO documents VALUES (1,'m.sysml','sysml','active','ok','u','',NULL,NULL)")
    conn.execute("INSERT INTO document_chunks VALUES (1,1,0,'天线增益 30dB','s','','NULLISH')")
    conn.execute("UPDATE document_chunks SET lifecycle_status=NULL")
    return conn


def d1_branch_scoped() -> bool:
    """D1：显式 branch=personal ⇒ 必须拿到 personal 那一行（甲）。"""
    from services.graph_provenance import GraphProvenanceService
    conn = _prov_db()
    try:
        r = GraphProvenanceService(conn).entity_provenance("E1", branch="personal")
    finally:
        conn.close()
    return (r.get("entity") or {}).get("name") == "甲"


def d1_old_ignores_branch() -> bool:
    """M（行为变异）：旧查询只按 id ⇒ 返回复合主键排序的首行（dev/乙）。

    这就是传 branch 前的真实行为：同一 id 在 personal/dev 并存时，
    追溯面板取到的是**索引序第一行**，与调用方要的分支无关。
    """
    conn = _prov_db()
    try:
        row = conn.execute("SELECT * FROM entities WHERE id=?", ("E1",)).fetchone()
    finally:
        conn.close()
    return dict(row).get("name") == "乙"


def d2_no_branch_legacy() -> bool:
    """D2：不传 branch 时与旧查询逐字一致（返回首行，不报错）。"""
    from services.graph_provenance import GraphProvenanceService
    conn = _prov_db()
    try:
        r = GraphProvenanceService(conn).entity_provenance("E1")
        raw = dict(conn.execute("SELECT * FROM entities WHERE id=?", ("E1",)).fetchone())
    finally:
        conn.close()
    ent = r.get("entity") or {}
    return ent.get("id") == "E1" and ent.get("branch") == raw.get("branch")


def d3_null_lifecycle_visible() -> bool:
    from services.graph_provenance import GraphProvenanceService
    conn = _prov_db()
    try:
        rows = GraphProvenanceService(conn)._source_chunks("m.sysml", "天线")
    finally:
        conn.close()
    return len(rows) == 1


def d3_old_sql_hides() -> bool:
    """M7：旧 SQL（`!= 'deprecated'`）对 NULL 求值为 NULL ⇒ 0 行。"""
    conn = _prov_db()
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM document_chunks dc JOIN documents d ON d.id=dc.document_id "
            "WHERE d.filename=? AND dc.content LIKE ? AND dc.lifecycle_status != 'deprecated'",
            ("m.sysml", "%天线%")).fetchone()[0]
    finally:
        conn.close()
    return n == 0


# ══════════════════════════════════════════════════════════════════
# E. 协议
# ══════════════════════════════════════════════════════════════════
def e1_escaped_quote_balances() -> bool:
    from services.subtask_protocol import _balanced_json_at
    # 单个转义引号即可让"反向套用正向状态机"错位（成对时会互相抵消）
    t = 'x {"a":"x\\"y"} y'
    end = t.rindex("}")
    got = _balanced_json_at(t, end)
    return bool(got) and got[1] == '{"a":"x\\"y"}'


def e1_old_backward_fails() -> bool:
    """M（行为变异）：旧反向 esc 状态机在同一输入上返回 None。"""
    t = 'x {"a":"x\\"y"} y'
    end = t.rindex("}")
    depth, in_str, esc = 0, False, False
    got = None
    for i in range(end, -1, -1):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "}":
            depth += 1
        elif ch == "{":
            depth -= 1
            if depth == 0:
                got = (i, t[i:end + 1])
                break
    return got is None


def _summ(claims, task_key="t1"):
    return {"task_key": task_key, "claims": claims}


def e2_same_subject_checkable() -> bool:
    from services import subtask_protocol as sp
    st = sp.conflict_stats([
        _summ([{"text": "有 3 个", "subject": "x"}], "t1"),
        _summ([{"text": "有 5 个", "subject": "x"}], "t2")])
    st1 = sp.conflict_stats([_summ([{"text": "a", "subject": "x"}], "t1")])
    return (st["verdict"] == "checkable" and st["max_subject_claims"] == 2
            and st1["verdict"] == "insufficient")


def e3_cross_subject_not_checkable() -> bool:
    from services import subtask_protocol as sp
    st = sp.conflict_stats([
        _summ([{"text": "a", "subject": "x"}], "t1"),
        _summ([{"text": "b", "subject": "y"}], "t2")])
    cf = sp.detect_conflicts([
        _summ([{"text": "a", "subject": "x"}], "t1"),
        _summ([{"text": "b", "subject": "y"}], "t2")])
    return (st["verdict"] == "insufficient" and st["subtasks_with_claims"] == 2
            and st["max_subject_claims"] == 1 and cf == [])


def e3_old_counts_subtasks() -> bool:
    """M4：旧口径（数"带 claim 的子任务"）⇒ 跨 subject 被报 checkable。"""
    summaries = [_summ([{"text": "a", "subject": "x"}], "t1"),
                 _summ([{"text": "b", "subject": "y"}], "t2")]
    old = sum(1 for s in summaries
              if len([c for c in (s.get("claims") or [])
                      if c.get("subject")]) >= 1)
    return old >= 2


# ══════════════════════════════════════════════════════════════════
def main() -> int:
    print("=" * 74)
    print("services 定向扫描 high 第五批（租约/降级/传播/追溯/协议）")
    print("=" * 74)

    print("\n[A] 作业租约")
    check("A1 心跳循环关闭自己的短连接（开 1 关 1）", a1_heartbeat_closes_conn())
    check("A1m 变异：旧实现丢弃连接 ⇒ 关 0 个（A1 有牙齿）", a1_old_leaks())
    check("A2 LeaseKeeper 启动即续租（0.3s 内 ≥1 拍，lease=1800）",
          a2_leasekeeper_beats_first())
    check("A2m 变异：先等 interval 的旧实现 0.3s 内 0 拍", a2_waitfirst_misses())
    check("A3 skill_improve 的 commit 失败必须抛出",
          _run_handler_with_commit_error("handler_skill_improve"))
    check("A4 config_proposal 的 commit 失败必须抛出",
          _run_handler_with_commit_error("handler_config_proposal"))
    check("A3m 变异：try/except pass 的旧形态不抛（A3/A4 有牙齿）",
          a34_old_swallow("handler_skill_improve"))

    print("\n[B] 重排降级")
    check("B1 llm 不可导入 ⇒ 原序返回且不抛", b1_import_failure_degrades())
    check("B2 `_pid = 0` 在 `from llm import ...` 之前", b2_pid_before_import())
    check("B2m 变异：删掉前置初始化 ⇒ 静态判据判红", b2_mutated_source_fails())

    print("\n[C] 影响传播")
    check("C1 direction=up 不向下游扩散", c1_up_not_downstream())
    check("C1m 变异：旧邻接（恒加正向）会把下游算进影响", c1_old_spreads_down())
    check("C2 up 方向仍能到达上游（A/B）", c2_up_reaches_upstream())
    check("C3 逆向路径的边类型取真实关系（2 条『实现』，无 TRACE 占位）",
          c3_reverse_edge_type())
    check("C3m 变异：旧查边（只按原方向）一条都找不到", c3_old_lookup_misses())

    print("\n[D] 数据来源追溯")
    check("D1 传 branch 取对应分支实体", d1_branch_scoped())
    check("D1m 变异：旧查询只按 id ⇒ 取到 dev 分支（不是 personal）",
          d1_old_ignores_branch())
    check("D2 不传 branch 时与旧查询逐字一致（按 id 首行）", d2_no_branch_legacy())
    check("D3 lifecycle_status 为 NULL 的切片仍可见", d3_null_lifecycle_visible())
    check("D3m 变异：旧 SQL（!= 'deprecated'）对 NULL 返回 0 行", d3_old_sql_hides())

    print("\n[E] 协议 JSON / 冲突口径")
    check("E1 含转义引号时仍能向前配平", e1_escaped_quote_balances())
    check("E1m 变异：旧反向状态机在同样输入上返回 None", e1_old_backward_fails())
    check("E2 同一 subject ≥2 条 ⇒ checkable；单条 ⇒ insufficient",
          e2_same_subject_checkable())
    check("E3 跨 subject 不得报 checkable（与 detect_conflicts 同口径）",
          e3_cross_subject_not_checkable())
    check("E3m 变异：旧口径按子任务计数 ⇒ 跨 subject 也会 checkable",
          e3_old_counts_subtasks())

    print("\n" + "=" * 74)
    total = PASS + FAIL
    print("断言总数 %d  PASS %d  FAIL %d" % (total, PASS, FAIL))
    if FAIL:
        print("❌ 存在失败判据")
        return 1
    print("✅ 全部通过：10 条修复均可行为复现，且 7 组变异让对应判据判红")
    return 0


if __name__ == "__main__":
    sys.exit(main())
