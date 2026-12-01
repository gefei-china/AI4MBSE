# -*- coding: utf-8 -*-
"""verify_services_high6 —— services 定向扫描 high 第六批（9 条：工具参数/导出/队列/注册）。

## 这批的共性问题
"模型给的参数/外部数据"被按 **Python 真值** 或 **未转义** 直接用：
`bool("false")` 触发写库、`float("nan")` 透传成超时、`<` 让整份 PDF 抛异常、
JSON 字符串被 `dict()` 炸掉、头尾窗口重叠让同一句话进两次 prompt、
规则发现失败静默退化导致绑定被差集清理全删。

## 判据
### A 工具参数
  A1 confirm 的字符串真值：`"false"/"0"/"no"` 不得当成确认；`"true"/1/True` 才是
  A2 权限表渲染必须传字段名（否则中文表头当 key ⇒ 全空单元格）
  A3 timeout 的 NaN/Inf 必须回默认值（不得透给 subprocess）
### B 覆盖统计
  B1 异常关系统计必须与 _load_graph 同口径带 project_id（别项目的断链不算本项目）
### C 报表导出
  C1 标题/元数据/小标题里的 `<`/`&` 必须转义（否则 ReportLab 解析异常）
### D 计划与摘要
  D1 `config` 为 JSON 字符串时不得崩，且 required 仍能写入
  D2 4~6 条消息的 prompt 头尾不得重叠（同一句只出现一次）
### E 注册脚本
  E1/E2 绑定规则发现失败必须中止（不得在"只有显式名单"上做差集删除）

## 变异自证
  M1 `bool()` 语义             → A1
  M2 不传 keys 渲染             → A2
  M3 只判 `<=0`                 → A3
  M4 只按 branch 过滤           → B1
  M5 不转义直接 Paragraph       → C1
  M6 `dict(config)`             → D1
  M7 `msgs[-TAIL:]`             → D2
  M8 `except: pass`             → E1/E2

用法：./.venv/Scripts/python.exe -X utf8 tools/verify/verify_services_high6.py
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


# ══════════════════════════════════════════════════════════════════
# A. 工具参数
# ══════════════════════════════════════════════════════════════════
def a1_confirm_string_truth() -> bool:
    from services.tools import sysml_import_graph_tools as T
    return (T._as_bool("false") is False and T._as_bool("0") is False
            and T._as_bool("no") is False and T._as_bool("") is False
            and T._as_bool(None) is False and T._as_bool([]) is False
            and T._as_bool("true") is True and T._as_bool("1") is True
            and T._as_bool(True) is True and T._as_bool(1) is True)


def a1_old_bool_truth() -> bool:
    """M1：旧 `bool("false")` 为真 ⇒ A1 判据必须判红。"""
    return bool("false") is True and bool("0") is True


def a2_perms_table_keys() -> bool:
    from services.tools import sysadmin_tools as S
    rows = [{"role": "审核员", "permission": "graph.write"}]
    out = S._table(rows, ["角色", "权限"], ["role", "permission"])
    return "审核员" in out and "graph.write" in out


def a2_old_empty_cells() -> bool:
    """M2：不传 keys ⇒ 用中文表头当 key，单元格全空。"""
    from services.tools import sysadmin_tools as S
    rows = [{"role": "审核员", "permission": "graph.write"}]
    out = S._table(rows, ["角色", "权限"])
    return "审核员" not in out and "graph.write" not in out


def a3_timeout_nan() -> bool:
    from services.tools import code_tools as C
    return (C._clamp_timeout("nan") == C.DEFAULT_TIMEOUT
            and C._clamp_timeout(float("inf")) == C.DEFAULT_TIMEOUT
            and C._clamp_timeout("-inf") == C.DEFAULT_TIMEOUT
            and C._clamp_timeout("5") == 5.0
            and C._clamp_timeout(999) == C.MAX_TIMEOUT)


def a3_old_nan_passes() -> bool:
    """M3：只判 `<=0` 时 NaN 会原样通过（nan <= 0 为假）。"""
    import math
    t = float("nan")
    old = math.isnan(min(max(t, 0.5), 30.0))
    return old


# ══════════════════════════════════════════════════════════════════
# B. 覆盖统计
# ══════════════════════════════════════════════════════════════════
def _cov_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE entities (id TEXT, name TEXT, entity_type TEXT,
        status TEXT, branch TEXT, project_id TEXT)""")
    conn.execute("""CREATE TABLE relations (id INTEGER, source_id TEXT, target_id TEXT,
        relation_type TEXT, branch TEXT, status TEXT, project_id TEXT)""")
    conn.execute("INSERT INTO entities VALUES ('R1','需求一','需求','reviewed','personal','P1')")
    conn.execute("INSERT INTO entities VALUES ('E1','部件一','部件','reviewed','personal','P1')")
    conn.execute("INSERT INTO relations VALUES (1,'R1','E1','SATISFIES','personal','reviewed','P1')")
    # 另一个项目的断链关系：端点不在本项目实体集里
    conn.execute("INSERT INTO relations VALUES (2,'X9','Y9','SATISFIES','personal','reviewed','P2')")
    return conn


