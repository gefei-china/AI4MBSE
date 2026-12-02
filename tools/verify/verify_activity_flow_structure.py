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

# ★ 2026-12-02 OCR 复核：本门禁全部判据都跑在 OMG 官方解析器上（java-runtime +
#   checker.jar + sysml.library，均 .gitignore、CI runner 上不存在）。缺资产时
#   `parse_text_ast` 返回 None，G1（合法性自证）就 AttributeError 崩，而崩的原因是
#   环境缺资产、不是判据有问题。按兄弟门禁 verify_view_hierarchy 的既定范式：
#   `available()` 显式探测、缺就 SKIP 并打印缺什么（SKIP ≠ 通过）。
import core.domain.sysml_ast as _sa
if not _sa.available():
    print("SKIP 活动图流程结构门禁 —— OMG SysML v2 解析器不可用")
    print("     原因：缺少 java-runtime / checker.jar / sysml.library（available()=False）")
    print("     影响：本门禁全部判据（含 G1-G4 合法性自证）都需真实解析，"
          "该维度在本次运行中**未验证**（SKIP ≠ 通过）。")
    print("     恢复：补上随包运行时后重跑。")
    sys.exit(0)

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
# ★ 2026-12-02 OCR：只断言「0 条边」是空前提 —— 若非法源连动作节点都没剩（ANTLR
#   在首错处放弃），0 边就不说明「补链被正确抑制」，只说明「什么都没解析出来」。
#   必须先坐实「动作节点确实还在」，0 边才有意义。
_il_nodes = {n["id"] for n in _il_act["nodes"]}
check("G4 源码有错时不再补链（视图不伪装成正常流程）",
      len(_il_act["edges"]) == 0
      and "acquireTelemetry" in _il_nodes,     # 前提：节点还在，边才是被抑制掉的
      (sorted(_il_nodes), [(e["source"], e["target"]) for e in _il_act["edges"]]))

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
# ★ 2026-12-02 OCR：上一版 B3 用的是 `n["properties"]["kind"]`，而 ViewModel 节点
#   的键只有 id/name/kind/type/attrs —— 过滤器恒空、`all()` 对空序列恒真 ⇒ 判据
#   永远绿（假绿）。这里改用真实键 `kind`，并断言「参与断言的动作节点数 > 0」，
#   否则又是一条空转判据。同时把「定义不是流程步骤」单独落一条（定义应整体不出现）。
_act_actions = [n for n in _act["nodes"] if n.get("kind") == "action"]
check("B3 无孤立动作节点（每个动作至少一进一出）",
      len(_act_actions) >= 3
      and all(any(t == n["id"] for s, t in _e) and any(s == n["id"] for s, t in _e)
              for n in _act_actions), (len(_act_actions), sorted(_e)))
check("B4 action def 不作为孤立方块出现在视图里",
      "transmitFlow" not in _nids, sorted(_nids))

# ═══════ C. 合法但无显式控制流 ═══════
print("=== C. 只有 action 声明（合法） ===")
_act2 = generate_views_from_sysml(ACTIONS_ONLY, view_types=["ACT"])["views"]["ACT"]
_e2 = [(e["source"], e["target"]) for e in _act2["edges"]]
check("C1 无显式控制流时仍补成正式流程（开始→5 动作→结束 = 6 条边）",
      len(_e2) == 6 and _e2[0][0] == "开始" and _e2[-1][1] == "结束", _e2)
check("C2 补链不把 action def 当成流程步骤",
      ("开始", "transmitFlow") not in _e2 and ("transmitFlow", "结束") not in _e2, _e2)

# ═══════ D. 不重复 ═══════
# ★ 2026-12-02 OCR：上一版拿 `_act`（已过 _finalize → _dedupe_view）判「无重复边」，
#   而 _dedupe_view 本来就按 (source,target,kind) 去重 ⇒ `len(pairs)==len(set(pairs))`
#   永远成立，判据空转。与兄弟门禁 B3 同一个陷阱。这里直接调未 finalize 的 _project。
import services.view_generator as _VG
_p_ents = [{"id": e["name"], "name": e["name"], "entity_type": e["entity_type"],
            "properties": e.get("properties") or {}} for e in _legal_parsed["nodes"]]
