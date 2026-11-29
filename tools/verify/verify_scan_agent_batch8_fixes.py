# -*- coding: utf-8 -*-
"""ocr scan（agent 批）第八批「待办收口 + 静默兜底补留痕」的修复门禁（2026-11-29）。

本批处理台账 `docs/agent_medlow_triage_2026-11-29.md` 里挂账的条目，以及上一批
（第七批）后由「静默兜底账本」B1/B2 抓出的 19 处新增 `except: pass / return 默认值`。

覆盖：
  A agent/final_content.py —— 章节正则不看围栏（#91 序号重排改坏代码块内示例、
    #92 `## 结论` 把真结论段挤成"已收敛"）；#94 交错血缘去重漏收敛（A1 B1 A2 B2）
  B agent/context_compress.py —— 尾部拼接标记让省略字数偏大（#80）
  C agent/auto_continue.py —— 未闭合围栏没剥掉，代码里的"需要你确认"被当成正文（#7）
  D agent/mcp_tool_meta.py —— `endswith("id")` 把 valid/isValid/void/paid/grid 当坐标（#103）
  E agent/conv_anchors.py —— 锚点不记来源键，parentId 一律渲染成 dataId（#86）
  F agent/context_meter.py —— 同源判据只单向，回放多出来的块永远看不见（#78）
  G agent/followup.py —— TTL/LRU 用挂钟，NTP 回跳 ⇒ 项永不过期（#11）
  H agent/orch_checkpoint.py —— bump_attempt 写失败返回 0，与「无此检查点」同形（#107）
  I 编排/会话层的静默降级补留痕（#137 / #138 / #139 + 今日 4 个提交新增的 9 处）

判据以**真函数调用**为主（内存库 / 真文本 / 真 AST），每组配变异自证：
把修复还原成旧写法 ⇒ 对应断言必须判红（证明断言有牙齿，不是"改了就绿"）。
"""
import ast
import inspect
import sys
import textwrap
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  [PASS] %s%s" % (name, ("  <- " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  <- " + str(detail)) if detail else ""))


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def mutate(func, old, new, label):
    """把函数源码里 `old` 换成 `new`，用同一份 globals 重新编译并调用。

    返回 (是否命中锚点, 调用结果或异常)。这是**真变异**：不是"把断言写松"，
    而是把被测代码改成旧写法，看断言是否翻红。
    """
    src = textwrap.dedent(inspect.getsource(func))
    if old not in src:
        return False, "锚点未命中: %r" % old[:40]
    ns = dict(func.__globals__)
    patched = src.replace(old, new, 1)
    try:
        exec(compile(patched, "<mut:%s>" % func.__name__, "exec"), ns)
        return True, ns[func.__name__]
    except Exception as e:                               # noqa: BLE001
        return True, "变异体编译/绑定失败: %s" % e


# ══════════════════════════════════════════════════════════════════════════
print("\n[A] final_content：章节正则必须看围栏 + 交错血缘要收敛")
from agent import final_content as fc                          # noqa: E402

_t1 = ("## 一、甲\n\n正文一\n\n```text\n## 一、示例\n## 二、示例\n```\n\n"
       "## 二、乙\n\n正文二\n\n## 一、丙\n\n正文三\n")
_o1, _n1 = fc.normalize_ordinal_headings(_t1)
check("A1 围栏外的真回退被重排（## 一、丙 → ## 三、丙）",
      "## 三、丙" in _o1 and _n1 == 1, "changed=%s" % _n1)
check("A2 围栏内的示例标题一字不动（原样留 `## 一、示例\\n## 二、示例`）",
      "```text\n## 一、示例\n## 二、示例\n```" in _o1)
check("A3 纯围栏内的回退不触发任何重排（changed=0 且原文不变）",
      fc.normalize_ordinal_headings(
          "```text\n## 一、示例\n## 二、示例\n## 一、又重开\n```\n") ==
      ("```text\n## 一、示例\n## 二、示例\n## 一、又重开\n```\n", 0))

_t3 = "## 结论\n真结论A 内容\n\n```md\n## 结论\n代码块里的结论\n```\n"
_o3, _n3 = fc.collapse_restated_sections(_t3)
check("A4 围栏内的 `## 结论` 不算章节 ⇒ 收敛数 0、正文零改动",
      _n3 == 0 and _o3 == _t3, "collapsed=%s" % _n3)

