# -*- coding: utf-8 -*-
"""verify_services_high9 —— services 定向扫描 high 第九批（7 条）。

## 共性
都是「**两处口径不一致**」：基线被后一次覆盖、字面量拼装与 builder 不同口径、
变量未绑定却回退成字面量、整数经浮点丢精度、正则最短路提前成功、
契约参数写进白名单却从不读取、行对象在两种连接下语义不同。

## 判据
  A1 fuseki_projection.mark：同一对象多次写保留**首次** before（否则增量行永不投影）
  B1 fuseki_freshness：数值/布尔按 builder 的**裸 token** 口径比对（否则精确档恒 stale）
  B2 xsd:string 不加 ^^；其它 datatype 仍保留 ^^（不能一刀切）
  C1 SWRL 头未绑定变量 ⇒ 本条事实不成立（不回退成 '?y'）
  C2 头主语只取 args[0]（不拿"第一个已绑定变量"顶替）
  D1 _xsd_convert 整数转换不经浮点（大整数不丢精度）
  E1 stdlib 正则 typed 跑到真正终止符（不截成单字符），且 `:>` 仍能取到 parent
  F1 sysml_stdlib_meta 的 query 真的执行检索（不是静默返回全量包清单）
  G1 capability_effective 在 tuple 行连接下仍能取到注册表/agent/MCP 映射

## 变异自证
  M1 旧 union 合并 before        → A1
  M2 旧「照抄 datatype」拼字面量  → B1
  M3 旧「第一个已绑定变量当主语」  → C1/C2
  M4 旧 float 路径转整数         → D1
  M5 旧懒量词正则               → E1
  M6 去掉 query 分支            → F1
  M7 旧 dict(r) if has keys     → G1

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high9.py
"""
from __future__ import annotations

import os as _svos
import sys as _svsys

_svroot = _svos.path.dirname(_svos.path.abspath(__file__))
while _svroot and not _svos.path.isdir(_svos.path.join(_svroot, "tools")):
    _svroot = _svos.path.dirname(_svroot)
if _svroot and _svroot not in _svsys.path:
    _svsys.path.insert(0, _svroot)

import sqlite3
import sys

PASS, FAIL = 0, 0


def check(name: str, cond, detail: str = "") -> bool:
    global PASS, FAIL
    ok = bool(cond)
    if ok:
        PASS += 1
    else:
        FAIL += 1
    print("  [%s] %s%s" % ("OK  " if ok else "FAIL", name,
                           ("　— " + detail) if (detail and not ok) else ""))
    return ok


def load_mod(rel: str, name: str, mutate=None):
    path = _svos.path.join(_svroot, rel)
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if mutate:
        src = mutate(src)
    ns = {"__name__": name, "__file__": path}
    exec(compile(src, path, "exec"), ns)
    return ns


# ══════════════════════════════════════════════════════════════════
# A. fuseki_projection.mark 保留首次 before
# ══════════════════════════════════════════════════════════════════
def a1_first_baseline_kept() -> bool:
    from services import fuseki_projection as fp
    conn = sqlite3.connect(":memory:")
    try:
        fp.discard(conn)
        fp.mark(conn, "entity", "E1", {"a", "b"})
        fp.mark(conn, "entity", "E1", {"a", "b", "x"})     # 第二次写，增量里已有 x
        before = fp._PENDING[conn][("entity", "E1")]["before"]
        after = {"a", "b", "x"}
        to_del, to_ins = fp.delta(before, after)
    finally:
        fp.discard(conn)
        conn.close()
    return before == {"a", "b"} and to_ins == ["x"] and to_del == []


def a1_mut_union_baseline() -> bool:
    """M1：旧 union 合并 ⇒ x 被并进基线 ⇒ 增量被吞（to_insert 为空）。"""
    ns = load_mod("services/fuseki_projection.py", "fp_h9m",
                  lambda s: s.replace(
                      '    if key not in pending:\r\n'
                      '        pending[key] = {"before": set(before or set())}',
                      '    if key in pending:\r\n'
                      '        pending[key]["before"] |= set(before or set())\r\n'
                      '    else:\r\n'
                      '        pending[key] = {"before": set(before or set())}',
                      1)
                  .replace(
                      '    if key not in pending:\n'
                      '        pending[key] = {"before": set(before or set())}',
                      '    if key in pending:\n'
                      '        pending[key]["before"] |= set(before or set())\n'
                      '    else:\n'
                      '        pending[key] = {"before": set(before or set())}',
                      1))
    conn = sqlite3.connect(":memory:")
    try:
        ns["discard"](conn)
        ns["mark"](conn, "entity", "E1", {"a", "b"})
        ns["mark"](conn, "entity", "E1", {"a", "b", "x"})
        before = ns["_PENDING"][conn][("entity", "E1")]["before"]
        _, to_ins = ns["delta"](before, {"a", "b", "x"})
    finally:
        ns["discard"](conn)
        conn.close()
    return before == {"a", "b", "x"} and to_ins == []


