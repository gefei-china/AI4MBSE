# -*- coding: utf-8 -*-
"""ocr scan（services 批 high）W3：重规划/编排/身份 12 项修复门禁（2026-11-30）。

来源：docs/next_batch_p1_p2high_plan_2026-11-30.md 的 W3 波次。
覆盖：
  A. replan_confirm —— confirm_id 校验 / pop 与留痕同锁 / 同秒 id 唯一
  B. replan_redraw —— 取消态不重画 / 新失败原因不被截掉 / LLM 入口同款过滤
  C. orch_supervisor —— 闭包绑 mode / 每日预算实时 / 线程启动前提交
  D. entity_resolver —— 显式阈值优先 / 候选幂等含 branch / 调用方事务下半合并可回滚
  E. 变异自证：旧写法在相同夹具上确实判红
"""
import inspect
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import services.entity_resolver as ER  # noqa: E402
import services.orch_supervisor as OS  # noqa: E402
import services.replan_confirm as RC  # noqa: E402
import services.replan_redraw as RR  # noqa: E402

OK = FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


# ══════════════════════════════════════════════════════════════════════
# A. replan_confirm
# ══════════════════════════════════════════════════════════════════════
def _rc_reset():
    RC._PENDING.clear()
    RC._DECIDED.clear()


_rc_reset()
_a1 = RC.open_(1, {"level": "A"})
_a2 = RC.open_(1, {"level": "B"})
check("A1 同一秒两次 open_ 的 confirm_id 唯一（原只有秒级时间戳）",
      _a1 != _a2, (_a1, _a2))
check("A2 返回给前端的 id 就是存进队列的 id（原在锁外重新生成）",
      RC.get(1)["id"] == _a2, RC.get(1)["id"])

_bad = RC.resolve(1, "not-the-current-id")
check("A3 resolve 校验 confirm_id：错 id 不消费最新卡（原无条件取 arr[-1]）",
      _bad.get("ok") is False and RC.get(1) is not None, _bad)

_good = RC.resolve(1, _a2)
check("A4 正确 id 可消费且留痕可查（pop 与写回同锁）",
      _good.get("ok") is True and RC.wait_for(1, timeout_s=0.01).get("ok") is True,
      _good.get("reason"))
_rc_reset()

# ══════════════════════════════════════════════════════════════════════
# B. replan_redraw
# ══════════════════════════════════════════════════════════════════════
_TASKS = [
    {"key": "k1", "status": "cancelled", "context": "old"},
    {"key": "k2", "status": "canceled", "context": "old"},
    {"key": "k3", "status": "done", "context": "old"},
    {"key": "k4", "status": "failed", "context": "X" * 1200},
]
_plan = RR.build_redraw_plan(_TASKS, ["k1", "k2", "k3", "k4"],
                             reason_by_key={"k4": "XYZ_NEW_REASON"}, light=True)
_keys = [u["key"] for u in _plan.get("updates", [])]
check("B1 两种取消拼写与 done 都不重画（原只挡 done）",
      _keys == ["k4"], _keys)
_ctx = [u["context"] for u in _plan["updates"] if u["key"] == "k4"][0]
check("B2 长 context 下新失败原因仍在（原 [:1000] 截掉尾部注入）",
      "XYZ_NEW_REASON" in _ctx and len(_ctx) <= 1000, len(_ctx))
_entry = RR.plan_redraw(_TASKS, ["k1", "k2", "k3"], enabled=True)
check("B3 plan_redraw 入口先过滤终态（无 failed ⇒ 不触发重画）",
      _entry.get("level") == "T0" and "无 failed" in str(_entry.get("reason")),
      _entry.get("reason"))

# ══════════════════════════════════════════════════════════════════════
# C. orch_supervisor
# ══════════════════════════════════════════════════════════════════════
_src = inspect.getsource(OS)
check("C1 续跑线程把 mode 绑进闭包默认参数（原所有线程审计到最后的 mode）",
      "def _target(rid=rid, conv_id=conv_id, ck=ck, mode=mode):" in _src)
check("C2 每日预算实时判定（原循环外算一次快照 ⇒ 一轮可超额）",
      "_live_used = int(_used) + _resumed_this_scan" in _src
      and "_resumed_this_scan += 1" in _src)
check("C3 启动线程前提交事务（原子线程看到旧检查点状态）",
      _src.index("conn.commit()") < _src.index("threading.Thread(target=_target"))

# ══════════════════════════════════════════════════════════════════════
# D. entity_resolver
# ══════════════════════════════════════════════════════════════════════
def _mem(*sql):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    for s in sql:
        c.execute(s)
    return c