_A = ("package A { part def 载荷 { attribute 质量 = 1.0; } }\n"
      + "\n".join("// 甲行%d 说明甲模型的内容填充" % i for i in range(20)))
_B = ("package B { part def 支架 { attribute 高度 = 2.0; } }\n"
      + "\n".join("// 乙行%d 说明乙模型的内容填充" % i for i in range(20)))
_A2, _B2 = _A + "\n// 甲追加：补充一条约束", _B + "\n// 乙追加：补充一条约束"
_t4 = ("```sysml\n%s\n```\n\n```sysml\n%s\n```\n\n"
       "```sysml\n%s\n```\n\n```sysml\n%s\n```\n" % (_A, _B, _A2, _B2))
_o4, _n4 = fc.dedupe_interim_code_blocks(_t4)
check("A5 ★交错血缘 A1 B1 A2 B2 ⇒ 收敛 2 块（A1/B1），A2/B2 都在",
      _n4 == 2 and _o4.count("```sysml") == 2
      and ("```sysml\n%s\n```" % _A2) in _o4
      and ("```sysml\n%s\n```" % _B2) in _o4, "removed=%s fences=%s"
      % (_n4, _o4.count("```sysml")))
check("A6 回归·单链 A1→A2 仍收敛 1（没有因交错判据放过头块）",
      fc.dedupe_interim_code_blocks(
          "```sysml\n%s\n```\n\n```sysml\n%s\n```\n" % (_A, _A2))[1] == 1)
check("A7 回归·两个不同交付物各一块 ⇒ 一块都不动",
      fc.dedupe_interim_code_blocks(
          "```sysml\n%s\n```\n\n```sysml\n%s\n```\n" % (_A, _B))[1] == 0)

print("\n[A·V] 变异自证")
_hit, _mut = mutate(fc.normalize_ordinal_headings, "if _spans:", "if False:",
                   "去掉围栏过滤")
if _hit and callable(_mut):
    _mo, _mn = _mut(_t1)
    check("A-V1 去掉围栏过滤 ⇒ A2 判据必翻红（围栏内示例被改）",
          "## 一、示例\n## 二、示例" not in _mo, "mut changed=%s" % _mn)
else:
    check("A-V1 去掉围栏过滤 ⇒ 变异体可复现", False, _mut)
_hit, _mut = mutate(fc.dedupe_interim_code_blocks,
                   "for later in eligible[j + 1:]",
                   "for later in eligible[j + 1:j + 2]",
                   "退回只比紧邻下一块")
if _hit and callable(_mut):
    check("A-V2 退回『只比紧邻下一块』⇒ A5 收敛数从 2 掉到 0（交错血缘全漏）",
          _mut(_t4)[1] == 0, "mut removed=%s" % _mut(_t4)[1])
else:
    check("A-V2 退回『只比紧邻下一块』⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[B] context_compress：省略字数必须与真正丢掉的字数相等")
from agent import context_compress as cc                       # noqa: E402

_s = ("开头说明。" * 60 + "\n```sysml\npackage P { }\n" + "x" * 200 + "\n```\n"
      + "第一段散文。" * 40 + "\n```python\nprint(1)\n" + "y" * 150 + "\n```\n"
      + "结尾结论。" * 40 + "\n```text\ncode\n" + "z" * 100 + "\n```\n"
      + "最后风险提示。" * 20)
# 尾部多段拼接标记（`_tail_slice` 用它显式告诉读者"这里有内容被跳过"）
_GAP = "\n⟪…（中间含代码块/正文，已省略）…⟫\n"


def _kept_of(ex, om):
    """excerpt 里**真正来自原文**的字符数（剥掉"已省略 N 字符"提示与拼接标记）。

    这是独立于 `omitted` 的第三量：`omitted` 是**报告给用户**的数，
    `len(s) - _kept_of(...)` 是**真正丢掉**的数 —— 两者不相等即为虚报。
    ⚠️ 不能写成 `len(ex) - len(head) - len(tail)`：那正是被测的旧公式本身，
       用它做判据等于自证同义反复（第一版就是这么错的，B-V1 抓出来的）。
    """
    _t = ex.replace(cc.MARK_MID.format(n=om), "").replace(cc.MARK_TAIL.format(n=om), "")
    return sum(len(p) for p in _t.split(_GAP))


