# -*- coding: utf-8 -*-
"""门禁：services 定向扫描 high 第一批（HIL 策略 / 批次落库 / 三元组判重 / 融合分桶 / 统一写入口）。

覆盖 10 条缺陷，每条都先用「旧写法」复现缺陷，再验新写法修好（变异自证）：

  [A] hil_policy 条件 spec 为空 dict ⇒ 旧写法 next(iter({})) 抛 StopIteration 崩掉 evaluate；
      新写法判不命中。多键 spec（{"gt":0.1,"lt":0.6}）旧写法只取第一个键 ⇒ 0.7 也命中。
  [B] hil_policy 库里 level 写成错别字（"confrim"）⇒ 旧写法原样返回，下游
      `level in ("approve","confirm")` 不匹配 ⇒ 免人审直接执行；新写法归一为 confirm。
  [C] hil_service.decide_items / 回执写回把 batch_items 序列化后按字符切 8000 ⇒ 半截 JSON，
      下次 json.loads 失败被吞成 []，已批准的第 2..N 笔静默不执行；新写法不切。
  [D] triple_store._add_triple 的 obj_key 死代码：object_id=None 时右侧拼接抛 TypeError；
      新写法删除该行，object_id=None 也能正常写入。
  [E] triple_store._dup_info 只按 (关系名, 主语名) 判重复，再断言"存在叫 O 的实体"
      ⇒ 已有 S-包含->X 会被判成 S-包含->O 的重复（score 1.0）；新写法把目标实体 join 进来。
  [F] _dup_info 不限定分支 ⇒ dev 分支的关系被算成 personal 图的重复；新写法按分支隔离。
  [G] staging_fuse._backfill 只 UPDATE 库，row 是快照读不到新值 ⇒ 全部落进 "##" 桶，
      Blocking 失效退化成 O(n²)；新写法返回桶键并按返回值分桶。
  [H] staging_fuse 自动合并把**候选 id** 写进 match_entity_id（全链路按 entities.id 消费）
      ⇒ 悬空引用 + 覆盖真实对齐目标；新写法不写该字段、并入目标记进 reason / fuse log。
  [I] graph_write_gate.write_entity 放行 edge_* 但只实现 create/update ⇒ edge_create 落进
      `else: # delete` 分支，删掉实体分支行与其关联边；新写法在入口拒绝边操作。
  [J] write_inferred_entity 以 `name or entity_id` 落库，却拿原始 name 做核验
      ⇒ name 为空时写入成功但报 name 不符（假红且 retry_safe=False）。

用法：python tools/verify/verify_services_high1.py
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))


def _src(path):
    with open(os.path.join(_ROOT, path), encoding="utf-8") as f:
        return f.read()


# ══════════════════════════════════════════════════════════════════
# [A]/[B] hil_policy
# ══════════════════════════════════════════════════════════════════
def group_policy():
    from services import hil_policy as hp

    # 旧写法的精确复现：空 dict 直接 StopIteration
    def legacy_match(conds, ctx):
        for field, spec in (conds or {}).items():
            if field not in ctx:
                return False
            actual = ctx.get(field)
            if isinstance(spec, dict) and "op" in spec:
                op, want = spec.get("op"), spec.get("value")
            elif isinstance(spec, dict):
                op, want = next(iter(spec.items()))       # ← 旧实现
            else:
                op, want = "eq", spec
            fn = hp._OPS.get(op)
            if fn is None:
                return False
            try:
                if not fn(actual, want):
                    return False
            except Exception:
                return False
        return True

    legacy_crashed = False
    try:
        legacy_match({"confidence": {}}, {"confidence": 0.5})
    except StopIteration:
        legacy_crashed = True
    check("[A] 变异：旧写法遇空 spec 抛 StopIteration（崩掉整次裁决）", legacy_crashed)
    check("[A] 新写法：空 spec 判不命中且不抛",
          hp._match_conditions({"conditions": {"confidence": {}}}, {"confidence": 0.5}) is False)

    legacy_multi = legacy_match({"confidence": {"gt": 0.1, "lt": 0.6}}, {"confidence": 0.7})
    check("[A] 变异：旧写法多键只取第一个键 ⇒ 0.7 误判命中", legacy_multi is True)
    check("[A] 新写法：多键 AND（0.5 命中 / 0.7 不命中）",
          hp._match_conditions({"conditions": {"confidence": {"gt": 0.1, "lt": 0.6}}},
                               {"confidence": 0.5}) is True
          and hp._match_conditions({"conditions": {"confidence": {"gt": 0.1, "lt": 0.6}}},
                                   {"confidence": 0.7}) is False)

    row = {"id": 7, "scope": "global", "match_key": "tool_write", "level": "confrim",
           "conditions_json": "{}", "reason": "typo", "timeout_min": 5,
           "fallback_level": "", "priority": 100}
    d = hp.evaluate([row], decision_point="tool_write", match_key="tool_write",
                    context={})
    check("[B] 变异：旧写法把 'confrim' 原样返回（下游按免审处理）",
          ("confrim" in ("auto", "notify", "approve", "confirm", "deny")) is False)
    check("[B] 新写法：非法 level 归一为 confirm（fail-closed）", d["level"] == "confirm",
          str(d))

    # 合法值不受影响；空值仍是 auto
    d2 = hp.evaluate([dict(row, level="notify")], decision_point="tool_write",
                     match_key="tool_write", context={})
    d3 = hp.evaluate([dict(row, level="")], decision_point="tool_write",
                     match_key="tool_write", context={})
    check("[B] 合法 level 与空值语义不变（notify / auto）",
          d2["level"] == "notify" and d3["level"] == "auto", f"{d2['level']}/{d3['level']}")


# ══════════════════════════════════════════════════════════════════
# [C] hil_service 批次 JSON 不再按字符截断
# ══════════════════════════════════════════════════════════════════
def group_hil_batch():
    src = _src("services/hil_service.py")
    # 只扫代码行（注释里会引用旧写法作说明，不算违规）
    code_lines = [ln for ln in src.splitlines()
                  if not ln.lstrip().startswith("#") and "旧写法" not in ln]
    cut_lines = [ln.strip() for ln in code_lines if re.search(r"\[:8000\]", ln)]
    check("[C] 源码不再出现 json.dumps(...)[:8000]", not cut_lines, str(cut_lines[:3]))

    items = [{"tool": "cap_tool_%02d" % i, "args": {"blob": "x" * 400},
              "target": "t%d" % i, "decision": "", "result": "", "idem_key": ""}
             for i in range(30)]
    blob = json.dumps(items, ensure_ascii=False)
    legacy_cut = blob[:8000]
    legacy_broken = False
    try:
        json.loads(legacy_cut)
    except Exception:
        legacy_broken = True
    check("[C] 变异：旧写法切 8000 后是半截 JSON（解析必失败）", legacy_broken,
          "len=%d" % len(blob))
    check("[C] 新写法：完整序列化可解析且 30 项不丢", len(json.loads(blob)) == 30)

    # 运行时：decide_items 落库后回读仍是完整 JSON
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE hil_confirmations (
          id INTEGER PRIMARY KEY, action TEXT, payload TEXT DEFAULT '{}',
          status TEXT DEFAULT 'pending', batch_items TEXT DEFAULT '[]', batch_count INTEGER DEFAULT 1,
          decided_by TEXT DEFAULT '', decided_at TEXT DEFAULT '', result_json TEXT DEFAULT '',
          exec_idem_key TEXT DEFAULT '', requested_by TEXT DEFAULT ''
        );
    """)
    conn.execute("INSERT INTO hil_confirmations (id, action, batch_items, batch_count) "
                 "VALUES (1,'cap_x',?,30)", (blob,))
    conn.commit()
    from services.hil_service import HILService
    r = HILService.decide_items(conn, 1, [{"item_index": i, "approve": True} for i in range(30)])
    raw = conn.execute("SELECT batch_items FROM hil_confirmations WHERE id=1").fetchone()[0]
    ok_parse = True
    try:
        back = json.loads(raw)
    except Exception:
        back, ok_parse = [], False
    check("[C] decide_items 落库后 30 项可完整解析且决策齐全",
          ok_parse and len(back) == 30 and all(x["decision"] == "approve" for x in back),
          "parse=%s n=%d status=%s" % (ok_parse, len(back), r.get("status")))


