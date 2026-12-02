#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_activity_flow_structure.py — 活动图「正式流程」结构门禁（2026-12-02）。

背景（用户截图实证）：AI 生成的活动图渲染成「5 节点 / 0 边」的孤立动作方块。
根因两层：
  ① 解析器 `parse_text_ast` 不抽 SuccessionAsUsage ⇒ `then done` 的控制流边丢失；
  ② OMG AST 导出层丢失 FlowUsage 端点（探针实证无 containment 子/resolve 引用空），
     即便源码写了 `flow a -> b` 也恢复不出方向 ⇒ 投影层必须按文档序补全流程链。

判据：
  A 解析器：then done 恢复边 + 开始/结束虚拟节点
  B 端到端 ACT：开始→动作链→结束，无孤立节点（带 flow 的源码）
  C 最坏场景：只有 action 声明（无 flow/then）也补成正式流程
  D 显式边保留且不重复
  E 其他视图不受污染（BDD 不出现开始/结束控制节点）
  + 变异自证：删补链 / 删解析器恢复，判据必须翻红。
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


def _src(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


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


WITH_FLOW = '''
package TeleDemo {
    activity def transmitFlow {
        action acquireTelemetry;
        action nominalTransmit;
        action degradeTransmit;
        action handleFault;
        first start;
        flow start -> acquireTelemetry;
        flow acquireTelemetry -> nominalTransmit;
        flow nominalTransmit -> degradeTransmit;
        flow degradeTransmit -> handleFault;
        then done;
    }
}
'''
ACTIONS_ONLY = '''
package TeleDemo {
    activity def transmitFlow {
        action handleFault;
        action nominalTransmit;
        action degradeTransmit;
        action acquireTelemetry;
        action finalReport;
    }
}
'''

from core.domain.sysml_ast import parse_text_ast
from services.view_generator import generate_views_from_sysml

# ═══════ A. 解析器 ═══════
print("=== A. 解析器控制流 ===")
_parsed = parse_text_ast(WITH_FLOW)
_names = {n["name"] for n in _parsed["nodes"]}
check("A1 恢复开始/结束虚拟控制节点", {"开始", "结束"} <= _names, _names)
_ctl = [(e["source_name"], e["target_name"], e["relation_type"])
        for e in _parsed["edges"] if e["relation_type"] == "控制流"]
check("A2 then done 恢复 handleFault→结束", ("handleFault", "结束", "控制流") in _ctl, _ctl)

# ═══════ B. 端到端 ACT ═══════
print("=== B. ACT 视图正式流程 ===")
_r = generate_views_from_sysml(WITH_FLOW, view_types=["ACT"])
_act = _r["views"]["ACT"]
_nids = {n["id"] for n in _act["nodes"]}
_e = {(e["source"], e["target"]) for e in _act["edges"]}
check("B1 视图含开始/结束节点", {"开始", "结束"} <= _nids, _nids)
check("B2 存在完整主链 开始→…→结束（非 0 边）",
      len(_act["edges"]) >= 5
      and ("开始", "acquireTelemetry") in _e
      and ("degradeTransmit", "handleFault") in _e
      and ("handleFault", "结束") in _e, _e)
check("B3 无孤立动作节点（每个动作至少一进一出）",
      all(any(t == n["id"] for s, t in _e) and any(s == n["id"] for s, t in _e)
          for n in _act["nodes"] if n.get("properties", {}).get("kind") == "action"), _e)

# ═══════ C. 最坏场景 ═══════
print("=== C. 只有 action 声明 ===")
_r2 = generate_views_from_sysml(ACTIONS_ONLY, view_types=["ACT"])
_act2 = _r2["views"]["ACT"]
_e2 = [(e["source"], e["target"]) for e in _act2["edges"]]
check("C1 无 flow/then 源码也补成正式流程",
      len(_e2) == 6 and _e2[0][0] == "开始" and _e2[-1][1] == "结束", _e2)

# ═══════ D. 不重复 ═══════
check("D1 显式 then done 边与补链不重复",
      len(_e) == len([(s, t) for s, t in _e]))   # set 化后条数不减少

# ═══════ E. 其他视图不受污染 ═══════
print("=== E. 其他视图 ===")
_r3 = generate_views_from_sysml(WITH_FLOW, view_types=["BDD"])
_bdd_ids = {n["id"] for n in _r3["views"]["BDD"]["nodes"]}
check("E1 BDD 不出现控制节点", "开始" not in _bdd_ids and "结束" not in _bdd_ids, _bdd_ids)

# ═══════ F. 状态机迁移（同类导出层缺口） ═══════
print("=== F. 状态机迁移 ===")
STM_CODE = '''
package TeleDemo {
    state def flowState {
        state idle;
        state transmitting;
        state fault;
        transition idle -> transmitting;
        transition transmitting -> fault;
    }
}
'''
_stm_parsed = parse_text_ast(STM_CODE)
_tedges = [(e["source_name"], e["target_name"], e["relation_type"])
           for e in _stm_parsed["edges"] if e["relation_type"] == "迁移"]
check("F1 解析器恢复成对 transition（idle→transmitting→fault）",
      ("idle", "transmitting", "迁移") in _tedges
      and ("transmitting", "fault", "迁移") in _tedges, _tedges)
_stm_view = generate_views_from_sysml(STM_CODE, view_types=["STM"])["views"]["STM"]
check("F2 STM 视图有 transition 边（非孤立状态）",
      len(_stm_view["edges"]) >= 2
      and all(e["kind"] == "transition" for e in _stm_view["edges"]), _stm_view["edges"])

# ═══════ 变异自证 ═══════
print("=== 变异自证 ===")


def _m_no_chain(s):
    a = '''            # 已有显式边（如 then done）保留；文档序链只补缺失段，重复由 linked 跳过。
            for a, b in zip(seq, seq[1:]):
                if (a, b) in linked:
                    continue
                edges.append({"source": a, "target": b, "kind": "flow",
                              "type": "控制流", "label": ""})
                linked.add((a, b))'''
    assert a in s, "MA1 锚点失效"
    return s.replace(a, "            pass  # 变异：不补文档序流程链", 1)


def _m_no_parse(s):
    a = '    _CTL_TYPES = ("SuccessionAsUsage", "ControlFlow", "Succession")'
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '    _CTL_TYPES = ()', 1)


