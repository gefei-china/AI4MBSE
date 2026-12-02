#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_view_element_recovery.py — 视图元素恢复门禁（2026-12-02 重写）。

**上一版这个门禁本身是假的**，必须说明白，否则改回去很容易：
  · 它的 fixture 全是**非法 SysML v2**：包级 `actor Op;`（"mismatched input 'actor'
    expecting '}'"）、`satisfy R by s;` 里 R 是 requirement **def**
    （"Couldn't resolve reference to Feature 'R'. Must reference a requirement."）。
  · 官方校验器在这些源上报错 ⇒ AST 只剩残缺骨架 ⇒ 端点本来就没了。
  · 门禁却把「源码写错」记成「导出层丢数据、不可恢复」，于是断言「satisfy 必须
    无边（宁可无边也不臆造）」——**用错误源码的残缺 AST 自证了一条错误结论**，
    解析器里的补链/配对启发式就是这样被"合法化"的。

本轮（导出器改直读 EMF 引用 resolve=true 后）用探针逐条实证，事实是：

| 能力 | 合法写法（issue_count==0） | AST 里怎么来的 | 病根 |
|---|---|---|---|
| actor | `use case U { subject s : Op; actor operator; }` | `ActorMembership --owned--> PartUsage` | 旧 fixture 把 actor 写包级＝语法错 |
| satisfy | `requirement r : R; satisfy r by s;` | `SatisfyRequirementUsage --satisfiedRequirement--> RequirementUsage(r)` | 旧导出器 resolve=false ⇒ 派生引用停在代理态 |
| bind | `bind s.x = c.y;` | `BindingConnectorAsUsage --connectorEnd--> … --FeatureChaining-->` | 投影 sel 不含 attribute ⇒ 有边也被丢 |

所以本门禁的判据方向整体反过来：
  G  先自证 fixture **真的是合法源码**（issue_count==0）——这一步不绿，后面全无意义；
  A  actor 来自 ActorMembership（合法源恢复）+ 非法包级 actor **不误收且有诊断**；
  B  bind 跨 FeatureChaining 恢复、PAR sel 纳入 attribute、_project 无悬空边；
  C  satisfy **合法源必须出边**（`s→r`）+ 非法源只报诊断不造边 + REQ 视图端到端有边；
  变异自证 6 组：删任一恢复分支、加名字兜底、删诊断透传，对应判据必须翻红。

⚠️ 纪律（写在这里防回退）：**fixture 合法性是判据前提**。凡「某个关系恢复不了」的
结论，先查 fixture 在官方校验器下的 issue_count，再看导出器 resolve 参数，最后才怀疑
解析器。顺序反了就会用残缺 AST 给自己发一张"不可恢复"的证明。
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


# ═══════ fixture：全部经官方校验器 0 错 ═══════
# actor 必须作用例成员，且 subject 要在第一个参数位（"Subject must be first parameter."）
UC_CODE = ('package T { part def Operator; '
           'use case Transmit { subject s : Operator; actor operator; } '
           'use case Receive; }')
PAR_CODE = r'''
package T {
    part def S { attribute x; }
    part s : S;
    constraint def C { attribute y; }
    constraint c : C;
    bind s.x = c.y;
}
'''
# 合法：先声明 requirement **usage**，再 satisfy（直接引用 definition 是非法写法）
SAT_CODE = ('package T { requirement def R; part def S; part s : S; '
            'requirement r : R; satisfy r by s; }')
# 反证用非法源：`satisfy R by s;`（R 是 definition）
SAT_ILLEGAL = 'package T { requirement def R; part def S; part s : S; satisfy R by s; }'
# 反证用非法源：包级 `actor Op;`
UC_ILLEGAL = 'package T { part def Operator; actor Op; }'

from core.domain.sysml_ast import parse_text_ast
from services.view_generator import generate_views_from_sysml

# ★ 2026-12-02 OCR 复核：本门禁**全部**判据都跑在 OMG 官方解析器上（java-runtime +
#   checker.jar + sysml.library，三者均 .gitignore、CI runner 上不存在）。缺资产时
#   `parse_text_ast` 返回 None，第一条判据就 AttributeError 崩 —— 而崩的原因是环境缺
#   资产，不是判据有问题，且"21 项检查"一条都没真跑。按兄弟门禁 verify_view_hierarchy
#   的既定范式处理：`available()` 显式探测、缺就 SKIP 并打印缺什么。
#   不用 try/except 吞异常 —— 那会把「解析器真的坏了」和「没装 java」压成同一种表现。
import core.domain.sysml_ast as _sa
if not _sa.available():
    print("SKIP 视图元素恢复门禁 —— OMG SysML v2 解析器不可用")
    print("     原因：缺少 java-runtime / checker.jar / sysml.library（available()=False）")
    print("     影响：本门禁全部 21 项判据都需真实解析（含 G1-G3 的合法性自证），"
          "该维度在本次运行中**未验证**（SKIP ≠ 通过；退出码 77，不进 PASS 计数）。")
    print("     恢复：补上随包运行时后重跑。")
    # ★ 2026-12-02 OCR 复核（#13）：原先 `sys.exit(0)` —— 而 `tools/gate_runner.py`
    #   只判 `rc == 0`，于是「资产缺失、21 项判据一条没跑」在机器报告里是 **PASS**，
    #   「SKIP ≠ 通过」只写在注释里、报表上完全看不出来。改用 77（gate_runner 现认得，
    #   记为 SKIP 并单列条数）。
    sys.exit(77)