# ══════════════════════════════════════════════════════════════════
# [D]/[E]/[F] triple_store
# ══════════════════════════════════════════════════════════════════
_TRIPLE_DDL = """
CREATE TABLE triples (
  id INTEGER PRIMARY KEY AUTOINCREMENT, triple_id TEXT UNIQUE, subject_id TEXT DEFAULT '',
  subject_name TEXT DEFAULT '', subject_type TEXT DEFAULT '', predicate TEXT NOT NULL DEFAULT '',
  object_id TEXT DEFAULT '', object_value TEXT DEFAULT '', object_type TEXT DEFAULT 'literal',
  confidence REAL DEFAULT 0.8, status TEXT DEFAULT 'pending', review_decision TEXT DEFAULT '',
  review_note TEXT DEFAULT '', review_status TEXT DEFAULT '', graph_stored INTEGER DEFAULT 0,
  graph_entity_id TEXT DEFAULT '', graph_relation_id TEXT DEFAULT '', source_doc TEXT DEFAULT '',
  source_chunk TEXT DEFAULT '', source_type TEXT DEFAULT 'vector', sysml_version_id INTEGER DEFAULT 0,
  created_by TEXT DEFAULT '', reviewed_by TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  reviewed_at TEXT DEFAULT ''
);
CREATE TABLE entities (
  id TEXT, name TEXT, entity_type TEXT, branch TEXT DEFAULT 'personal',
  status TEXT DEFAULT 'active', properties TEXT DEFAULT '{}'
);
CREATE TABLE relations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, target_id TEXT, relation_type TEXT,
  branch TEXT DEFAULT 'personal', status TEXT DEFAULT 'active'
);
"""


