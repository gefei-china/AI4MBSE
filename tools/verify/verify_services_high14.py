# -*- coding: utf-8 -*-
"""OCR 扫描 P1 第二批（静默失败 / 事务归属 / 资源泄漏）—— 8 项判据 + 5 组变异自证。

  A. workflows/planner.py       `_replan_notes` 在 try 内初始化却在 return 里无条件读
                                ⇒ try 早退时降级响应变 NameError（500）
  B. workflows/tools.py         `_load_from_db` 的宽 try 包住整个逐行循环 ⇒ 一行坏数据
                                静默丢掉后面所有工具（"绑了却不在候选里"）
  C. plugin_system/store/files.py  read_server_json 全异常吞掉 ⇒ 损坏的 server.json 与
                                "没有 server.json" 无法区分
  D. adapters/transcript_fts.py   MATCH 失败静默返回 [] ⇒ 坏索引与"没有证据"同形，
                                上层可能因此保留未验证笔记
  E. knowledge_pipeline/dedup.py  stamp_content_hash 对调用方连接无条件 commit
                                ⇒ 破坏上传路径的原子性
  F. llm/thinking_autotune.py     连接只在成功路径 close ⇒ 异常时句柄泄漏；
                                异常与"无需调参"同形
"""
from __future__ import annotations

import ast
import io
import json
import logging
import os
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

PASS = FAIL = 0
FAILED: list = []


def check(name: str, cond: bool, info: str = "") -> bool:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[OK  ] " + name)
    else:
        FAIL += 1
        FAILED.append(name)
        print("[FAIL] " + name + ("  :: " + info if info else ""))
    return bool(cond)


def _src(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class _Cap(logging.Handler):
    def __init__(self):
        super().__init__()
        self.recs: list = []
        self.setLevel(logging.DEBUG)

    def emit(self, record):
        self.recs.append(record)


def _cap(level_or_name) -> _Cap:
    h = _Cap()
    lg = logging.getLogger(level_or_name) if isinstance(level_or_name, str) else level_or_name
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    return h


# ══════════════════════════════════════════════════════════════════════
# A. planner：_replan_notes 必须在 try 之前初始化
# ══════════════════════════════════════════════════════════════════════
print("\n=== A. workflows/planner.py ===")


def _init_at_body_level(src: str, var: str) -> bool:
    """函数体内是否存在**方法体层级**（col_offset ≤ 8）的 `var` 赋值。

    旧实现在 try 内部初始化（缩进 12），因此本判据等价于「是否在 try 之前就定义」：
    方法体层级的赋值必然先于任何 try 内语句执行。
    """
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        tgts = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(isinstance(t, ast.Name) and t.id == var for t in tgts):
            if node.col_offset <= 8:
                return True
    return False


check("A1 _replan_notes 在方法体层级初始化（先于任何 try 内语句）",
      _init_at_body_level(_src("workflows/planner.py"), "_replan_notes"))

_p_src = _src("workflows/planner.py")
# 变异 MA1：把初始化搬回 try 内部（旧实现）⇒ A1 判红
_mut_a1 = _p_src.replace(
    "        _replan_notes: list = []   # 决策摘要（进 data，供审计/前端展示）\n"
    "        _done_lats: list = []      # done 任务耗时（M4 预算偏离的滑动窗口）\n", "")
_mut_a1 = _mut_a1.replace(
    "                _rl = None\n",
    "                _rl = None\n"
    "            _replan_notes: list = []\n", 1)
check("MA1 变异（初始化搬回 try 内）⇒ A1 判据判红",
      not _init_at_body_level(_mut_a1, "_replan_notes"))

# ══════════════════════════════════════════════════════════════════════
# B. tools._load_from_db：坏行不得连累其他行
# ══════════════════════════════════════════════════════════════════════
print("\n=== B. workflows/tools.py ===")
import workflows.tools as WT  # noqa: E402


class _Row(dict):
    """第 2 行缺列：取任何键都抛 KeyError，模拟老库 schema 漂移。"""

    bad = False

    def __getitem__(self, k):
        if self.bad:
            raise KeyError(k)
        return dict.__getitem__(self, k)


def _good(n):
    return _Row({"name": n, "description": "d", "source": "tool", "mcp_server_id": 0,
                 "version": "1", "side_effect": "read", "risk_level": "low",
                 "owner": "", "input_schema": "{}"})


class _Conn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, *a):
        if "source='builtin'" in sql:
            return types.SimpleNamespace(fetchall=lambda: [])
        if "mcp_servers" in sql:
            return types.SimpleNamespace(fetchall=lambda: [])
        return types.SimpleNamespace(fetchall=lambda: self._rows)


