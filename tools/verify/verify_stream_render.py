# -*- coding: utf-8 -*-
"""门禁：流式正文增量渲染 / 代码围栏 / 原文真源（2026-11-29 审查 #22/#23/#24）。

为什么单独包一层 Python：
  仓库的门禁执行器（`tools/gate_runner.py`）只认 `tools/verify/verify_*.py`，
  JS harness 必须有一个可被清单登记的入口，否则断言永远不会在 CI 里跑。

判据（由 `_stream_render_harness.js` 直接 exec `11-pipeline.js` 的真函数得出）：
  A 增量：已完成行的 DOM 节点不被重建（选中/滚动不被打断）、行序正确
  B 围栏：围栏内不解析 Markdown（`#` 不变标题、`-` 不变列表）、围栏生成 <pre>、
         未闭合围栏也走代码渲染、闭合后不重复输出、pre 内不残留 ```
  C 原文真源：登记后返回原始 Markdown；未登记回落 textContent；空节点安全

用法：python tools/verify/verify_stream_render.py
退出码 0 = 全绿；1 = 有红项。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_HARNESS = os.path.join(_ROOT, "tools", "verify", "_stream_render_harness.js")


def main() -> int:
    node = shutil.which("node")
    if not node:
        print("SKIP: 未找到 node，无法执行前端 harness")
        return 0
    if not os.path.exists(_HARNESS):
        print("FAIL: harness 缺失 %s" % _HARNESS)
        return 1
    p = subprocess.run([node, _HARNESS], cwd=_ROOT, capture_output=True, text=True, timeout=120)
    out = (p.stdout or "").strip()
    line = out.splitlines()[-1] if out else ""
    try:
        data = json.loads(line)
    except Exception:
        print("FAIL: harness 输出不可解析（exit=%s）" % p.returncode)
        print((p.stderr or "")[-800:])
        return 1
    checks = data.get("checks") or []
    bad = [c for c in checks if not c.get("ok")]
    for c in checks:
        if c.get("ok"):
            print("  PASS %s" % c.get("id"))
        else:
            print("  FAIL %s  <- %s" % (c.get("id"), c.get("detail", "")))
    print("=== %d PASS / %d FAIL ===" % (len(checks) - len(bad), len(bad)))
    return 0 if checks and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
