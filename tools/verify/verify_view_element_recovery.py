#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_view_element_recovery.py — 视图元素恢复门禁（2026-12-02）。

用户问「需求图/用例图/参数图/BDD/IBD 等其他视图呢」——逐类型探针实证：
  · UC/SEQ 恒报「最小输入集缺失：actor」：`actor Op;` 在 OMG AST 里是**包级
    ReferenceUsage**（无 ActorUsage 元类），解析器节点表不收 ⇒ actor 丢失。
  · PAR 无绑定边：`bind s.x = c.y` 在 AST 里是 BindingConnectorAsUsage，端点经
    connectorEnd→ReferenceSubsetting→Feature→FeatureChaining 可恢复；且 PAR 投影
    sel 不含 attribute（参数位）⇒ 即使有 bind 边也全被丢弃。
  · satisfy：需求名在 AST 里彻底丢失（FeatureReferenceExpression 只剩自引用），
    **不可恢复**——本门禁固化这一事实，防止未来有人用假启发式臆造端点。

修复：解析器恢复包级 ReferenceUsage→actor 节点 + BindingConnectorAsUsage→bind 边；
PAR 投影 sel 纳入 attribute 并对边做端点存在性校验。

判据：actor 恢复 / UC 关联边 / PAR 绑定边 / satisfy 不可恢复纪律 / 变异自证。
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


UC_CODE = 'package T { actor Op; use case Transmit; use case Receive; }'
PAR_CODE = r'''
package T {
    part def S { attribute x; }
    part s : S;
    constraint def C { attribute y; }
    constraint c : C;
    bind s.x = c.y;
}
'''
SAT_CODE = 'package T { requirement def R; part def S; part s : S; satisfy R by s; }'

from core.domain.sysml_ast import parse_text_ast
from services.view_generator import generate_views_from_sysml