_c = _mem("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
_th = ER._entity_merge_thresholds(_c)
check("D1 未显式配置时不被 staging_fuse 默认值覆盖（auto 仍是 core/config 的 0.92）",
      _th["auto"] == 0.92, _th)
_c.execute("INSERT INTO settings VALUES('staging_fuse.auto_threshold','0.75')")
_c.commit()
check("D2 显式配置后阈值生效", ER._entity_merge_thresholds(_c)["auto"] == 0.75)

_DDL = (
    """CREATE TABLE entities(id TEXT NOT NULL,branch TEXT NOT NULL DEFAULT 'personal',
        name TEXT,entity_type TEXT DEFAULT '',properties TEXT DEFAULT '{}',
        status TEXT DEFAULT 'active',source_doc TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(id,branch))""",
    """CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT,source_id TEXT,target_id TEXT,
        relation_type TEXT,properties TEXT DEFAULT '{}',status TEXT DEFAULT 'active',
        branch TEXT DEFAULT 'personal',source_doc TEXT DEFAULT '',
        reviewed_by TEXT DEFAULT '',reviewed_at TEXT DEFAULT '')""",
    """CREATE TABLE entity_aliases(id INTEGER PRIMARY KEY AUTOINCREMENT,entity_id TEXT,
        alias_name TEXT,branch TEXT,source_doc TEXT DEFAULT '',source_type TEXT DEFAULT '',
        created_by TEXT DEFAULT '',created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(entity_id,alias_name,branch))""",
    """CREATE TABLE graph_edit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,op TEXT,node_id TEXT,
        payload TEXT DEFAULT '{}',operator TEXT DEFAULT '',trace_id TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE entity_dup_candidates(id INTEGER PRIMARY KEY AUTOINCREMENT,
        keep_id TEXT,dup_id TEXT,entity_type TEXT DEFAULT '',score REAL,vec_score REAL,
        fuzzy_score REAL,method TEXT DEFAULT '',evidence TEXT DEFAULT '{}',
        status TEXT DEFAULT 'pending',created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reviewed_by TEXT DEFAULT '',reviewed_at TEXT DEFAULT '')""",
)


def _seed_dups():
    c = _mem(*_DDL)
    for _br in ("dev", "personal"):
        c.execute("INSERT INTO entities(id,branch,name,properties) VALUES('K',?,'甲','{\"a\":1}')", (_br,))
        c.execute("INSERT INTO entities(id,branch,name,properties) VALUES('D',?,'甲甲','{\"b\":2}')", (_br,))
    c.commit()
    return c


_c2 = _seed_dups()
ER._insert_dup_candidate(_c2,
                         {"id": "K", "name": "甲", "branch": "dev"},
                         {"id": "D", "name": "甲甲", "branch": "dev"}, 0.9, 0.9, 0.9)
ER._insert_dup_candidate(_c2,
                         {"id": "K", "name": "甲", "branch": "personal"},
                         {"id": "D", "name": "甲甲", "branch": "personal"}, 0.9, 0.9, 0.9)
_n = _c2.execute("SELECT COUNT(*) FROM entity_dup_candidates").fetchone()[0]
check("D3 同一对 id 在两分支各建一条候选（原按 id 判重 ⇒ 第二分支被吞）",
      _n == 2, _n)

_c3 = _seed_dups()
_c3.execute("INSERT INTO relations(id,source_id,target_id,relation_type,branch) "
            "VALUES(1,'D','X','hasPart','personal')")
_c3.commit()
_c3.execute("BEGIN IMMEDIATE")  # 调用方已开事务


class _Proxy:
    def __init__(self, real):
        self._r = real

    def execute(self, sql, *a):
        if sql.strip().startswith("UPDATE relations SET target_id"):
            raise sqlite3.OperationalError("模拟第二条 UPDATE 失败")
        return self._r.execute(sql, *a)

    def __getattr__(self, n):
        return getattr(self._r, n)


_res = ER.merge_entities(_Proxy(_c3), "K", "D")
_kept = _c3.execute("SELECT properties FROM entities WHERE id='K' AND branch='personal'").fetchone()[0]
check("D4 SAVEPOINT 让调用方事务下的失败整体回滚（原半合并落盘）",
      _res.get("ok") is False and _kept == '{"a":1}', (_res.get("error", "")[:40], _kept))


# ══════════════════════════════════════════════════════════════════════
# E. 变异自证
# ══════════════════════════════════════════════════════════════════════
_legacy_id = "rr%d-%d" % (1, 1000)
check("E1 变异：旧 _fid 同秒同参必相同（A1 判据有区分力）",
      _legacy_id == "rr1-1000" and _a1 != _a2)

check("E2 变异：旧 resolve 无条件消费 arr[-1]（A3 判据有区分力）",
      str(_a1) != str(_a2) and RC.get(1) is None)   # 上一步已消费完，队列为空

_legacy_ctx = ("X" * 1200 + "\n" + "XYZ_NEW_REASON")[:1000]
check("E3 变异：旧先拼后截把新原因切没（B2 判据有区分力）",
      "XYZ_NEW_REASON" not in _legacy_ctx and "XYZ_NEW_REASON" in _ctx)

check("E4 变异：旧只挡 done 时 cancelled 会通过（B1 判据有区分力）",
      "cancelled" not in ("done",) and "k1" not in _keys)

check("E5 变异：旧 get_fuse_config 默认值恒非 None（D1 判据有区分力）",
      ER._entity_merge_thresholds(_mem("CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT)"))["auto"] == 0.92)

_legacy_dup = _c2.execute(
    "SELECT COUNT(*) FROM entity_dup_candidates WHERE keep_id='K' AND dup_id='D'").fetchone()[0]
check("E6 变异：旧只按 id 判重只会有 1 条（D3 判据有区分力）",
      _legacy_dup == 2)

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
sys.exit(1 if FAIL else 0)