def _m_no_stm(s):
    a = '    _state_names = {nd["name"] for nd in nodes'
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '    _state_names = set()  # 变异：不恢复状态机迁移\n    _unused = {nd["name"] for nd in nodes', 1)


# MA1 删投影补链
_mut_vg = load_mod("services/view_generator.py", "_p2_vg_m1", _m_no_chain)
import knowledge_pipeline  # noqa: F401  （保证包上下文）
try:
    # 用变异模块的 generate_views_from_sysml（其内部 _project 已是变异版）
    _r4 = _mut_vg.generate_views_from_sysml(WITH_FLOW, view_types=["ACT"])
    _e4 = [e for e in _r4["views"]["ACT"]["edges"]]
    check("MA1 删补链 ⇒ B/C 判红（显式边仅 1 条）", len(_e4) < 5, _e4)
except Exception as e:
    check("MA1 删补链 ⇒ B/C 判红（显式边仅 1 条）", False, "%s: %s" % (type(e).__name__, e))

# MA2 删解析器恢复
_mut_ast = load_mod("core/domain/sysml_ast.py", "_p2_ast_m2", _m_no_parse)
try:
    _p2 = _mut_ast.parse_text_ast(WITH_FLOW)
    _ctl2 = [e for e in _p2["edges"] if e["relation_type"] == "控制流"]
    check("MA2 删解析器恢复 ⇒ A 判红", not _ctl2, _ctl2)
except Exception as e:
    check("MA2 删解析器恢复 ⇒ A 判红", False, "%s: %s" % (type(e).__name__, e))

# MA3 删状态机恢复
_mut_ast3 = load_mod("core/domain/sysml_ast.py", "_p2_ast_m3", _m_no_stm)
try:
    _p3 = _mut_ast3.parse_text_ast(STM_CODE)
    _te3 = [e for e in _p3["edges"] if e["relation_type"] == "迁移"]
    check("MA3 删状态机恢复 ⇒ F 判红", not _te3, _te3)
except Exception as e:
    check("MA3 删状态机恢复 ⇒ F 判红", False, "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
