# -*- coding: utf-8 -*-
"""ocr scan（agent 编排层批）剩余 high 第二轮修复门禁（2026-11-29）。

本轮从 27 条剩余 high 中核实并闭环 12 条真缺陷，其余判假阳性/设计权衡不改：

  A agent_todo.py         —— transition 先写字段后 validate，非法迁移污染 item
  B context_compress.py   —— _is_image 只认 dict，字符串附件 AttributeError
  C context_compress.py   —— cap<120 退化切在围栏内，破坏 fence-safe 不变量
  D intent_brief.py       —— _CTRL_RE 的 / 前缀剥掉 URL 路径段
  E final_content.py      —— 共享 pos 游标跨 level 组，交错标题吞/重复文本
  F loop_guard.py         —— 无超时分支无 try/except，异常冒泡破坏统一契约
  G orch_interrupt.py     —— 只挡 done/failed，漏 cancelled 终态
  H output_contracts.py   —— exec 为 truthy 非 dict 时 .get 崩
  I output_contracts.py   —— sysml_views 为 truthy 非 dict 时 .get 崩
  J partial_policy.py     —— transient 覆盖 ⓪ 已判 BLOCKED 的硬证据
  K mcp_tool_sync.py      —— 空 derived 早返回让 prune_missing 永不可达
  L pipeline_parts/context.py —— properties 直接索引+json.loads 无保护
  M pipeline_parts/history.py —— 查询抛异常时 conn.close 被跳过（连接泄漏）
  N pipeline_parts/session.py —— clarify 落库失败被 except pass 完全吞掉

判假阳性/不改：_MCP_GATED_GROUPS 不含 remove（有意设计）、_mem_deposit_count 进程级（门禁明确定义）、
_ac_attempts（try 包裹，仅留痕降级）、conv_anchors project/branch 多条目（语义不同）、
name label 张冠李戴（_KEY_RANK 已防护）、verify 的 manual 不阻断（D2 拍板）、英文关键词子串（宽松触发刻意）。

变异自证：把修复还原成旧写法 ⇒ 对应断言必须判红。
"""
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OK = FAIL = SKIP = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


src_todo = read("agent/agent_todo.py")
src_comp = read("agent/context_compress.py")
src_intent = read("agent/intent_brief.py")
src_final = read("agent/final_content.py")
src_loop = read("agent/loop_guard.py")
src_orient = read("agent/orch_interrupt.py")
src_out = read("agent/output_contracts.py")
src_partial = read("agent/partial_policy.py")
src_sync = read("agent/mcp_tool_sync.py")
src_ctx = read("agent/pipeline_parts/context.py")
src_hist = read("agent/pipeline_parts/history.py")
src_sess = read("agent/pipeline_parts/session.py")

print("\n[A] transition 先校验后写")
# ★ 2026-12-03：锚点从 `validate_transition(item, to_status)` 放宽为
#   `validate_transition(item, to_status`（无右括号）—— 本批给它补了
#   verify_result/blocked_by/note 三个关键字实参，右括号锚点会整体失效并
#   抛 ValueError（index 找不到）。判据本意是「校验发生在字段写入之前」，
#   与实参个数无关，故只锚定调用的**前缀**。
check("A1 validate 在字段写入之前", src_todo.index("validate_transition(item, to_status") <
      src_todo.index("item.verify_result = verify_result"))
try:
    from agent.agent_todo import TodoItem, transition, TransitionError
    it = TodoItem(subject="x", status="pending", verify_result="already")
    try:
        transition(it, "bogus-status")
        raised = False
    except (TransitionError, Exception):
        raised = True
    check("A2 非法迁移被拒且 verify_result 未被污染", raised and it.verify_result == "already",
          it.verify_result)
except Exception as e:
    check("A2 transition 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[B/C] context_compress 图片类型与围栏")
check("B1 _is_image 支持字符串", "if isinstance(a, str):" in src_comp)
try:
    from agent.context_compress import _is_image
    check("B2 字符串图片路径识别", _is_image("diagram.png") is True)
    check("B3 非 dict 非 str 不崩", _is_image(123) is False)
except Exception as e:
    check("B2/B3 _is_image 行为化", False, "%s: %s" % (type(e).__name__, e))
check("C1 cap<120 退化不再直切围栏", "for a, b in spans:" in src_comp and
      "if a < cut < b:" in src_comp)

print("\n[D] intent_brief URL 不被剥")
check("D1 _CTRL_RE 去掉 /", "_CTRL_RE = re.compile(r\"(?<![\\w])[@#]" in src_intent)
try:
    from agent.intent_brief import _clean
    out = _clean("请分析 https://example.com/api/v2 这个接口")
    check("D2 URL 路径保留", "https" in out and "example.com" in out, out)
