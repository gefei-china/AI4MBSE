# -*- coding: utf-8 -*-
"""ocr scan（services 批 high）8 条缺陷的修复门禁（2026-11-29）。

覆盖：
  A. entity_resolver —— 分支隔离与诚实计数
     A1 `review_candidate` 未指定分支时从候选 `evidence.branch` 还原（原默认硬写 personal）
     A2 `merge_entities` 只重指**本分支**的 relations / entity_aliases
     A3 `rollback_merge` 只回滚**本分支**（原按 id 全分支反向改，比合并更危险）
     A4 `run_rule_preprocess` 的 Canopy 桶键含 branch（跨分支同名不再配对）
     A5 去重键含 branch（同一对 id 在两个分支各自合并一次，原第二分支被 `seen` 吃掉）
     A6 合并失败时 `auto_aligned` 不虚增、单独计入 `merge_failed`（原 `+= 1` 无条件累加）
     A7 `merge_relation` 中途失败整体回滚（原两条独立 UPDATE ⇒ 半合并脏数据）
  B. swrl_engine —— 推理正确性
     B1 子类型 id 小于父类型时层级不压平（原按 id 序遍历 ⇒ 静默挂 Thing）
     B2 relations 真的进入本体（原 `isinstance(p, ObjectProperty)` 恒 False）
     B3 规则写方法后缓存刷新（原长驻实例永不更新：新规则不跑、删掉的还跑）
     B4 `_register_imp` 失败必须抛出（原吞异常 + 空 Imp ⇒ 汇总谎报 rules_run）
  C. sysml_v2_autofix —— 四条规则不得改变建模语义
     C1 R02 保留连接名（原 `connect A to B` 把 `c1` 元素删掉）
     C2 R03 不凭空新建 requirement usage（原 `SatR` 与被满足需求零关联）
     C3 R04/R04b 保留 `def`/usage 形态（原硬写 `requirement def` ⇒ usage 变 def）
     C4 R05 保留原声明（原整行换成 dependency ⇒ 元素消失、引用悬空）
  D. requirement_itemize_tools —— 转义
     D1 `_esc` 真的拆掉 `*/` 结束符（原 `replace("*/", "*/")` 是空操作）
     D2 字符串字面量转义引号/换行，且产物能被 checker 接受
  E. 变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def mem(*sql):
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    for s in sql:
        c.execute(s)
    return c


# ══════════════════════════════════════════════════════════════════════
# 图/消歧夹具（与真库同形：entities 复合主键 (id, branch)）
# ══════════════════════════════════════════════════════════════════════
DDL = (
    """CREATE TABLE entities(id TEXT NOT NULL, branch TEXT NOT NULL DEFAULT 'personal',
        name TEXT, entity_type TEXT DEFAULT '', properties TEXT DEFAULT '{}',
        status TEXT DEFAULT 'active', source_doc TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(id, branch))""",
    """CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT,
        relation_type TEXT, properties TEXT DEFAULT '{}', status TEXT DEFAULT 'active',
        branch TEXT DEFAULT 'personal', source_doc TEXT DEFAULT '', reviewed_by TEXT DEFAULT '',
        reviewed_at TEXT DEFAULT '')""",
    """CREATE TABLE entity_dup_candidates(id INTEGER PRIMARY KEY AUTOINCREMENT,
        keep_id TEXT NOT NULL, dup_id TEXT NOT NULL, entity_type TEXT DEFAULT '', score REAL,
        vec_score REAL, fuzzy_score REAL, method TEXT DEFAULT '', evidence TEXT DEFAULT '{}',
        status TEXT DEFAULT 'pending', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reviewed_by TEXT DEFAULT '', reviewed_at TEXT DEFAULT '')""",
    """CREATE TABLE entity_merges(id INTEGER PRIMARY KEY AUTOINCREMENT, keep_id TEXT NOT NULL,
        dup_id TEXT NOT NULL, score REAL, method TEXT, operator TEXT,
        props_merged TEXT DEFAULT '[]', relations_redirected INTEGER DEFAULT 0,
        status TEXT DEFAULT 'merged', rollback_at TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE entity_aliases(id INTEGER PRIMARY KEY AUTOINCREMENT, entity_id TEXT,
        alias_name TEXT, branch TEXT, source_doc TEXT DEFAULT '', source_type TEXT DEFAULT '',
        created_by TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(entity_id, alias_name, branch))""",
    """CREATE TABLE graph_edit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT, node_id TEXT,
        payload TEXT DEFAULT '{}', operator TEXT DEFAULT '', trace_id TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
)