_ident, _caps = [], []
for _cap in (400, 800, 1200, 2000):
    _ex, _om = cc.smart_excerpt(_s, _cap)
    _caps.append(_om)
    _ident.append(len(_s) - _kept_of(_ex, _om) == _om)
check("B1 ★四个 cap 下『报告省略的字数』==『真正丢掉的字数』",
      all(_ident), "omitted=%s 逐档吻合=%s" % (_caps, _ident))
check("B2 cap 足够大时不报省略（omitted=0、逐字节返回）",
      _caps[3] == 0 and cc.smart_excerpt(_s, 2000)[0] == _s, "omitted=%s" % _caps[3])
_spans = cc._fence_spans(_s)
_gaps = cc._prose_gaps(_s, _spans)
_prose_total = sum(b - a for a, b in _gaps)
_t_tail, _t_used = cc._tail_slice(_s, _spans, 280)
check("B3 `_tail_slice` 返回『取自原文的字数』而不是拼接后长度",
      isinstance((_t_tail, _t_used), tuple)
      and _t_used == min(280, _prose_total)
      and len(_t_tail) != _t_used,
      "used=%s prose_total=%s len(tail)=%s" % (_t_used, _prose_total, len(_t_tail)))

print("\n[B·V] 变异自证")
_hit, _mut = mutate(cc.smart_excerpt,
                   "omitted = max(0, len(s) - len(head) - tail_used)",
                   "omitted = max(0, len(s) - len(head) - len(tail))",
                   "退回按拼接后长度算")
if _hit and callable(_mut):
    _bad = []
    for _cap in (400, 800):
        _ex, _om = _mut(_s, _cap)
        _bad.append(len(_s) - _kept_of(_ex, _om) == _om)
    check("B-V1 退回 `len(tail)` ⇒ B1 必翻红（标记文字被算成『已省略』）",
          not all(_bad), "mut 逐档吻合=%s" % _bad)
else:
    check("B-V1 退回 `len(tail)` ⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[C] auto_continue：未闭合围栏里的词不算正文")
from agent import auto_continue as ac                          # noqa: E402

check("C1 未闭合 ``` 里的『需要你确认』不判为等待许可",
      ac.looks_awaiting_permission(
          "下面是代码：\n```sysml\n// 需要你确认这个包名\npart def X { }\n") is False)
check("C2 未闭合 ~~~ 同理",
      ac.looks_awaiting_permission("附录：\n~~~\n需要你确认\n") is False)
check("C3 闭合围栏里的词同样不算正文",
      ac.looks_awaiting_permission("说明如下：\n```md\n需要你确认\n```\n") is False)
check("C4 ★正文里真在征求许可仍必须判中（不能为了剥围栏而漏判）",
      ac.looks_awaiting_permission("已完成两处改动，需要你确认后我再继续。") is True)

print("\n[C·V] 变异自证")
_hit, _mut = mutate(ac.looks_awaiting_permission,
                   r'prose = _re.sub(r"```[\s\S]*?(?:```|$)", "", t)',
                   r'prose = _re.sub(r"```[\s\S]*?(?:```)", "", t)',
                   "要求闭合围栏")
if _hit and callable(_mut):
    check("C-V1 要求闭合围栏 ⇒ 未闭合用例被当成正文（C1 翻红）",
          _mut("下面是代码：\n```sysml\n// 需要你确认这个包名\npart def X { }\n") is True)
else:
    check("C-V1 要求闭合围栏 ⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[D] mcp_tool_meta：只有真正的标识符字段才算坐标")
from agent import mcp_tool_meta as mt                          # noqa: E402

_TRUE_FIELDS = ["id", "ID", "Id", "projectId", "elementId", "branchId",
                "versionId", "PROJECTID", "project_id", "userId", "dataId"]
_FALSE_FIELDS = ["valid", "isValid", "void", "paid", "grid", "projectid", "aid", "", "width"]
_bad = [k for k in _TRUE_FIELDS if not mt._is_id_field(k)]
_bad += [k for k in _FALSE_FIELDS if mt._is_id_field(k)]
check("D1 ★17+ 个用例：camel/UPPER/snake 算坐标，valid/isValid/void/paid/grid 不算",
      not _bad, "误判=%s" % _bad)