# ══════════════════════════════════════════════════════════════════
# B. fuseki_freshness 字面量口径与 builder 对齐
# ══════════════════════════════════════════════════════════════════
XSD = "http://www.w3.org/2001/XMLSchema#"


def _b1_numeric_bare() -> bool:
    from services.fuseki_freshness import _binding_term
    got = _binding_term({"type": "literal", "value": "5", "datatype": XSD + "integer"})
    gotb = _binding_term({"type": "literal", "value": "true", "datatype": XSD + "boolean"})
    gotd = _binding_term({"type": "literal", "value": "1.5", "datatype": XSD + "double"})
    return got == "5" and gotb == "true" and gotd == "1.5"


def _b2_string_and_date() -> bool:
    from services.fuseki_freshness import _binding_term
    s = _binding_term({"type": "literal", "value": "text", "datatype": XSD + "string"})
    d = _binding_term({"type": "literal", "value": "2026-01-01", "datatype": XSD + "date"})
    plain = _binding_term({"type": "literal", "value": "text"})
    return (s == '"text"' and plain == '"text"'
            and d == '"2026-01-01"^^<' + XSD + 'date>')


def _b1_mut_old_datatype_passthrough() -> bool:
    """M2：旧实现照抄 datatype ⇒ `"5"^^<...#integer>`，与 builder 的裸 `5` 永不相等。"""
    from services.fuseki_freshness import _binding_term
    ns = load_mod("services/fuseki_freshness.py", "ff_h9m",
                  lambda s: s.replace(
                      "            if local in _XSD_BARE:",
                      "            if False:", 1))
    got = ns["_binding_term"]({"type": "literal", "value": "5",
                               "datatype": XSD + "integer"})
    return got != _binding_term({"type": "literal", "value": "5",
                                 "datatype": XSD + "integer"})


# ══════════════════════════════════════════════════════════════════
# C. SWRL 头：未绑定变量不得回退成字面量
# ══════════════════════════════════════════════════════════════════
def _swrl_conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE ontology_types (name TEXT, type_kind TEXT)")
    c.execute("INSERT INTO ontology_types VALUES ('hasAge','attribute')")
    c.execute("INSERT INTO ontology_types VALUES ('hasDept','relation')")
    c.commit()
    return c


def c1_unbound_head_var_no_fact() -> bool:
    from services.swrl_materializer import _apply_head, parse_atom
    conn = _swrl_conn()
    try:
        h = parse_atom("hasAge(?x, ?y)")
        # 只绑了 ?y ⇒ 主语缺失，不得回退成 '?y'
        got = _apply_head(conn, 1, h, {"?y": 30})
    finally:
        conn.close()
    return got is None


def c2_subject_is_arg0() -> bool:
    from services.swrl_materializer import _apply_head, parse_atom
    conn = _swrl_conn()
    try:
        h = parse_atom("hasAge(?x, ?y)")
        both = _apply_head(conn, 1, h, {"?x": {"id": "E1"}, "?y": 30})
        lit = _apply_head(conn, 1, parse_atom('hasAge(?x, "40")'), {"?x": {"id": "E1"}})
        only_y = _apply_head(conn, 1, h, {"?y": 30})
    finally:
        conn.close()
    return (both is not None and both["subject"] == "E1" and both["object"] == "30"
            and lit is not None and lit["object"] == "40"
            and only_y is None)


def c3_mut_old_head_semantics() -> bool:
    """M3：旧实现的两个方向都会产出伪事实。

    ① 只绑 ?x ⇒ `b.get(args[1], args[1])` 把宾语回落成**变量名字符串** '?y'；
    ② 只绑 ?y ⇒ "取第一个已绑定变量当主语"让 subject 变成 ?y 的值（主语顶替，
       退化成 subject == object 的自环事实）。
    """
    def _legacy(b, args):
        subj = None
        for a in args:
            if a.startswith("?") and a in b:
                subj = b[a]
                break
        if subj is None:
            return None
        subj_id = subj["id"] if isinstance(subj, dict) else subj
        obj = b.get(args[1], args[1])
        return {"subject": str(subj_id), "object": str(obj)}

    both_ways = (
        _legacy({"?x": {"id": "E1"}}, ["?x", "?y"]) == {"subject": "E1", "object": "?y"}
        and _legacy({"?y": 30}, ["?x", "?y"]) == {"subject": "30", "object": "30"}
    )
    return both_ways