_bad = _good("bad_tool")
_bad.bad = True
_reg = WT.ToolRegistry(_Conn([_good("t1"), _bad, _good("t3")]))
_names = [t["name"] for t in _reg._db_tools]
check("B1 单行解析失败只跳过该行，后续工具照常加载",
      _names == ["t1", "t3"], "loaded=%s" % _names)

# 变异 MB1：宽 try 包住整个循环（旧实现）⇒ bad_tool 之后的 t3 丢失
_old_loop = '''
        try:
            for row in conn.execute("SELECT * FROM tools WHERE status='active'").fetchall():
                _schema = row["input_schema"]
                try:
                    _schema = json.loads(_schema or "{}")
                except Exception:
                    _schema = {}
                self._db_tools.append({"name": row["name"], "desc": row["description"],
                                       "source": row["source"], "mcp_server_id": row["mcp_server_id"],
                                       "type": "tool", "version": row["version"],
                                       "side_effect": row["side_effect"], "risk_level": row["risk_level"],
                                       "owner": row["owner"], "input_schema": _schema, "health": "ok"})
        except Exception:
            pass
'''


def _mut_b1(s: str) -> str:
    """把加固后的加载段换回旧实现（一个 try 包住整个循环）。"""
    start = s.index("        try:\n            _rows = conn.execute(\"SELECT * FROM tools")
    end = s.index("        try:\n            # 内置工具全状态跟踪")
    return s[:start] + _old_loop.lstrip("\n") + s[end:]


_wt_m1 = types.ModuleType("wt_m1")
_wt_m1.__file__ = os.path.join(ROOT, "workflows/tools.py")
sys.modules["wt_m1"] = _wt_m1
exec(compile(_mut_b1(_src("workflows/tools.py")), _wt_m1.__file__, "exec"), _wt_m1.__dict__)
_reg_m1 = _wt_m1.ToolRegistry(_Conn([_good("t1"), _bad, _good("t3")]))
_names_m1 = [t["name"] for t in _reg_m1._db_tools]
check("MB1 变异（宽 try 包整个循环）⇒ B1 判据判红",
      _names_m1 == ["t1"], "loaded=%s" % _names_m1)

# ══════════════════════════════════════════════════════════════════════
# C. files.read_server_json：坏文件必须留痕
# ══════════════════════════════════════════════════════════════════════
print("\n=== C. plugin_system/store/files.py ===")
import plugin_system.store.files as PF  # noqa: E402

_tmp = tempfile.mkdtemp(prefix="mbse_pf_")
try:
    _dir = os.path.join(_tmp, "p1")
    os.makedirs(_dir, exist_ok=True)
    with io.open(os.path.join(_dir, "server.json"), "w", encoding="utf-8") as f:
        f.write("{ this is not json ")
    _orig_dir = PF.PLUGIN_DIR
    PF.PLUGIN_DIR = _tmp
    _h = _cap("mbse.plugin.store.files")
    try:
        _r = PF.read_server_json("p1")
    finally:
        PF.PLUGIN_DIR = _orig_dir
        logging.getLogger("mbse.plugin.store.files").removeHandler(_h)
    check("C1 损坏的 server.json 返回 None 且留下 warning 日志",
          _r is None and any(r.levelno >= logging.WARNING for r in _h.recs),
          "recs=%d" % len(_h.recs))

    PF.PLUGIN_DIR = _tmp
    try:
        _h2 = _cap("mbse.plugin.store.files")
        _r2 = PF.read_server_json("p_absent")   # 真的没有这个文件
        logging.getLogger("mbse.plugin.store.files").removeHandler(_h2)
    finally:
        PF.PLUGIN_DIR = _orig_dir
    check("C2 文件不存在时返回 None 且不打日志（两种情况可区分）",
          _r2 is None and len(_h2.recs) == 0, "recs=%d" % len(_h2.recs))
finally:
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