_info = {"inputSchema": {"required": ["projectId", "valid"],
                         "properties": {"version": {"properties": {"branchId": {},
                                                                   "isValid": {}}},
                                        "paid": {"properties": {"elementId": {}}}}}}
check("D2 `_address_set` 里没有 valid / isValid（伪坐标不进坐标轴）",
      mt._address_set(_info) == {"projectId", "branchId", "elementId"},
      sorted(mt._address_set(_info)))
check("D3 嵌套对象里的真坐标仍被收进（elementId 不能因父键叫 paid 而丢）",
      "elementId" in mt._address_set(_info))

print("\n[D·V] 变异自证")
_src_meta = read("agent/mcp_tool_meta.py")
_idfn_src = inspect.getsource(mt._is_id_field)
check("D-V1 `_is_id_field` 不再用 `f.lower().endswith(\"id\")` 一刀切",
      'f.lower().endswith("id")' not in _idfn_src,
      "旧写法=小写后 endswith('id')")
check("D-V2 判据改成了词边界（`== \"id\"` / `endswith(\"Id\")` / `endswith(\"_id\")` 三选）",
      'f.lower() == "id"' in _idfn_src and 'f.endswith("Id")' in _idfn_src
      and 'f.lower().endswith("_id")' in _idfn_src)

# ══════════════════════════════════════════════════════════════════════════
print("\n[E] conv_anchors：锚点记来源键，容器类不能被标成写入目标")
import sqlite3                                                 # noqa: E402
from agent import conv_anchors as ca                           # noqa: E402

_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
# 老库：没有 source_key 列（模拟升级前的表）
_c.execute("CREATE TABLE conversation_anchors (conversation_id INTEGER NOT NULL, "
           "slot TEXT NOT NULL, value TEXT NOT NULL DEFAULT '', "
           "label TEXT NOT NULL DEFAULT '', "
           "updated_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(conversation_id, slot))")
_c.execute("INSERT INTO conversation_anchors (conversation_id, slot, value, label) "
           "VALUES (7,'project','P0','老数据')")
_c.commit()
ca.ensure_table(_c)
_cols = [r[1] for r in _c.execute("PRAGMA table_info(conversation_anchors)")]
check("E1 老库（无 source_key）升级时自动补列", "source_key" in _cols, _cols)
check("E2 补列不动老数据（老行仍在，source_key 为 ''）",
      dict(_c.execute("SELECT value, label, source_key FROM conversation_anchors "
                      "WHERE conversation_id=7").fetchone())
      == {"value": "P0", "label": "老数据", "source_key": ""})

ca.set_anchor(_c, 8, "element", "P1", "父包", source_key="parentId")
ca.set_anchor(_c, 8, "version", "V9", "已发布版本", source_key="versionId")
ca.set_anchor(_c, 9, "element", "D9", "载荷模型", source_key="dataId")
check("E3 `set_anchor/load_anchors` 往返保留 source_key",
      {a["value"]: a["source_key"] for a in ca.load_anchors(_c, 8)}
      == {"P1": "parentId", "V9": "versionId"})
_r8 = ca.render_block(ca.load_anchors(_c, 8))
_r9 = ca.render_block(ca.load_anchors(_c, 9))
check("E4 ★parentId 派生的锚点渲染为『容器/宿主，不是写入目标』并写对键名",
      "容器/宿主" in _r8 and "parentId=P1" in _r8 and "dataId=P1" not in _r8)
check("E5 真目标元素仍按 dataId 渲染（没有把所有锚点都说成容器）",
      "dataId=D9" in _r9 and "容器/宿主" not in _r9)

print("\n[E·V] 变异自证")
_hit, _mut = mutate(ca.render_block,
                   '_k = (a.get("source_key") or "").strip() or "dataId"',
                   '_k = "dataId"',
                   "退回一律 dataId")
if _hit and callable(_mut):
    check("E-V1 退回一律 dataId ⇒ E4 翻红（父包被标成目标元素）",
          "容器/宿主" not in _mut(ca.load_anchors(_c, 8)))
else:
    check("E-V1 退回一律 dataId ⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[F] context_meter：同源判据必须双向（回放多出来的块也要报）")
from agent import context_meter as cm                          # noqa: E402