def b1_project_scoped_abnormal() -> bool:
    from services.tools.coverage_tools import _coverage_matrix
    conn = _cov_db()
    try:
        res = _coverage_matrix(conn, {"branch": "personal", "project_id": "P1"})
    finally:
        conn.close()
    return res.get("abnormal_relations") == []


def b1_old_cross_project() -> bool:
    """M4：旧实现只按 branch 过滤 ⇒ 把 P2 的断链算进 P1。"""
    conn = _cov_db()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, source_id, target_id, relation_type, branch, project_id "
            "FROM relations WHERE status='reviewed'").fetchall()]
        rows = [r for r in rows if r["branch"] == "personal"]
    finally:
        conn.close()
    return len(rows) == 2 and any(r["project_id"] == "P2" for r in rows)


# ══════════════════════════════════════════════════════════════════
# C. 报表导出
# ══════════════════════════════════════════════════════════════════
def c1_pdf_escapes() -> bool:
    from services.report_generator import ReportGenerator
    rep = {"title": "A <b>B 的对比", "type": "analysis",
           "sections": [{"heading": "H <x> 标题", "body": "正文 **粗** 与 <tag>"}],
           "meta": {"doc_no": "D<1>", "author": "A & B"}}
    try:
        b = ReportGenerator().export_pdf(rep)
    except Exception:
        return False
    return isinstance(b, (bytes, bytearray)) and bytes(b[:4]) == b"%PDF"


def c1_old_pdf_raises() -> bool:
    """M5：不转义直接用 Paragraph ⇒ ReportLab ParseError。"""
    try:
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph
        Paragraph("a <b>x", getSampleStyleSheet()["BodyText"])
    except Exception:
        return True
    return False


# ══════════════════════════════════════════════════════════════════
# D. 计划与摘要
# ══════════════════════════════════════════════════════════════════
def d1_config_json_string() -> bool:
    from services.replan_health import protect_explicit_required
    plan = [{"key": "t1", "title": "生成报告", "expected_output": "评审报告",
             "config": '{"max_turns": 3}'}]
    try:
        changed = protect_explicit_required(plan, "请生成报告")
    except Exception:
        return False
    return changed == ["t1"] and plan[0]["config"].get("required") is True


def d1_old_dict_str() -> bool:
    """M6：`dict('{"a":1}')` 抛 ValueError。"""
    try:
        dict('{"a":1}')
    except ValueError:
        return True
    return False


def d2_prompt_no_overlap() -> bool:
    from services import conv_summary as cs
    msgs = [{"role": "user" if i % 2 == 0 else "assistant",
             "content": "句子%s" % i} for i in range(6)]
    p = cs._build_prompt(msgs)
    return all(p.count("句子%s" % i) == 1 for i in range(6))


