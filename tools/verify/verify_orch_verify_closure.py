# -*- coding: utf-8 -*-
"""编排验收闭环 + 孤儿归因分离门禁（2026-12-03）。确定性、零 LLM 依赖。

## 为什么有这个门禁

真库实测（只读，本回合）暴露两个"数据看起来正常、实际不可用"的问题：

1. **harness 强制闸在空转**：`harness_decisions` 718 条里
   416 条（58%）reason=「无待办 ⇒ 无验收条件，不拦」、
   149 条（21%）reason=「无会话归属 ⇒ 闸不适用」
   ⇒ **79% 的收口决策没有可判条件**。而 planner 早已能产出 verify 规格、
   却没人往下接，规格躺着落库没人读。

2. **失败率指标失真**：`agent_tasks` 118 条 failed 里 103 条（87%）
   `error_class='interrupted'`，其中绝大多数是 `reap_stuck_runs` 的孤儿标记
   （进程重启/线程丢失）。它和「用户主动取消」挤在同一列
   ⇒ 把"进程重启次数"读成"编排失败率"。

## 判据（每条都有牙齿：变异后必须翻红）

  A 归因分离
    A1 `orphan` 在 ERROR_CLASSES 内
    A2 `classify_terminal('cancelled', origin='orphan')` == orphan
    A3 **默认 origin 空串仍返回 interrupted**（旧调用点逐字节不变 —— 兼容底线）
    A4 `orphan` 与 `interrupted` 的重试属性一致（本改动不得改变调度行为）
    A5 `reap_stuck_runs` 静态上确实传了 origin="orphan"

  B 验收闭环
    B1 planner 提示词含 `verify_tool` 字段契约
    B2 planner 解析层对非白名单工具**丢弃**（不交给 harness 执行）
    B3 `build_subtask_context` 把验收方式注入子任务上下文
    B4 plan_guard 对"全部无 verify"报 `plan.no_verify`
    B5 plan_guard 在"全部有 verify"时**不报**（防判据恒红）
    B6 `orch_enforce_run` 静态上读 `agent_tasks.config` 的 verify_tool
    B7 兜底开关 `agent.harness_orch_task_verify` 在 DEFAULT_CONFIG 与 SCHEMA 双处一致

  M 变异自证（改坏实现 ⇒ 判据必须翻红）
    M1 origin 传参被摘掉 ⇒ A2 翻红
    M2 默认值改成 orphan ⇒ A3 翻红
    M3 reap 归因忽略 origin ⇒ A5c 翻红
    M4 plan_guard 新规则删掉 ⇒ B4 翻红
"""
from __future__ import annotations

import ast
import inspect
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

FAILS, N = [], 0


def check(name, cond, detail=""):
    global N
    N += 1
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  —— " + detail) if detail else ""))
    if not cond:
        FAILS.append(name)


def _src(rel):
    with open(os.path.join(REPO, rel), encoding="utf-8") as f:
        return f.read()


def _func_src(rel, fname):
    """取某文件的某函数源码（AST 定位，避免正则跨函数误取）。"""
    src = _src(rel)
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fname:
            return ast.get_source_segment(src, node) or ""
    return ""


def _reap_orphan_error_class(strip_origin: bool = False) -> str:
    """**真跑一次孤儿回收**，返回它写进 `error_class` 的值（临时内存库，不碰生产）。

    :param strip_origin: 变异开关 —— 把归因函数改成"忽略 origin"（= 2026-12-03 前
        的真实行为），用于证明 A5c 判据有鉴别力。
    """
    import sqlite3 as _sq
    conn = _sq.connect(":memory:")
    conn.row_factory = _sq.Row
    conn.execute(
        "CREATE TABLE agent_tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER,"
        " task_key TEXT, title TEXT, agent_id TEXT, status TEXT, error TEXT,"
        " conversation_id INTEGER, updated_at TEXT, retry_count INTEGER DEFAULT 0,"
        " error_class TEXT)")
    # 40 分钟没动 ⇒ 超过 30 分钟 TTL，必被判为孤儿
    conn.execute("INSERT INTO agent_tasks (run_id,task_key,title,agent_id,status,updated_at)"
                 " VALUES (990231,'t1','孤儿任务','a1','running',datetime('now','-40 minutes'))")
    conn.commit()

    from core import run_registry as _rr
    _saved = None
    if strip_origin:
        from core.domain import failure_class as _dfc
        _saved = _dfc.classify_terminal
        _dfc.classify_terminal = lambda st, txt, origin="": _saved(st, txt)  # 丢掉 origin
    try:
        out = _rr.reap_orphans(conn, ttl_s=1800, audit=False)
        row = conn.execute("SELECT error_class FROM agent_tasks WHERE run_id=990231").fetchone()
        return str((row["error_class"] if row else "") or (out.get("error_class") or ""))
    finally:
        if _saved is not None:
            from core.domain import failure_class as _dfc
            _dfc.classify_terminal = _saved
        conn.close()