_real_measure = cm.measure
cm.measure = lambda conn, **f: {"by_block": {"注入A": {"rows": 3}, "凭空多出": {"rows": 2}},
                                "rows": 5, "total_tokens": 10, "digest": "x"}
try:
    _r_extra = cm.assert_injection_equals(None, {"注入A": 3})
    _r_all = cm.assert_injection_equals(None, {"注入A": 3, "凭空多出": 2})
    _r_diff = cm.assert_injection_equals(None, {"注入A": 4})
finally:
    cm.measure = _real_measure
check("F1 ★声明漏了一个块 ⇒ ok=False 且 extra 指出是哪个块",
      _r_extra["ok"] is False
      and [e["block"] for e in _r_extra["extra"]] == ["凭空多出"], _r_extra["extra"])
check("F2 声明全集且条数一致 ⇒ ok=True", _r_all["ok"] is True)
check("F3 条数不符仍报 diffs（双向没有削弱原方向）", _r_diff["ok"] is False
      and _r_diff["diffs"][0]["expected"] == 4)

print("\n[F·V] 变异自证")
_hit, _mut = mutate(cm.assert_injection_equals,
                   'return {"ok": not diffs and not extra,',
                   'return {"ok": not diffs,',
                   "退回单向")
if _hit and callable(_mut):
    # 变异体的 globals 是快照副本 ⇒ 里面的 measure 还是真的，得显式换成桩
    _mut.__globals__["measure"] = (
        lambda conn, **f: {"by_block": {"注入A": {"rows": 3}, "凭空多出": {"rows": 2}},
                           "rows": 5, "total_tokens": 10, "digest": "x"})
    _m_ok = _mut(None, {"注入A": 3})["ok"]
    check("F-V1 退回单向判据 ⇒ F1 翻红（多出来的块被放过）", _m_ok is True)
else:
    check("F-V1 退回单向判据 ⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[G] followup：进程内 TTL 必须用单调时钟")
import time as _time                                           # noqa: E402
from agent import followup as fu                               # noqa: E402

_src_fu = read("agent/followup.py")
check("G1 `_now()` 返回 time.monotonic()（不是 time.time()）",
      "return time.monotonic()" in _src_fu)
check("G2 真调用：`_now()` 与 monotonic 同尺度（差 < 1s）",
      abs(fu._now() - _time.monotonic()) < 1.0,
      "now=%.3f mono=%.3f" % (fu._now(), _time.monotonic()))
check("G3 真调用：`_now()` 与挂钟不同源（差值远大于 1 年，证明没用 time.time）",
      abs(fu._now() - _time.time()) > 365 * 86400,
      "delta=%.0fs" % abs(fu._now() - _time.time()))
_t0, _t1 = fu._now(), fu._now()
check("G4 单调不减（连续两次调用不倒退）", _t1 >= _t0)

# ══════════════════════════════════════════════════════════════════════════
print("\n[H] orch_checkpoint：bump_attempt 的『写失败』不能与『无此检查点』同形")
from agent import orch_checkpoint as oc                        # noqa: E402

_c2 = sqlite3.connect(":memory:")
_c2.execute("CREATE TABLE orch_checkpoints (run_id INTEGER PRIMARY KEY, "
            "attempt_count INTEGER, updated_at TEXT)")
_c2.execute("INSERT INTO orch_checkpoints (run_id, attempt_count) VALUES (1, 0)")
_c2.commit()
check("H1 正常递增：0 → 1 → 2", (oc.bump_attempt(_c2, 1), oc.bump_attempt(_c2, 1)) == (1, 2))
check("H2 无此检查点仍返回 0（语义未被 -1 抢走）", oc.bump_attempt(_c2, 999) == 0)
_c2.close()
check("H3 ★写库失败返回 -1（不再是 0）", oc.bump_attempt(_c2, 1) == -1)

print("\n[H·V] 变异自证")
_hit, _mut = mutate(oc.bump_attempt, "        return -1", "        return 0",
                   "退回 0")
if _hit and callable(_mut):
    check("H-V1 退回 `return 0` ⇒ H3 与 H2 无法区分（翻红）", _mut(_c2, 1) == 0)
else:
    check("H-V1 退回 `return 0` ⇒ 变异体可复现", False, _mut)