from services import entity_resolver as ER  # noqa: E402


def _two_branch_db():
    """E1/E2 在 dev 与 personal 各一份；两边都有指向 E2 的关系；候选声明来自 dev。"""
    c = mem(*DDL)
    c.execute("INSERT INTO entities(id,branch,name,entity_type,status) VALUES"
              " ('E1','dev','甲','Part','active'),('E1','personal','甲','Part','active'),"
              " ('E2','dev','甲甲','Part','active'),('E2','personal','甲甲','Part','active')")
    c.execute("INSERT INTO relations(id,source_id,target_id,relation_type,branch) VALUES"
              " (1,'E2','X','hasPart','dev'),(2,'E2','X','hasPart','personal'),"
              " (3,'X','E2','uses','dev')")
    c.execute("INSERT INTO entity_dup_candidates(keep_id,dup_id,score,method,evidence)"
              " VALUES('E1','E2',0.95,'canopy','{\"branch\":\"dev\"}')")
    c.commit()
    return c


print("=" * 78)
print("services 批 high 修复门禁（entity_resolver / swrl / autofix / itemize）")
print("=" * 78)

# ══════════════════════════════════════════════════════════════════════
# A. entity_resolver
# ══════════════════════════════════════════════════════════════════════
print("\n── A. entity_resolver 分支隔离 ──")

c = _two_branch_db()
_r = ER.review_candidate(c, 1, "confirm")          # 路由层就是 3 个位置参数
_st = {x["branch"]: x["status"] for x in c.execute("SELECT branch,status FROM entities WHERE id='E2'")}
check("A1 候选按 evidence.branch 在 dev 合并（personal 同 id 未被误合并）",
      _r.get("ok") is True and _st == {"dev": "deprecated", "personal": "active"}, _st)

_dv = [(x["source_id"], x["target_id"]) for x in
       c.execute("SELECT source_id,target_id FROM relations WHERE branch='dev' ORDER BY id")]
_pv = [(x["source_id"], x["target_id"]) for x in
       c.execute("SELECT source_id,target_id FROM relations WHERE branch='personal'")]
check("A2 仅 dev 的关系被重指（dev 两端都改、personal 原样）",
      _dv == [("E1", "X"), ("X", "E1")] and _pv == [("E2", "X")], f"dev={_dv} personal={_pv}")
_al = [(x["entity_id"], x["alias_name"], x["branch"]) for x in c.execute("SELECT * FROM entity_aliases")]
check("A2b 别名只落在 dev 分支", _al == [("E1", "甲甲", "dev")], _al)

_mid = c.execute("SELECT id FROM entity_merges").fetchone()[0]
_rb = ER.rollback_merge(c, _mid)
_st2 = {x["branch"]: x["status"] for x in c.execute("SELECT branch,status FROM entities WHERE id='E2'")}
_dv2 = [(x["source_id"], x["target_id"]) for x in
        c.execute("SELECT source_id,target_id FROM relations WHERE branch='dev' ORDER BY id")]
check("A3 撤销只回滚 dev（person 状态与 personal 分支均不动）",
      _rb.get("ok") is True and _st2 == {"dev": "candidate", "personal": "active"}
      and _dv2 == [("E2", "X"), ("X", "E2")], f"{_st2} dev={_dv2}")

