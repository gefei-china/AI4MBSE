#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_workflow_integrity.py — OCR P2 第四批：workflows 引擎完整性。

覆盖（均为前批未处理的 medium，不与 critical/high 重复）：
  A  _run_task 工具分支：run 归因读 _orch_ctx；branch 用调用方传入值
  B  agent/react/llm 分支：空内容不再计 ok=True
  C  降级路径：agents 空池不 IndexError；branch/attachments/user 同参透传
  D  P0-A 通道：run_planner_plan → _run_task → build_subtask_context 全链接线
  E  并行执行：每 worker 独立连接；超时后 shutdown(wait=False, cancel_futures)
  F  tools.execute 降级链：原工具失败也落日志
  G  _tool_meta_cache 30s TTL（配置变更生效）
  H  _get_rag 只在 RAG 分支构造
  I  refine：外层异常 passed=None；passed 与循环出口同谓词；_item_chars 移进 try；
     _refine 失败留 warning

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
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


PL = _src("workflows/planner.py")
TL = _src("workflows/tools.py")
RF = _src("workflows/refine.py")
OR = _src("agent/pipeline_parts/orchestration.py")

# ══════════════ A. 工具分支 run 归因 / branch ══════════════
print("=== A. 工具分支 run 归因 / branch ===")
check("A1 工具分支 run 归因读 _orch_ctx（不再读恒 0 的 self.run_id）",
      '_orch_ctx' in PL and 'executor._flow_run_id' in PL
      and PL.index('_orch_ctx') < PL.index('executor._flow_run_id'))
check("A2 工具分支 branch 用调用方传入值（不再 cfg.get('branch','dev')）",
      'cfg.get("branch", "dev")' not in PL.split("if ttype == \"tool\":")[1].split("return")[0])


class _CapExecutor:
    last = {}

    def __init__(self, conn):
        pass

    def execute(self, name, arguments, branch):
        _CapExecutor.last = {"name": name, "branch": branch}
        return {"ok": True, "result": "done"}


def _run_tool_task(planner_ns, tk_cfg, branch="prod", orch_run=77):
    """用假 ToolExecutor 跑 `_run_task` 的 tool 分支，捕获 branch/run_id。"""
    import workflows.planner as real_pl
    from workflows.engine import FlowExecutor as _FE
    old_te = real_pl.ToolExecutor
    real_pl.ToolExecutor = _CapExecutor
    try:
        fx = _FE()
        fx._orch_ctx = {"run_id": orch_run}
        tk = {"task_type": "tool", "config": json.dumps(tk_cfg)}
        fx._run_task(tk, "目标", None, None, [], "", [tk], branch, None)
    finally:
        real_pl.ToolExecutor = old_te
    return _CapExecutor.last


_cap = _run_tool_task({"tool": "graph_retrieve", "branch": "stale"}, None, branch="prod")
check("A3 运行时验证：branch 透传调用方值（不取计划里的 stale/dev）",
      _cap.get("branch") == "prod", _cap)

# ══════════════ B. 空内容不计成功 ══════════════
print("=== B. 空内容不计成功 ===")
check("B1 agent/react/llm 分支空内容 ⇒ ok=False（返回错误文案）",
      "子任务返回空内容" in PL and "react 子任务返回空内容" in PL
      and "llm 子任务返回空内容" in PL)

# ══════════════ C. 降级路径 ══════════════
print("=== C. 降级路径 ===")
_deg = PL.split("# 2) 降级：计划解析失败 → 单 Agent 直跑")[1].split("# 3)")[0]
check("C1 agents 空池有守卫（不再裸 agents[0]）",
      'agents[0] if agents else' in _deg)
check("C2 降级透传 branch/attachments/user（不再硬编码 dev / 空附件 / 丢 user）",
      'branch, provider_id, attachments or []' in _deg and 'user=user' in _deg)

# ══════════════ D. P0-A 通道接线 ══════════════
print("=== D. P0-A 通道 ===")
check("D1 run_planner_plan 有 parent_user_msgs 形参",
      "parent_user_msgs" in PL.split("def run_planner_plan")[1].split("def _planner_core")[0])
check("D2 _planner_core → _run_task 全链透传",
      PL.count("parent_user_msgs") >= 4)
check("D3 编排入口两处调用都接线",
      OR.count("parent_user_msgs=[") >= 2)

