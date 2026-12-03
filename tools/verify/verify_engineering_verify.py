# -*- coding: utf-8 -*-
# CI-OPTIONAL: [local] tier=local（见 tools/gates_manifest.json）：工程优化验证集的门禁包装器。
"""调用 tools/eval/run_engineering_verify.py --mode baseline。

零 LLM、零生产写库；27 条用例（16 门禁 / 8 数据判据 / 3 噪声观测），
`--self-test` 的负对照由 runner 自身保证，本包装器只锁“现状基线”。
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
        [sys.executable, "-X", "utf8", _RUNNER, "--mode", "baseline"],
        cwd=_REPO,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