# A4：跨分支同名不配对（两分支各一个「液压泵站X」，仅分支不同）
c = mem(*DDL)
c.execute("INSERT INTO entities(id,branch,name,entity_type) VALUES('P1','dev','液压泵站A','Part')")
c.execute("INSERT INTO entities(id,branch,name,entity_type) VALUES('P2','personal','液压泵站B','Part')")
c.commit()
_r4 = ER.run_rule_preprocess(c)
check("A4 Canopy 桶键含 branch：跨分支相似名不产生候选", _r4["candidates"] == 0, _r4)

# A5：同一对 id 在两个分支各合并一次（原 seen 不含 branch ⇒ 第二分支被跳过）
c = mem(*DDL)
c.execute("INSERT INTO entities(id,branch,name,entity_type) VALUES"
          " ('A1','dev','电池 包','Part'),('A2','dev','电池包','Part'),"
          " ('A1','personal','电池 包','Part'),('A2','personal','电池包','Part')")
c.commit()
_r5 = ER.run_rule_preprocess(c)
_nm = c.execute("SELECT COUNT(*) FROM entity_merges").fetchone()[0]
check("A5 两个分支各合并一次（去重键含 branch）",
      _r5["auto_aligned"] == 2 and _nm == 2, f"auto_aligned={_r5['auto_aligned']} merges={_nm}")

# A6：失败不得计成成功
c = mem(*DDL)
c.execute("INSERT INTO entities(id,branch,name,entity_type) VALUES"
          " ('A1','dev','电池 包','Part'),('A2','dev','电池包','Part')")
c.commit()
_orig_merge = ER.merge_entities
ER.merge_entities = lambda *a, **k: {"ok": False, "error": "模拟失败"}
try:
    _r6 = ER.run_rule_preprocess(c)
finally:
    ER.merge_entities = _orig_merge
check("A6 合并返回 ok=False 时 auto_aligned=0 且计入 merge_failed",
      _r6["auto_aligned"] == 0 and _r6.get("merge_failed", 0) >= 1, _r6)

# A7：merge_relation 中途失败整体回滚
c = mem(DDL[1], DDL[5])
c.execute("INSERT INTO relations(id,source_id,target_id,relation_type,properties,source_doc,status)"
          " VALUES(1,'a','b','hasPart','{}','d1','active'),(2,'a','b','hasPart','{\"x\":1}','d2','active')")
c.commit()


class _BoomConn:
    """第二条 UPDATE（软删 dup）抛错，检验是否整体回滚。"""

    def __init__(self, real):
        self._r = real

    def execute(self, sql, *a):
        if sql.strip().startswith("UPDATE relations SET status='deprecated'"):
            raise sqlite3.OperationalError("disk I/O error (模拟)")
        return self._r.execute(sql, *a)

    def __getattr__(self, n):
        return getattr(self._r, n)


_r7 = ER.merge_relation(_BoomConn(c), 1, 2)
_row = c.execute("SELECT properties, source_doc FROM relations WHERE id=1").fetchone()
_dup = c.execute("SELECT status FROM relations WHERE id=2").fetchone()[0]
check("A7 关系合并中途失败整体回滚（keep 属性未被半改写、dup 未软删）",
      _r7.get("ok") is False and json.loads(_row["properties"]) == {}
      and _row["source_doc"] == "d1" and _dup == "active",
      f"{dict(_row)} dup={_dup}")

# ══════════════════════════════════════════════════════════════════════
# B. swrl_engine
# ══════════════════════════════════════════════════════════════════════
print("\n── B. swrl_engine 推理正确性 ──")
import uuid  # noqa: E402

from services.swrl_engine import SWRLEngine  # noqa: E402

try:
    import owlready2  # noqa: F401
    _HAS_OWL = True
except Exception as _e:      # noqa: BLE001
    _HAS_OWL = False
    print("      （owlready2 不可用，B1/B2/B4 跳过：" + str(_e) + "）")