# 变异 MC1：回到静默
_pf_m1 = types.ModuleType("pf_m1")
_pf_m1.__file__ = os.path.join(ROOT, "plugin_system/store/files.py")
sys.modules["pf_m1"] = _pf_m1
exec(compile(_src("plugin_system/store/files.py").replace(
    "        logger.warning(\"server.json 读取/解析失败（按无配置处理）plugin=%s path=%s: %s\",\n"
    "                       plugin_id, path, str(e)[:200])\n", ""),
    _pf_m1.__file__, "exec"), _pf_m1.__dict__)
_tmp2 = tempfile.mkdtemp(prefix="mbse_pf2_")
try:
    os.makedirs(os.path.join(_tmp2, "p1"), exist_ok=True)
    with io.open(os.path.join(_tmp2, "p1", "server.json"), "w", encoding="utf-8") as f:
        f.write("{ bad ")
    _pf_m1.PLUGIN_DIR = _tmp2
    _h3 = _cap("mbse.plugin.store.files")
    _r3 = _pf_m1.read_server_json("p1")
    logging.getLogger("mbse.plugin.store.files").removeHandler(_h3)
finally:
    import shutil
    shutil.rmtree(_tmp2, ignore_errors=True)
check("MC1 变异（删掉 warning）⇒ C1 判据判红", _r3 is None and len(_h3.recs) == 0,
      "recs=%d" % len(_h3.recs))

# ══════════════════════════════════════════════════════════════════════
# D. transcript_fts：MATCH 失败要能被识别
# ══════════════════════════════════════════════════════════════════════
print("\n=== D. adapters/transcript_fts.py ===")
import adapters.transcript_fts as TF  # noqa: E402

_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
_c.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT)")
_c.execute("INSERT INTO messages (id, role, content) VALUES (1,'user','这里有关键词甲乙丙')")
# 同名普通表（不是 fts5 虚表）⇒ MATCH 必然 OperationalError，模拟索引损坏
_c.execute("CREATE TABLE transcript_fts (kind TEXT, ref_id INT, title TEXT, body TEXT)")
_h4 = _cap("mbse.adapters.transcript_fts")
_rows = TF.search_transcripts(_c, "甲乙丙")
logging.getLogger("mbse.adapters.transcript_fts").removeHandler(_h4)
check("D1 MATCH 失败：降级 LIKE 仍能取到正文，且 LAST_MATCH_ERROR 非空 + 有日志",
      len(_rows) > 0 and bool(TF.LAST_MATCH_ERROR) and len(_h4.recs) > 0,
      "rows=%d err=%r recs=%d" % (len(_rows), TF.LAST_MATCH_ERROR[:60], len(_h4.recs)))

_tf_m1 = types.ModuleType("tf_m1")
_tf_m1.__file__ = os.path.join(ROOT, "adapters/transcript_fts.py")
sys.modules["tf_m1"] = _tf_m1
exec(compile(_src("adapters/transcript_fts.py").replace(
    "            LAST_MATCH_ERROR = \"%s: %s\" % (type(e).__name__, str(e)[:200])",
    "            pass"), _tf_m1.__file__, "exec"), _tf_m1.__dict__)
_c2 = sqlite3.connect(":memory:")
_c2.row_factory = sqlite3.Row
_c2.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT)")
_c2.execute("INSERT INTO messages (id, role, content) VALUES (1,'user','这里有关键词甲乙丙')")
_c2.execute("CREATE TABLE transcript_fts (kind TEXT, ref_id INT, title TEXT, body TEXT)")
_tf_m1.search_transcripts(_c2, "甲乙丙")
check("MD1 变异（MATCH 失败不留痕）⇒ D1 判据判红", not _tf_m1.LAST_MATCH_ERROR,
      "err=%r" % _tf_m1.LAST_MATCH_ERROR[:60])

# ══════════════════════════════════════════════════════════════════════
# E. dedup.stamp_content_hash：不替调用方提交
# ══════════════════════════════════════════════════════════════════════
print("\n=== E. knowledge_pipeline/dedup.py ===")
import knowledge_pipeline.dedup as DD  # noqa: E402

_e = sqlite3.connect(":memory:")
_e.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, content_sha256 TEXT)")
_e.execute("INSERT INTO documents (id, content_sha256) VALUES (1, NULL)")
_e.execute("INSERT INTO documents (id, content_sha256) VALUES (2, NULL)")
_sha = DD.stamp_content_hash(_e, 1, b"abc")
check("E1 调用方已有未提交事务时，指纹写入不替其 commit",
      bool(_sha) and _e.in_transaction is True,
      "sha=%r in_tx=%s" % (_sha[:8], _e.in_transaction))

