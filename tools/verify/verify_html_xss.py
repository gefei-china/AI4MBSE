# -*- coding: utf-8 -*-
"""未转义 innerHTML + HTML 预览净化门禁的 Python 包装器（判据在 check_html_xss.js）。"""
import subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "tools" / "verify" / "check_html_xss.js"
def main():
    node = r"C://Users//gefei//.workbuddy//binaries//node//versions//22.23.4-6//node.exe"
    from pathlib import Path as _P
    if not _P(node).exists(): node = "node"
    r = subprocess.run([node, str(JS)], cwd=str(ROOT), text=True,
                       capture_output=True, encoding="utf-8", errors="replace")
    sys.stdout.write(r.stdout); sys.stderr.write(r.stderr)
    return r.returncode
if __name__ == "__main__": sys.exit(main())
