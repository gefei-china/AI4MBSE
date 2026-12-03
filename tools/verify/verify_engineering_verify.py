# -*- coding: utf-8 -*-
# CI-OPTIONAL: [local] tier=local（见 tools/gates_manifest.json）：工程优化验证集的门禁包装器。
"""先跑 runner 的 --self-test 负对照，再锁 --mode baseline 现状基线。

零 LLM、零生产写库；27 条用例（16 门禁 / 8 数据判据 / 3 噪声观测）。

★ 2026-12-03 open-code-review 修复（#10）：此前只调 --mode baseline，
  runner 的 --self-test 负对照没有任何门禁会执行 —— 若 run_gate/run_sql
  回归为恒 ok=True（或用例清单被清空），baseline 门禁照样假绿。
  现在负对照先跑：负对照不红 ⇒ 直接判红，整次验证无效。
"""
import os
import subprocess
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_RUNNER = os.path.join(_REPO, "tools", "eval", "run_engineering_verify.py")


def main() -> int:
    if not os.path.isfile(_RUNNER):
        print("[FAIL] 验证集 runner 不存在：%s" % _RUNNER)
        return 1
    result = subprocess.run(
        [sys.executable, "-X", "utf8", _RUNNER, "--self-test"],
        cwd=_REPO,
    )
    if result.returncode != 0:
        print("[FAIL] runner 负对照未判红（rc=%d），runner 无牙齿，基线结果不可信"
              % result.returncode)
        return 1
    result = subprocess.run(
        [sys.executable, "-X", "utf8", _RUNNER, "--mode", "baseline"],
        cwd=_REPO,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