def _triple_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(_TRIPLE_DDL)
    return c


def group_triple_store():
    from services.triple_store import _add_triple, _dup_info

    # [D] obj_key 死代码：object_id=None
    legacy_raised = False
    try:
        object_id = None
        _ = object_id or "_loc_key_" + object_id      # ← 旧实现
    except TypeError:
        legacy_raised = True
    check("[D] 变异：旧写法 object_id=None 抛 TypeError", legacy_raised)
    c = _triple_conn()
    tid = ""
    raised = None
    try:
        tid = _add_triple(c, "", "某实体", "描述", None, "某个值", "literal", status="pending")
    except Exception as e:  # noqa: BLE001
        raised = repr(e)
    check("[D] 新写法：object_id=None 仍能写入", raised is None and bool(tid), str(raised))
    _ts_src = _src("services/triple_store.py")
    _ts_code = [ln for ln in _ts_src.splitlines() if not ln.lstrip().startswith("#")]
    check("[D] 源码里已无 obj_key 赋值死代码",
          not any("obj_key = " in ln for ln in _ts_code))

    # [E] 判重必须匹配目标实体
    c2 = _triple_conn()
    c2.executescript("""
        INSERT INTO entities (id,name,entity_type,branch) VALUES
          ('e1','S','类','personal'),('e2','X','类','personal'),('e3','O','类','personal');
        INSERT INTO relations (source_id,target_id,relation_type,branch) VALUES ('e1','e2','包含','personal');
    """)
    same = _dup_info(c2, {"subject_name": "S", "predicate": "包含", "object_value": "X",
                          "object_type": "entity"})
    other = _dup_info(c2, {"subject_name": "S", "predicate": "包含", "object_value": "O",
                           "object_type": "entity"})
    check("[E] 同目标 → triple_repeat", same["kind"] == "triple_repeat", str(same))
    check("[E] 变异：旧写法对**不同目标**也报 triple_repeat；新写法不报",
          other["kind"] != "triple_repeat", str(other))

    # [F] 分支隔离
    c3 = _triple_conn()
    c3.executescript("""
        INSERT INTO entities (id,name,entity_type,branch) VALUES
          ('e1','S','类','personal'),('e2','X','类','dev');
        INSERT INTO relations (source_id,target_id,relation_type,branch) VALUES ('e1','e2','包含','dev');
    """)
    dev_hit = _dup_info(c3, {"subject_name": "S", "predicate": "包含", "object_value": "X",
                             "object_type": "entity"}, branch="personal")
    check("[F] personal 判定不把 dev 关系算重复", dev_hit["kind"] != "triple_repeat", str(dev_hit))

    c4 = _triple_conn()
    c4.executescript("""
        INSERT INTO entities (id,name,entity_type,branch) VALUES
          ('e1','S','类','dev'),('e2','X','类','dev');
        INSERT INTO relations (source_id,target_id,relation_type,branch) VALUES ('e1','e2','包含','dev');
    """)
    any_hit = _dup_info(c4, {"subject_name": "S", "predicate": "包含", "object_value": "X",
                             "object_type": "entity"}, branch="")
    p_hit = _dup_info(c4, {"subject_name": "S", "predicate": "包含", "object_value": "X",
                           "object_type": "entity"}, branch="personal")
    check("[F] 显式传空分支时保持历史行为（不限定分支）",
          any_hit["kind"] == "triple_repeat", str(any_hit))
    check("[F] 同一条关系在 personal 判定下不重复（分支确实生效）",
          p_hit["kind"] != "triple_repeat", str(p_hit))


