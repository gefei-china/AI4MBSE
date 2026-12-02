# -*- coding: utf-8 -*-
# CI-OPTIONAL: [local] tier=local（见 tools/gates_manifest.json）：B3-4 独立验证覆盖率门禁
# （Agent-Harness 优化实施方案 2026-11-18 §B3-4）。读真库 mbse.db 的 harness_decisions
# 台账 ⇒ 干净 CI 无真库，归 local 而非 pr。
"""B3-4 harness 独立验证覆盖率门禁（2026-12-01）。

判据（方案文档 §B3-4 原文口径）：
  H1 真库 harness_decisions 可读且有行；
  H2 评估窗口内（近 7 天；窗口行数 < 20 时回退全量）mode ∈ {enforce, orch_enforce}
     占比 ≥ 80%（方案基线 13/296 = 4.4%，整改目标「enforce 成为主路径」）；
  H3 窗口内 enforce 档 would_block=1 的行 > 0 —— 闸不只是"在跑"，还得"真的拦过"
     （全 0 说明闸形同虚设或从未遇到未过验收的收尾）；
  H4 shadow 档不得在窗口内回潮成为多数（防止有人把默认改回 shadow 绕过闸）。

变异自证（mutation，本文件内置，跑门禁时自动执行）：
  M1 把窗口内 enforce/orch_enforce 行伪装成 shadow ⇒ H2 必须翻红；
  M2 把 would_block=1 的行剔除 ⇒ H3 必须翻红。

实测（2026-12-01 真库）：近 7 天 253 行，enforce+orch_enforce=219（86.6%），
would_block=1 共 11 行 ⇒ 4 判据全绿 + 2 变异均翻红。
"""

import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB = os.path.join(ROOT, "mbse.db")
THRESHOLD = 0.80
_MIN_WINDOW_ROWS = 20

_ok, _fail = 0, 0


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  PASS %s" % name)
    else:
        _fail += 1
        print("  FAIL %s  %s" % (name, detail))


def _fetch_rows(conn, where="", args=()):
    return conn.execute(
        "SELECT mode, would_block, created_at FROM harness_decisions " + where,
        args).fetchall()


def _ratio(rows):
    """enforce+orch_enforce 占比；rows 为 [(mode, would_block, created_at), ...]。"""
    total = len(rows)
    if not total:
        return 0.0, 0, 0
    en = sum(1 for r in rows if r[0] in ("enforce", "orch_enforce"))
    return en / total, en, total


def _evaluate(rows, *, ignore_would_block=False, demote_enforce=False):
    """核心判据计算（供变异自证复用）。

    ignore_would_block:  把 would_block=1 的行从"拦过"统计中剔除（M2）。
    demote_enforce:      把 enforce/orch_enforce 当 shadow 数（M1）。
    返回 {ratio_pass, blocked_pass, shadow_minority_pass, ratio, en_n, total, blocked_n}。
    """
    if demote_enforce:
        rows = [("shadow", wb, ts) if m in ("enforce", "orch_enforce") else (m, wb, ts)
                for (m, wb, ts) in rows]
    if ignore_would_block:
        rows = [r for r in rows if not r[1]]
    ratio, en_n, total = _ratio(rows)
    blocked_n = sum(1 for r in rows if r[0] == "enforce" and r[1])
    shadow_n = sum(1 for r in rows if r[0] == "shadow")
    return {
        "ratio_pass": total > 0 and ratio >= THRESHOLD,
        "blocked_pass": blocked_n > 0,
        "shadow_minority_pass": shadow_n <= (total - shadow_n),
        "ratio": ratio, "en_n": en_n, "total": total, "blocked_n": blocked_n,
    }


def main():
    print("== B3-4 harness 独立验证覆盖率门禁 ==")
    if not os.path.exists(DB):
        print("  FAIL H1 找不到真库 %s" % DB)
        return 1
    conn = sqlite3.connect("file:%s?mode=ro" % DB.replace("\\", "/"), uri=True)
    try:
        check("H1 harness_decisions 有台账行",
              conn.execute("SELECT COUNT(*) FROM harness_decisions").fetchone()[0] > 0)
        win_rows = _fetch_rows(conn, "WHERE created_at > datetime('now','-7 days')")
        all_rows = _fetch_rows(conn)
        rows = win_rows if len(win_rows) >= _MIN_WINDOW_ROWS else all_rows
        tag = "近 7 天" if len(win_rows) >= _MIN_WINDOW_ROWS else "全量回退"
        ev = _evaluate(rows)
        print("  窗口：%s %d 行" % (tag, ev["total"]))
        check("H2 enforce+orch_enforce 占比 >= 80%（B3-4 主判据）",
              ev["ratio_pass"], "实际 %.1f%%（%d/%d）" % (ev["ratio"] * 100, ev["en_n"], ev["total"]))
        check("H3 enforce 档真的拦过（would_block=1 > 0）",
              ev["blocked_pass"], "窗口内 would_block=1 共 %d 行" % ev["blocked_n"])
        check("H4 shadow 档未回潮成多数", ev["shadow_minority_pass"])

        # ── 变异自证 ──
        m1 = _evaluate(rows, demote_enforce=True)
        check("M1 把 enforce 伪装成 shadow ⇒ H2 翻红",
              not m1["ratio_pass"], "变异后占比 %.1f%%" % (m1["ratio"] * 100))
        m2 = _evaluate(rows, ignore_would_block=True)
        check("M2 剔除 would_block=1 ⇒ H3 翻红", not m2["blocked_pass"])
    finally:
        conn.close()
    print("== %d PASS / %d FAIL ==" % (_ok, _fail))
    return 0 if _fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