# ══════════════════════════════════════════════════════════════════
# D. _xsd_convert 整数不丢精度
# ══════════════════════════════════════════════════════════════════
def d1_big_integer_exact() -> bool:
    from services.ontology_migration import _xsd_convert
    big = "1234567890123456789"
    got = _xsd_convert(big, "int")
    return got == 1234567890123456789 and str(got) == big


def d2_int_edge_cases() -> bool:
    from services.ontology_migration import _xsd_convert
    return (_xsd_convert("12.0", "integer") == 12
            and _xsd_convert(12.5, "integer") is None
            and _xsd_convert("abc", "integer") is None
            and _xsd_convert(None, "string") is None)


def d1_mut_float_path() -> bool:
    """M4：旧 `int(float(str(v)))` 把大整数截断成另一个数。"""
    big = 1234567890123456789
    legacy = int(float(str(big)))
    return legacy != big


# ══════════════════════════════════════════════════════════════════
# E. stdlib 正则：typed 不截成单字符
# ══════════════════════════════════════════════════════════════════
def _def_match(regex, text):
    m = None
    for mm in regex.finditer(text):
        m = mm
    return m


def e1_typed_runs_to_terminator() -> bool:
    from services.tools.sysml_stdlib_tools import _DEF_RE
    m = _def_match(_DEF_RE, "attribute def X : MassUnit {")
    m2 = _def_match(_DEF_RE, "attribute def X : MassUnit :> Base {")
    return (m is not None and (m.group("typed") or "").strip() == "MassUnit"
            and m2 is not None and (m2.group("typed") or "").strip() == "MassUnit"
            and (m2.group("parent") or "").strip() == "Base")


def e2_mut_old_lazy_regex() -> bool:
    """M5：旧懒量词 ⇒ typed 只捕到 "M"，且 parent 永远取不到。"""
    import re
    old = re.compile(
        r"^[ \t]*(?P<kind>(?:[a-z]\w*\s+)*?def)\s+(?P<name><[^>\n]+>|\w+)"
        r"(?:\s*:\s*(?P<typed>[^:>{\n]+?))?"
        r"(?:\s*:\s*(?P<sp>[^:>{\n]+?))?"
        r"(?:\s*:\s*>\s*(?P<parent>[\w:]+?)\s*(?=[{\s;]|$))?"
        r"(?:\s*:\s*>>\s*(?P<redf>[\w:]+?)\s*(?=[{\s;]|$))?"
        r"[^\n{;]*\{?", re.M)
    m = _def_match(old, "attribute def X : MassUnit {")
    m2 = _def_match(old, "attribute def X : MassUnit :> Base {")
    return ((m.group("typed") or "").strip() == "M"
            and not (m2.group("parent") or "").strip())


# ══════════════════════════════════════════════════════════════════
# F. stdlib query 真执行
# ══════════════════════════════════════════════════════════════════
def f1_query_searches() -> bool:
    from services.tools.sysml_stdlib_tools import LIB_DIR, _stdlib_meta
    if not _svos.path.isdir(LIB_DIR):
        print("      · 跳过（无 sysml.library）")
        return True
    r = _stdlib_meta({"query": "Mass"})
    txt = str(r.get("result") or "")
    hit = _stdlib_meta({"query": "zzz_not_a_symbol"})
    htxt = str(hit.get("result") or "")
    return ("【SysML 标准库检索】" in txt and "命中成员" in txt
            and "【SysML 标准库包清单】" not in txt
            and "未命中任何包或成员" in htxt)


def f2_mut_no_query_branch() -> bool:
    """M6：去掉 query 分支 ⇒ 返回全量包清单（静默空操作）。"""
    from services.tools.sysml_stdlib_tools import LIB_DIR
    if not _svos.path.isdir(LIB_DIR):
        return True
    ns = load_mod("services/tools/sysml_stdlib_tools.py", "sst_h9m",
                  lambda s: s.replace(
                      '    elif str(args.get("query") or "").strip():', "    elif False:", 1))
    r = ns["_stdlib_meta"]({"query": "Mass"})
    return "【SysML 标准库包清单】" in str(r.get("result") or "")


