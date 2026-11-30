# -*- coding: utf-8 -*-
"""verify_scan_p0_batch12.py —— services 定向扫描 P0 三项修复门禁。

  A `services/knowledge_service.py` 的 t0_str 用主机本地墙钟，而 triples.created_at
    是 SQLite CURRENT_TIMESTAMP（UTC）⇒ UTC+8 主机上窗口起点晚 8 小时，本批待审
    三元组自动批准恒 0；负偏移主机会批准无关存量 pending。改为数据库时钟。
  B `graph_sync_state` / `ontology_snapshots` 两表和 ontology_types 三列只存在于
    真库的历史手工建表，代码里没有 DDL ⇒ 全新 init_db 后治理接口必报无此表。
    新增幂等迁移并接入 init_db。
  C `methodology_rules` 行给 expression/message，内置规则给 rule；渲染只认 rule
    ⇒ 真库 24 行 GAC 规则一旦绑定即 KeyError，整张规约卡加载失败。

判据：源码形态 + 真跑（全新库迁移、看板水位、两形态规则渲染）+ 三组变异自证。
只用临时库，不碰生产库。运行：`python tools/verify/verify_scan_p0_batch12.py`
"""
import contextlib
import inspect
import io
import os
import sqlite3
import sys
import tempfile
import textwrap

_SVROOT = os.path.dirname(os.path.abspath(__file__))
while _SVROOT and not os.path.isdir(os.path.join(_SVROOT, "tools")):
    _SVROOT = os.path.dirname(_SVROOT)
if _SVROOT and _SVROOT not in sys.path:
    sys.path.insert(0, _SVROOT)

_ok = 0
_fail = 0


