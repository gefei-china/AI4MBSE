#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_activity_flow_structure.py — 活动图/状态机「正式流程」结构门禁（2026-12-02 重写）。

背景（用户截图实证）：AI 生成的活动图渲染成「5 节点 / 0 边」的孤立动作方块。
**第一版门禁把自己骗了**：它的 fixture 本身就是非法 SysML
（`activity def` / `flow a -> b;` / `transition a -> b;`），官方校验器报 15 条语法错，
AST 只剩残缺骨架；门禁却在残缺 AST 上断言「补链后的边数」——把「解析失败」当成了
「投影缺链」，还据此写了文档序补链的启发式，把真因藏了两轮。

2026-12-02 探针（IssueProbe 直读 EMF 引用）后的真实结论：
  · `activity def F`      → 语法错（v2 是 `action def F`）
  · `flow a -> b;`        → 语法错（v2 无此写法；控制流是 `first a then b`）
  · `transition a -> b;`  → 语法错（v2 是 `transition first a then b`）
  · 合法写法在 AST 里端点**完整**：SuccessionAsUsage → EndFeatureMembership →
    ReferenceUsage → ReferenceSubsetting → 目标语义节点；TransitionUsage 的源状态挂在
    Membership.memberElement 上。导出器补上 resolve=true 后这些引用都能直读。

判据：
  A 解析器：合法 `first a then b` 全文恢复控制流边；`then done` → 虚拟「结束」
  B 端到端 ACT：开始→动作链→结束，无孤立动作节点
  C 合法但无显式控制流：仍按文档序补成正式流程（且不把 action def 串进链）
  D 显式边保留且不重复
  E 其他视图不受污染（BDD 不出现控制节点）
  F 状态机：合法 `transition first a then b` → 迁移边，无「开始→状态」假边
  G **源码合法性自证**：fixture issue_count==0；非法写法必须被报出（行号+消息），
    且此时**不再补链**、视图不再伪装成正常流程
  + 变异自证 4 组：删补链 / 删控制流恢复 / 删迁移恢复 / 删 issue 透传，均须判红。
