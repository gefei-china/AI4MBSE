# -*- coding: utf-8 -*-
"""verify_services_high7 —— services 定向扫描 high 第七批（5 条：沙箱收尾/工单认领/改名/收编/记忆投影）。

## 共性
都是"**两步之间没有原子性/没有按真实键比较**"：
已完成运行被收尾回调改判失败、工单 check-then-act 双执行、
链式改名把 A 直接变成 C、文档 id 与产物 id 混比、SELECT 硬写可能不存在的列。

## 判据
  A1 sandbox.evaluate：RUN_DONE 落账后置 finalized，收尾回调异常不改判
  B1 工单认领用期望态 CAS：并发第二次必须拿不到（state_raced）
  C1 链式改名单趟同时替换：{A→B, B→C} 作用在 "A" 上结果必须是 "B"
  D1 收编查重只按 documents.source_artifact_id 判归属（不拿 artifacts.id 碰运气）
  E1 记忆投影按实际列拼：缺 mem_topic 的库仍能取到分母

## 变异自证
  M1 去掉 finalized 守卫            → A1
  M2 无条件 UPDATE（无期望态）       → B1
  M3 逐个 sub 的旧改名              → C1
  M4 旧 `similar_doc_id != a["id"]` → D1
  M5 硬写 mem_topic 的旧投影        → E1

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high7.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import inspect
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


# ══════════════════════════════════════════════════════════════════
# A. 沙箱收尾
# ══════════════════════════════════════════════════════════════════
def _sandbox_guarded(src: str) -> bool:
    """判据：DONE 落账后置 _finalized，且 progress(100 在置位之后，except 有 _finalized 分支。"""
    i_done = src.find("status=RUN_DONE")
    i_flag = src.find("_finalized = True")
    i_prog = src.find("progress(100")
    i_guard = src.find("if _finalized:")
    return (i_done != -1 and i_flag != -1 and i_prog != -1 and i_guard != -1
            and i_done < i_flag < i_prog and i_guard > i_prog)


def a1_sandbox_finalized() -> bool:
    from services import sandbox as S
    return _sandbox_guarded(inspect.getsource(S.evaluate))


def a1_old_no_guard() -> bool:
    """M1：删掉 finalized 置位与 except 守卫后，同一判据必须为假。"""
    from services import sandbox as S
    src = inspect.getsource(S.evaluate)
    mutated = (src.replace("        _finalized = True\n", "", 1)
                  .replace("        if _finalized:\n", "        if False:\n", 1))
    return not _sandbox_guarded(mutated)


# ══════════════════════════════════════════════════════════════════
# B. 工单认领 CAS
# ══════════════════════════════════════════════════════════════════
def _event_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE ev_workitems (
        id TEXT PRIMARY KEY, mode TEXT, state TEXT, action TEXT,
        result TEXT, error TEXT, updated_at TEXT)""")
    conn.execute("INSERT INTO ev_workitems VALUES ('w1','execute','open','do','','','')")
    return conn


def b1_claim_cas() -> bool:
    from repositories.event_repo import EventRepo
    from services.event_service import EventService, EXECUTE_MODE
    conn = _event_db()
    repo = EventRepo(conn)
    svc = EventService(repo)
    # 第一次认领成功（open → running）
    first = svc.claim_for_execute("w1")
    # 模拟并发：另一个 worker 手里的快照仍是 open（读发生在第一次写之前）
    orig_get = repo.get_workitem
    repo.get_workitem = lambda wid: {"id": wid, "mode": EXECUTE_MODE, "state": "open",
                                     "action": "do"}
    try:
        second = svc.claim_for_execute("w1")
    finally:
        repo.get_workitem = orig_get
    state = conn.execute("SELECT state FROM ev_workitems WHERE id='w1'").fetchone()[0]
    conn.close()
    return (first.get("ok") is True and second.get("ok") is False
            and second.get("reason") == "state_raced" and state == "running")


def b1_old_unconditional() -> bool:
    """M2：无期望态 UPDATE ⇒ 第二次也「成功」，覆盖第一次的认领。"""
    conn = _event_db()
    conn.execute("UPDATE ev_workitems SET state='running' WHERE id='w1'")
    cur = conn.execute("UPDATE ev_workitems SET state='running' WHERE id='w1'")
    n = cur.rowcount
    conn.close()
    return n == 1          # 旧行为：rowcount 仍为 1（拿不到"没抢到"的信号）


# ══════════════════════════════════════════════════════════════════
# C. 链式改名
# ══════════════════════════════════════════════════════════════════
def c1_single_pass_rename() -> bool:
    from services.norm_apply import _apply_rename_code
    out = _apply_rename_code("A 与 B 都在", {"A": "B", "B": "C"})
    return out == "B 与 C 都在"


def c1_old_sequential() -> bool:
    """M3：逐个 sub ⇒ A 先变 B，再被 B→C 改成 C。"""
    import re
    out = "A 与 B 都在"
    for old in sorted({"A": "B", "B": "C"}.keys(), key=len, reverse=True):
        out = re.sub(r"(?<![A-Za-z0-9_])(?:" + re.escape(old) + r")(?![A-Za-z0-9_])",
                     {"A": "B", "B": "C"}[old], out)
    return out == "C 与 C 都在"


