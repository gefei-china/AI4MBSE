# -*- coding: utf-8 -*-
"""ocr scan（services 批 high）W2b：本体迁移正确性 4 项修复门禁（2026-11-30）。

来源：docs/next_batch_p1_p2high_plan_2026-11-30.md 的 W2b 波次。
覆盖：
  A1 `_xsd_convert`：None 不再变成字符串 "None"；补 date / dateTime 分支
  A2 违例按 kind 分别截断（原合并后切前 N ⇒ card_src/card_tgt 被 domain 挤掉）
  A3 build_plan 的 op payload 带 domain_classes（原 dry-run 从库读域、apply 从 payload 读 ⇒ 范围不一致）
  A4 save_plan 允许 failed 行重建（原把 failed 当"已处理" ⇒ saved=0、plan_id 返回 0）
  B. 变异自证：旧写法在相同夹具上确实判红
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.ontology_migration import (  # noqa: E402
    _xsd_convert, build_plan, save_plan, validate_relation_instances)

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
# A1. 类型转换
# ══════════════════════════════════════════════════════════════════════
check("A1a string/enum 遇 None 返回 None（旧写法产出字符串 'None'）",
      _xsd_convert(None, "string") is None and _xsd_convert(None, "enum") is None,
      (_xsd_convert(None, "string"), _xsd_convert(None, "enum")))
check("A1b date 合法日期可转换、非法日历日被拒",
      _xsd_convert("2026-11-30", "date") == "2026-11-30"
      and _xsd_convert("2026-02-30", "date") is None,
      (_xsd_convert("2026-11-30", "date"), _xsd_convert("2026-02-30", "date")))
check("A1c dateTime 含 Z 与无 Z 均可转换",
      _xsd_convert("2026-11-30T10:00:00", "dateTime") is not None
      and _xsd_convert("2026-11-30T10:00:00Z", "dateTime") is not None,
      (_xsd_convert("2026-11-30T10:00:00Z", "dateTime")))


# ══════════════════════════════════════════════════════════════════════
# A2. 按 kind 截断：域违例 60 条 + 基数违例 1 条，limit=50
# ══════════════════════════════════════════════════════════════════════
_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
_c.executescript("""
CREATE TABLE entities(id TEXT,name TEXT,entity_type TEXT,properties TEXT,
    is_current INTEGER DEFAULT 1,status TEXT DEFAULT 'active');
CREATE TABLE relations(id INTEGER PRIMARY KEY,source_id TEXT,target_id TEXT,
    relation_type TEXT,status TEXT DEFAULT 'active');
""")
for _i in range(1, 64):
    _c.execute("INSERT INTO entities VALUES(?,?,?,?,1,'active')",
               ("E%d" % _i, "e%d" % _i, "WrongType", "{}"))
for _i in range(1, 65):
    _c.execute("INSERT INTO relations VALUES(?,?,?,'r','active')",
               (_i, "E1", "E%d" % (_i % 63 + 1)))
_c.commit()
_cons = {"allowed_values": {"src": ["RightType"]}, "card_src": {"max": 3}}
_viol = validate_relation_instances(_c, "r", _cons, limit_per_kind=50)
_kinds = {}
for _x in _viol:
    _kinds[_x["kind"]] = _kinds.get(_x["kind"], 0) + 1
check("A2 按 kind 分别截断：domain 50 条 + card_src 仍在报告里",
      _kinds.get("domain") == 50 and _kinds.get("card_src", 0) >= 1, _kinds)


# ══════════════════════════════════════════════════════════════════════
# A3. build_plan payload 的 domain_classes 与 apply 范围一致
# ══════════════════════════════════════════════════════════════════════
_c3 = sqlite3.connect(":memory:")
_c3.row_factory = sqlite3.Row
_c3.executescript("""
CREATE TABLE ontology_versions(id INTEGER PRIMARY KEY,status TEXT,released_at TEXT DEFAULT '');
CREATE TABLE ontology_change_logs(id INTEGER PRIMARY KEY,action TEXT,before TEXT,after TEXT,
    created_at TEXT DEFAULT '2026-11-30 00:00:00');
CREATE TABLE ontology_types(id INTEGER PRIMARY KEY,name TEXT,type_kind TEXT,
    properties TEXT DEFAULT '{}',constraints TEXT DEFAULT '{}');
CREATE TABLE entities(id TEXT,name TEXT,entity_type TEXT,properties TEXT DEFAULT '{}',
    is_current INTEGER DEFAULT 1,status TEXT DEFAULT 'active',branch TEXT DEFAULT 'personal');
CREATE TABLE relations(id INTEGER PRIMARY KEY,source_id TEXT,target_id TEXT,
    relation_type TEXT,status TEXT DEFAULT 'active');