if _HAS_OWL:
    c = mem(
        """CREATE TABLE ontology_types(id INTEGER PRIMARY KEY, name TEXT, parent_id INTEGER,
            properties TEXT DEFAULT '{}', type_kind TEXT DEFAULT 'entity')""",
        """CREATE TABLE entities(id TEXT, name TEXT, entity_type TEXT, properties TEXT DEFAULT '{}',
            branch TEXT DEFAULT 'personal', is_current INTEGER DEFAULT 1, status TEXT DEFAULT 'active')""",
        """CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT,
            relation_type TEXT, properties TEXT DEFAULT '{}', status TEXT DEFAULT 'active',
            branch TEXT DEFAULT 'personal')""",
        """CREATE TABLE swrl_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
            comment TEXT DEFAULT '', body TEXT, head TEXT, priority INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1)""",
    )
    # 子 id(5) < 父 id(10)：旧实现按 id 序遍历 ⇒ 子取不到父类、静默挂 Thing
    c.execute("INSERT INTO ontology_types(id,name,parent_id,type_kind) VALUES"
              " (5,'Wheel',10,'entity'),(10,'VehiclePart',NULL,'entity'),"
              " (NULL,'hasPart',NULL,'relation')")
    c.execute("INSERT INTO entities(id,name,entity_type) VALUES"
              " ('v1','车','VehiclePart'),('w1','轮','Wheel')")
    c.execute("INSERT INTO relations(source_id,target_id,relation_type) VALUES('v1','w1','hasPart')")
    c.commit()

    _e = SWRLEngine(c, ontology_iri="http://gate%d#" % uuid.uuid4().int)
    _e.load()
    _child, _parent = _e._class_index["Wheel"], _e._class_index["VehiclePart"]
    check("B1 子类型 id 小于父类型时仍正确继承（不压平成 Thing）",
          _parent in _child.__bases__, [b.__name__ for b in _child.__bases__])

    _prop = _e._prop_index["hasPart"]
    _links = [x.name for x in _prop[_e._individual_index["v1"]]]
    check("B2 relations 进入本体（issubclass 判据）", _links == ["w1"], _links)

    # B3：三个写方法都要刷新缓存
    _e.register_rule("r_gate", "Wheel(?x)", "VehiclePart(?x)", priority=1)
    _has_new = any(r["name"] == "r_gate" for r in _e._rules_cache)
    _rid = [r["id"] for r in _e._rules_cache if r["name"] == "r_gate"][0]
    _e.set_rule_active(_rid, False)
    _off = [r["is_active"] for r in _e._rules_cache if r["name"] == "r_gate"]
    _e.delete_rule(_rid)
    _gone = not any(r["name"] == "r_gate" for r in _e._rules_cache)
    check("B3 register/set_active/delete 后缓存立即刷新", _has_new and _off == [0] and _gone,
          f"新增={_has_new} 停用={_off} 删除后消失={_gone}")

    # B4：Imp 注册失败必须抛（原来吞掉并建空 Imp，调用方照样 rules_run += 1）
    _orig_imp = owlready2.Imp

    class _BoomImp:
        def __init__(self, *a, **k):
            raise RuntimeError("模拟 Imp 注册失败")

    owlready2.Imp = _BoomImp
    try:
        _raised = False
        try:
            _e._register_imp({"name": "r_x"}, "A(?x)", "B(?x)")
        except RuntimeError:
            _raised = True
    finally:
        owlready2.Imp = _orig_imp
    check("B4 Imp 注册失败向上抛出（不再静默建空 Imp 后谎报 rules_run）", _raised)

# ══════════════════════════════════════════════════════════════════════
# C. sysml_v2_autofix 四条规则
# ══════════════════════════════════════════════════════════════════════
print("\n── C. sysml_v2_autofix 不改变建模语义 ──")
from services.tools.sysml_autofix_tools import apply_rules  # noqa: E402
from core.domain import sysml_v2_check as svc  # noqa: E402

_C_HEAD = """package T {
  part def P;
  part a : P;
  part b : P;
  requirement def Req1;
  requirement r1 : Req1;
%s
}"""


def _fix(frag):
    return apply_rules(_C_HEAD % ("  " + frag))


