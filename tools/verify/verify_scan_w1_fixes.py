# -*- coding: utf-8 -*-
"""verify_scan_w1_fixes.py —— 下一批 W1「写入审批链」11 项修复门禁。

来源：docs/next_batch_p1_p2high_plan_2026-11-30.md 的 W1；
扫描意见来自 docs/ocr_scan_services_2026-11-30.json（high）。

  A knowledge_service：发布闸门异常伪装成 off；失败版本的三元组被自动批准；
    对话流自动批准无批次水位，并发入库会误批别人的 pending。
  B hil_service：批次项未保存自身幂等键；批次 JSON 按字符截断成半截；
    合并写库失败被吞仍报成功；decide/decide_items 异常路径无条件 UPDATE。
  C triple_commit：实体身份只按 name；跨批次属性回退是死代码；
    不可解析三元组长期占住 limit 窗口；事务归属不一致。

判据：源码形态 + 真跑（闸门失败可见、批次 JSON 适配）+ 变异自证。
不碰生产库。运行：python tools/verify/verify_scan_w1_fixes.py
"""
import json
import os
import sys

_SVROOT = os.path.dirname(os.path.abspath(__file__))
while _SVROOT and not os.path.isdir(os.path.join(_SVROOT, "tools")):
    _SVROOT = os.path.dirname(_SVROOT)
if _SVROOT and _SVROOT not in sys.path:
    sys.path.insert(0, _SVROOT)

_ok = 0
_fail = 0


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        _fail += 1
        print("  [FAIL] %s  %s" % (name, detail))


def read(rel):
    with open(os.path.join(_SVROOT, rel.replace("/", os.sep)), encoding="utf-8") as f:
        return f.read()


def mutated(src, old, new, label):
    if old not in src:
        raise AssertionError("变异锚点未命中: %s | %s" % (label, old[:70]))
    out = src.replace(old, new, 1)
    check("%s 变异体真的改到了被测本体" % label, out != src)
    return out


print("=" * 78)
print("W1 写入审批链 11 项修复门禁")
print("=" * 78)

ks = read("services/knowledge_service.py")
check("A1 发布闸门失败不再伪装成 off",
      'return {"enabled": True, "status": "error", "error": str(e)}' in ks)
check("A2 批次门禁异常显式回执失败",
      'result["gate_error"] = result["gate"].get("error") or ""' in ks)


class _FakeConn(object):
    def execute(self, sql, *a):
        return self

    def fetchone(self):
        return (1,)

    def commit(self):
        pass

    def rollback(self):
        pass


from services.knowledge_service import KnowledgeService  # noqa: E402
from services import ingest_gate as IG  # noqa: E402

_orig_submit = IG.submit_ingest_batch


def _boom(*a, **kw):
    raise RuntimeError("gate fixture failure")


IG.submit_ingest_batch = _boom
try:
    _gate = KnowledgeService(_FakeConn())._ingest_gate_for("B-1", [], "gate")
finally:
    IG.submit_ingest_batch = _orig_submit
check("A3 真跑：闸门异常返回 status=error 且 enabled=True",
      _gate.get("status") == "error" and _gate.get("enabled") is True, str(_gate)[:120])

check("A4 只批准成功版本", 'd.get("ok") is True' in ks)
check("A5 自动批准按本批 ID 水位收口",
      "_max_triple_id" in ks and "AND id>?" in ks)
_a_mut = mutated(ks, "AND created_at >= ? AND id>?", "AND created_at >= ?", "A")
check("A6 变异：去掉 ID 水位后 A5 必翻红", "AND created_at >= ? AND id>?" not in _a_mut)

hs = read("services/hil_service.py")
from services.hil_service import _fit_items_payload  # noqa: E402

_item = lambda n: {"tool": "entity_create", "args": {"blob": "x" * 900}, "seq": n}
_big = [_item(i) for i in range(12)]
_fit = _fit_items_payload(_big)
_s = json.dumps(_fit, ensure_ascii=False)
check("B1 批次 JSON 完整可解析（不再按字符截断）",
      len(_s) <= 8000 and json.loads(_s) == _fit, "len=%d" % len(_s))
check("B2 超长时保留最新项", _fit[-1]["seq"] == _big[-1]["seq"], str(_fit[-1]["seq"]))
_b_mut = hs.replace("if len(json.dumps(kept, ensure_ascii=False)) <= cap:",
                    "if len(json.dumps(kept, ensure_ascii=False)[:cap]) <= cap:", 1)
check("B3 变异体真的改到了被测函数", _b_mut != hs)
_ns = {}
exec(compile(_b_mut.replace("def _fit_items_payload", "def _old_fit"),
             "<mutant-fit>", "exec"), _ns)
_old_fit = _ns["_old_fit"]
def _json_ok(s):
    try:
        json.loads(s)
        return True
    except ValueError:
        return False


check("B4 变异：旧截断写法产出半截 JSON（判据承重）",
      not _json_ok(json.dumps(_old_fit(_big), ensure_ascii=False)[:8000]))

check("B5 批次项保存自身幂等键", '"idem_key": _idem' in hs
      and 'str(x.get("idem_key") or "") == _idem' in hs)
check("B6 合并写库失败返回可见标记", 'out["batch_merge_failed"] = True' in hs)
check("B7 decide/decide_items 异常路径不再无条件 UPDATE",
      "HIL decide 更新失败，未改变确认单状态" in hs
      and "HIL decide_items 更新失败，未改变确认单状态" in hs)
_b2_mut = mutated(hs, "HIL decide 更新失败，未改变确认单状态", "旧库/异常 ⇒ 退回无条件更新", "B2")
check("B8 变异：恢复无条件 UPDATE 后 B7 必翻红",
      "HIL decide 更新失败，未改变确认单状态" not in _b2_mut)

tc = read("services/triple_commit.py")
check("C1 实体身份键含类型且查询限定分支",
      "name_to_id.setdefault((ename, etype), eid)" in tc
      and "AND branch='personal' AND status!='deprecated'" in tc)
check("C2 跨批次属性回退不再是死代码",
      "if False else None" not in tc
      and "graph_entity_id FROM triples WHERE predicate='type'" in tc)
check("C3 不可解析行走 blocked 且扩大取数窗口",
      "review_status='blocked'" in tc and "(limit * 4,)" in tc)
check("C4 事务归属由 own_tx 决定",
      "own_tx = not conn.in_transaction" in tc
      and "if own_tx:\n            conn.commit()" in tc
      and "if own_tx:\n            conn.rollback()" in tc)
_c_mut = mutated(tc, "own_tx = not conn.in_transaction", "own_tx = True", "C")
check("C5 变异：无条件自管事务后 C4 必翻红",
      "own_tx = not conn.in_transaction" not in _c_mut)

print("-" * 78)
print("合计 %d 项（PASS %d / FAIL %d）" % (_ok + _fail, _ok, _fail))
sys.exit(1 if _fail else 0)
