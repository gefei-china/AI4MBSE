# -*- coding: utf-8 -*-
"""HTML 属性转义门禁的 Python 包装器（实体判据在 check_attr_escape.js）。"""
import subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "tools" / "verify" / "check_attr_escape.js"

def main():
    node = r"C://Users//gefei//.workbuddy//binaries//node//versions//22.23.4-6//node.exe"
    import os
    if not Path(node).exists():
        node = "node"
    r = subprocess.run([node, str(JS)], cwd=str(ROOT), text=True,
                       capture_output=True, encoding="utf-8", errors="replace")
    sys.stdout.write(r.stdout); sys.stderr.write(r.stderr)
    return r.returncode

if __name__ == "__main__":
    sys.exit(main())
