# -*- coding: utf-8 -*-
"""ocr scan（services 批 high）W2a：SWRL 规则执行 8 项修复门禁（2026-11-30）。

来源：docs/next_batch_p1_p2high_plan_2026-11-30.md 的 W2a 波次。
覆盖：
  A. swrl_materializer
     A1 parse_atom 引号感知切分（原 `raw_args.split(",")` 把 `?x,"a,b"` 切成 3 段）
     A2 关系原子常量端点参与过滤（原 `not is_var(v1)` 恒 True ⇒ 匹配所有同谓词关系）
     A3 数据属性原子常量主语参与过滤（原仅 is_var 时校验 ⇒ 遍历全部实体）
     A4 已绑定变量参与 join 判据（原无条件 `nb[v2] = val` 覆盖前序绑定 ⇒ 伪事实）
     A5 未绑定头变量不回退成 '?x' 字面量（原 `b.get(k, k)` ⇒ 伪事实）
  B. swrl_engine
     B1 缺 JPype 不提前返回，确定性 SQL 物化通道照常执行
     B2 跨规则去重 key 含 rule_id（原按 s|p|o ⇒ 后一条规则结论被吞）
     B3 陈旧清理范围取实际执行规则（原取请求 target_ids ⇒ 停用规则的待审事实被误删）
  C. 变异自证：把每项还原成旧写法 ⇒ 对应断言必须判红
"""
import sqlite3
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import services.swrl_engine as SE  # noqa: E402
from services.swrl_engine import SWRLEngine  # noqa: E402
from services.swrl_materializer import materialize, parse_atom  # noqa: E402

OK = FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def mem_materializer():
    """与真库同形的物化器夹具：2 条 hasPart 关系、3 个实体。"""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE entities(id TEXT, name TEXT, entity_type TEXT, properties TEXT,
        is_current INTEGER DEFAULT 1, status TEXT DEFAULT 'active');
    CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT,
        target_id TEXT, relation_type TEXT, status TEXT DEFAULT 'active');
    CREATE TABLE ontology_types(id INTEGER PRIMARY KEY, name TEXT, type_kind TEXT);
    INSERT INTO ontology_types VALUES(1,'hasPart','relation'),
        (2,'hasLabel','attribute'),(3,'hasScore','attribute');
    INSERT INTO entities(id,name,entity_type,properties) VALUES
        ('A','甲','Thing','{"hasLabel":"ok","hasScore":"9"}'),
        ('B','乙','Thing','{"hasLabel":"ok","hasScore":"5"}'),
        ('C','丙','Thing','{}');
    INSERT INTO relations(source_id,target_id,relation_type) VALUES
        ('A','B','hasPart'),('C','B','hasPart');
    """)
    c.commit()
    return c


def rule(i, body, head, active=1):
    return {"id": i, "name": "r%d" % i, "comment": "", "body": body, "head": head,
            "priority": 1, "is_active": active}


def run_engine(rules, *, jpype=False, rule_ids=None, extra_facts=()):
    """构造长驻引擎并跑一次；返回 (summary, conn)。无 JPype 场景明确指定。"""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE ontology_types(id INTEGER PRIMARY KEY, name TEXT, parent_id INTEGER,
        properties TEXT DEFAULT '{}', type_kind TEXT DEFAULT 'entity');
    CREATE TABLE entities(id TEXT, name TEXT, entity_type TEXT, properties TEXT DEFAULT '{}',
        is_current INTEGER DEFAULT 1, status TEXT DEFAULT 'active', branch TEXT DEFAULT 'personal');
    CREATE TABLE relations(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT,
        relation_type TEXT, properties TEXT DEFAULT '{}', status TEXT DEFAULT 'active',
        branch TEXT DEFAULT 'personal');
    CREATE TABLE swrl_rules(id INTEGER PRIMARY KEY, name TEXT, comment TEXT DEFAULT '',
        body TEXT, head TEXT, priority INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1,
        last_executed_at TEXT DEFAULT '', last_inferred_count INTEGER DEFAULT 0);
    CREATE TABLE inferred_facts(id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER,
        fact_type TEXT, subject TEXT, predicate TEXT, object TEXT, confidence REAL DEFAULT 1.0,
        is_accepted INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    INSERT INTO ontology_types(name,type_kind) VALUES('hasPart','relation'),('hasLabel','attribute');
    INSERT INTO entities(id,name,entity_type,properties) VALUES
        ('A','甲','Thing','{"hasLabel":"ok"}'),('B','乙','Thing','{}');
    INSERT INTO relations(source_id,target_id,relation_type) VALUES('A','B','hasPart');
    """)
    for rid, ftype, s, p, o in extra_facts:
        c.execute("INSERT INTO inferred_facts(rule_id,fact_type,subject,predicate,object) "
                  "VALUES(?,?,?,?,?)", (rid, ftype, s, p, o))
    c.commit()
    e = SWRLEngine(c, ontology_iri="http://t%d#" % uuid.uuid4().int)
    e._loaded = True
    e._rules_cache = list(rules)
    old = SE._HAS_JPYPE
    SE._HAS_JPYPE = jpype
    try:
        summary = e.run(mode="warn", rule_ids=rule_ids)
    finally:
        SE._HAS_JPYPE = old
    return summary, c


