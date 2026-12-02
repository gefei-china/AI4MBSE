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
# ★ 2026-12-02 OCR 在结论里给出的自然反例，三组都**合法**（issue_count==0 由判据自证）：
#   TYPED_CODE     —— `action x : Foo` 产生「类型」边 x→Foo。定义被剔除后若边集不同步
#                     收窄，该边会占住 outs[x]，补链跳过合法主链 x→y（主链断在 x）。
#   GHOST_SRC_CODE —— 解不开的端点在 **earlier** 侧（对称于 GHOST_CODE 的 later 侧）：
#                     旧缺陷会把「源码写错」当库外，补出幻影「开始」。
#   BOTH_EXT_CODE  —— 两端都在库外（start/done）⇒ 必须得到 开始→结束；旧写法两个
#                     替换互为前置，双双跳过 ⇒ 合法控制流被静默丢弃。
TYPED_CODE = 'package T { action def Foo { } action x : Foo; action y; }'
GHOST_SRC_CODE = 'package T { action def F { action a; first ghost then a; } }'
BOTH_EXT_CODE = 'package T { action def F { action a; first start then done; } }'

from core.domain.sysml_ast import parse_text_ast
from services.view_generator import generate_views_from_sysml
import core.domain.sysml_ast as _SA

# ══════ P. 不依赖 OMG 运行时的判据（**必须在 SKIP 之前跑**）══════════════════════
# ★ 2026-12-02 OCR 复核（#2）：原先把 SKIP 放在所有判据之前，而这两个门禁在 CI 上
#   （java-runtime/checker.jar 被 .gitignore）恒 SKIP ⇒ CI 对 `allow_chain`/`_src_dirty`
#   这条本次正修的契约**零覆盖**，却仍报绿。下面这些判据只走伪 `parse_strict` 与源文本，
#   不需要解析器，因此放在 SKIP 之前 —— 至少「未知校验态不得补链」「告警按病因分离」
#   这两条契约在 CI 上是真的被验过的。
print("=== P. 不依赖解析器的契约（CI 也会跑）===")


def _fake_strict(_code):
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": -1, "parse_issues": [],
            "unresolved": {}, "resolve_failed": {}}


def _fake_strict_rfail(_code):
    """只有导出侧解析失败（resolve_failed），源码本身没问题。"""
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": 0, "parse_issues": [],
            "unresolved": {}, "resolve_failed": {"satisfiedRequirement": 3}}


def _fake_strict_unres(_code):
    """源码引用写错（unresolved，目标停在代理态）。"""
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": 0, "parse_issues": [],
            "unresolved": {"satisfiedRequirement": {"count": 2, "sample": "R -> 1.sysml#|1"}},
            "resolve_failed": {}}


def _fake_strict_both(_code):
    """两类解析异常**同时**出现：同一引用先进 resolveFailed（回落），仍停在代理态。

    ★ 2026-12-02 OCR 第三轮复核（#7）：旧实现的 `elif _rfail` 链只在两者**各自孤立**
    出现时被 H1 覆盖到，两者同时非空这一组合从没被验过 —— 而代码注释里恰好承认
    「同一条引用会先进 resolveFailed 再进 unresolved」，即这个组合是**常态**。
    该组合下 _rfail 告警被整条吞掉，用户只被引导去改源码。
    """
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": 0, "parse_issues": [],
            "unresolved": {"satisfiedRequirement": {"count": 2, "sample": "R -> 1.sysml#|1"}},
            "resolve_failed": {"satisfiedRequirement": 3}}


def _fake_strict_trunc(_code):
    """节点表被 MAX_NODES 截断（导出器对「目标在本资源内但不在已导出节点里」的引用直接丢弃）。"""
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": 0, "parse_issues": [],
            "unresolved": {}, "resolve_failed": {}, "truncated": True}