"""
import io
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = io.open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ★ 全部用**官方校验器 0 错**的合法写法（issue_count==0 由 G1 判据自证）
WITH_FLOW = '''
package TeleDemo {
    action def transmitFlow {
        action acquireTelemetry;
        action nominalTransmit;
        action degradeTransmit;
        action handleFault;
        first start then acquireTelemetry;
        first acquireTelemetry then nominalTransmit;
        first nominalTransmit then degradeTransmit;
        first degradeTransmit then handleFault;
        first handleFault then done;
    }
}
'''
ACTIONS_ONLY = '''
package TeleDemo {
    action def transmitFlow {
        action handleFault;
        action nominalTransmit;
        action degradeTransmit;
        action acquireTelemetry;
        action finalReport;
    }
}
'''
ILLEGAL_FLOW = '''
package TeleDemo {
    activity def transmitFlow {
        action acquireTelemetry;
        action nominalTransmit;
        flow acquireTelemetry -> nominalTransmit;
    }
}
'''
STM_CODE = '''
package TeleDemo {
    state def flowState {
        state idle;
        state transmitting;
        state fault;
        transition first idle then transmitting;
        transition first transmitting then fault;
    }
}
'''

from core.domain.sysml_ast import parse_text_ast
from services.view_generator import generate_views_from_sysml

# ═══════ G1. fixture 合法性自证（先跑：fixture 非法则后面全是假的） ═══════
print("=== G. 源码合法性自证 ===")
_legal_parsed = parse_text_ast(WITH_FLOW)
check("G1 活动图 fixture 本身合法（issue_count==0）",
      _legal_parsed.get("issue_count") == 0,
      _legal_parsed.get("parse_issues"))
check("G2 状态机 fixture 本身合法（issue_count==0）",
      parse_text_ast(STM_CODE).get("issue_count") == 0)

_illegal = generate_views_from_sysml(ILLEGAL_FLOW, view_types=["ACT"])
_iw = (_illegal["views"]["ACT"].get("warnings") or [""])[0]
check("G3 非法写法被报出且带行号（不再静默）",
      "语法/语义错误" in _iw and "第" in _iw, _iw)
_il_act = _illegal["views"]["ACT"]
check("G4 源码有错时不再补链（视图不伪装成正常流程）",
      len(_il_act["edges"]) == 0, [(e["source"], e["target"]) for e in _il_act["edges"]])

# ═══════ A. 解析器 ═══════
print("=== A. 解析器控制流 ===")
_names = {n["name"] for n in _legal_parsed["nodes"]}
check("A1 恢复开始/结束虚拟控制节点", {"开始", "结束"} <= _names, _names)
_ctl = [(e["source_name"], e["target_name"], e["relation_type"])
        for e in _legal_parsed["edges"] if e["relation_type"] == "控制流"]
check("A2 `first a then b` 全部恢复为控制流边",
      [("acquireTelemetry", "nominalTransmit", "控制流"),
       ("degradeTransmit", "handleFault", "控制流")] == [x for x in _ctl
       if x[0] in ("acquireTelemetry", "degradeTransmit")], _ctl)
check("A3 `first start then a` → 开始→首个动作",
      ("开始", "acquireTelemetry", "控制流") in _ctl, _ctl)
check("A4 `first x then done` → 末个动作→结束",
      ("handleFault", "结束", "控制流") in _ctl, _ctl)

# ═══════ B. 端到端 ACT ═══════
print("=== B. ACT 视图正式流程 ===")
_act = generate_views_from_sysml(WITH_FLOW, view_types=["ACT"])["views"]["ACT"]
_nids = {n["id"] for n in _act["nodes"]}
_e = {(e["source"], e["target"]) for e in _act["edges"]}
check("B1 视图含开始/结束节点", {"开始", "结束"} <= _nids, _nids)
check("B2 存在完整主链 开始→…→结束（非 0 边）",
      len(_act["edges"]) >= 5
      and ("开始", "acquireTelemetry") in _e
      and ("degradeTransmit", "handleFault") in _e
      and ("handleFault", "结束") in _e, _e)
check("B3 无孤立动作节点（usage 每个都至少一进一出）",
      all(any(t == n["id"] for s, t in _e) and any(s == n["id"] for s, t in _e)
          for n in _act["nodes"]
          if n.get("properties", {}).get("kind") == "action"
          and not n.get("properties", {}).get("is_definition")), _e)

# ═══════ C. 合法但无显式控制流 ═══════
print("=== C. 只有 action 声明（合法） ===")
_act2 = generate_views_from_sysml(ACTIONS_ONLY, view_types=["ACT"])["views"]["ACT"]
_e2 = [(e["source"], e["target"]) for e in _act2["edges"]]
check("C1 无显式控制流时仍补成正式流程（开始→5 动作→结束 = 6 条边）",
      len(_e2) == 6 and _e2[0][0] == "开始" and _e2[-1][1] == "结束", _e2)
check("C2 补链不把 action def 当成流程步骤",
      ("开始", "transmitFlow") not in _e2 and ("transmitFlow", "结束") not in _e2, _e2)

# ═══════ D. 不重复 ═══════
_pairs = [(e["source"], e["target"]) for e in _act["edges"]]
check("D1 显式边与补链不重复", len(_pairs) == len(set(_pairs)), _pairs)

# ═══════ E. 其他视图不受污染 ═══════
print("=== E. 其他视图 ===")
_bdd_ids = {n["id"] for n in generate_views_from_sysml(WITH_FLOW, view_types=["BDD"])["views"]["BDD"]["nodes"]}
check("E1 BDD 不出现控制节点", "开始" not in _bdd_ids and "结束" not in _bdd_ids, _bdd_ids)

# ═══════ F. 状态机迁移 ═══════
print("=== F. 状态机迁移 ===")
_stm_parsed = parse_text_ast(STM_CODE)
_tedges = [(e["source_name"], e["target_name"], e["relation_type"])
           for e in _stm_parsed["edges"] if e["relation_type"] == "迁移"]
check("F1 解析器恢复迁移（idle→transmitting→fault）",
      ("idle", "transmitting", "迁移") in _tedges
      and ("transmitting", "fault", "迁移") in _tedges, _tedges)
_stm_view = generate_views_from_sysml(STM_CODE, view_types=["STM"])["views"]["STM"]
check("F2 STM 视图只有 transition 边（无「开始→状态」假控制流）",
      len(_stm_view["edges"]) == 2
      and all(e["kind"] == "transition" for e in _stm_view["edges"]), _stm_view["edges"])

# ═══════ 变异自证 ═══════
print("=== 变异自证 ===")


def _m_no_chain(s):
    a = "            for a, b in zip(seq, seq[1:]):"
    assert s.count(a) == 1, "MA1 锚点失效"
    return s.replace(a, "            for a, b in ():  # 变异：不补文档序流程链", 1)


def _m_no_parse(s):
    a = '    _CTL_TYPES = ("SuccessionAsUsage", "ControlFlow", "Succession")'
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '    _CTL_TYPES = ()', 1)


def _m_no_tr(s):
    a = '        elif n["type"] == "TransitionUsage":'
    assert s.count(a) == 1, "MA3 锚点失效"
    return s.replace(a, '        elif False:  # 变异：不恢复迁移', 1)


def _m_no_issue(s):
    a = "    if _issues:\n        _f = _issues[0] or {}"
    assert s.count(a) == 1, "MA4 锚点失效"
    return s.replace(a, "    if False:  # 变异：不透传源码诊断\n        _f = _issues[0] or {}", 1)


_mut_vg = load_mod("services/view_generator.py", "_p2_vg_m1", _m_no_chain)
try:
    _c_e = [(e["source"], e["target"])
            for e in _mut_vg.generate_views_from_sysml(ACTIONS_ONLY, view_types=["ACT"])["views"]["ACT"]["edges"]]
    check("MA1 删补链 ⇒ C1 判红（无显式边时不补链）", len(_c_e) != 6, _c_e)
except Exception as e:
    check("MA1 删补链 ⇒ C1 判红（无显式边时不补链）", False, "%s: %s" % (type(e).__name__, e))

_mut_ast = load_mod("core/domain/sysml_ast.py", "_p2_ast_m2", _m_no_parse)
try:
    _p2 = _mut_ast.parse_text_ast(WITH_FLOW)
    check("MA2 删控制流恢复 ⇒ A 判红",
          not [e for e in _p2["edges"] if e["relation_type"] == "控制流"])
except Exception as e:
    check("MA2 删控制流恢复 ⇒ A 判红", False, "%s: %s" % (type(e).__name__, e))

_mut_ast3 = load_mod("core/domain/sysml_ast.py", "_p2_ast_m3", _m_no_tr)
try:
    _p3 = _mut_ast3.parse_text_ast(STM_CODE)
    check("MA3 删迁移恢复 ⇒ F1 判红",
          not [e for e in _p3["edges"] if e["relation_type"] == "迁移"])
except Exception as e:
    check("MA3 删迁移恢复 ⇒ F1 判红", False, "%s: %s" % (type(e).__name__, e))

_mut_vg4 = load_mod("services/view_generator.py", "_p2_vg_m4", _m_no_issue)
try:
    _w4 = (_mut_vg4.generate_views_from_sysml(ILLEGAL_FLOW, view_types=["ACT"])["views"]["ACT"]
           .get("warnings") or [""])[0]
    check("MA4 删 issue 透传 ⇒ G3 判红（诊断消失）", "语法/语义错误" not in _w4, _w4)
except Exception as e:
    check("MA4 删 issue 透传 ⇒ G3 判红（诊断消失）", False, "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
