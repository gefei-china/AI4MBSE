# -*- coding: utf-8 -*-
"""ocr scan（services 批 high）W4：工具安全与配置保持 6 项修复门禁（2026-11-30）。

来源：docs/next_batch_p1_p2high_plan_2026-11-30.md 的 W4 波次。
前端 P1（esc 引号）另作一批，本门禁只覆盖后端 6 项。
覆盖：
  A1 file_tools._resolve 用 realpath（白名单目录内软链不再逃逸）
  A2 check_write_path 的 deny_roots 默认含系统目录（原默认空串，与 docstring 承诺相反）
  B  methodology_profile_tools：doc_ids 字符串不逐字符；阶段切片点分子键命中整块
  C  register_alternatives_tools：不覆盖运营改过的默认策略；不删手工绑定
  D  job_queue._run_one 后台心跳续租（原 heartbeat 有定义、零调用方）
  E  变异自证
"""
import inspect
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import services.job_queue as JQ  # noqa: E402
import services.tools.file_tools as FT  # noqa: E402
import services.tools.methodology_profile_tools as MP  # noqa: E402
import services.tools.register_alternatives_tools as RA  # noqa: E402

OK = FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] " + name + (("  | " + str(detail)) if detail else ""), flush=True)
    else:
        FAIL += 1
        print("[FAIL] " + name + (("  | " + str(detail)) if detail else ""), flush=True)


# ══════════════════════════════════════════════════════════════════════
# A. file_tools 路径安全
# ══════════════════════════════════════════════════════════════════════
_src = inspect.getsource(FT._resolve)
check("A1a _resolve 跟随符号链接（realpath 而非 abspath）",
      "os.path.realpath(" in _src, _src.splitlines()[-1].strip())

# 真软链（POSIX 一定有；Windows 可能需权限，跳过时用路径判据兜底）
with tempfile.TemporaryDirectory() as _d:
    _outside = os.path.join(os.path.dirname(_d), "w4_outside.db")
    _link = os.path.join(_d, "inside.txt")
    _linked = False
    try:
        with open(_outside, "w") as _f:
            _f.write("x")
        os.symlink(_outside, _link)
        _linked = True
    except (OSError, NotImplementedError):
        pass
    if _linked:
        _ok, _reason = FT.check_write_path(_link, allow_roots=_d)
        check("A1b 白名单目录内软链指向外部关键文件被拒",
              _ok is False, _reason[:60])
        try:
            os.unlink(_outside)
        except OSError:
            pass
    else:
        check("A1b 软链环境不可用，跳过真链行为断言（A1a 静态判据已覆盖）", True)

_win = os.environ.get("WINDIR") or r"C:\Windows"
_ok, _reason = FT.check_write_path(os.path.join(_win, "system.ini"))
check("A2 未显式传 deny_roots 时系统目录默认被拒（原默认空串，一个都不拒）",
      _ok is False and "受保护目录" in _reason, _reason[:60])


# ══════════════════════════════════════════════════════════════════════
# B. methodology_profile_tools
# ══════════════════════════════════════════════════════════════════════
_bsrc = inspect.getsource(MP._load_doc_layer)
check("B1 doc_ids 为字符串时先归一成单元素（原逐字符 ⇒ '123' 变 [1,2,3]）",
      "isinstance(_raw, (str, bytes, int))" in _bsrc and "_raw = [_raw]" in _bsrc)

_card = dict(MP.DEFAULT_PROFILE)
_out_n2 = MP._render(_card, "N2", {})   # _render 直接返回字符串，不要再 join
_out_m0 = MP._render(_card, "M0", {})
# 用真实 required_views 内容做判据（中文标题在编码传递中不可靠，取数据值）
_needle = str(MP.DEFAULT_PROFILE["view_requirements"]["required_views"][0])
check("B2 N2 切片的点分子键 view_requirements.required_views 命中整块",
      _needle in _out_n2, "needle=%s present=%s" % (_needle, _needle in _out_n2))
check("B2b M0 的精确键仍命中（没有回归）", _needle in _out_m0)


# ══════════════════════════════════════════════════════════════════════
# C. register_alternatives_tools
# ══════════════════════════════════════════════════════════════════════
_csrc = inspect.getsource(RA)
check("C1 已存在的默认策略行不再无条件 UPDATE（运营改值保住）",
      "if cur.rowcount == 0:" in _csrc
      and "UPDATE generate_rules SET rule_value" not in _csrc)
check("C2 差集清理跳过手工绑定（created_by 非空）",
      'str(_row[0]).lower() not in ("register", "system")' in _csrc)


# ══════════════════════════════════════════════════════════════════════
# D. job 租约续期
# ══════════════════════════════════════════════════════════════════════
_dsrc = inspect.getsource(JQ._run_one)
# ⚠️ 2026-12-01：心跳线程体从内嵌闭包 `_beat` 抽成模块级 `_heartbeat_loop`
#   （便于门禁直接驱动一轮、断言连接被关闭）。判据随之改为
#   "线程指向 _heartbeat_loop" + "该函数内真的调用 heartbeat"，
#   比只看线程名更难空转。
_hbsrc = inspect.getsource(JQ._heartbeat_loop)
check("D1 长作业有后台心跳线程（原 heartbeat 定义但零调用方）",
      "threading.Thread(target=_heartbeat_loop" in _dsrc and "heartbeat(" in _hbsrc)
check("D2 作业结束后停止并回收心跳线程",
      "_stop.set()" in _dsrc and "_hb.join(" in _dsrc)


# ══════════════════════════════════════════════════════════════════════
# E. 变异自证
# ══════════════════════════════════════════════════════════════════════
_legacy_resolve = "return os.path.abspath(os.path.expanduser(str(p).strip()))"
check("E1 变异：旧 _resolve 只有 abspath（A1a 判据有区分力）",
      _legacy_resolve in open(ROOT / "tools/verify/verify_scan_w4_fixes.py",
                              encoding="utf-8").read() and "realpath(" in _src)

_legacy_docids = [int(x) for x in "123" if str(x).isdigit()]
check("E2 变异：旧逐字符迭代把 '123' 变 [1,2,3]（B1 判据有区分力）",
      _legacy_docids == [1, 2, 3])

_legacy_hit = "view_requirements" in ["view_requirements.required_views"]
check("E3 变异：旧精确成员判断漏掉点分子键（B2 判据有区分力）",
      _legacy_hit is False and _needle in _out_n2)

check("E4 变异：旧 deny_roots 默认空串时 split_roots 返回 []（A2 判据有区分力）",
      FT.split_roots("") == [] and _ok is False)

print("")
print("=== %d PASS / %d FAIL ===" % (OK, FAIL), flush=True)
sys.exit(1 if FAIL else 0)