_p_rels = [{"id": "r%d" % i, "source": e["source_name"], "target": e["target_name"],
            "type": e["relation_type"], "properties": {}} for i, e in
           enumerate(_legal_parsed["edges"])]
_raw_nodes, _raw_edges, _ = _VG._project("ACT", _p_ents, _p_rels, None)
_pairs = [(e["source"], e["target"]) for e in _raw_edges]
check("D1 显式边与补链不重复（断言未去重的原始投影，且确有边）",
      len(_pairs) >= 5 and len(_pairs) == len(set(_pairs)), _pairs)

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

# ═══════ G5/G6. 端点纪律：库外可补、解不开不补 ═══════
# ★ 2026-12-02 OCR（幻影连线）：`_leaf_of` 返回 None 其实混着三件事 —— 走不通、
#   名字不在可下钻引用里、目标被裁掉。旧代码一律当「端点在标准库」⇒ 补出
#   开始/结束幻影节点。修法：导出器新增 external 记录（目标已解析但不在本资源内），
#   只有**确认库外**才补。下面两条 fixture 就是这个区分的正反证。
GHOST_CODE = 'package T { action def F { action a; first a then ghost; } }'
START_CODE = 'package T { action def F { action a; first start then a; } }'
_ghost = parse_text_ast(GHOST_CODE)
_ghost_ctl = [(e["source_name"], e["target_name"]) for e in _ghost["edges"]
              if e["relation_type"] == "控制流"]
check("G5 端点解不开时不造幻影开始（issue>0 且 unresolved 非空、无控制流边）",
      (_ghost.get("issue_count") or 0) > 0 and bool(_ghost.get("unresolved"))
      and _ghost_ctl == [], (_ghost.get("issue_count"), _ghost_ctl))
_st = parse_text_ast(START_CODE)
_st_ctl = [(e["source_name"], e["target_name"]) for e in _st["edges"]
           if e["relation_type"] == "控制流"]
check("G6 端点确认在库外（start）时照常补开始节点",
      _st.get("issue_count") == 0 and ("开始", "a") in _st_ctl
      and bool(_st.get("external")), (_st.get("issue_count"), _st_ctl,
                                      len(_st.get("external") or [])))

# ═══════ G7. 校验状态未知时不得补链 ═══════
# OCR 指出：issue_count == -1（校验器抛异常）时 details 必为空，旧写法把它当「干净」
# ⇒ 既不告警又照旧补链。这里用伪 parse_strict 造出「未知态」直接验投影层。
_known = generate_views_from_sysml(ACTIONS_ONLY, view_types=["ACT"])["views"]["ACT"]
import core.domain.sysml_ast as _SA


def _fake_strict(_code):
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": -1, "parse_issues": [],
            "unresolved": {}, "resolve_failed": {}}


_orig_strict = _SA.parse_strict
_SA.parse_strict = _fake_strict
try:
    _unknown = generate_views_from_sysml("package T { }", view_types=["ACT"])["views"]["ACT"]
finally:
    _SA.parse_strict = _orig_strict
check("G7 校验状态未知（issue_count=-1）⇒ 不补链且有告警",
      len(_unknown["edges"]) == 0 and any("校验" in w for w in _unknown["warnings"]),
      (_unknown["edges"], _unknown["warnings"]))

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


def _m_keep_def(s):
    # 变异：ACT 不再剔除 action def（上一版就是这样，定义成了零边孤立方块）
    a = ('        sel = [e for e in sel\n'
         '               if _elem_kind(e) != "action"\n'
         '               or not (e.get("properties") or {}).get("is_definition")]')
    assert s.count(a) == 1, "MA5 锚点失效"
    return s.replace(a, '        # 变异：保留 action def 在 sel 里', 1)