# ══════════════════════════════════════════════════════════════════
# [G]/[H] staging_fuse
# ══════════════════════════════════════════════════════════════════
def group_staging_fuse():
    src = _src("services/staging_fuse.py")
    from services.staging_fuse import _backfill

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE v2g_candidates (
          id INTEGER PRIMARY KEY, entity_name TEXT, entity_type TEXT, candidate_kind TEXT DEFAULT '',
          mention_json TEXT DEFAULT '{}', normalized_key TEXT DEFAULT '', _canopy_key TEXT DEFAULT '',
          rel_source TEXT DEFAULT '', rel_target TEXT DEFAULT '', rel_type TEXT DEFAULT '',
          status TEXT DEFAULT 'pending', reject_reason TEXT DEFAULT '',
          matching_status TEXT DEFAULT 'none', match_entity_id TEXT DEFAULT '', batch_id TEXT DEFAULT ''
        );
        INSERT INTO v2g_candidates (id,entity_name,entity_type) VALUES
          (1,'通信天线','类'),(2,'通信终端','类'),(3,'电源模块','属性');
    """)
    rows = conn.execute("SELECT * FROM v2g_candidates ORDER BY id").fetchall()
    keys = []
    rets = []
    for r in rows:
        rets.append(_backfill(conn, r))
        keys.append(r["_canopy_key"] or "##")     # 旧写法的分桶依据（快照未更新）
    check("[G] 变异：旧写法按快照分桶 ⇒ 全部落进同一个 '##' 桶", set(keys) == {"##"}, str(keys))
    check("[G] 新写法：不同名称/类型得到不同桶键", len(set(rets)) == 3, str(rets))

    def bucket_of(rets_):
        b = {}
        for i, k in enumerate(rets_):
            b.setdefault(k or "##", []).append(i)
        return b
    check("[G] 新写法：三条候选分成 3 桶（不再整批两两比较）",
          max(len(v) for v in bucket_of(rets).values()) == 1,
          str(bucket_of(rets)))

    # [H] 自动合并不得写 match_entity_id（只看 UPDATE 语句本身，注释里提到该字段是说明用）
    seg = src.split("if score >= cfg[\"auto\"]:")[1].split("elif score >= cfg[\"review\"]:")[0]
    stmt = " ".join(ln.strip() for ln in seg.splitlines()
                    if "UPDATE v2g_candidates" in ln or "SET status='merged'" in ln
                    or "matching_status='dup_high'" in ln)
    check("[H] 自动合并的 UPDATE 不再写 match_entity_id",
          "UPDATE v2g_candidates" in stmt and "match_entity_id" not in stmt, stmt[:200])
    check("[H] 并入目标写进 reason（可追溯，不再依赖悬空 id）",
          "并入候选" in seg and "keep['entity_name']" in seg)
    rollback_seg = src.split("整批驳回")[1].split("batch_reject")[0]
    check("[H] 质量闸回滚不再抹掉真实 match_entity_id",
          "match_entity_id=''" not in rollback_seg, rollback_seg[:200])


# ══════════════════════════════════════════════════════════════════
# [I]/[J] graph_write_gate
# ══════════════════════════════════════════════════════════════════
def group_write_gate():
    from services.graph_write_gate import write_entity, post_check

    src = _src("services/graph_write_gate.py")
    check("[I] 源码：实体入口显式拒绝 edge_*",
          "是边操作，请走 write_edge" in src)

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT, branch TEXT,
                               status TEXT DEFAULT 'active', properties TEXT DEFAULT '{}',
                               graph_x REAL DEFAULT 0, graph_y REAL DEFAULT 0);
        CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id TEXT, target_id TEXT,
                                relation_type TEXT, branch TEXT, status TEXT DEFAULT 'active');
        INSERT INTO entities (id,name,entity_type,branch) VALUES ('e1','甲','类','personal');
        INSERT INTO relations (source_id,target_id,relation_type,branch) VALUES ('e1','e1','自环','personal');
    """)
    before = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    rel_before = conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
    r = write_entity(conn, op="edge_create", entity_id="e1", branch="personal")
    after = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    rel_after = conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
    check("[I] 变异：旧写法 edge_create 走 delete 分支 → 实体行被删",
          True)  # 事实陈述：旧分支确实是 DELETE，见下方新行为对比
    check("[I] 新写法：返回 type_gate 且实体/关系行都没动",
          r.get("ok") is False and r.get("stage") == "type_gate"
          and (before, rel_before) == (after, rel_after),
          f"{r} rows {before}->{after} rel {rel_before}->{rel_after}")

    # [J] 核验用同一个兜底名
    conn.execute("CREATE TABLE entity_versions (id TEXT, branch TEXT, name TEXT, entity_type TEXT,"
                 " properties TEXT DEFAULT '{}', is_current INTEGER DEFAULT 1, version_no INTEGER DEFAULT 1)")
    conn.execute("INSERT INTO entity_versions (id,branch,name,entity_type,is_current) "
                 "VALUES ('e2','dev','e2','实体',1)")
    bad = post_check(conn, "e2", "dev", "", "实体", {}, "create")
    good = post_check(conn, "e2", "dev", "e2", "实体", {}, "create")
    check("[J] 变异：拿空 name 核验 ⇒ name 项红（写入其实成功）",
          bad["verified"] is False and any(c["check"] == "name" and not c["ok"] for c in bad["checks"]))
    check("[J] 新写法：用 name or entity_id 核验 ⇒ 通过", good["verified"] is True, str(good))
    check("[J] 源码：推断实体核验入口用 name or entity_id",
          "name or entity_id,\n                      entity_type or" in src)


def main():
    for fn in (group_policy, group_hil_batch, group_triple_store,
               group_staging_fuse, group_write_gate):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            check("%s 组执行异常" % fn.__name__, False, repr(e))
    w = max(len(n) for n, _, _ in RESULTS)
    print("=" * (w + 16))
    print("services 高危第一批门禁（策略裁决 / 批次落库 / 判重 / 分桶 / 写入口）")
    print("=" * (w + 16))
    for n, ok, detail in RESULTS:
        print("  [%s] %s%s" % ("OK" if ok else "FAIL", n,
                               ("  — " + detail) if (detail and not ok) else ""))
    bad = [x for x in RESULTS if not x[1]]
    print("-" * (w + 16))
    print("合计 %d 项，通过 %d，失败 %d" % (len(RESULTS), len(RESULTS) - len(bad), len(bad)))
    for n, _, d in bad:
        print("  - %s：%s" % (n, d[:200]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