""")
_c3.execute("INSERT INTO ontology_types VALUES(1,'mass','attribute',"
            "'{\"type\":\"string\"}','{\"domain_classes\":[\"Widget\"],\"xsd_type\":\"int\"}')")
for _eid, _et, _props in (("W1", "Widget", '{"mass":"1"}'),
                          ("W2", "Widget", '{"mass":"2"}'),
                          ("G1", "Gadget", '{"mass":"3"}')):
    _c3.execute("INSERT INTO entities(id,name,entity_type,properties,is_current,status) "
                "VALUES(?,?,?,?,1,'active')", (_eid, _eid, _et, _props))
_bef = {"name": "mass", "type_kind": "attribute",
        "constraints": {"domain_classes": ["Widget"], "xsd_type": "string"}}
_aft = {"name": "mass", "type_kind": "attribute",
        "constraints": {"domain_classes": ["Widget"], "xsd_type": "int"}}
_c3.execute("INSERT INTO ontology_change_logs(action,before,after) VALUES('update',?,?)",
            (json.dumps(_bef), json.dumps(_aft)))
_c3.commit()
_plan = build_plan(_c3)
_conv = [o for o in _plan["ops"] if o["op_type"] == "convert_prop_values"]
check("A3a build_plan 的 convert_prop_values payload 带 domain_classes",
      bool(_conv) and _conv[0]["payload"].get("domain_classes") == ["Widget"],
      [_o["payload"].get("domain_classes") for _o in _conv])
if _conv:
    _dom = _conv[0]["payload"]["domain_classes"]
    _in_scope = _c3.execute(
        "SELECT COUNT(*) FROM entities WHERE status!='deprecated' AND entity_type IN (%s)"
        % ",".join("?" * len(_dom)), tuple(_dom)).fetchone()[0]
    check("A3b dry-run 估算与 payload 域内实体数一致（域外 Gadget 不计）",
          _in_scope == _conv[0]["affected"],
          "域内=%d affected=%d" % (_in_scope, _conv[0]["affected"]))


# ══════════════════════════════════════════════════════════════════════
# A4. failed 允许重建
# ══════════════════════════════════════════════════════════════════════
def _plan_db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE ontology_instance_migrations(id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id INTEGER,change_log_id INTEGER,version_id INTEGER,op_type TEXT,target TEXT,
        payload TEXT,affected INTEGER,sample TEXT,status TEXT,created_by TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP);
    """)
    return c


_c4 = _plan_db()
_c4.execute("INSERT INTO ontology_instance_migrations(plan_id,change_log_id,op_type,target,payload,status) "
            "VALUES(1,7,'flag_violations','X','{}','failed')")
_c4.commit()
_op = {"op_type": "flag_violations", "target": "X", "change_log_id": 7,
       "payload": {}, "affected": 1}
_pid = save_plan(_c4, {"ops": [_op]}, {})
check("A4a failed 行不挡重建：plan_id 非 0", _pid != 0, _pid)
_c4b = _plan_db()
_c4b.execute("INSERT INTO ontology_instance_migrations(plan_id,change_log_id,op_type,target,payload,status) "
             "VALUES(1,7,'flag_violations','X','{}','pending')")
_c4b.commit()
check("A4b pending 行仍然挡重复（去重能力没丢）",
      save_plan(_c4b, {"ops": [_op]}, {}) == 0)


# ══════════════════════════════════════════════════════════════════════
# B. 变异自证
# ══════════════════════════════════════════════════════════════════════
check("B1 变异：旧 str(None) 产出 'None'（A1a 判据有区分力）",
      str(None) == "None" and _xsd_convert(None, "string") is None)

_legacy_cut = [{"kind": "domain"}] * 60 + [{"kind": "card_src"}]
check("B2 变异：旧 out[:50] 把唯一 card_src 切掉（A2 判据有区分力）",
      not any(x["kind"] == "card_src" for x in _legacy_cut[:50])
      and any(x["kind"] == "card_src" for x in _viol))

_legacy_payload = {"prop_key": "mass", "from_type": "string", "to_type": "int"}
check("B3 变异：旧 payload 无 domain_classes ⇒ apply 会扫全表 3 条（A3 判据有区分力）",
      "domain_classes" not in _legacy_payload
      and _c3.execute("SELECT COUNT(*) FROM entities WHERE status!='deprecated'").fetchone()[0] == 3)

_c5 = _plan_db()
_c5.execute("INSERT INTO ontology_instance_migrations(plan_id,change_log_id,op_type,target,payload,status) "
            "VALUES(1,7,'flag_violations','X','{}','failed')")
_c5.commit()
_legacy_dup = _c5.execute(
    "SELECT id FROM ontology_instance_migrations WHERE op_type=? AND target=? "
    "AND status!='dismissed' LIMIT 1", ("flag_violations", "X")).fetchone()
check("B4 变异：旧 status!='dismissed' 把 failed 当重复（A4 判据有区分力）",
      _legacy_dup is not None and _pid != 0)

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
sys.exit(1 if FAIL else 0)