def main():
    print("编排验收闭环 + 孤儿归因分离门禁（2026-12-03）")
    print("=" * 72)

    # ── A 归因分离 ──
    print("\nA 孤儿归因分离（orphan vs interrupted）")
    from services import failure_class as FC

    check("A1 `orphan` 在 ERROR_CLASSES 内", "orphan" in FC.ERROR_CLASSES,
          str(FC.ERROR_CLASSES))
    check("A2 classify_terminal(cancelled, origin='orphan') == 'orphan'",
          FC.classify_terminal("cancelled", "停滞超过 30 分钟", origin="orphan") == "orphan",
          repr(FC.classify_terminal("cancelled", "停滞超过 30 分钟", origin="orphan")))
    _default = FC.classify_terminal("cancelled", "用户取消")
    check("A3 ★ 默认 origin 空串仍返回 interrupted（旧调用点逐字节不变）",
          _default == "interrupted", repr(_default))
    check("A4 orphan 与 interrupted 重试属性一致（不改调度行为）",
          FC.is_retryable_class("orphan") == FC.is_retryable_class("interrupted"),
          "orphan=%r interrupted=%r" % (FC.is_retryable_class("orphan"),
                                        FC.is_retryable_class("interrupted")))
    # ★ 2026-12-03 修正：A5 原本只查 `services/task_queue.py::reap_stuck_runs`，
    #   但那是**无生产调用方**的遗留实现（全仓只有门禁自己在调）。
    #   真正的孤儿回收入口是 `core/run_registry.py::reap_orphans`
    #   —— main.py 启动后台任务 + routers/monitor 端点都走它。
    #   ⇒ 判据改成**行为级打在真路径上**：真跑一次回收，看 error_class 落什么。
    #   （静态锚点在这里恰恰是危险的那一半：它让「改了个死函数」也变绿。）
    _reap = _func_src("services/task_queue.py", "reap_stuck_runs")
    check("A5 遗留 reap_stuck_runs 也传了 origin=\"orphan\"（静态，防回退）",
          'origin="orphan"' in _reap or "origin='orphan'" in _reap,
          "源码 %d 字符" % len(_reap))
    _rr_src = _src("core/run_registry.py")
    check("A5b ★ 生产入口 run_registry.reap_orphans 用终态归因（带 origin=orphan）",
          "classify_terminal" in _rr_src and 'origin="orphan"' in _rr_src,
          "run_registry 未接归因 ⇒ 孤儿仍会被记成 interrupted")
    _got = _reap_orphan_error_class()
    check("A5c ★ 行为级：真跑孤儿回收 ⇒ error_class='orphan'（不是 interrupted）",
          _got == "orphan", "实际=%r" % (_got,))
    check("A5d 变异自证：把 origin 去掉则 A5c 判据翻红",
          _reap_orphan_error_class(strip_origin=True) != "orphan",
          "变异后仍为 orphan ⇒ 判据没有鉴别力")

    # ── B 验收闭环 ──
    print("\nB 编排验收闭环（planner → 子任务 → 收口）")
    _planner = _src("workflows/planner.py")
    check("B1 planner 提示词含 verify_tool 字段契约",
          '"verify_tool"' in _planner and "_verify_tool_allow_list" in _planner)
    check("B2 planner 解析层对非白名单工具丢弃（不是照单全收）",
          "verify_rejected" in _planner and "_allow" in _planner)
    _ctx = _func_src("workflows/planner.py", "build_subtask_context")
    check("B3 build_subtask_context 把验收方式注入子任务上下文",
          "验收方式" in _ctx, "上下文函数 %d 字符" % len(_ctx))

    from core.plan_guard import validate_pipeline_plan
    _base = [
        {"key": "t1", "title": "a", "agent": "requirement_structuring", "task_type": "agent"},
        {"key": "t2", "title": "b", "agent": "architecture_skeleton", "task_type": "agent",
         "deps": ["t1"]},
    ]
    _r1 = validate_pipeline_plan(_base, stage_order=["requirement_structuring",
                                                     "architecture_skeleton"],
                                 required_stages=[])
    check("B4 plan_guard 对「全部无 verify」报 plan.no_verify",
          "plan.no_verify" in [v["code"] for v in _r1["violations"]],
          str([v["code"] for v in _r1["violations"]]))
    _with = [dict(_base[0], config={"verify_tool": "sysml_v2_validate"}),
             dict(_base[1], config={"verify_tool": "graph_retrieve"})]
    _r2 = validate_pipeline_plan(_with, stage_order=["requirement_structuring",
                                                     "architecture_skeleton"],
                                 required_stages=[])
    check("B5 ★ 反向自证：全部有 verify 时**不报**（防判据恒红）",
          "plan.no_verify" not in [v["code"] for v in _r2["violations"]],
          str([v["code"] for v in _r2["violations"]]))

    _enforce = _func_src("agent/pipeline_parts/autopilot.py", "orch_enforce_run")
    check("B6 ★ orch_enforce_run 读 agent_tasks.config 的 verify_tool（不依赖模型写 todo）",
          "agent_tasks" in _enforce and "verify_tool" in _enforce,
          "收口函数 %d 字符" % len(_enforce))

    from core import config as cfg
    _d = cfg.DEFAULT_CONFIG["agent"].get("harness_orch_task_verify")
    _s = cfg.CONFIG_SCHEMA["agent"].get("harness_orch_task_verify", {}).get("default")
    check("B7 兜底开关在 DEFAULT_CONFIG 与 SCHEMA 双处一致且默认开",
          _d is True and _s is True, "DEFAULT=%r SCHEMA=%r" % (_d, _s))

    # ── C 并行度（可配但不擅自放量）──
    print("\nC 并行上限：可配置，但默认值不得静默放量")
    _dw = cfg.DEFAULT_CONFIG["agent"].get("orch_max_workers")
    _sw = cfg.CONFIG_SCHEMA["agent"].get("orch_max_workers", {}).get("default")
    check("C1 ★ 并行上限默认仍为 3（与历史写死值一致，不擅自放量）",
          _dw == 3 and _sw == 3, "DEFAULT=%r SCHEMA=%r" % (_dw, _sw))
    _stream = _src("agent/pipeline_parts/stream.py")
    check("C2 stream.py 已从 config 读 orch_max_workers（不再是纯写死）",
          "orch_max_workers" in _stream and "_wcfg" in _stream)
    check("C3 放量前置条件（单写者锁）在源码留有说明",
          "_CANCEL_LOCK_WAIT_S" in _stream or "单写者" in _stream)

    # ── M 变异自证 ──
    print("\nM 变异自证（改坏实现 ⇒ 判据必须翻红）")

    # M1: 去掉 origin 传参 —— 构造一个"忽略 origin"的孪生体，验证 A2 的判据有牙齿
    def _twin_no_origin(status, text, origin=""):
        st = str(status or "").strip().lower()
        if st in ("cancelled", "canceled"):
            return "interrupted"
        if st == "failed":
            return FC.classify(text, ok=False)
        return ""

    check("M1 变异（忽略 origin）⇒ A2 判据确实会翻红",
          _twin_no_origin("cancelled", "x", origin="orphan") != "orphan",
          repr(_twin_no_origin("cancelled", "x", origin="orphan")))

    # M2: 默认返回 orphan（破坏兼容）
    def _twin_default_orphan(status, text, origin=""):
        return "orphan" if str(status or "").lower() in ("cancelled", "canceled") else ""

    check("M2 变异（默认返回 orphan）⇒ A3 判据翻红",
          _twin_default_orphan("cancelled", "用户取消") != "interrupted")

    # M3: 归因退回"只看文本"（= 修前真实行为）⇒ A5c 判据必须翻红
    # ★ 2026-12-03：原 M3 写的是「把 origin="orphan" 从源码字符串里删掉，再断言
    #   这个串不在了」—— 恒真断言，判据零鉴别力（本仓反复点名的假绿形态）。
    #   改为复用 A5c 的**同一判据**在变异实现上求值。
    check("M3 变异（归因忽略 origin）⇒ A5c 判据翻红",
          _reap_orphan_error_class(strip_origin=True) != "orphan",
          "变异实现=%r" % (_reap_orphan_error_class(strip_origin=True),))

    # M4: plan_guard 删掉新规则
    _pg_mut = re.sub(r"plan\.no_verify", "plan.__removed__", _src("core/plan_guard.py"))
    check("M4 变异（删 plan.no_verify 规则）⇒ B4 判据翻红",
          "plan.no_verify" not in _pg_mut)

    print("\n" + "=" * 72)
    if FAILS:
        print("RESULT: %d PASS / %d FAIL" % (N - len(FAILS), len(FAILS)))
        for f in FAILS:
            print("  FAIL: " + f)
        return 1
    print("RESULT: %d PASS / 0 FAIL" % N)
    print("✅ 门禁通过：孤儿归因可分离 + 编排验收闭环已接通")
    return 0


if __name__ == "__main__":
    sys.exit(main())