# ═══════ A. actor 恢复 ═══════
print("=== A. actor 恢复 ===")
_p = parse_text_ast(UC_CODE)
_actors = [n for n in _p["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
check("A1 包级 ReferenceUsage 恢复为 actor 节点",
      [n["name"] for n in _actors] == ["Op"], _actors)
# A2 判别性 fixture：嵌套在 satisfy 里的 ReferenceUsage('subj') 绝不能被当 actor
_NESTED = 'package T { requirement def R; part def S; part s:S; satisfy R by s; actor Op; }'
_pn = parse_text_ast(_NESTED)
_an = [n["name"] for n in _pn["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
check("A2 只收包级 actor，嵌套 ReferenceUsage 不误收",
      _an == ["Op"], _an)

_uc = generate_views_from_sysml(UC_CODE, view_types=["UC"])["views"]["UC"]
check("A3 UC 视图有 actor + 关联边（最小输入集告警消失）",
      any(n.get("kind") == "actor" for n in _uc["nodes"])
      and len(_uc["edges"]) >= 2 and not _uc["warnings"],
      (_uc["nodes"], _uc["edges"], _uc["warnings"]))

_seq = generate_views_from_sysml(UC_CODE, view_types=["SEQ"])["views"]["SEQ"]
check("A4 SEQ 最小输入集不再缺 actor",
      not any("actor" in w for w in _seq["warnings"]), _seq["warnings"])

# ═══════ B. bind 恢复 ═══════
print("=== B. bind 恢复 ===")
_p2 = parse_text_ast(PAR_CODE)
_b = [(e["source_name"], e["target_name"], e["relation_type"])
      for e in _p2["edges"] if e["relation_type"] == "绑定"]
check("B1 BindingConnectorAsUsage 恢复为绑定边（x→y）",
      ("x", "y", "绑定") in _b, _b)

_par = generate_views_from_sysml(PAR_CODE, view_types=["PAR"])["views"]["PAR"]
_bedges = [e for e in _par["edges"] if e["kind"] == "bind"]
check("B2 PAR 视图含 attribute 参数节点 + bind 边",
      {"x", "y"} <= {n["id"] for n in _par["nodes"]} and len(_bedges) >= 1,
      ([n["id"] for n in _par["nodes"]], _par["edges"]))
# B3 必须绕过 _finalize（它会替投影层丢悬空边，令断言恒真）——直接调 _project
import services.view_generator as _VG
_ents = [{"id": e["name"], "name": e["name"], "entity_type": e["entity_type"],
          "properties": e.get("properties") or {}} for e in _p2["nodes"]]
_rels = [{"id": "r%d" % i, "source": e["source_name"], "target": e["target_name"],
          "type": e["relation_type"], "properties": {}}
         for i, e in enumerate(_p2["edges"])]
_pnodes, _pedges, _ = _VG._project("PAR", _ents, _rels, None)
_pids = {n["id"] for n in _pnodes}
check("B3 _project 自身的边端点都在 sel 内（无悬空边）",
      all(e["source"] in _pids and e["target"] in _pids for e in _pedges)
      and any(e["kind"] == "bind" for e in _pedges),
      (_pids, _pedges))

# ═══════ C. satisfy 不可恢复纪律 ═══════
print("=== C. satisfy 不可恢复纪律 ===")
_p3 = parse_text_ast(SAT_CODE)
_sat = [e for e in _p3["edges"] if e["relation_type"] == "满足"]
check("C1 AST 丢需求名时绝不臆造 satisfy 端点（宁可无边）",
      _sat == [], _sat)

# ═══════ 变异自证 ═══════
print("=== 变异自证 ===")


def _m_no_actor(s):
    # 短唯一锚点：让 actor 恢复循环零次执行（完整复刻「不恢复」旧实现）
    a = '    for n in ast["nodes"]:\n        if n["type"] != "ReferenceUsage" or not n.get("name"):'
    assert s.count(a) == 1, "MA1 锚点失效"
    return s.replace(a, '    for n in ():\n        if n["type"] != "ReferenceUsage" or not n.get("name"):', 1)


def _m_no_bind(s):
    a = '''        elif n["type"] == "BindingConnectorAsUsage":'''
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '''        elif False and n["type"] == "BindingConnectorAsUsage":''', 1)


def _m_no_attr(s):
    # 短唯一锚点：清空 bind 参数位集合，完整复刻「attribute 不参与 PAR」的旧实现
    a = '        _bind_attrs = set()'
    assert s.count(a) == 1, "MA3 锚点失效"
    # 让循环不填任何 attribute（保留空集合），等价于旧实现只选 constraint/parameter
    anchor = ('            if _edge_kind(r["type"]) == "bind":\n'
              '                for nid in (r["source"], r["target"]):')
    assert s.count(anchor) == 1, "MA3b 锚点失效"
    return s.replace(anchor,
                     '            if False and _edge_kind(r["type"]) == "bind":\n'
                     '                for nid in (r["source"], r["target"]):', 1)


# MA1 删 actor 恢复
_m = load_mod("core/domain/sysml_ast.py", "_p2_ast_ma1", _m_no_actor)
try:
    _p = _m.parse_text_ast(UC_CODE)
    _act = [n for n in _p["nodes"] if (n.get("properties") or {}).get("kind") == "actor"]
    check("MA1 删 actor 恢复 ⇒ A 判红", not _act, _act)
except Exception as e:
    check("MA1 删 actor 恢复 ⇒ A 判红", False, "%s: %s" % (type(e).__name__, e))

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
    # 用变异模块的 generate_views_from_sysml（其 _project 为变异版）
    import knowledge_pipeline  # noqa: F401
    _v = _m.generate_views_from_sysml(PAR_CODE, view_types=["PAR"])["views"]["PAR"]
    _bb = [e for e in _v["edges"] if e["kind"] == "bind"]
    check("MA3 删 attribute 投影 ⇒ B2 判红", not _bb, _v["edges"])
except Exception as e:
    check("MA3 删 attribute 投影 ⇒ B2 判红", False, "%s: %s" % (type(e).__name__, e))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