def _m_rev_trans(s):
    # 变异：迁移方向反转（把 earlier 槽位当目标）——F1 必须判红
    a = '                    if slot2 == "earlier" and src_l is None:'
    assert s.count(a) == 1, "MA6 锚点失效"
    return s.replace(a, '                    if slot2 == "later" and tgt_l is None:  # 变异：方向反转', 1)


def _m_ext_always(s):
    # 变异：把「解不开」也当库外（旧行为）⇒ 幻影开始节点复活，G5 必须判红
    a = "        if not uniq and saw_ext:"
    assert s.count(a) == 1, "MA7 锚点失效"
    return s.replace(a, "        if not uniq:  # 变异：不区分库外与解不开", 1)


def _m_known_clean(s):
    # 变异：回到「只看 details 非空」的旧判据 ⇒ 未知态被当成干净，G7 必须判红
    a = "    _src_dirty = bool(_issues) or not _known_clean"
    assert s.count(a) == 1, "MA8 锚点失效"
    return s.replace(a, "    _src_dirty = bool(_issues)  # 变异：未知态视为干净", 1)


_mut_vg5 = load_mod("services/view_generator.py", "_p2_vg_m5", _m_keep_def)
try:
    _n5 = {n["id"] for n in _mut_vg5.generate_views_from_sysml(
        WITH_FLOW, view_types=["ACT"])["views"]["ACT"]["nodes"]}
    check("MA5 保留 action def ⇒ B4 判红（定义成为孤立方块）",
          "transmitFlow" in _n5, sorted(_n5))
except Exception as e:
    check("MA5 保留 action def ⇒ B4 判红（定义成为孤立方块）", False,
          "%s: %s" % (type(e).__name__, e))

_mut_ast6 = load_mod("core/domain/sysml_ast.py", "_p2_ast_m6", _m_rev_trans)
try:
    _t6 = [(e["source_name"], e["target_name"]) for e in _mut_ast6.parse_text_ast(STM_CODE)["edges"]
           if e["relation_type"] == "迁移"]
    check("MA6 迁移方向反转 ⇒ F1 判红", ("idle", "transmitting") not in _t6, _t6)
except Exception as e:
    check("MA6 迁移方向反转 ⇒ F1 判红", False, "%s: %s" % (type(e).__name__, e))

_mut_ast7 = load_mod("core/domain/sysml_ast.py", "_p2_ast_m7", _m_ext_always)
try:
    _g7 = [(e["source_name"], e["target_name"]) for e in _mut_ast7.parse_text_ast(GHOST_CODE)["edges"]
           if e["relation_type"] == "控制流"]
    # 注意幻影可能挂任一侧：`first a then ghost` 里解不开的是 later ⇒ 变异后补出
    # 「a→结束」。判据与 G5 对齐为「任何控制流边都不许有」，不能只盯「开始→a」。
    check("MA7 不区分库外与解不开 ⇒ G5 判红（幻影端点复活）",
          bool(_g7), _g7)
except Exception as e:
    check("MA7 不区分库外与解不开 ⇒ G5 判红（幻影开始复活）", False,
          "%s: %s" % (type(e).__name__, e))

_mut_vg8 = load_mod("services/view_generator.py", "_p2_vg_m8", _m_known_clean)
try:
    _orig_strict8 = _SA.parse_strict
    _SA.parse_strict = _fake_strict
    try:
        _u8 = _mut_vg8.generate_views_from_sysml("package T { }", view_types=["ACT"])["views"]["ACT"]
    finally:
        _SA.parse_strict = _orig_strict8
    check("MA8 未知态视为干净 ⇒ G7 判红（补链又回来了）",
          len(_u8["edges"]) > 0, _u8["edges"])
except Exception as e:
    check("MA8 未知态视为干净 ⇒ G7 判红（补链又回来了）", False,
          "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