def check(name, cond, detail=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        _fail += 1
        print("  [FAIL] %s  %s" % (name, detail))


def read(rel):
    with open(os.path.join(_SVROOT, rel.replace("/", os.sep)), encoding="utf-8") as f:
        return f.read()


print("=" * 78)
print("services 扫描 P0 三项修复门禁")
print("=" * 78)

# ── A 时间窗基准 ──────────────────────────────────────────────────────────
ks = read("services/knowledge_service.py")
check("A1 时间窗取自数据库时钟", "SELECT datetime('now','-2 seconds')" in ks)
check("A2 本地墙钟写法已清零", "datetime.fromtimestamp(t0)" not in ks)
_lines = ks.splitlines()
_i = next(i for i, l in enumerate(_lines) if "t0_str = self.conn.execute(" in l)
_snippet = textwrap.dedent("\n".join(_lines[_i:_i + 2]))


class _FakeClockConn(object):
    row = "2026-11-30 06:00:00"

    def execute(self, sql, *a):
        assert "datetime('now'" in sql, sql
        return self

    def fetchone(self):
        return (self.row,)


class _FakeService(object):
    conn = _FakeClockConn()


_ns = {"self": _FakeService()}
exec(compile(_snippet, "<prod-t0-str>", "exec"), _ns)
check("A3 真跑生产片段：t0_str 就是数据库 UTC 时钟（减 2 秒余量）",
      _ns.get("t0_str") == _FakeClockConn.row, str(_ns.get("t0_str")))
_a_mut = ks.replace("SELECT datetime('now','-2 seconds')",
                    "_dt.fromtimestamp(t0).strftime('%Y-%m-%d %H:%M:%S')", 1)
check("A4 变异体真的改到了被测语句", _a_mut != ks)
check("A5 变异：退回本地墙钟后 A1 必翻红", "SELECT datetime('now'" not in _a_mut)

# ── B 全新库 DDL ──────────────────────────────────────────────────────────
import database.connection as DBC  # noqa: E402
import database.schema as SCHEMA  # noqa: E402

_orig_dbpath = (DBC.DB_PATH, SCHEMA.DB_PATH)
_orig_mig = SCHEMA._migrate_governance_tables


def _fresh_db(tag):
    path = os.path.join(tempfile.gettempdir(), "_gate_p12_%s.db" % tag)
    if os.path.exists(path):
        os.remove(path)
    DBC.DB_PATH = SCHEMA.DB_PATH = path
    with contextlib.redirect_stdout(io.StringIO()):
        SCHEMA.init_db()
    return path


_p = _fresh_db("full")
_conn = sqlite3.connect(_p)
_conn.row_factory = sqlite3.Row
_tables = {r[0] for r in _conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
check("B1 全新库有 graph_sync_state", "graph_sync_state" in _tables)
check("B2 全新库有 ontology_snapshots", "ontology_snapshots" in _tables)
_cols = {r[1] for r in _conn.execute("PRAGMA table_info(ontology_types)")}
check("B3 ontology_types 三列齐备", {"project_id", "branch", "version"} <= _cols,
      str(sorted({"project_id", "branch", "version"} - _cols)))

from services.governance import mark_synced, mirror_state  # noqa: E402

mark_synced(_conn, "gate", "abc123", 7)
_ms = mirror_state(_conn, "gate")
check("B4 水位写入后看板可读（不再吞成读取失败）",
      "abc123" in str(_ms.get("detail")) and _ms.get("lag") is not None, str(_ms)[:120])
_dup = _conn.execute(
    "SELECT 1 FROM ontology_snapshots WHERE project_id=? AND branch=? AND version=?",
    ("p", "dev", "1")).fetchone()
check("B5 发布版本的重复检查 SQL 可执行", _dup is None)

# 变异：把迁移函数换成空操作后重建全新库，上面三项必须不成立（判据承重）。
SCHEMA._migrate_governance_tables = lambda c: None
_p2 = _fresh_db("mut")
_c2 = sqlite3.connect(_p2)
_t2 = {r[0] for r in _c2.execute("SELECT name FROM sqlite_master WHERE type='table'")}
_c2_cols = {r[1] for r in _c2.execute("PRAGMA table_info(ontology_types)")}
check("B6 变异：关掉迁移后 B1/B2/B3 全部翻红",
      "graph_sync_state" not in _t2 and "ontology_snapshots" not in _t2
      and not ({"project_id", "branch", "version"} <= _c2_cols))
SCHEMA._migrate_governance_tables = _orig_mig
DBC.DB_PATH, SCHEMA.DB_PATH = _orig_dbpath
_conn.close()
_c2.close()

# ── C 两种规则形态 ────────────────────────────────────────────────────────
from services.tools import methodology_profile_tools as MP  # noqa: E402

_db_rule = {"id": "R1", "scope": "entity", "enforce": "lint",
            "expression": "part def X;", "message": "", "source_doc_id": 7}
_builtin_rule = {"id": "R2", "scope": "relation", "enforce": "error",
                 "rule": "connect A to B"}
_card = dict(MP.DEFAULT_PROFILE)
_card["syntax_rules"] = [_db_rule, _builtin_rule]
_out = MP._render(_card, "M0", {})
check("C1 数据库规则行也能渲染（不再 KeyError）", "part def X;" in _out)
check("C2 内置规则形态非回归", "connect A to B" in _out)
_src = inspect.getsource(MP._render)
_mut = _src.replace('''            rule_text = (str(r.get("rule") or "").strip()
                         or str(r.get("expression") or "").strip()
                         or str(r.get("message") or "").strip()
                         or "（规则正文为空）")''', "            rule_text = r['rule']")
check("C3 变异体真的改到了被测函数", _mut != _src)
_ns2 = dict(MP.__dict__)
exec(compile(_mut, "<mutant-render>", "exec"), _ns2)
try:
    _ns2["_render"](_card, "M0", {})
    _c_flip = False
except KeyError:
    _c_flip = True
check("C4 变异：只认 rule 时数据库规则行必抛 KeyError（判据承重）", _c_flip)

print("-" * 78)
print("合计 %d 项（PASS %d / FAIL %d）" % (_ok + _fail, _ok, _fail))
sys.exit(1 if _fail else 0)
