"""工程优化验证集 runner（零生产写库、零 LLM 调用）。

用法（必须用项目 venv）：
    .venv/Scripts/python.exe -X utf8 tools/eval/run_engineering_verify.py --mode baseline
    .venv/Scripts/python.exe -X utf8 tools/eval/run_engineering_verify.py --mode acceptance
    .venv/Scripts/python.exe -X utf8 tools/eval/run_engineering_verify.py --self-test

模式：
    baseline   断言“现状基线”，用于发现漂移。
    acceptance 断言“验收目标”（全部门禁 rc=0、数据阈值达标）；修复前红是按设计。
    self-test  负对照：故意给错期望值，runner 必须判红；不红则整次验证无效。

★ 2026-12-03 open-code-review 修复（#0/#1/#2/#8/#16/#20）：
  - DB 路径优先读 MBSE_DB_PATH / MBSE_GATE_DB（与 tools/gate_runner.py 口径一致，
    防止 --isolate-db 场景下静默读生产库）；
  - run_sql 捕获 sqlite3.Error → 记为该用例 FAIL，不再让缺表/锁库中断整轮；
  - 未知 kind 一律记 FAIL（fail-closed），不再默认 ok=True 空转；
  - self-test 的 green 用例查找带缺省，用例清单被清空时报"清单为空"而非 StopIteration；
  - 报告 head 动态取 git rev-parse，不再冻结提交号；
  - 嵌套门禁子进程补 MBSE_INVARIANT_ORIGIN=verify（对齐 gate_runner.run_one 环境卫生）。
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CASES = HERE / "engineering_verify_cases.jsonl"
DB = Path(os.environ.get("MBSE_DB_PATH") or os.environ.get("MBSE_GATE_DB") or (REPO / "mbse.db"))
OUT_DIR = REPO / "outputs"

OPS = {
    "=": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
}

KNOWN_KINDS = ("gate", "sql", "note")


def load_cases():
    rows = []
    with open(CASES, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                rows.append(json.loads(line))
    return rows


def _gate_env():
    env = dict(os.environ)
    env.setdefault("MBSE_INVARIANT_ORIGIN", "verify")
    return env


def run_gate(case, mode):
    prefix = "baseline" if mode == "baseline" else "target"
    exp_rc = int(case.get(prefix + "_rc", 0))
    exp_key = str(case.get(prefix + "_key") or "")
    cmd = [sys.executable, "-X", "utf8", str(REPO / case["script"])]
    try:
        r = subprocess.run(
            cmd, cwd=str(REPO), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300, env=_gate_env(),
        )
        rc, out = r.returncode, (r.stdout or "") + "\n" + (r.stderr or "")
    except subprocess.TimeoutExpired as exc:
        rc, out = -99, "TIMEOUT: %s" % exc
    except FileNotFoundError as exc:
        rc, out = -98, "SCRIPT NOT FOUND: %s" % exc
    key_hit = (not exp_key) or (exp_key in out)
    ok = (rc == exp_rc) and key_hit
    return {
        "id": case["id"], "kind": "gate", "name": case["name"],
        "expected_rc": exp_rc, "actual_rc": rc,
        "expected_key": exp_key, "key_hit": bool(key_hit),
        "ok": bool(ok), "tail": out[-500:],
    }


def run_sql(case, mode):
    prefix = "baseline" if mode == "baseline" else "target"
    op = case[prefix + "_op"]
    want = case[prefix + "_value"]
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True)
        try:
            got = con.execute(case["sql"]).fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as exc:
        return {
            "id": case["id"], "kind": "sql", "name": case["name"],
            "op": op, "expected": want, "actual": "ERROR: %s" % exc,
            "ok": False, "error": str(exc),
        }
    ok = OPS[op](got, want)
    return {
        "id": case["id"], "kind": "sql", "name": case["name"],
        "op": op, "expected": want, "actual": got, "ok": bool(ok),
    }


def check_case(case, mode):
    kind = case.get("kind")
    if kind == "gate":
        return run_gate(case, mode)
    if kind == "sql":
        return run_sql(case, mode)
    if kind == "note":
        return {
            "id": case["id"], "kind": "note", "name": case["name"],
            "note": case.get("note", ""), "ok": True, "status": "observe",
        }
    # fail-closed：未知 kind（含拼写错 "SQL"/"gate "）记 FAIL，不静默通过
    return {
        "id": case.get("id", "?"), "kind": str(kind), "name": case.get("name", "?"),
        "ok": False, "error": "未知 kind=%r（允许：%s）" % (kind, ", ".join(KNOWN_KINDS)),
    }


def self_test():
    cases = load_cases()
    if not cases:
        print("[self-test] FAIL：用例清单为空，runner 无断言面，整次验证无效")
        return 2
    green = next((c for c in cases if c.get("kind") == "gate" and c.get("baseline_rc") == 0),
                 None)
    if green is None:
        print("[self-test] FAIL：清单中没有 baseline_rc=0 的门禁用例，key 负对照无锚点")
        return 2

    # 用不存在的脚本造 rc 反例，判据仍然确定。
    wrong_rc = {"id": "SELF-RC", "kind": "gate", "name": "synthetic-missing-script",
                "script": "tools/verify/__self_test_missing__.py",
                "baseline_rc": 0, "baseline_key": ""}
    r1 = run_gate(wrong_rc, "baseline")

    wrong_key = dict(green)
    wrong_key["baseline_key"] = "__NEVER_MATCH__"
    r2 = run_gate(wrong_key, "baseline")

    ok = (not r1["ok"]) and (not r2["ok"])
    print("[self-test] 反转 rc 的负对照：%s（actual=%s）" % ("判红" if not r1["ok"] else "空转", r1["actual_rc"]))
    print("[self-test] 反转 key 的负对照：%s（key_hit=%s）" % ("判红" if not r2["ok"] else "空转", r2["key_hit"]))
    print("[self-test] %s" % ("OK，runner 有牙齿" if ok else "FAIL，runner 空转，整次验证无效"))
    return 0 if ok else 2


def _current_head():
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO),
                           capture_output=True, text=True, encoding="utf-8", timeout=15)
        if r.returncode == 0 and r.stdout.strip():
            return "master@%s" % r.stdout.strip()
    except Exception:
        pass
    return "unknown"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["baseline", "acceptance"], default="baseline")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    results = []
    for case in load_cases():
        res = check_case(case, args.mode)
        results.append(res)
        if res["kind"] == "note":
            print("[OBSERVE] %s %s" % (res["id"], res["name"]))
        elif res["ok"]:
            print("[PASS] %s %-42s" % (res["id"], res["name"]))
        else:
            detail = ""
            if res["kind"] == "gate":
                detail = " rc=%s/want=%s key_hit=%s" % (
                    res["actual_rc"], res["expected_rc"], res["key_hit"])
            elif res["kind"] == "sql":
                detail = " got=%s want=%s %s" % (
                    res["actual"], res["expected"], res["op"])
            else:
                detail = " %s" % res.get("error", "")
            print("[FAIL] %s %-42s%s" % (res["id"], res["name"], detail))

    counting = [r for r in results if r["kind"] != "note"]
    passed = sum(1 for r in counting if r["ok"])
    failed = len(counting) - passed
    report = {
        "mode": args.mode,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "head": _current_head(),
        "summary": {"pass": passed, "fail": failed, "observe": len(results) - len(counting)},
        "cases": results,
    }
    OUT_DIR.mkdir(exist_ok=True)
    out_path = OUT_DIR / ("engineering_verify_report_%s.json" % args.mode)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n== %s: %d PASS / %d FAIL / %d OBSERVE ==" % (
        args.mode, passed, failed, len(results) - len(counting)))
    print("报告：%s" % out_path)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