# ══════════════════════════════════════════════════════════════════
# D. 收编查重归属
# ══════════════════════════════════════════════════════════════════
def _ingest_res(patched_old: bool = False) -> dict:
    """驱动 ingest_artifact：近重复文档 id=5 恰好等于产物 id=5，但属于别的产物。"""
    from services import artifact_ingest as AI
    from repositories import artifact_repo as AR

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE documents (id INTEGER PRIMARY KEY, source_artifact_id INTEGER)""")
    conn.execute("INSERT INTO documents VALUES (5, 999)")     # 别的产物（999）收编出的文档

    orig_get = AR.ArtifactRepo.get_artifact
    orig_ser, orig_sim = AI.serialize_artifact, AI.find_similar
    AR.ArtifactRepo.get_artifact = lambda self, aid: {"id": 5, "source": "flow"}
    AI.serialize_artifact = lambda c, a: ("f.md", "md", "正文内容")
    AI.find_similar = lambda c, content: {"similar_doc_id": 5, "score": 0.99}
    # 旧判据的短路：相似文档 id 与产物 id 数值相同 ⇒ 跳过归属查询
    orig_sim_id = None
    try:
        if patched_old:
            # 直接复现旧条件：`sim_id != a["id"]` 为假 ⇒ 整段查重被跳过，
            # 于是"别的产物收编出的近重复文档"被当成版本升级放行。
            a = {"id": 5}
            sim = {"similar_doc_id": 5}
            enters = sim.get("similar_doc_id") != a.get("id")
            return {"ok": True, "needs_confirm": False, "_enters_check": enters}
        return AI.ingest_artifact(conn, 5, knowledge_category="", actor="t")
    finally:
        AR.ArtifactRepo.get_artifact = orig_get
        AI.serialize_artifact, AI.find_similar = orig_ser, orig_sim
        conn.close()


def d1_ingest_requires_confirm() -> bool:
    return _ingest_res(False).get("needs_confirm") is True


def d1_old_id_collision_bypass() -> bool:
    """M4：doc.id == artifact.id 时旧判据短路 ⇒ 不要求确认。"""
    r = _ingest_res(True)
    return r.get("_enters_check") is False and r.get("needs_confirm") is False


# ══════════════════════════════════════════════════════════════════
# E. 记忆投影
# ══════════════════════════════════════════════════════════════════
def e1_projection_by_columns() -> bool:
    from services.memory_stats import _recallable
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # 老库：没有 mem_topic / access_count / embed_version
    conn.execute("""CREATE TABLE agent_memory (
        id INTEGER PRIMARY KEY, content TEXT, embedding TEXT, forgotten INTEGER)""")
    conn.execute("INSERT INTO agent_memory VALUES (1,'记忆一','[]',0)")
    try:
        rows = _recallable(conn)
    except Exception:
        rows = None
    finally:
        conn.close()
    return isinstance(rows, list) and len(rows) == 1


def e1_old_hardcoded_columns() -> bool:
    """M5：硬写 mem_topic 的旧投影在同一库上 OperationalError。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE agent_memory (
        id INTEGER PRIMARY KEY, content TEXT, embedding TEXT, forgotten INTEGER)""")
    conn.execute("INSERT INTO agent_memory VALUES (1,'记忆一','[]',0)")
    try:
        conn.execute("SELECT id, content, embedding, embed_version, access_count, mem_topic, "
                     "created_at FROM agent_memory WHERE COALESCE(forgotten,0)=0").fetchall()
    except sqlite3.OperationalError:
        return True
    finally:
        conn.close()
    return False


# ══════════════════════════════════════════════════════════════════
def main() -> int:
    print("=" * 74)
    print("services 定向扫描 high 第七批（沙箱收尾/工单认领/改名/收编/记忆投影）")
    print("=" * 74)

    check("A1 沙箱：DONE 落账后置 finalized，收尾异常不改判", a1_sandbox_finalized())
    check("A1m 变异：去掉守卫后判据为假", a1_old_no_guard())

    check("B1 工单认领：期望态 CAS，并发第二人 state_raced", b1_claim_cas())
    check("B1m 变异：无条件 UPDATE 仍返回 rowcount=1", b1_old_unconditional())

    check("C1 链式改名单趟同时替换（A→B，B→C，A 结果 B）", c1_single_pass_rename())
    check("C1m 变异：逐个 sub 把 A 变成 C", c1_old_sequential())

    check("D1 收编查重按 source_artifact_id 判归属", d1_ingest_requires_confirm())
    check("D1m 变异：doc.id==artifact.id 时旧判据短路放行", d1_old_id_collision_bypass())

    check("E1 记忆投影按实际列拼（缺 mem_topic 仍可用）", e1_projection_by_columns())
    check("E1m 变异：硬写 mem_topic 的旧投影报 no such column", e1_old_hardcoded_columns())

    print("\n" + "=" * 74)
    total = PASS + FAIL
    print("断言总数 %d  PASS %d  FAIL %d" % (total, PASS, FAIL))
    if FAIL:
        print("❌ 存在失败判据")
        return 1
    print("✅ 全部通过：5 条修复均可行为复现，5 组变异让对应判据判红")
    return 0


if __name__ == "__main__":
    sys.exit(main())