# ══════════════════════════════════════════════════════════════════════════
print("\n[I] 静默降级必须留痕（AST：宽 except 的 handler 体内要有 logging 调用）")


def _broad(type_node):
    if type_node is None:
        return True
    if isinstance(type_node, ast.Name):
        return type_node.id in ("Exception", "BaseException")
    if isinstance(type_node, ast.Attribute):
        return type_node.attr in ("Exception", "BaseException")
    if isinstance(type_node, ast.Tuple):
        return any(_broad(e) for e in type_node.elts)
    return False


def _has_log(handler):
    for n in ast.walk(handler):
        if isinstance(n, ast.Call):
            f = n.func
            name = ""
            if isinstance(f, ast.Attribute):
                base = f.value
                name = (getattr(base, "id", "") or "") + "." + f.attr
            elif isinstance(f, ast.Name):
                name = f.id
            low = name.lower()
            if "log" in low or "warn" in low or "audit" in low or "degrade" in low:
                return True
    return False


def _silent_lines(src, func_name=None):
    tree = ast.parse(src)
    nodes = [tree]
    if func_name:
        nodes = [n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name == func_name]
    out = []
    for root in nodes:
        for n in ast.walk(root):
            if isinstance(n, ast.ExceptHandler) and _broad(n.type) and not _has_log(n):
                out.append(n.lineno)
    return out


def _today_handlers(src, mark="静默兜底账本", look_back=4):
    """本批新补留痕的那些 handler（靠 handler 上方几行内的标记注释定位）。

    为什么不直接断言「函数内没有静默 handler」：这些函数里**本来就**有别的静默
    降级（历史遗留，不属本批范围）。用函数级断言会把历史债算成本批的锅，
    变成"要么改历史债、要么把断言写松"的二选一 —— 两者都错。
    本批的承诺只有一条：**新加的每个宽 except 都必须留痕**，所以只盯这些。
    """
    lines = src.splitlines()
    out = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.ExceptHandler):
            continue
        # 本仓写法是把说明注释写在 `except` 行**之后**、日志调用之前
        _win = "\n".join(lines[max(0, node.lineno - 1):node.lineno + look_back])
        if mark not in _win:
            continue
        out.append((node.lineno, _broad(node.type), _has_log(node)))
    return out


_sil_orch = _silent_lines(read("agent/pipeline_parts/orchestration.py"))
check("I1 编排 Mixin 里 16 个宽 except 全部有日志（团队辅助方法不再静默返回空）",
      _sil_orch == [], "静默行=%s" % _sil_orch)
check("I2 `_persist_hil_confirm` 不再 `except: pass`（卡片落库失败可见）",
      _silent_lines(read("agent/pipeline_parts/session.py"), "_persist_hil_confirm") == [])
# 今日 4 个提交（03d34ea / 708a1d4 / c97f001 / d2b2cac）新增的 9 处 —— 由
# 「静默兜底账本」B1/B2 抓出（它们的基线早于这几个提交，所以 CI 一直没拦住）
for _rel in ("agent/loop_guard.py",
             "llm/probe.py",
             "plugin_system/legacy_sync.py",
             "plugin_system/store/files.py",
             "plugin_system/store/dependencies.py",
             "plugin_system/store/crud.py",
             "workflows/tools.py",
             "agent/pipeline_parts/history.py",
             "agent/pipeline_parts/context.py"):
    _hs = _today_handlers(read(_rel))
    check("I3 %s 里本批新补留痕的 %d 处宽 except 全部可见"
          % (_rel, len(_hs)),
          bool(_hs) and all(logged for _ln, broad, logged in _hs if broad),
          [(ln, broad, logged) for ln, broad, logged in _hs])

print("\n[I·V] 变异自证")
_hit, _mut_src = True, read("agent/pipeline_parts/orchestration.py").replace(
    'logger.warning("团队名册注入失败（按『无团队』降级，成员不可见）: %s", _e)',
    "pass", 1)
check("I-V1 把名册处的 warning 改回 `pass` ⇒ I1 必翻红（AST 判据有牙齿）",
      _mut_src != read("agent/pipeline_parts/orchestration.py")
      and _silent_lines(_mut_src) != [],
      "变异后静默行=%s" % _silent_lines(_mut_src)[:5])

# ══════════════════════════════════════════════════════════════════════════
print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
if FAIL:
    sys.exit(1)