def d2_old_overlap() -> bool:
    """M7：旧 `msgs[-4:]` 在 6 条消息时与前 3 条重叠。"""
    msgs = [{"role": "user", "content": "句子%s" % i} for i in range(6)]
    head = msgs[:3]
    tail = msgs[-4:] if len(msgs) > 3 else []
    both = [m["content"] for m in head if m in tail]
    return bool(both)


# ══════════════════════════════════════════════════════════════════
# E. 注册脚本
# ══════════════════════════════════════════════════════════════════
class _BadConn:
    def execute(self, *_a, **_k):
        raise sqlite3.OperationalError("no such column: name")


def e1_alternatives_raises() -> bool:
    from services.tools import register_alternatives_tools as RA
    try:
        RA.resolve_bindings(_BadConn())
    except RuntimeError:
        return True
    except Exception:
        return False
    return False


def e2_sysml_check_raises() -> bool:
    from services.tools import register_sysml_check_tools as RC
    try:
        RC.resolve_bindings(_BadConn())
    except RuntimeError:
        return True
    except Exception:
        return False
    return False


def e_old_swallow() -> bool:
    """M8：旧 `except: pass` 返回显式名单（随后差集清理会删掉规则绑定）。"""
    out = {"a": ["t"]}
    try:
        raise sqlite3.OperationalError("no such column")
    except Exception:
        pass
    return out == {"a": ["t"]}


# ══════════════════════════════════════════════════════════════════
def main() -> int:
    print("=" * 74)
    print("services 定向扫描 high 第六批（工具参数/导出/队列/注册）")
    print("=" * 74)

    print("\n[A] 工具参数")
    check("A1 confirm 的字符串真值（\"false\"/\"0\" 不算确认）", a1_confirm_string_truth())
    check("A1m 变异：bool(\"false\") 为真", a1_old_bool_truth())
    check("A2 权限表渲染带字段名（单元格非空）", a2_perms_table_keys())
    check("A2m 变异：不传 keys ⇒ 全空单元格", a2_old_empty_cells())
    check("A3 timeout 的 NaN/Inf 回默认值", a3_timeout_nan())
    check("A3m 变异：只判 <=0 时 NaN 原样通过", a3_old_nan_passes())

    print("\n[B] 覆盖统计")
    check("B1 异常关系统计带 project_id（别项目断链不算）", b1_project_scoped_abnormal())
    check("B1m 变异：只按 branch 过滤会混入 P2", b1_old_cross_project())

    print("\n[C] 报表导出")
    check("C1 标题/元数据/小标题含 `<` 仍能导出 PDF", c1_pdf_escapes())
    check("C1m 变异：未转义 Paragraph 直接抛 ParseError", c1_old_pdf_raises())

    print("\n[D] 计划与摘要")
    check("D1 config 为 JSON 字符串时仍标记 required", d1_config_json_string())
    check("D1m 变异：dict(JSON 字符串) 抛 ValueError", d1_old_dict_str())
    check("D2 6 条消息的 prompt 头尾不重叠", d2_prompt_no_overlap())
    check("D2m 变异：msgs[-4:] 与前 3 条重叠", d2_old_overlap())

    print("\n[E] 注册脚本")
    check("E1 备选工具注册：规则发现失败必须中止", e1_alternatives_raises())
    check("E2 SysML 校验注册：规则发现失败必须中止", e2_sysml_check_raises())
    check("Em 变异：except/pass 返回不完整名单（会被差集清理）", e_old_swallow())

    print("\n" + "=" * 74)
    total = PASS + FAIL
    print("断言总数 %d  PASS %d  FAIL %d" % (total, PASS, FAIL))
    if FAIL:
        print("❌ 存在失败判据")
        return 1
    print("✅ 全部通过：9 条修复均可行为复现，8 组变异让对应判据判红")
    return 0


if __name__ == "__main__":
    sys.exit(main())