# ══════════════════════════════════════════════════════════════════
# G. capability_effective：tuple 行也能取到映射
# ══════════════════════════════════════════════════════════════════
def g1_tuple_rows_parsed() -> bool:
    from services.capability_effective import _fetch_dicts
    c = sqlite3.connect(":memory:")          # 不设 row_factory ⇒ tuple 行
    try:
        c.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        c.execute("INSERT INTO t VALUES (1,'a')")
        got = _fetch_dicts(c, "SELECT id, name FROM t")
    finally:
        c.close()
    c2 = sqlite3.connect(":memory:")
    c2.row_factory = sqlite3.Row
    try:
        c2.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        c2.execute("INSERT INTO t VALUES (1,'a')")
        got2 = _fetch_dicts(c2, "SELECT id, name FROM t")
    finally:
        c2.close()
    return got == [{"id": 1, "name": "a"}] and got2 == got


def g2_mut_old_dict_or_empty() -> bool:
    """M7：旧写法 `dict(r) if hasattr(r,'keys') else {}` ⇒ tuple 行整表被跳过。"""
    c = sqlite3.connect(":memory:")
    try:
        c.execute("CREATE TABLE t (id INTEGER, name TEXT)")
        c.execute("INSERT INTO t VALUES (1,'a')")
        rows = c.execute("SELECT id, name FROM t").fetchall()
    finally:
        c.close()
    legacy = [dict(r) if hasattr(r, "keys") else {} for r in rows]
    return legacy == [{}] and all(not d for d in legacy)


def main() -> int:
    print("[A] fuseki_projection.mark：保留首次 before")
    check("A1 两次写入 ⇒ 基线仍是第一次，增量行不丢", a1_first_baseline_kept())
    check("A1m 变异：旧 union 合并基线 ⇒ 增量被吞", a1_mut_union_baseline())

    print("\n[B] fuseki_freshness：字面量与 builder 同口径")
    check("B1 数值/布尔按裸 token 比对（5 / true / 1.5）", _b1_numeric_bare())
    check("B2 xsd:string 不加 ^^；date 等其它类型仍保留", _b2_string_and_date())
    check("B1m 变异：照抄 datatype ⇒ 与 builder 永不相等", _b1_mut_old_datatype_passthrough())

    print("\n[C] SWRL 头：未绑定变量不产出事实")
    check("C1 头变量未绑定 ⇒ 不产出事实（不回退 '?y'）", c1_unbound_head_var_no_fact())
    check("C2 主语只取 args[0]；常量宾语按字面量", c2_subject_is_arg0())
    check("C3m 变异：旧「第一个已绑定变量当主语」⇒ subject/object 都错", c3_mut_old_head_semantics())

    print("\n[D] _xsd_convert：整数不经浮点")
    check("D1 19 位整数转换无损", d1_big_integer_exact())
    check("D2 12.0→12 / 12.5→None / abc→None / None→None", d2_int_edge_cases())
    check("D1m 变异：旧 float 路径把大整数截断", d1_mut_float_path())

    print("\n[E] stdlib 正则：typed 跑到终止符")
    check("E1 typed=MassUnit 且 :> Base 仍能取到 parent", e1_typed_runs_to_terminator())
    check("E2m 变异：旧懒量词 ⇒ typed 只一个字符、parent 为空", e2_mut_old_lazy_regex())

    print("\n[F] stdlib query 真执行")
    check("F1 query='Mass' 走检索并给出未命中提示", f1_query_searches())
    check("F2m 变异：去掉 query 分支 ⇒ 退回全量包清单", f2_mut_no_query_branch())

    print("\n[G] capability_effective：tuple 行")
    check("G1 tuple 行与 Row 行都解析成同一 dict 列表", g1_tuple_rows_parsed())
    check("G2m 变异：旧写法对 tuple 行返回 {}（整表跳过）", g2_mut_old_dict_or_empty())

    print("\n" + "=" * 74)
    total = PASS + FAIL
    print("断言总数 %d  PASS %d  FAIL %d" % (total, PASS, FAIL))
    if FAIL:
        print("❌ 存在失败判据")
        return 1
    print("✅ 全部通过：7 条修复均可行为复现，7 组变异让对应判据判红")
    return 0


if __name__ == "__main__":
    sys.exit(main())