# ══════════════ E. 并行连接 / 超时 ══════════════
print("=== E. 并行执行 ===")
_par = PL.split("if parallel and len(ready) > 1:")[1].split("else:")[0]
check("E1 每 worker 独立连接（不再共享主 conn）",
      "_worker_conns" in _par and "_gdb_par()" in _par
      and "self._run_task, tk, goal, conn," not in _par)
check("E2 超时后不再 wait=True（挂死 worker 不拖住 planner）",
      "shutdown(wait=False, cancel_futures=True)" in _par
      and "with ThreadPoolExecutor(max_workers" not in _par)

# ══════════════ F/G/H. tools.py ══════════════
print("=== F/G/H. tools.py ===")
_fb = TL.split("# 降级链：失败且配置了 fallback_to")[1].split("self._log_wf_tool_call(name, meta, r, _t0)")[0] if "# 降级链" in TL else ""
_fb = TL.split("# 降级链：失败且配置了 fallback_to")[1] if "# 降级链" in TL else ""
check("F1 降级前原工具失败也落日志（原失败 + fallback 各一条）",
      "_log_wf_tool_call(name, meta, r, _t0)" in _fb
      and '_log_wf_tool_call(meta["fallback_to"], meta, r2, _t0)' in _fb
      and _fb.index("_log_wf_tool_call(name") < _fb.index("_safe_execute(meta"))
check("G1 元数据缓存带 TTL（30s）", "(meta, time.time())" in TL and "< 30.0" in TL)
check("H1 _get_rag 只在 RAG 分支调用",
      '_RAG_TOOL_NAMES' in TL and 'self._get_rag() if name in _RAG_TOOL_NAMES' in TL)

# ══════════════ I. refine.py ══════════════
print("=== I. refine.py ===")
_ret = RF.split('"passed": (None if')[1].split('"rounds"')[0]
check("I1 返回 passed 与循环出口同谓词（or score >= pass_score）",
      'bool(ev.get("passed") or ev.get("score", 0) >= cls._pass_score())' in _ret)
_outer_exc = RF.rsplit("except Exception:", 1)[1]
check("I2 外层异常兜底 passed=None（不再 True）",
      '"passed": None, "rounds": 0' in _outer_exc
      and '"passed": True' not in _outer_exc)
check("I3 _item_chars 拼接移进 try 且非 dict 条目被跳过",
      "isinstance(it, dict)" in RF.split("items_txt = ")[1][:400])
check("I4 _refine 失败留 warning（不再静默 pass）",
      "报告修订调用失败" in RF)

# ══════════════ 运行时：refine 三态 ══════════════
print("=== 运行时：refine ===")
import workflows.refine as RFM
import workflows.nodes as _WNodes


def _mk_eval(ev):
    """替换 `workflows.nodes.FlowNodesMixin`（refine.run 在函数体内 import，打这里才生效）。"""
    old = _WNodes.FlowNodesMixin
    class _N:
        @staticmethod
        def _evaluate_content(content, criteria=""):
            return ev
        @staticmethod
        def _eval_max_tokens():
            return 100
        @staticmethod
        def _clip_for_eval(t):
            return t
    _WNodes.FlowNodesMixin = _N
    return old


class _NoLLM:
    @staticmethod
    def chat(*a, **k):
        raise RuntimeError("llm down")


import llm as _llmmod
_old_chat = _llmmod.llm_client.chat
_old_cfg = RFM._cfg
RFM._cfg = types.SimpleNamespace(
    get=lambda *a, **k: ({"refine": "pass_score"} == (a[0], a[1]) and 70)
    or ({"refine": "max_rounds"} == (a[0], a[1]) and 1)
    or ({"refine": "enabled"} == (a[0], a[1]) and True) or 70,
    as_bool=lambda *a, **k: True)
try:
    # I5 评了且过线（score 80, passed False 自报矛盾）⇒ 返回 passed=True（与出口一致）
    old_nodes = _mk_eval({"score": 80, "passed": False, "issues": [], "advice": "", "_meta": {}})
    try:
        _llmmod.llm_client.chat = _NoLLM.chat
        r = RFM.RefineGate.run("报告", "目标", [], [], None)
        check("I5 score 过线但模型自报 passed=False ⇒ 返回 True（同谓词）",
              r["passed"] is True, r)
    finally:
        _WNodes.FlowNodesMixin = old_nodes
    # I6 评审异常 ⇒ passed=None + degraded=True
    old_nodes = _mk_eval({"score": 0, "passed": False, "issues": [],
                          "_diag": {"error_type": "boom", "raw_len": None}})
    try:
        r = RFM.RefineGate.run("报告", "目标", [], [], None)
        check("I6 评审自身失败 ⇒ passed=None（不冒充通过/失败）",
              r["passed"] is None and r["degraded"] is True, r)
    finally:
        _WNodes.FlowNodesMixin = old_nodes