_e2 = sqlite3.connect(":memory:")
_e2.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, content_sha256 TEXT)")
_e2.execute("INSERT INTO documents (id, content_sha256) VALUES (1, NULL)")
_e2.commit()
_sha2 = DD.stamp_content_hash(_e2, 1, b"abc")
_row = _e2.execute("SELECT content_sha256 FROM documents WHERE id=1").fetchone()
_e2.rollback()
check("E2 无外层事务时仍能落库（自带事务边界，行为不退化）",
      bool(_sha2) and not _e2.in_transaction and _row and _row[0] == _sha2,
      "sha=%r in_tx=%s" % (_sha2[:8], _e2.in_transaction))

_dd_m1 = types.ModuleType("dd_m1")
_dd_m1.__file__ = os.path.join(ROOT, "knowledge_pipeline/dedup.py")
sys.modules["dd_m1"] = _dd_m1
exec(compile(_src("knowledge_pipeline/dedup.py").replace(
    "    _own_tx = not getattr(conn, \"in_transaction\", False)", "    _own_tx = True"),
    _dd_m1.__file__, "exec"), _dd_m1.__dict__)
_e3 = sqlite3.connect(":memory:")
_e3.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, content_sha256 TEXT)")
_e3.execute("INSERT INTO documents (id, content_sha256) VALUES (1, NULL)")
_dd_m1.stamp_content_hash(_e3, 1, b"abc")
check("ME1 变异（无条件 commit）⇒ E1 判据判红", _e3.in_transaction is False,
      "in_tx=%s" % _e3.in_transaction)

# ══════════════════════════════════════════════════════════════════════
# F. thinking_autotune：异常路径必须 close
# ══════════════════════════════════════════════════════════════════════
print("\n=== F. llm/thinking_autotune.py ===")
import llm.thinking_autotune as TA  # noqa: E402

_closed = {"v": False}
# suggest_thinking_off 先判 os.path.exists(db_path)，必须给真实存在的路径
_fd, _fake_db = tempfile.mkstemp(prefix="mbse_ta_", suffix=".db")
os.close(_fd)


class _BadConn:
    def execute(self, *a, **k):
        raise sqlite3.OperationalError("no such table: llm_usage_stats")

    def close(self):
        _closed["v"] = True


_orig_connect = sqlite3.connect
sqlite3.connect = lambda *a, **k: _BadConn()
_h5 = _cap("mbse.llm.thinking_autotune")
try:
    _out = TA.suggest_thinking_off(db_path=_fake_db)
finally:
    sqlite3.connect = _orig_connect
    logging.getLogger("mbse.llm.thinking_autotune").removeHandler(_h5)
check("F1 读取失败：返回空建议 + 关闭连接（不泄漏）+ 留日志",
      _out == [] and _closed["v"] is True and len(_h5.recs) > 0,
      "out=%s closed=%s recs=%d" % (_out, _closed["v"], len(_h5.recs)))
try:
    os.unlink(_fake_db)
except OSError:
    pass

_ta_m1 = types.ModuleType("ta_m1")
_ta_m1.__file__ = os.path.join(ROOT, "llm/thinking_autotune.py")
sys.modules["ta_m1"] = _ta_m1
exec(compile(_src("llm/thinking_autotune.py").replace(
    "    finally:\n        if conn is not None:\n            conn.close()", "    finally:\n        pass"),
    _ta_m1.__file__, "exec"), _ta_m1.__dict__)
_closed["v"] = False
sqlite3.connect = lambda *a, **k: _BadConn()
try:
    _out_m1 = _ta_m1.suggest_thinking_off(db_path=_fake_db)
finally:
    sqlite3.connect = _orig_connect
check("MF1 变异（异常路径不 close）⇒ F1 判据判红",
      _out_m1 == [] and _closed["v"] is False, "closed=%s" % _closed["v"])

# ══════════════════════════════════════════════════════════════════════
print("\n" + "=" * 66)
print("PASS %d / FAIL %d" % (PASS, FAIL))
if FAILED:
    print("失败项：")
    for f in FAILED:
        print("  - " + f)
print("=" * 66)
sys.exit(0 if FAIL == 0 else 1)