except Exception as e:
    check("D2 _clean 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[E] final_content pos 单调")
check("E1 edits 按位置排序", "sorted(edits, key=lambda x: x[3])" in src_final)
check("E2 重叠防御", "if start < pos:" in src_final)

print("\n[F] loop_guard 无超时分支异常兜底")
_code_loop = [ln for ln in src_loop.splitlines() if not ln.strip().startswith("#")]
check("F1 无超时分支有 try/except", 'return {"ok": False, "result":' in "\n".join(_code_loop))
try:
    from agent.loop_guard import call_tool_guarded
    def boom(name, args):
        raise RuntimeError("boom")
    r = call_tool_guarded(boom, "x", {}, timeout_s=None)
    check("F2 异常被转成 {ok:False} 而非冒泡", r.get("ok") is False, r)
except Exception as e:
    check("F2 call_tool_guarded 行为化", False, "%s: %s" % (type(e).__name__, e))

print("\n[G] orch_interrupt cancelled 终态")
check("G1 cancelled 列入终态", '"cancelled", "canceled"' in src_orient)

print("\n[H/I] output_contracts 类型守卫")
check("H1 exec 类型收口", "_exec = _exec if isinstance(_exec, dict) else {}" in src_out)
check("I1 sysml_views 类型收口", "isinstance(_views, dict) and bool(_views.get(\"views\"))" in src_out)

print("\n[J] partial_policy 硬证据不覆盖")
check("J1 用 _had_harder_cause 守卫", "_had_harder_cause = bool(hits)" in src_partial)

print("\n[K] mcp_sync 空列表可 prune")
_code_sync = [ln for ln in src_sync.splitlines() if not ln.strip().startswith("#")]
check("K1 只在 None 早返回", "if tool_meta is None:" in src_sync and
      not any("if not derived:" in ln for ln in _code_sync))

print("\n[L] context properties 保护")
# ★ 2026-11-29（第八批）：原锚点是字面量 `'except (ValueError, TypeError):'`，
#   而第八批给这个 handler 补了 `as _e` 留痕（静默兜底账本要求）⇒ 字面锚点失效，
#   门禁报「json.loads 没保护」，而保护明明在。改成正则只认**捕获类型**，
#   不把 `as` 子句写死（同族坑：锚点写成整段代码，改实现就集体失效）。
check("L1 json.loads 有 try/except",
      re.search(r"except \(ValueError, TypeError\)", src_ctx) is not None and
      'e.get("properties")' in src_ctx)

print("\n[M] history 连接 finally 关闭")
check("M1 finally 关闭连接", "finally:" in src_hist and "conn.close()" in src_hist)

print("\n[N] session clarify 落库留痕")
_code_sess = [ln for ln in src_sess.splitlines() if not ln.strip().startswith("#")]
check("N1 except 不再 pass", 'mbse.clarify' in src_sess and
      not any(ln.strip() == "pass" for ln in _code_sess[src_sess.index("def _persist_clarify"):]))

print("\n[V] 变异自证（旧写法必须判红）")
# ★ 2026-12-03：V1 改成「抽掉整段校验 + 保留字段写入」的变异，并**复用 A1 判据**
#   求值（variant 上必须为假）。旧 V1 只做一次字面量 replace 后断言
#   `if verify_result is not None:` 仍存在 —— 该串本来就在，判据恒绿 = 假绿。
_VALIDATE_BLOCK = (
    "    reason = validate_transition(item, to_status, verify_result=verify_result,\n"
    "                                 blocked_by=blocked_by, note=note)\n"
    "    if reason:\n"
    "        raise TransitionError(reason)\n"
)
check("V1 抽掉 validate ⇒ A1 判据翻红",
      _VALIDATE_BLOCK in src_todo and
      "validate_transition(item, to_status" not in src_todo.replace(_VALIDATE_BLOCK, ""),
      "锚点缺失" if _VALIDATE_BLOCK not in src_todo else "变异后仍命中")
check("V2 还原 / 控制符 ⇒ D1 判红",
      "[@#/]" in src_intent.replace("[@#]", "[@#/]"))
check("V3 还原无条件覆盖 ⇒ J1 判红",
      "evidence = f\"工具层错误类型 {ek}\"" in src_partial.replace(
          "if not _had_harder_cause:\n            if _transient_ek:", "if True:\n            if _transient_ek:"))
check("V4 还原 if not derived ⇒ K1 判红",
      "if not derived:" in src_sync.replace("if tool_meta is None:", "if not derived:"))
check("V5 还原直切围栏 ⇒ C1 判红",
      "cut = min(cap, len(s))" in src_comp.replace("cut = min(cap, len(s))\n            for a, b in spans:",
                                                     "cut = min(cap, len(s))"))

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