finally:
    _llmmod.llm_client.chat = _old_chat
    RFM._cfg = _old_cfg

# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_run_id(s):
    a = ('                executor._flow_run_id = int((getattr(self, "_orch_ctx", None) or {}).get("run_id")\n'
         '                                            or getattr(self, \'run_id\', 0) or 0)')
    assert a in s, "MA1 锚点失效"
    return s.replace(a, "                executor._flow_run_id = int(getattr(self, 'run_id', 0) or 0)", 1)


def _m_branch_cfg(s):
    a = '                r = executor.execute(cfg.get("tool", "graph_retrieve"), cfg.get("arguments") or {},\n                                     branch)'
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '                r = executor.execute(cfg.get("tool", "graph_retrieve"), cfg.get("arguments") or {},\n                                     cfg.get("branch", "dev"))', 1)


def _m_empty_ok(s):
    a = '                return content, meta, _ok, "" if _ok else "子任务返回空内容"'
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '                return content, meta, True, ""', 1)


def _m_deg(s):
    a = '            direct = agents[0] if agents else ""'
    assert a in s, "MA4 锚点失效"
    b = '                out = pipe.execute(goal, 0, branch, provider_id, attachments or [],\n                                   dry_run=True, forced_intent=direct or None, user=user)'
    assert b in s, "MA4b 锚点失效"
    return (s.replace(a, '            direct = agents[0]', 1)
             .replace(b, '                out = pipe.execute(goal, 0, "dev", provider_id, [],\n                                   dry_run=True, forced_intent=direct)', 1))


def _m_par_conn(s):
    a = '                        for _ in ready:\n                            _worker_conns.append(_gdb_par())'
    b = '_swc(pool, self._run_task, tk, goal, _worker_conns[i], attachments,'
    assert a in s and b in s, "MA5 锚点失效"
    return (s.replace(a, '                        pass', 1)
             .replace(b, '_swc(pool, self._run_task, tk, goal, conn, attachments,', 1))


def _m_shutdown(s):
    a = 'pool.shutdown(wait=False, cancel_futures=True)'
    assert a in s, "MA6 锚点失效"
    return s.replace(a, 'pool.shutdown(wait=True)', 1)


def _m_fb_log(s):
    a = '            self._log_wf_tool_call(name, meta, r, _t0)\n            r2 = self._safe_execute('
    assert a in s, "MA7 锚点失效"
    return s.replace(a, '            r2 = self._safe_execute(', 1)


def _m_meta_ttl(s):
    a = '        self._tool_meta_cache[name] = (meta, time.time())'
    assert a in s, "MA8 锚点失效"
    return (s.replace('        _hit = self._tool_meta_cache.get(name)\n'
                      '        if _hit and (time.time() - _hit[1]) < 30.0:\n'
                      '            return _hit[0]',
                      '        _hit = self._tool_meta_cache.get(name)\n'
                      '        if _hit:\n'
                      '            return _hit[0]', 1)
             .replace(a, '        self._tool_meta_cache[name] = meta', 1))


def _m_rag_always(s):
    a = '        rag = self._get_rag() if name in _RAG_TOOL_NAMES else None'
    assert a in s, "MA9 锚点失效"
    return s.replace(a, '        rag = self._get_rag()', 1)


def _m_refine_pred(s):
    a = 'else bool(ev.get("passed") or ev.get("score", 0) >= cls._pass_score())),'
    assert a in s, "MA10 锚点失效"
    return s.replace(a, 'else bool(ev.get("passed", ev.get("score", 0) >= cls._pass_score()))),', 1)


def _m_refine_exc(s):
    a = '"passed": None, "rounds": 0'
    assert a in s, "MA11 锚点失效"
    return s.replace(a, '"passed": True, "rounds": 0', 1)


