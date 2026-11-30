# -*- coding: utf-8 -*-
"""前端 escQ inline XSS 门禁的 Python 包装器（实体判据在 check_escq_inline.js）。

为什么包一层：gates_manifest / ci.yml 的接线校验只认 `python tools/verify/X.py`，
直接挂 .js 会被 G6a 判成"清单说该跑、CI 里没有"。包装器只负责定位 node 与 JS，
真正的断言（escQ 往返 + 全仓静态哨兵 + 变异自证）都在 JS 里，避免两套判据漂移。
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "tools" / "verify" / "check_escq_inline.js"


def _node() -> str:
    for p in (
        os.environ.get("NODE_BIN", ""),
        r"C:\Users\gefei\.workbuddy\binaries\node\versions\22.23.4-6\node.exe",
        r"C:\Program Files\nodejs\node.exe",
    ):
        if p and Path(p).exists():
            return p
    for name in ("node", "node.exe"):
        try:
            r = subprocess.run([name, "--version"], capture_output=True, timeout=10)
            if r.returncode == 0:
                return name
        except (OSError, subprocess.SubprocessError):
            continue
    raise RuntimeError("找不到 node 解释器（escQ 门禁需要 JS 判据）")


def main() -> int:
    r = subprocess.run([_node(), str(JS)], cwd=str(ROOT), text=True,
                       capture_output=True, encoding="utf-8", errors="replace")
    sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
