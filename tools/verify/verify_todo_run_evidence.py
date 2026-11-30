# -*- coding: utf-8 -*-
"""verify_todo_run_evidence.py —— 守卫 run 维度待办清单**真的带出 evidence**。

## 事故（2026-11-30，A2「全仓零未定义名字」抓出）

`agent/todo_store.py` 里 `_run_cols_ev`（唯一一条带 `COALESCE(evidence,'')` 的
run 维度 SQL）被定义在 **`list_todos()` 函数体内**，而 `run_todos()` 直接引用它：

    def list_todos(...):
        _run_cols_ev = ("SELECT ... COALESCE(evidence,'') ... WHERE run_id=? ...")
    def run_todos(...):
        rows = conn.execute(_run_cols_ev, ...)   # ← NameError

`run_todos` 每次都 NameError，紧接着被 `except Exception` 吞掉，退回**不带 evidence**
的 6 列 legacy 查询（`has_ev=False`）⇒ 调用方拿到的 `evidence` 恒 `{}`。
也就是说 2026-11-27 那条注释「run_todos 也必须带 evidence —— 编排收口的验收统计
走它，缺列会让『仅自述』在编排路径上再次隐身」**从未生效**，而且是静默失效：
调用方只看到「有清单」，看不到「证据被吞了」。

## 守什么

  [A] 常量在模块级定义、run_todos 引用的是模块级名字（源码形态）
  [B] **跨过函数边界**：真内存库 INSERT 带 evidence ⇒ run_todos 读回同一对象
  [C] 非回归：list_todos 仍能读出 evidence；空 evidence 行仍是 `{}`
  [D] 变异自证：把 run_todos 的引用改回旧名字（NameError 形态）⇒ [B] 必须翻红
  [E] 变异自证：SQL 去掉 evidence 列（legacy 形态）⇒ [B] 必须翻红

只碰内存库，不读写生产库。运行：`python tools/verify/verify_todo_run_evidence.py`
"""
import inspect
import json
import os
import sqlite3
import sys

_SVROOT = os.path.dirname(os.path.abspath(__file__))
while _SVROOT and not os.path.isdir(os.path.join(_SVROOT, "tools")):
    _SVROOT = os.path.dirname(_SVROOT)
if _SVROOT and _SVROOT not in sys.path:
    sys.path.insert(0, _SVROOT)

from agent import todo_store as TS  # noqa: E402

_ok = 0
_fail = 0


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [PASS] %s" % name)
    else:
        _fail += 1
        print("  [FAIL] %s  %s" % (name, detail))


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE agent_todos(
        id INTEGER PRIMARY KEY, seq INTEGER, subject TEXT, status TEXT, verify TEXT,
        verify_result TEXT, blocked_by TEXT, note TEXT, verify_tool TEXT, verify_args TEXT,
        evidence TEXT, run_id INTEGER, conversation_id INTEGER)""")
    conn.execute(
        "INSERT INTO agent_todos(id,seq,subject,status,verify_result,verify_tool,verify_args,"
        "evidence,run_id,conversation_id) VALUES(1,1,'A','done','ok','tool_x','{}',?,7,3)",
        (json.dumps({"kind": "tool", "tool": "tool_x"}),))
    conn.execute("INSERT INTO agent_todos(id,seq,subject,status,evidence,run_id,conversation_id)"
                 " VALUES(2,2,'B','done','',7,3)")
    conn.commit()
    return conn


def _has_evidence(fn, conn):
    """真实调用 + 读回数据，不靠看源码。"""
    rows = fn(conn, 7)
    return len(rows) == 2 and rows[0]["evidence"] == {"kind": "tool", "tool": "tool_x"} \
        and rows[1]["evidence"] == {}


def _mutated(new_src, label):
    """exec 到 globals 快照；被测函数引用的模块级名字随快照走。"""
    ns = dict(TS.__dict__)
    exec(compile(new_src, "<mutant-%s>" % label, "exec"), ns)
    return ns["run_todos"]


print("=" * 78)
print("run 维度 evidence 门禁")
print("=" * 78)

# [A] 源码形态：模块级常量 + run_todos 引用它；list_todos 内不得再留同名局部
src_module = open(os.path.join(_SVROOT, "agent", "todo_store.py"), encoding="utf-8").read()
check("A1 模块级 _RUN_COLS_EV 唯一定义", src_module.count("\n_RUN_COLS_EV = (") == 1,
      "hits=%d" % src_module.count("\n_RUN_COLS_EV = ("))
check("A2 list_todos 内不再藏 _run_cols_ev 局部", "_run_cols_ev = (" not in src_module)
check("A3 run_todos 引用模块级名字",
      "conn.execute(_RUN_COLS_EV," in inspect.getsource(TS.run_todos))
check("A4 该 SQL 确实取 evidence 列",
      "COALESCE(evidence,'')" in TS._RUN_COLS_EV)

# [B] 跨过函数边界：真库真读
conn = _db()
rows = TS.run_todos(conn, 7)
check("B1 run_todos 返回 2 条", len(rows) == 2, str(rows))
check("B2 带 evidence 的行原样读回",
      rows[0]["evidence"] == {"kind": "tool", "tool": "tool_x"}, str(rows[0]["evidence"]))
check("B3 空 evidence 行是 {} 而非 None", rows[1]["evidence"] == {}, str(rows[1]["evidence"]))
check("B4 其余列没被 SQL 换位弄坏",
      rows[0]["verify_tool"] == "tool_x" and rows[0]["verify_result"] == "ok", str(rows[0]))

# [C] 非回归
lt = TS.list_todos(conn, 3)
check("C1 list_todos 仍能读 evidence",
      len(lt) == 2 and lt[0]["evidence"] == {"kind": "tool", "tool": "tool_x"}, str(lt))

# [D] 变异：引用改回旧名字（重现 NameError → 静默退回 legacy）
orig_src = inspect.getsource(TS.run_todos)
mut_src = orig_src.replace("conn.execute(_RUN_COLS_EV,", "conn.execute(_run_cols_ev,")
check("D0 变异体真的改到了被测本体", mut_src != orig_src and "_run_cols_ev," in mut_src)
mut_fn = _mutated(mut_src, "old-name")
check("D1 基线：现实现能读出 evidence", _has_evidence(TS.run_todos, _db()))
check("D2 变异：旧名字让 evidence 静默丢失（判据承重）",
      not _has_evidence(mut_fn, _db()))

# [E] 变异：SQL 去掉 evidence 列（legacy 形态）
# 用「列仍在但恒为空」模拟 legacy：索引不变，只有 evidence 消失 ⇒ 不靠崩证明判据承重
blank_sql = TS._RUN_COLS_EV.replace("COALESCE(evidence,'')", "''")
check("E0 变异体真的改到了被测 SQL", blank_sql != TS._RUN_COLS_EV)
ns2 = dict(TS.__dict__)
ns2["_RUN_COLS_EV"] = blank_sql
exec(compile(orig_src, "<mutant-blank-evidence>", "exec"), ns2)
mut_fn2 = ns2["run_todos"]
check("E1 变异：SQL 不取 evidence 时读不出（判据承重）",
      not _has_evidence(mut_fn2, _db()))

print("-" * 78)
print("合计 %d 项（PASS %d / FAIL %d）" % (_ok + _fail, _ok, _fail))
sys.exit(1 if _fail else 0)