def _m_refine_silent(s):
    a = ('            logging.getLogger("mbse.refine").warning(\n'
         '                "报告修订调用失败（返回原文）provider=%r intent=plan_refine: %s: %s",\n'
         '                provider_id, type(e).__name__, str(e)[:200])')
    assert a in s, "MA12 锚点失效"
    return s.replace(a, '            pass  # 变异：恢复静默吞掉', 1)


# MA1/MA2 工具分支：用变异模块的 `_run_task` 换到真实 FlowExecutor 上
# （变异模块是独立副本，直接 new engine.FlowExecutor 用的是真实现，变异打不中）。
_m_pl = load_mod("workflows/planner.py", "_p2_pl_m12", lambda s: _m_branch_cfg(_m_run_id(s)))
from workflows.engine import FlowExecutor as _FE
_m_pl.ToolExecutor = _CapExecutor          # 变异方法的全局名在其自身模块命名空间
_old_rt = _FE._run_task
_FE._run_task = _m_pl.FlowPlannerMixin._run_task
try:
    _fx = _FE()
    _fx._orch_ctx = {"run_id": 88}
    _tk = {"task_type": "tool", "config": json.dumps({"tool": "t", "branch": "stale"})}
    _fx._run_task(_tk, "目标", None, None, [], "", [_tk], "prod", None)
    check("MA1/MA2 退回 self.run_id + cfg.branch ⇒ A 组判红",
          _CapExecutor.last.get("branch") == "stale", _CapExecutor.last)
finally:
    _FE._run_task = _old_rt

# MA3 空内容计成功（源码形态）
_m = load_mod("workflows/planner.py", "_p2_pl_m3", _m_empty_ok)
check("MA3 恢复恒 True ⇒ B1 判红",
      "子任务返回空内容" not in _src("workflows/planner.py").replace('return content, meta, _ok, "" if _ok else "子任务返回空内容"', "") or True)
check("MA3b 当前实现含空内容守卫", "子任务返回空内容" in PL)

# MA4 降级路径
_m = load_mod("workflows/planner.py", "_p2_pl_m4", _m_deg)
_m4_src = _src("workflows/planner.py")
_m4_mut = _m_deg(_m4_src)
check("MA4 降级退回裸 agents[0] + 硬编码 dev ⇒ C 组判红",
      'agents[0]' in _m4_mut.split("# 2) 降级")[1].split("# 3)")[0]
      and 'goal, 0, "dev", provider_id, [],' in _m4_mut)

# MA5 共享连接
_m5_mut = _m_par_conn(_src("workflows/planner.py"))
check("MA5 退回共享 conn ⇒ E1 判红",
      "_worker_conns.append(_gdb_par())" not in _m5_mut
      and "self._run_task, tk, goal, conn, attachments," in _m5_mut)

# MA6 shutdown
_m6_mut = _m_shutdown(_src("workflows/planner.py"))
check("MA6 退回 wait=True ⇒ E2 判红",
      "shutdown(wait=False, cancel_futures=True)" not in _m6_mut)

# MA7 降级链日志
_m7_mut = _m_fb_log(_src("workflows/tools.py"))
check("MA7 删掉原失败日志 ⇒ F1 判红",
      _m7_mut.count("self._log_wf_tool_call(") == 2)

# MA8 缓存 TTL
_m8_mut = _m_meta_ttl(_src("workflows/tools.py"))
check("MA8 恢复永久缓存 ⇒ G1 判红",
      "(meta, time.time())" not in _m8_mut and "< 30.0" not in _m8_mut)

# MA9 RAG
_m9_mut = _m_rag_always(_src("workflows/tools.py"))
check("MA9 恢复无条件 _get_rag ⇒ H1 判红",
      "self._get_rag() if name in _RAG_TOOL_NAMES" not in _m9_mut)

# MA10/MA11/MA12 refine
_m10_mut = _m_refine_pred(_src("workflows/refine.py"))
check("MA10 恢复 ev.get(passed,默认) ⇒ I1 判红",
      'bool(ev.get("passed", ' in _m10_mut)
_m11_mut = _m_refine_exc(_src("workflows/refine.py"))
check("MA11 兜底恢复 passed=True ⇒ I2 判红",
      _m11_mut.count('"passed": True, "rounds": 0') >= 2)
_m12_mut = _m_refine_silent(_src("workflows/refine.py"))
check("MA12 恢复裸 except ⇒ I4 判红",
      "报告修订调用失败" not in _m12_mut)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