def _fake_strict_ext_trunc(_code):
    """库外端点表被 MAX_EXT 截断。"""
    return {"nodes": [{"name": "a", "entity_type": "动作",
                       "properties": {"kind": "action"}}],
            "edges": [], "issue_count": 0, "parse_issues": [],
            "unresolved": {}, "resolve_failed": {}, "external_truncated": True}


def _with_strict(fake, fn):
    _orig = _SA.parse_strict
    _SA.parse_strict = fake
    try:
        return fn()
    finally:
        _SA.parse_strict = _orig


_unknown = _with_strict(_fake_strict, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
check("G7 校验状态未知（issue_count=-1）⇒ 不补链且有告警",
      len(_unknown["edges"]) == 0 and any("校验" in w for w in _unknown["warnings"]),
      (_unknown["edges"], _unknown["warnings"]))


# ★ 2026-12-02 OCR 复核（#11）：`unresolved` 与 `resolve_failed` 病因不同、且可能
#   重复计数同一条引用。旧实现把两者加总、统一给「引用了 definition」的修法建议
#   ⇒ 导出侧异常（源码可能完全合法）被说成源码写错，把用户引去改没问题的模型。
_rf_act = _with_strict(_fake_strict_rfail, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
_un_act = _with_strict(_fake_strict_unres, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
_rf_w = " ".join(_rf_act["warnings"] or [])
_un_w = " ".join(_un_act["warnings"] or [])
check("H1 两类解析失败告警按病因分离（导出侧异常不得说成源码写错）",
      "导出器" in _rf_w and "源码有" not in _rf_w
      and "源码有" in _un_w and "导出器" not in _un_w, (_rf_w[:120], _un_w[:120]))

# ★ 2026-12-02 OCR 第三轮复核（#7）：H1 只验「各自孤立」的两种形态，恰好漏掉
#   「两者同时非空」—— 而那是**常态**（同一引用先进 resolveFailed 再停在代理态）。
#   旧 `elif` 链在该组合下把 _rfail 整条吞掉，报表上只剩「改源码」的错误引导。
_both_act = _with_strict(_fake_strict_both, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
_both_w = " ".join(_both_act["warnings"] or [])
check("H3 两类病因同时出现时两条告警都在（互斥即静默丢信息）",
      "导出器" in _both_w and "源码有" in _both_w, _both_w[:160])

# ★ 2026-12-02 OCR 第三轮复核（#10）：截断有**两条**通道 —— 节点表（MAX_NODES）与
#   库外端点表（MAX_EXT）。此前只给后者留痕：节点被裁掉时导出器把「目标在本资源内、
#   但不在已导出节点里」的引用**直接丢弃**（不写边、也不算 external），视图静默缺边，
#   而用户得不到任何提示。两条通道的纪律必须一致：都得有一条告警说出来。
_tr_act = _with_strict(_fake_strict_trunc, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
_ext_act = _with_strict(_fake_strict_ext_trunc, lambda: generate_views_from_sysml(
    "package T { }", view_types=["ACT"])["views"]["ACT"])
_tr_w = " ".join(_tr_act["warnings"] or [])
_extr_w = " ".join(_ext_act["warnings"] or [])
check("H4 两条截断通道（节点表 / 库外端点表）都留痕告警",
      "节点数超上限" in _tr_w and "库外端点记录已超上限" in _extr_w,
      ("节点截断告警=%r" % _tr_w[:60], "端点截断告警=%r" % _extr_w[:60]))


# ★ 2026-12-02 OCR 复核（#10）：库外判定必须精确到「(节点, 引用名)」。旧实现只要该
#   节点有**任意** external 记录就置 saw_ext ⇒ 与端点无关的外部引用会让另一条解不开
#   的端点链被判成库外、补出幻影。这条没有自然复现用例（要同一节点同时有「指向库里
#   的端点引用」和「解不开的端点引用」），故以**代码形态判据**兜底：断言节点级判定
#   已消失、按引用名判定的守卫在场。标注清楚，不冒充行为判据。
_AST_SRC = io.open(os.path.join(ROOT, "core/domain/sysml_ast.py"), encoding="utf-8").read()


def _h2_ok(src):
    """H2 的形态判据本体，抽成函数供 H2 与 MA11 **共用**。

    ★ 2026-12-02 OCR 第三轮复核（#9）：原 MA11 断言「变异后精确守卫串消失 + 节点级串出现」，
    而 `_m_ext_coarse()` 做的就是这两处替换 ⇒ 该断言**恒真**（套套逻辑），H2 的条件被改坏、
    或被改成恒 True 的废话，MA11 照样绿。抽出函数后 MA11 判「源文本成立、变异文本不成立」，
    才真正检验了 H2 的判别力。
    """
    return ("_EXT_BY_SRC.get(cur):" not in src
            and 'if _r in _LEAF_REFS and not any(rr == _r for rr, _t in out.get(cur, ())):' in src)


check("H2 库外判定按「(节点, 引用名)」而非节点级（防回退到幻影端点）",
      _h2_ok(_AST_SRC), "节点级外部引用判定复活")

if not _SA.available():
    print("SKIP 活动图流程结构门禁 —— OMG SysML v2 解析器不可用")
    print("     原因：缺少 java-runtime / checker.jar / sysml.library（available()=False）")
    print("     影响：本门禁余下判据（含 G1-G4 合法性自证）都需真实解析，"
          "该维度在本次运行中**未验证**（SKIP ≠ 通过；退出码 77，不进 PASS 计数）。")
    print("     恢复：补上随包运行时后重跑。")
    # ★ 2026-12-02 OCR 第三轮复核（#8）：P 段（G7/H1/H2）**特意前移到 SKIP 之前**，
    #   就是为了「CI 上没有 Java 资产时这几条契约仍然真跑」。但它们只累加 `_FAIL`，
    #   若此处一律 `sys.exit(77)`，一次真实契约回归会被报成 SKIP、永不判红 ——
    #   前移的目的当场落空。故：已累加失败 ⇒ 1（红），干净 ⇒ 77（SKIP）。
    sys.exit(1 if _FAIL else 77)


def _parse_or_die(code, tag):
    """解析；None 时区分「资产/编译不可用」与「资产在但解析失败」。

    ★ 2026-12-02 OCR 复核（#12）：`available()` 只看 java/checker.jar/源码/库四项，
    不覆盖 `javac` 缺失、类编译失败（`_ensure_class()` 返回 False）、JVM 异常退出、
    180s 超时 —— 这些情况下 `parse_text_ast()` 同样返回 None，随后 `.get()` 立刻
    AttributeError 崩掉，正是本次想消除的崩溃形态。这里显式判 None 并给出**可行动**
    结论：缺资产 ⇒ SKIP(77)；资产在而解析失败 ⇒ FAIL(1) 且说明不是判据问题。
    """
    p = parse_text_ast(code)
    if p is None:
        # ★ 2026-12-02 OCR 第五轮（#1/#2/#3）+ 第三轮（#12）复核：`None` 有四种来源，
        #   混一种就会把「真缺陷」说成「环境缺失」，或者反过来：
        #     · available() False                      ⇒ 缺 java/jar/源码/库 → 环境 → SKIP
        #     · 类造不出来 **且** 缺 javac             ⇒ 环境缺工具链        → 环境 → SKIP
        #     · 类造不出来 **且** javac 在             ⇒ 导出器编译失败      → 缺陷 → FAIL(1)
        #     · 类可用    但解析仍 None                ⇒ JVM 崩溃/超时/产物坏 → 缺陷 → FAIL(1)
        #   〔关键一〕`_ensure_class()` 在 CLASS 存在且不比 SRC 旧时**直接返回 True、根本
        #   不看 javac**。所以「缺 javac」只有在**类不可用**时才算环境问题；若类可用而
        #   javac 恰好缺失，None 只能来自 JVM 崩溃 —— 那是真缺陷，SKIP 会把它变成绿。
        #   〔关键二〕**任何 SKIP 分支都必须 `1 if _FAIL else 77`**。P 段（G7/H1/H2/H3/H4）
        #   特意跑在探针之前，就是为了让契约回归在缺资产的环境里**照样判红**；这里若一律
        #   退 77，P 段的意义当场作废（这不是假设 —— 上一版就是这么写的，被复核抓了两次）。
        if not _SA.available():
            print("SKIP %s —— 解析运行时/资产不可用（可用=False）" % tag)
            sys.exit(1 if _FAIL else 77)
        if not _SA._ensure_class():
            if not os.path.isfile(_SA.JAVAC):
                print("SKIP %s —— 类产物不可用且缺少 javac（环境缺工具链，非导出器缺陷）" % tag)
                sys.exit(1 if _FAIL else 77)
            print("[FAIL] %s —— javac 在，但 SysMLAstExport.java 编译失败/类产物不可用" % tag)
            print("     这是**导出器自身缺陷**（不是环境缺失、不是判据问题）："
                  "先跑 `javac` 看编译错误，AST 导出链路整体不可信。")
            sys.exit(1)
        print("[FAIL] %s —— 类可用但解析返回 None（JVM 崩溃 / 超时 / 通信失败）" % tag)
        print("     这不是判据失败，也不是源码问题；先跑 "
              "`python -c \"import core.domain.sysml_ast as s; print(s.parse_ast('package T{}'))\"` 定位。")
        sys.exit(1)
    return p


# ═══════ G1. fixture 合法性自证（先跑：fixture 非法则后面全是假的） ═══════
print("=== G. 源码合法性自证 ===")
_legal_parsed = _parse_or_die(WITH_FLOW, "WITH_FLOW")
check("G1 活动图 fixture 本身合法（issue_count==0）",
      _legal_parsed.get("issue_count") == 0,
      _legal_parsed.get("parse_issues"))
_stm_parsed = _parse_or_die(STM_CODE, "STM_CODE")
check("G2 状态机 fixture 本身合法（issue_count==0）",
      _stm_parsed.get("issue_count") == 0, _stm_parsed.get("parse_issues"))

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
# 复用 G2 的解析结果（同一 fixture 不重复起 Java 子进程）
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
_ghost = _parse_or_die(GHOST_CODE, "GHOST_CODE")
_ghost_ctl = [(e["source_name"], e["target_name"]) for e in _ghost["edges"]
              if e["relation_type"] == "控制流"]
# ★ 2026-12-02 OCR 复核（#7）：只断言「0 条控制流边」是空前提 —— 若连可解端点
#   `a` 都没解析出来，"没有幻影端点"就退化成"什么都没有"。像 G4 一样补上
#   「`a` 节点仍在」这个前提，0 边才真正说明「幻影是被抑制掉的」。
check("G5 端点解不开时不造幻影结束（前提：可解端点仍在、issue>0、unresolved 非空）",
      (_ghost.get("issue_count") or 0) > 0 and bool(_ghost.get("unresolved"))
      and "a" in {n["name"] for n in (_ghost.get("nodes") or [])}
      and _ghost_ctl == [], (_ghost.get("issue_count"), _ghost_ctl,
                             [n["name"] for n in (_ghost.get("nodes") or [])]))
_st = _parse_or_die(START_CODE, "START_CODE")
_st_ctl = [(e["source_name"], e["target_name"]) for e in _st["edges"]
           if e["relation_type"] == "控制流"]
check("G6 端点确认在库外（start）时照常补开始节点",
      _st.get("issue_count") == 0 and ("开始", "a") in _st_ctl
      and bool(_st.get("external")), (_st.get("issue_count"), _st_ctl,
                                      len(_st.get("external") or [])))

# ═══════ G8. 对称负例：解不开的端点在 **earlier** 侧 ═══════
# ★ 2026-12-02 OCR 复核（#14）：GHOST_CODE 只把解不开的端点放在 later 侧 —— 在旧缺陷
#   下它补出的是幻影「结束」，而 G5 的标题却写「不造幻影**开始**」。earlier 侧
#   （`if ext_src and tgt: src = "开始"`）此前**只有 G6 正例、没有负例**，于是「把解不开
#   的源当库外」这条回归（本轮正在修的 miss_src）一路绿灯。这里补上对称负例。
_gs = _parse_or_die(GHOST_SRC_CODE, "GHOST_SRC_CODE")
_gs_ctl = [(e["source_name"], e["target_name"]) for e in _gs["edges"]
           if e["relation_type"] == "控制流"]
check("G8 解不开的端点在 earlier 侧时同样不造幻影开始（对称负例）",
      (_gs.get("issue_count") or 0) > 0 and bool(_gs.get("unresolved"))
      and "a" in {n["name"] for n in (_gs.get("nodes") or [])}
      and _gs_ctl == [], (_gs.get("issue_count"), _gs_ctl,
                          [n["name"] for n in (_gs.get("nodes") or [])]))

# ═══════ G9. 两端都在库外：合法的 开始→结束 不得丢 ═══════
# ★ 2026-12-02 OCR 复核（#15）：两个虚拟端点替换互为前置 ⇒ `first start then done;`
#   两端都库外时两边都被跳过，合法的 开始→结束 被静默丢弃（正是本改动要消灭的漏边）。
_be = _parse_or_die(BOTH_EXT_CODE, "BOTH_EXT_CODE")
_be_ctl = [(e["source_name"], e["target_name"]) for e in _be["edges"]
           if e["relation_type"] == "控制流"]
check("G9 两端都在库外（start/done）⇒ 仍有 开始→结束 控制流边",
      _be.get("issue_count") == 0 and ("开始", "结束") in _be_ctl, _be_ctl)

# ═══════ G10. 定义被剔除后，指向定义的边不得打断主链 ═══════
# ★ 2026-12-02 OCR 复核（high，#16）：`action x : Foo` 会产出「类型」边 x→Foo。定义 Foo
#   已从节点集剔除，但边集若不同步收窄，x→Foo 仍会占住 outs[x] ⇒ 补链的
#   `if outs.get(a) ...: continue` 跳过合法主链 x→y ⇒ 视图里主链断在 x、y 变游离方块。
#   前提（Foo 不在节点集）+ 结论（x→y 在）必须**成对**断言：只断言后者的话，
#   「定义没被剔除」的实现也能通过。
_tp = generate_views_from_sysml(TYPED_CODE, view_types=["ACT"])["views"]["ACT"]
_tp_ids = {n["id"] for n in _tp["nodes"]}
_tp_e = {(e["source"], e["target"]) for e in _tp["edges"]}
check("G10 定义类型引用不打断补链主链（前提：Foo 已剔除；结论：x→y 仍在）",
      "Foo" not in _tp_ids and ("x", "y") in _tp_e
      and ("开始", "x") in _tp_e and ("y", "结束") in _tp_e, sorted(_tp_e))

# 注：G7（校验状态未知不得补链）已前移到「P. 不依赖解析器的契约」段 —— 它只需要
# 伪 parse_strict，放在 SKIP 之后会让 CI 永远验不到这条契约（OCR 复核 #2/#1 同源）。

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
    # ★ 2026-12-02 OCR 复核（#6）第二次整改：上一版改「槽位→变量」的**条件**，实测
    #   **根本走不到反向**：`transition first idle then transmitting` 的源端并不在嵌套
    #   Succession 的 earlierOccurrence 里，而是由后面的 fallback（Membership.memberElement
    #   → `_leaf_of`）补出来的。于是变异体只拿到 src_l=transmitting、tgt_l=None，
    #   边被**丢弃**（探针实测：整个 fixture 0 条迁移边），而「断言 (idle,transmitting)
    #   不在」被「边没了」满足 —— 又一次分辨不出方向反转与数据丢失。
    #   现在直接变异**发射点**（唯一一行 add(src_l, tgt_l, ...)），端点真的交换、
    #   边数不变 ⇒ 判据必须要求「反向边存在 + 正向边不存在」才有意义。
    a = '                add(src_l, tgt_l, _REL_TRANSITION, {"sysml": "TransitionUsage"})'
    assert s.count(a) == 1, "MA6 锚点失效"
    out = s.replace(a, '                add(tgt_l, src_l, _REL_TRANSITION, '
                       '{"sysml": "TransitionUsage"})  # 变异：方向反转', 1)
    assert out != s, "MA6 变异未落到被测代码（变异体 == 源）"
    return out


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
    # 断言「反向边**存在**且正向边不存在」—— 双向判据才能区分「方向反转」与「边被丢弃」。
    check("MA6 迁移方向反转 ⇒ F1 判红（反向边出现，非单纯丢边）",
          ("transmitting", "idle") in _t6 and ("idle", "transmitting") not in _t6, _t6)
except Exception as e:
    check("MA6 迁移方向反转 ⇒ F1 判红（反向边出现，非单纯丢边）", False,
          "%s: %s" % (type(e).__name__, e))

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


def _m_ext_guard_drop(s):
    # 变异（#15）：把「对侧也有库外端点」从判据里去掉 —— 回到两个替换互为前置的旧写法
    a = "            if ext_src and (tgt or ext_tgt):"
    assert s.count(a) == 1, "MA9 锚点失效"
    out = s.replace(a, "            if ext_src and tgt:  # 变异：两端库外时互相阻塞", 1)
    assert out != s, "MA9 变异未落到被测代码"
    return out


def _m_edge_sel_drop(s):
    # 变异（#16）：边集不再按 sel 收窄 —— 定义边重新占住 outs[x]，主链断在 x
    a = ('            if k in ("flow", "controlflow", "succession", "dependency") \\\n'
         '                    and r["source"] in sel_ids and r["target"] in sel_ids:')
    assert s.count(a) == 1, "MA10 锚点失效"
    out = s.replace(a, '            if k in ("flow", "controlflow", "succession", "dependency"):'
                    '  # 变异：边集不收窄', 1)
    assert out != s, "MA10 变异未落到被测代码"
    return out


def _m_ext_coarse(s):
    # 变异（#10）：库外判定退回**节点级**（只要该节点有任意 external 记录就置位）
    a = ('                for _r in (_EXT_BY_SRC.get(cur) or ()):\n'
         '                    if _r in _LEAF_REFS and not any(rr == _r for rr, _t in out.get(cur, ())):\n'
         '                        saw_ext = True')
    assert s.count(a) == 1, "MA11 锚点失效"
    out = s.replace(a, '                if _EXT_BY_SRC.get(cur):  # 变异：节点级判定\n'
                       '                    saw_ext = True', 1)
    assert out != s, "MA11 变异未落到被测代码"
    return out


def _m_drop_trunc_warn(s):
    # 变异（#10）：节点表截断不再留痕（退回「静默丢边」，用户看不到任何提示）
    a = '    if parsed.get("truncated"):'
    assert s.count(a) == 1, "MA13 锚点失效"
    out = s.replace(a, '    if False and parsed.get("truncated"):  # 变异：截断不留痕', 1)
    assert out != s, "MA13 变异未落到被测代码"
    return out


def _m_warn_merge(s):
    # 变异（#7）：把独立的两条告警退回「两者互斥」的 elif 语义 ——
    # `_unres` 非空即吞掉导出侧告警。这精确复刻了被修掉的那个缺陷形态。
    a = "        if _rfail:"
    assert s.count(a) == 1, "MA12 锚点失效"
    out = s.replace(a, "        if _rfail and not _unres:  # 变异：退回 elif 语义", 1)
    assert out != s, "MA12 变异未落到被测代码"
    return out


_mut_ast9 = load_mod("core/domain/sysml_ast.py", "_p2_ast_m9", _m_ext_guard_drop)
try:
    _be9 = [(e["source_name"], e["target_name"]) for e in _mut_ast9.parse_text_ast(BOTH_EXT_CODE)["edges"]
            if e["relation_type"] == "控制流"]
    check("MA9 两端库外互相阻塞 ⇒ G9 判红（开始→结束 丢失）",
          ("开始", "结束") not in _be9, _be9)
except Exception as e:
    check("MA9 两端库外互相阻塞 ⇒ G9 判红（开始→结束 丢失）", False,
          "%s: %s" % (type(e).__name__, e))

_mut_vg10 = load_mod("services/view_generator.py", "_p2_vg_m10", _m_edge_sel_drop)
try:
    _tp10 = _mut_vg10.generate_views_from_sysml(TYPED_CODE, view_types=["ACT"])["views"]["ACT"]
    _tp10_e = {(e["source"], e["target"]) for e in _tp10["edges"]}
    check("MA10 边集不按 sel 收窄 ⇒ G10 判红（主链断在 x）",
          ("x", "y") not in _tp10_e, sorted(_tp10_e))
except Exception as e:
    check("MA10 边集不按 sel 收窄 ⇒ G10 判红（主链断在 x）", False,
          "%s: %s" % (type(e).__name__, e))


try:
    # 不赋值的 load_mod 调用本身就是证据：变异源码语法被破坏时它会**抛异常**，
    # 由外层 except 记红。（★ OCR 第四轮 #6：原先写的 `assert _mut_ast11 is not None`
    # 恒真 —— load_mod 要么返回模块、要么抛，永远不会返回 None。）
    load_mod("core/domain/sysml_ast.py", "_p2_ast_m11", _m_ext_coarse)
    # H2 是**源码形态**判据 ⇒ 喂文本，而不是喂变异模块对象。
    _m11_src = _m_ext_coarse(_AST_SRC)
    # ★ 对判据（源成立 + 变异体不成立）：只断言后半句会和 `_m_ext_coarse` 的替换动作同义反复。
    check("MA11 库外判定退回节点级 ⇒ H2 判红（精确守卫消失）",
          _h2_ok(_AST_SRC) and not _h2_ok(_m11_src),
          "变异体仍满足 H2 ⇒ 该形态判据对变异无感知（判据无效）")
except Exception as e:
    check("MA11 库外判定退回节点级 ⇒ H2 判红（精确守卫消失）", False,
          "%s: %s" % (type(e).__name__, e))

_mut_vg12 = load_mod("services/view_generator.py", "_p2_vg_m12", _m_warn_merge)
try:
    _w12 = _with_strict(_fake_strict_both, lambda: _mut_vg12.generate_views_from_sysml(
        "package T { }", view_types=["ACT"])["views"]["ACT"])
    _w12_txt = " ".join(_w12["warnings"] or [])
    # 对判据：源上 H3 成立（两条都在），变异体上不成立（导出侧告警被吞）。
    check("MA12 退回 elif 互斥 ⇒ H3 判红（导出侧告警被吞掉）",
          ("导出器" in _both_w) and ("导出器" not in _w12_txt), _w12_txt[:120])
except Exception as e:
    check("MA12 退回 elif 互斥 ⇒ H3 判红（导出侧告警被吞掉）", False,
          "%s: %s" % (type(e).__name__, e))

_mut_vg13 = load_mod("services/view_generator.py", "_p2_vg_m13", _m_drop_trunc_warn)
try:
    _w13 = _with_strict(_fake_strict_trunc, lambda: _mut_vg13.generate_views_from_sysml(
        "package T { }", view_types=["ACT"])["views"]["ACT"])
    _w13_txt = " ".join(_w13["warnings"] or [])
    # 对判据：源上有这条告警，变异体上没有。
    check("MA13 节点截断不留痕 ⇒ H4 判红（静默丢边）",
          ("节点数超上限" in _tr_w) and ("节点数超上限" not in _w13_txt), _w13_txt[:120])
except Exception as e:
    check("MA13 节点截断不留痕 ⇒ H4 判红（静默丢边）", False,
          "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