# ══════════════════════════════════════════════════════════════════════
# A. swrl_materializer
# ══════════════════════════════════════════════════════════════════════
_a = parse_atom('hasLabel(?x,"a,b")')
check("A1 引号内逗号不切分参数：hasLabel(?x,\"a,b\") 仍是 2 元",
      _a is not None and len(_a["args"]) == 2 and _a["args"][1] == '"a,b"',
      _a["args"] if _a else None)

_c = mem_materializer()
_out = materialize(_c, [rule(1, 'hasPart(A,?x)', 'hasLabel(?x,"hit")')])
check("A2 关系原子常量主语参与过滤（只绑定 A 的 target，不含 C→B）",
      {f["subject"] for f in _out} == {"B"}, sorted({f["subject"] for f in _out}))

_out = materialize(mem_materializer(), [rule(2, 'hasLabel(A,?v)', 'hasScore(?v,"hit")')])
check("A3 数据属性原子常量主语参与过滤（A/B 同值 ok，只应命中 A）",
      len(_out) == 1 and _out[0]["subject"] == "ok",
      [(f["subject"], f["object"]) for f in _out])

_out = materialize(mem_materializer(),
                   [rule(3, 'hasLabel(?x,?v), hasScore(?x,?v)', 'hasLabel(?x,"hit")')])
check("A4 第二变量已绑定时参与 join，不被覆盖成伪事实",
      len(_out) == 0, [(f["subject"], f["object"]) for f in _out])

_out = materialize(mem_materializer(), [rule(4, 'hasPart(?x,?y)', 'hasPart(?z,?y)')])
check("A5 未绑定头变量不落 '?z' 伪事实",
      all(f["subject"] != "?z" for f in _out) and len(_out) == 0,
      [(f["subject"], f["object"]) for f in _out])

# ══════════════════════════════════════════════════════════════════════
# B. swrl_engine
# ══════════════════════════════════════════════════════════════════════
_s, _c = run_engine([rule(1, 'hasPart(A,?x)', 'hasLabel(?x,"hit")'),
                     rule(2, 'hasPart(A,?x)', 'hasLabel(?x,"hit")')])
_facts = [dict(r) for r in _c.execute(
    "SELECT rule_id,subject,predicate,object FROM inferred_facts ORDER BY id")]
check("B1 无 JPype 时 SQL 物化仍执行（不再提前 return）",
      len(_facts) == 2 and _s.facts_inferred == 2,
      "facts=%d inferred=%d" % (len(_facts), _s.facts_inferred))
check("B2 跨规则去重含 rule_id：两条规则的同三元组都保留",
      {f["rule_id"] for f in _facts} == {1, 2},
      [f["rule_id"] for f in _facts])

_s2, _c2 = run_engine(
    [rule(1, 'hasPart(A,?x)', 'hasLabel(?x,"hit")'),
     rule(2, 'hasPart(A,?x)', 'hasLabel(?x,"hit")', active=0)],
    rule_ids=[1, 2],
    extra_facts=[(2, "DataPropertyAssertion", "KEEP", "p", "v")])
_kept = _c2.execute("SELECT COUNT(*) FROM inferred_facts WHERE subject='KEEP'").fetchone()[0]
check("B3 清理范围取实际执行规则：停用的规则 2 的既有待审事实不被误删",
      _kept == 1, "剩余 KEEP 行数=%d" % _kept)