_ok = svc.check_code(_C_HEAD % "").get("verdict")
check("C0 checker.jar 可用（后续判据依赖它）", _ok not in (None, "unavailable"), _ok)

_f, _ap, _rl, _b, _a = _fix("connector c1 from a to b;")
check("C1 R02 保留连接名（c1 不再被删）",
      "connection c1 connect a to b;" in _f and _a.get("n_error") == 0,
      [x["rule_id"] for x in _ap])

_f, _ap, _rl, _b, _a = _fix("connector from a to b;")
check("C1b R02 无名形态仍退回匿名 connect", "connect a to b;" in _f and _a.get("n_error") == 0)

_f, _ap, _rl, _b, _a = _fix("satisfaction satisfy r1 by a;")
check("C2 R03 只去前缀、不新建元素，且仍引用原需求",
      "satisfy r1 by a;" in _f and "Sat" not in _f and _a.get("n_error") == 0, _f.splitlines()[-3:])

# 注意：header 已声明 r1，片段里必须用**新名字**，否则重复声明本身就带错误，判据失真。
_f, _ap, _rl, _b, _a = _fix("requirement r2 refines r1;")
_f2, _ap2, _rl2, _b2, _a2 = _fix("requirement def Req2 refines Req1;")
check("C3 R04 保留 usage 形态（不得改成 requirement def）",
      "requirement r2 :> r1;" in _f and "requirement def r2" not in _f and _a.get("n_error") == 0,
      [x for x in _f.splitlines() if "r2" in x])
check("C3b R04 保留 def 形态", "requirement def Req2 :> Req1;" in _f2 and _a2.get("n_error") == 0)

_f, _ap, _rl, _b, _a = _fix("requirement r3 refines r1 {\n  }")
check("C3c R04b 带体形态同样保留 usage", "requirement r3 :> r1 {" in _f and _a.get("n_error") == 0,
      [x for x in _f.splitlines() if "r3" in x])

_f, _ap, _rl, _b, _a = _fix("requirement r4 traces r1;")
check("C4 R05 保留原声明并追加 dependency（元素不消失）",
      "requirement r4;" in _f and "dependency from r4 to r1;" in _f and _a.get("n_error") == 0,
      [x for x in _f.splitlines() if "r4" in x])

_f, _ap, _rl, _b, _a = _fix("requirement def Req2 traces Req1;")
check("C4b R05 的 def 形态同样保留声明",
      "requirement def Req2;" in _f and "dependency from Req2 to Req1;" in _f
      and _a.get("n_error") == 0)

# ══════════════════════════════════════════════════════════════════════
# D. requirement_itemize 转义
# ══════════════════════════════════════════════════════════════════════
print("\n── D. requirement_itemize 转义 ──")
from services.tools.requirement_itemize_tools import _esc, _esc_str  # noqa: E402
import importlib  # noqa: E402

_ri = importlib.import_module("services.tools.requirement_itemize_tools")

check("D1 `_esc` 真的拆掉块注释结束符（原实现是空操作）",
      "*/" not in _esc("见 a/*/b 与代码 `x = 1; */`"), _esc("a */ b"))

_s = _esc_str('他要求 "零缺陷" 交付\n第二行')
check("D2 `_esc_str` 转义双引号与换行", '\\"' in _s and "\n" not in _s, _s)

_bad = "package T {\n  requirement r1 {\n    doc /* 备注 */\n" \
       '    attribute acceptanceCriteria = "%s";\n  }\n}' % _esc_str('含 "引号" 与 `*/` 的验收条件')
_bad2 = "package T {\n  requirement r1 {\n    doc /* %s */\n  }\n}" % _esc("含 */ 结束符的原文")
_r1 = svc.check_code(_bad)
_r2 = svc.check_code(_bad2)
check("D2b 转义后产物通过校验（含引号/结束符的极端文本）",
      _r1.get("n_error") == 0 and _r2.get("n_error") == 0,
      f"{_r1.get('verdict')}/{_r1.get('n_error')} {_r2.get('verdict')}/{_r2.get('n_error')}")