def _parse_or_die(code, tag):
    """解析；None 时区分「资产/编译不可用」与「资产在但解析失败」。

    ★ 2026-12-02 OCR 复核（#12）：`available()` 只覆盖 java/checker.jar/源码/库四项，
    不覆盖 `javac` 缺失、类编译失败（`_ensure_class()` 返回 False）、JVM 异常退出、
    180s 超时 —— 这些情况下 `parse_text_ast()` 同样返回 None，随后 `_pg.get(...)` 立刻
    AttributeError 崩掉，正是注释里声称已消除的崩溃形态。这里显式判 None（不套
    try/except 吞异常），给出**可行动**结论：缺资产 ⇒ SKIP(77)；资产在而解析失败
    ⇒ FAIL(1)，并说明这不是判据问题。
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
        if not _sa.available():
            print("SKIP %s —— 解析运行时/资产不可用（可用=False）" % tag)
            sys.exit(1 if _FAIL else 77)
        if not _sa._ensure_class():
            if not os.path.isfile(_sa.JAVAC):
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

# ═══════ G. 合法性自证（判据前提）═══════
print("=== G. fixture 合法性自证 ===")
_pg = _parse_or_die(UC_CODE, "UC_CODE")
check("G1 合法 actor 源 issue_count==0（前提：不是残缺 AST）",
      _pg.get("issue_count") == 0, _pg.get("parse_issues"))
_pg2 = _parse_or_die(SAT_CODE, "SAT_CODE")
check("G2 合法 satisfy 源 issue_count==0",
      _pg2.get("issue_count") == 0, _pg2.get("parse_issues"))
_pg3 = _parse_or_die(PAR_CODE, "PAR_CODE")
check("G3 合法 bind 源 issue_count==0",
      _pg3.get("issue_count") == 0, _pg3.get("parse_issues"))
# G4 反向自证：校验器真的在跑（非法源必须报错，否则 issue_count 恒 0 毫无意义）
_pg4 = _parse_or_die(SAT_ILLEGAL, "SAT_ILLEGAL")
check("G4 校验器有效：非法 satisfy 源 issue_count>0",
      (_pg4.get("issue_count") or 0) > 0 and bool(_pg4.get("parse_issues")),
      (_pg4.get("issue_count"), _pg4.get("parse_issues")))

# ═══════ A. actor 恢复 ═══════
print("=== A. actor 恢复 ===")
_actors = [n for n in _pg["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
check("A1 合法源 ActorMembership→actor 节点（名字取自源码，不猜）",
      [n["name"] for n in _actors] == ["operator"]
      and all(n["entity_type"] == "参与者" for n in _actors),
      _actors)
check("A2 actor 必须带 in_use_case 标记（作用例成员，不是包级）",
      bool(_actors) and all((n.get("properties") or {}).get("in_use_case") is True
                            for n in _actors),
      [n.get("properties") for n in _actors])
# A3 判别性：非法包级 actor 既不能恢复、也必须报诊断（不得静默当 actor）
_pia = _parse_or_die(UC_ILLEGAL, "UC_ILLEGAL")
_aia = [n["name"] for n in _pia["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
check("A3 非法包级 actor 不误收，且上报诊断",
      _aia == [] and (_pia.get("issue_count") or 0) > 0,
      (_aia, _pia.get("issue_count"), _pia.get("parse_issues")))

_uc = generate_views_from_sysml(UC_CODE, view_types=["UC"])["views"]["UC"]
check("A4 UC 视图有 actor + 关联边（最小输入集告警消失）",
      any(n.get("kind") == "actor" for n in _uc["nodes"])
      and len(_uc["edges"]) >= 2 and not _uc["warnings"],
      (_uc["nodes"], _uc["edges"], _uc["warnings"]))

_seq = generate_views_from_sysml(UC_CODE, view_types=["SEQ"])["views"]["SEQ"]
check("A5 SEQ 最小输入集不再缺 actor",
      not any("actor" in w for w in _seq["warnings"]), _seq["warnings"])

# ═══════ B. bind 恢复 ═══════
print("=== B. bind 恢复 ===")
_b = [(e["source_name"], e["target_name"], e["relation_type"])
      for e in _pg3["edges"] if e["relation_type"] == "绑定"]
check("B1 BindingConnectorAsUsage 沿 FeatureChaining 恢复为绑定边（x→y）",
      ("x", "y", "绑定") in _b, _b)

_par = generate_views_from_sysml(PAR_CODE, view_types=["PAR"])["views"]["PAR"]
_bedges = [e for e in _par["edges"] if e["kind"] == "bind"]
check("B2 PAR 视图含 attribute 参数节点 + bind 边",
      {"x", "y"} <= {n["id"] for n in _par["nodes"]} and len(_bedges) >= 1,
      ([n["id"] for n in _par["nodes"]], _par["edges"]))
# B3 必须绕过 _finalize（它会替投影层丢悬空边，令断言恒真）——直接调 _project
import services.view_generator as _VG
_ents = [{"id": e["name"], "name": e["name"], "entity_type": e["entity_type"],
          "properties": e.get("properties") or {}} for e in _pg3["nodes"]]
_rels = [{"id": "r%d" % i, "source": e["source_name"], "target": e["target_name"],
          "type": e["relation_type"], "properties": {}}
         for i, e in enumerate(_pg3["edges"])]
_pnodes, _pedges, _ = _VG._project("PAR", _ents, _rels, None)
_pids = {n["id"] for n in _pnodes}
check("B3 _project 自身的边端点都在 sel 内（无悬空边）",
      all(e["source"] in _pids and e["target"] in _pids for e in _pedges)
      and any(e["kind"] == "bind" for e in _pedges),
      (_pids, _pedges))

# ═══════ C. satisfy 满足边（合法必出、非法不造）═══════
print("=== C. satisfy 满足边 ===")
_sat = [(e["source_name"], e["target_name"], e["relation_type"])
        for e in _pg2["edges"] if e["relation_type"] == "满足"]
check("C1 合法源 satisfiedRequirement 可直读 ⇒ 必有 s→r 满足边",
      ("s", "r", "满足") in _sat, _sat)
_sat_il = [e for e in _pg4["edges"] if e["relation_type"] == "满足"]
check("C2 非法源只报诊断、绝不臆造满足边",
      _sat_il == [] and (_pg4.get("issue_count") or 0) > 0 and bool(_pg4.get("unresolved")),
      (_sat_il, _pg4.get("issue_count"), _pg4.get("unresolved")))
# C3 跨边界断言：单元级「解析器有边」不等于「视图里有边」（投影会再丢一次）
_req = generate_views_from_sysml(SAT_CODE, view_types=["REQ"])["views"]["REQ"]
check("C3 REQ 视图端到端有 satisfy 边（s→r），不被投影层丢第二次",
      ("s", "r", "satisfy") in [(e["source"], e["target"], e["kind"])
                                for e in _req["edges"]],
      ([n["id"] for n in _req["nodes"]], _req["edges"]))

# ═══════ 变异自证 ═══════
print("=== 变异自证 ===")


def _m_no_actor(s):
    # 短唯一锚点：让 actor 恢复分支整体空转（完整复刻「不恢复」旧实现）
    a = '        if am["type"] != "ActorMembership":\n            continue'
    assert s.count(a) == 1, "MA1 锚点失效"
    return s.replace(a, '        if True:\n            pass\n        if True:\n            continue', 1)


def _m_no_bind(s):
    a = '''        elif n["type"] == "BindingConnectorAsUsage":'''
    assert s.count(a) == 1, "MA2 锚点失效"
    return s.replace(a, '''        elif False and n["type"] == "BindingConnectorAsUsage":''', 1)


def _m_no_attr(s):
    # 短唯一锚点：让 bind 参数位集合恒空，完整复刻「attribute 不参与 PAR」的旧实现
    anchor = ('            if _edge_kind(r["type"]) == "bind":\n'
              '                for nid in (r["source"], r["target"]):')
    assert s.count(anchor) == 1, "MA3 锚点失效"
    return s.replace(anchor,
                     '            if False and _edge_kind(r["type"]) == "bind":\n'
                     '                for nid in (r["source"], r["target"]):', 1)


def _m_no_satisfied(s):
    # 只删 satisfiedRequirement 读取 ⇒ 回落 assertedConstraint（指向自身）⇒ 满足边消失
    a = '                if r == "satisfiedRequirement":'
    assert s.count(a) == 1, "MA4 锚点失效"
    return s.replace(a, '                if r == "__never_satisfied__":', 1)


def _m_fabricate(s):
    # 注入「引用解不出名字就按名字兜底猜一个需求」的旧启发式 —— C2 必须立刻判红。
    # ★ 用 `nm(req) is None` 作触发条件而非 `req is None`：实测非法源里 req 并非空，
    #   而是落在一个**无名字的代理节点**上（nm(req)=None）——这正是「静默丢端点」
    #   比「报错」更难查的原因，变异必须打在这个真实缺口上。
    a = "            if who and req and nm(req) and nm(req) != nm(who):"
    assert s.count(a) == 1, "MA5 锚点失效"
    inj = ('            if req and nm(req) is None:\n'
           '                _fbn = next((x["name"] for x in nodes\n'
           '                             if x["entity_type"] == "需求"\n'
           '                             and (x.get("properties") or {}).get("is_definition")), "")\n'
           '                req = next((k for k, v in id_of.items() if v == _fbn), None)\n'
           '            if who and req and nm(req) and nm(req) != nm(who):')
    return s.replace(a, inj, 1)


def _m_no_issue(s):
    # 抹掉诊断透传 ⇒ 「源码非法」与「关系恢复不了」再次无法区分
    a = '            "issue_count": ast.get("issues") if isinstance(ast.get("issues"), int) else -1,'
    assert s.count(a) == 1, "MA6 锚点失效"
    return s.replace(a, '            "issue_count": 0,', 1)


# MA1 删 actor 恢复
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma1", _m_no_actor)
try:
    _p = _m.parse_text_ast(UC_CODE)
    _act = [n for n in _p["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
    check("MA1 删 actor 恢复 ⇒ A1 判红", not _act, _act)
except Exception as e:
    check("MA1 删 actor 恢复 ⇒ A1 判红", False, "%s: %s" % (type(e).__name__, e))

# MA2 删 bind 恢复
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma2", _m_no_bind)
try:
    _p = _m.parse_text_ast(PAR_CODE)
    _bb = [e for e in _p["edges"] if e["relation_type"] == "绑定"]
    check("MA2 删 bind 恢复 ⇒ B1 判红", not _bb, _bb)
except Exception as e:
    check("MA2 删 bind 恢复 ⇒ B1 判红", False, "%s: %s" % (type(e).__name__, e))

# MA3 删 attribute 投影
_m = load_mod("services/view_generator.py", "_p2_vg_ma3", _m_no_attr)
try:
    _v = _m.generate_views_from_sysml(PAR_CODE, view_types=["PAR"])["views"]["PAR"]
    _bb = [e for e in _v["edges"] if e["kind"] == "bind"]
    check("MA3 删 attribute 投影 ⇒ B2 判红", not _bb, _v["edges"])
except Exception as e:
    check("MA3 删 attribute 投影 ⇒ B2 判红", False, "%s: %s" % (type(e).__name__, e))

# MA4 删 satisfiedRequirement 读取
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma4", _m_no_satisfied)
try:
    _p = _m.parse_text_ast(SAT_CODE)
    _s = [(e["source_name"], e["target_name"], e["relation_type"])
          for e in _p["edges"] if e["relation_type"] == "满足"]
    # ★ 实测：删掉 satisfiedRequirement 后满足边**不会消失**，而是端点从 usage(r)
    #   错挂到 definition(R)（assertedConstraint 指过去）。旧实现的病是「边上挂错
    #   端点」，比「没边」更难发现 —— 所以 C1 断言必须卡精确端点，不能只数条数。
    check("MA4 只读 assertedConstraint ⇒ C1 判红（端点错挂到定义 R）",
          ("s", "r", "满足") not in _s, _s)
except Exception as e:
    check("MA4 只读 assertedConstraint ⇒ C1 判红（端点错挂到定义 R）", False,
          "%s: %s" % (type(e).__name__, e))

# MA5 注入名字兜底 ⇒ 非法源被臆造出边
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma5", _m_fabricate)
try:
    _p = _m.parse_text_ast(SAT_ILLEGAL)
    _s = [(e["source_name"], e["target_name"]) for e in _p["edges"]
          if e["relation_type"] == "满足"]
    check("MA5 加名字兜底 ⇒ C2 判红（非法源被造出边）", bool(_s), _s)
except Exception as e:
    check("MA5 加名字兜底 ⇒ C2 判红（非法源被造出边）", False,
          "%s: %s" % (type(e).__name__, e))

# MA6 删诊断透传 ⇒ 非法源无法与「恢复失败」区分
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma6", _m_no_issue)
try:
    _p = _m.parse_text_ast(SAT_ILLEGAL)
    check("MA6 删诊断透传 ⇒ C2 判红（issue_count 被抹成 0）",
          (_p.get("issue_count") or 0) == 0, _p.get("issue_count"))
except Exception as e:
    check("MA6 删诊断透传 ⇒ C2 判红（issue_count 被抹成 0）", False,
          "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