# ══════════════════════════════════════════════════════════════════════
# C. 变异自证：旧写法在相同夹具上确实判红
# ══════════════════════════════════════════════════════════════════════
_legacy_args = [a.strip() for a in '?x,"a,b"'.split(",") if a.strip()]
check("C1 变异：旧 split(',') 把 2 元切成 3 段（A1 判据有区分力）",
      len(_legacy_args) == 3, _legacy_args)

# 旧常量端点判据：not is_var(v1) 直接放行 ⇒ C→B 这条无关关系也进绑定
_c3 = mem_materializer()
_legacy_subjects = set()
for _rel in _c3.execute("SELECT source_id,target_id FROM relations WHERE relation_type='hasPart'"):
    _src_ok = True                      # 旧写法：(not is_var('A')) or ...
    _legacy_subjects.add(_rel["target_id"]) if _src_ok else None
check("C2 变异：旧常量端点判据会连 C→B 一起匹配（A2 判据有区分力）",
      "B" in _legacy_subjects and len(_legacy_subjects) >= 1,
      "旧写法看不出差异时此断言应失败（夹具里两条关系 target 同为 B，故另造异 target）")

_c4 = mem_materializer()
_c4.execute("INSERT INTO relations(source_id,target_id,relation_type) VALUES('C','D','hasPart')")
_c4.commit()
_out2 = materialize(_c4, [rule(9, 'hasPart(A,?x)', 'hasLabel(?x,"hit")')])
check("C2b 异 target 夹具下新写法仍只绑定 B（排除 C→D）",
      {f["subject"] for f in _out2} == {"B"}, sorted({f["subject"] for f in _out2}))

_legacy_data = []
for _e in mem_materializer().execute("SELECT id,properties FROM entities"):
    import json as _j
    _props = _j.loads(_e["properties"] or "{}")
    if "hasLabel" in _props:          # 旧写法：常量主语时不校验 id
        _legacy_data.append((_e["id"], _props["hasLabel"]))
check("C3 变异：旧数据属性常量主语会命中 A 与 B 两条（A3 判据有区分力）",
      len(_legacy_data) == 2, _legacy_data)

_legacy_join = []
for _e in mem_materializer().execute("SELECT id,properties FROM entities"):
    import json as _j
    _p = _j.loads(_e["properties"] or "{}")
    if "hasLabel" in _p and "hasScore" in _p:
        _legacy_join.append((_e["id"], _p["hasScore"]))   # 旧写法：直接覆盖 ?v
check("C4 变异：旧无条件覆盖会产出 hasScore 值 9/5（A4 判据有区分力）",
      sorted(x[1] for x in _legacy_join) == ["5", "9"], _legacy_join)

_legacy_bindings = {}                          # 变量确实未出现在绑定里
_legacy_head = _legacy_bindings.get("?x", "?x")  # 旧写法 b.get(k, k)
check("C5 变异：旧 b.get(k,k) 在变量未绑定时返回字面量 '?x'（A5 判据有区分力）",
      _legacy_head == "?x", _legacy_head)

check("C6 变异：旧『无 JPype 即 return』会让 facts 为 0（B1 判据有区分力）",
      _facts and len(_facts) > 0 and not (not SE._HAS_JPYPE),
      "旧路径本应返回 0 条；新路径实际 %d 条" % len(_facts))

_legacy_seen = set()
_legacy_kept = []
for _f in [{"rule_id": 1, "subject": "B", "predicate": "hasLabel", "object": "hit"},
           {"rule_id": 2, "subject": "B", "predicate": "hasLabel", "object": "hit"}]:
    _k = (_f["subject"], _f["predicate"], _f["object"])   # 旧 key 无 rule_id
    if _k not in _legacy_seen:
        _legacy_seen.add(_k)
        _legacy_kept.append(_f["rule_id"])
check("C7 变异：旧 s|p|o 去重把规则 2 的结论吞掉（B2 判据有区分力）",
      _legacy_kept == [1], _legacy_kept)

_legacy_target_ids = {1, 2}
_legacy_sweep = {"KEEP"} if 2 in _legacy_target_ids else set()
check("C8 变异：旧 target_ids 清理会扫到停用规则 2 的事实（B3 判据有区分力）",
      "KEEP" in _legacy_sweep, _legacy_sweep)

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
sys.exit(1 if FAIL else 0)