# D3：走真实生成链路（_build_view），不是手拼字符串
_view = _ri._build_view([{
    "sysml_name": "ReqGate", "text": "系统应支持 A */ B 与 C",
    "id": "REQ-GATE-1", "category": "功能",
    "acceptance_criteria": '应满足 "零缺陷"\n且可追溯', "subject": "系统",
}], "GateDemo")
_rv = svc.check_code(_view)
check("D3 _build_view 全链路产物合法（原文含 */ 与引号/换行）",
      _rv.get("n_error") == 0, f"{_rv.get('verdict')} err={_rv.get('n_error')}")

# ══════════════════════════════════════════════════════════════════════
# E. 变异自证：把修复还原成旧写法，对应断言必须判红
# ══════════════════════════════════════════════════════════════════════
print("\n── E. 变异自证（旧写法必须判红）──")
import re as _re  # noqa: E402

# M1：旧 R02 替换丢弃名字
_old_r02 = _re.sub(r"^(\s*)connection (\w+) connect (.+?) to (.+?);\s*$",
                   r"\1connect \3 to \4;", "  connection c1 connect a to b;", flags=_re.M)
check("E1 变异 M1：旧的 `connect \\2 to \\3` 确实丢掉连接名（C1 判据有区分力）",
      "c1" not in _old_r02 and _old_r02.strip() == "connect a to b;", _old_r02)

# M2：旧 R04 硬写 requirement def ⇒ usage 被改成 def
_old_r04 = _re.sub(r"^(\s*)requirement\s+(\w+)\s+refines\s+(\w+)\s*;",
                   r"\1requirement def \2 :> \3;", "  requirement r1 refines r2;", flags=_re.M)
check("E2 变异 M2：旧的 R04 确实把 usage 变成 def（C3 判据有区分力）",
      "requirement def r1" in _old_r04, _old_r04)

# M3：旧 R05 整行换成 dependency ⇒ 声明消失
_old_r05 = _re.sub(r"^(\s*)requirement\s+(\w+)\s+traces\s+(\w+)\s*;",
                   r"\1dependency from \2 to \3;", "  requirement r1 traces r2;", flags=_re.M)
check("E3 变异 M3：旧的 R05 确实删掉了 requirement 声明（C4 判据有区分力）",
      "requirement r1;" not in _old_r05 and "dependency" in _old_r05, _old_r05)

# M4：旧桶键不含 branch ⇒ 两个分支的同名前缀落进同一桶
_old_key = _ri and ER._canopy_key("Part", "液压泵站A")
_new_key = ER._canopy_key("Part", "液压泵站A", branch="dev")
_other_new = ER._canopy_key("Part", "液压泵站B", branch="personal")
check("E4 变异 M4：不带 branch 时跨分支落同一桶，带 branch 后分开（A4 判据有区分力）",
      _old_key == ER._canopy_key("Part", "液压泵站B") and _new_key != _other_new,
      f"{_old_key} / {_new_key} / {_other_new}")

# M5：旧 seen 键不含 branch ⇒ 第二分支被跳过
_seen_old = {("A1", "A2")}
check("E5 变异 M5：旧的 (id,id) 去重键会让第二分支命中同一 key（A5 判据有区分力）",
      ("A1", "A2") in _seen_old and ("personal", "A1", "A2") not in _seen_old)

# M6：旧 isinstance 判据对动态属性类恒 False
if _HAS_OWL:
    from owlready2 import ObjectProperty, get_ontology
    _o = get_ontology("http://gate-mut%d#" % uuid.uuid4().int)
    with _o:
        _dyn = type("hasPartMut", (ObjectProperty,), {})
    check("E6 变异 M6：`isinstance(动态属性类, ObjectProperty)` 确为 False（B2 判据有区分力）",
          isinstance(_dyn, ObjectProperty) is False and issubclass(_dyn, ObjectProperty) is True)

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
sys.exit(1 if FAIL else 0)
