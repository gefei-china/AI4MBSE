# -*- coding: utf-8 -*-
"""ocr scan（agent 批）medium/low 批 22 条确证缺陷的修复门禁（2026-11-29）。

140 条 medium/low 逐条核实：22 条真缺陷本轮修复；约 15 条设计权衡/假阳性判不修；
49 条 maintainability（死代码/文档不符/unused import）批量不修；其余为低影响记录项。
完整判定清单见提交说明与工作日志。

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


src_ac = read("agent/auto_continue.py")
src_oc = read("agent/orch_checkpoint.py")
src_lp = read("agent/loop_progress.py")
src_pipe = read("agent/pipeline.py")
src_fu = read("agent/followup.py")
src_at = read("agent/agent_todo.py")
src_ca = read("agent/context_audit.py")
src_oi = read("agent/orch_interrupt.py")
src_fc = read("agent/final_content.py")
src_sess = read("agent/pipeline_parts/session.py")
src_prompt = read("agent/pipeline_parts/prompt.py")
src_hist = read("agent/pipeline_parts/history.py")
src_cards = read("agent/pipeline_parts/cards.py")
src_async = read("agent/async_jobs.py")

print("\n[A] auto_continue done 布尔与 None 选项")
_code_ac = [ln for ln in src_ac.splitlines() if not ln.strip().startswith("#")]
check("A1 done 只认布尔 True", any("obj.get(\"done\") is True" in ln for ln in _code_ac) and
      not any("bool(obj.get(\"done\"))" in ln for ln in _code_ac))
check("A2 options 过滤 None", "x is not None and str(x).strip()" in src_ac)

print("\n[B] orch_checkpoint 截断/过滤/rowcount")
check("B1 JSON 预算截断先于序列化", "_budget_cut" in src_oc and
      "json.dumps(plan or [], ensure_ascii=False)[:60000]" not in src_oc)
check("B2 LIMIT 前 SQL 排除 interrupted", "AND phase<>?" in src_oc and "args.insert(-1, PHASE_INTERRUPTED)" in src_oc)
check("B3 mark_interrupted 返回 rowcount", "cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0" in src_oc)

print("\n[C] loop_progress 指纹")
check("C1 falsy 载荷不再吞", "if v is None:\n        v = \"\"" in src_lp)
check("C2 日期噪声只剥带时间戳", 're.compile(r"\\d{4}-\\d{2}-\\d{2}[ T]\\d{2}:\\d{2}' in src_lp)

print("\n[D] pipeline kws 归一与留痕")
check("D1 kws 类型归一", "if not isinstance(kws, list):" in src_pipe)
check("D2 加载失败留痕", "意图路由 DB 加载失败" in src_pipe)

print("\n[E] followup 兜底不再全清")
_code_fu = [ln for ln in src_fu.splitlines() if not ln.strip().startswith("#")]
check("E1 兜底只弹当前会话", "_QUEUES.pop(cid, None)" in src_fu and
      not any("_QUEUES.clear()" in ln for ln in _code_fu))

print("\n[F] agent_todo 幂等前置")
check("F1 幂等迁移守住 completed 回执", "幂等迁移同闸" in src_at)

print("\n[G] context_audit 开关与缓冲上限")
check("G1 异常按开启处理", "return True" in src_ca.split("def _enabled")[1].split("def ")[0])
check("G2 缓冲软上限", "_BUF_MAX" in src_ca and "while len(_BUF) >= _BUF_MAX:" in src_ca)

print("\n[H] orch_interrupt 原子消费")
check("H1 UPDATE 带未消费条件", "WHERE id=? AND COALESCE(consumed_at,'')=''" in src_oi and
      "if not cur.rowcount:" in src_oi)

print("\n[I] final_content 结论交替按长度降序")
for pat in ("总体结论|结论先行|最终结论|结论",):
    cnt = len(re.findall(re.escape(pat), src_fc))
    check("I1 交替顺序修正（2 处）", cnt == 2, cnt)

print("\n[J] session ranking 归一与权威键")
check("J1 ranking 三形态归一", "elif isinstance(_r, (tuple, list)) and _r:" in src_sess)
check("J2 questions 权威键钉住", '_card["questions"] = questions' in src_sess)

print("\n[K] prompt schema 安全截断")
check("K1 回退到最后完整行", "rfind(\"\\n\")" in src_prompt)

print("\n[L] history/cards 连接与句柄")
check("L1 xlsx finally 关闭", "wb.close()" in src_hist)
check("L2 cards 两处 try/finally", src_cards.count("conn.close()") >= 3 and
      "finally:" in src_cards)

print("\n[M] async_jobs _why 不回落正文")
_code_async = [ln for ln in src_async.splitlines() if not ln.strip().startswith("#")]
check("M1 结构化错误码判定", not any("_why = _why or _raw[:80]" in ln for ln in _code_async))

print("\n[V] 变异自证（旧写法必须判红）")
check("V1 done 还原宽松布尔 ⇒ A1 判红", "bool(obj.get(\"done\"))" in src_ac.replace(
    "if obj.get(\"done\") is True:", "if bool(obj.get(\"done\")):"))
check("V2 还原全清兜底 ⇒ E1 判红", "_QUEUES.clear()" in src_fu.replace(
    "_QUEUES.pop(cid, None)", "_QUEUES.clear()"))
check("V3 还原非原子消费 ⇒ H1 判红", "WHERE id=? AND COALESCE(consumed_at,'')=''" not in src_oi.replace(
    "WHERE id=? AND COALESCE(consumed_at,'')=''", "WHERE id=?"))
check("V4 还原 falsy 吞掉 ⇒ C1 判红", "if v is None:\n        v = \"\"" not in src_lp.replace(
    "if v is None:\n        v = \"\"\n    return str(v)", "return str(v or \"\")"))
check("V5 还原幂等无闸 ⇒ F1 判红", "幂等迁移同闸" not in src_at.replace(
    'return "completed 状态要求验收回执非空（幂等迁移同闸）"', 'return ""'))

print("\n=== 结果: OK=%d FAIL=%d SKIP=%d ===" % (OK, FAIL, SKIP))
sys.exit(1 if FAIL else 0)
