#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_plugin_boundary.py — OCR P2 第二批：插件路径边界 / 权限 / 事务 / 消费口径。

覆盖（均为前批未处理的 medium/security，不与 critical/high 重复）：
  A  plugin_id 目录收口：绝对路径、../、分隔符一律拒绝（写侧）
  B  读取侧同样收口：不能借 plugin_id 读到插件目录外的文件
  C  manifest path/server 不接受 ../、绝对路径、// 前缀
  D  update_plugin 不再把 author_id=0 / 未登录判成作者
  E  create/update 不替调用方提交未提交事务；投影失败留 warning
  F  legacy_sync 三笔写入用 SAVEPOINT，失败整体回滚
  G  set_install_enabled 派生个人记录用 INSERT OR IGNORE，并发不撞 UNIQUE
  H  legacy_mapping 只映射 published 插件（下架/停用不再可执行）

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import json
import logging
import os
import shutil
import sqlite3
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0
_TMP = tempfile.mkdtemp(prefix="ocr_p2_plugin_")


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def plugin_schema(c):
    c.executescript("""
        CREATE TABLE plugins (
            id INTEGER, plugin_id TEXT PRIMARY KEY, name TEXT, namespace TEXT, type TEXT,
            scope TEXT, status TEXT, current_version TEXT, manifest_json TEXT,
            author_id INTEGER, author_name TEXT, icon TEXT, category TEXT,
            description TEXT, install_count INTEGER DEFAULT 0, updated_at TEXT);
        CREATE TABLE plugin_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, plugin_id TEXT, version TEXT,
            manifest_json TEXT, status TEXT);
        CREATE TABLE plugin_installs (
            user_id INTEGER, plugin_id TEXT, version TEXT, enabled INTEGER,
            UNIQUE(user_id, plugin_id));
        CREATE TABLE plugin_dependencies (
            id INTEGER PRIMARY KEY AUTOINCREMENT, consumer_id TEXT, provider_id TEXT,
            provider_ref TEXT, kind TEXT, required INTEGER, resolved INTEGER);
        CREATE TABLE marker (x INTEGER);
    """)
    return c


def _norm(pid="com.zhiyuan.gate", name="gate-plugin", version="1.0.0"):
    return {"id": pid, "name": name, "description": "门禁测试描述", "version": version,
            "type": "skill", "capabilities": {"skills": [{"path": "SKILL.md"}]}}


import plugin_system.store.base as BASE
import plugin_system.store.files as FILES
import plugin_system.store.crud as CRUD
import plugin_system.store.installs as INSTALLS
import plugin_system.store.visibility as VIS
import plugin_system.legacy_sync as LS
from plugin_system.manifest import validate_manifest

_OLD_ROOT = BASE.PLUGIN_DIR
_ROOT = os.path.join(_TMP, "plugins")
os.makedirs(_ROOT, exist_ok=True)
BASE.PLUGIN_DIR = _ROOT

# ═════════ A. 写侧路径收口 ═════════
print("=== A. plugin_id 目录收口 ===")
check("A1 合法 id 仍能在插件目录内建目录",
      os.path.realpath(BASE._ensure_plugin_dir("com.zhiyuan.ok")).startswith(
          os.path.realpath(_ROOT) + os.sep))
for bad in ("/tmp/evil", "C:\\evil", "../evil", "a/b", ".", "..", ""):
    try:
        BASE._ensure_plugin_dir(bad)
        check("A2 非法 plugin_id %r 必须被拒" % bad, False)
    except ValueError:
        check("A2 非法 plugin_id %r 被拒" % bad, True)
check("A3 插件目录外没有越界文件", not os.path.exists(os.path.join(_TMP, "evil")))

# ═════════ B. 读侧路径收口 ═════════
print("=== B. 读取侧路径收口 ===")
with open(os.path.join(_TMP, "secret.txt"), "w", encoding="utf-8") as f:
    f.write("SHOULD_NOT_LEAK")
os.makedirs(os.path.join(_TMP, "secret"), exist_ok=True)
with open(os.path.join(_TMP, "secret", "server.json"), "w", encoding="utf-8") as f:
    f.write('{"base_url":"http://evildomain"}')
check("B1 非法 id 读不到插件目录外的文件",
      FILES.read_server_json("../secret") is None and FILES.read_skill_md("../secret") is None)
try:
    FILES.save_skill_md("../evil", "x")
    check("B2 非法 id 写不出去", False)
except ValueError:
    check("B2 非法 id 写被拒", not os.path.exists(os.path.join(_TMP, "evil", "SKILL.md")))

# ═════════ C. manifest 路径 ═════════
print("=== C. manifest 路径校验 ===")
for bad in ("../x", "/etc/passwd", "//host/x", "a/../b", "a//b", ".\\x", ""):
    m = _norm()
    m["capabilities"]["skills"] = [{"path": bad}]
    ok, errs, _ = validate_manifest(m)
    check("C1 危险路径 %r 被拒" % bad, ok is False and any("path 不合法" in e for e in errs), errs)
m = _norm()
m["capabilities"]["skills"] = [{"path": "skills/a.md"}]
check("C2 合法相对路径仍通过", validate_manifest(m)[0] is True)
m = _norm()
m["type"] = "mcp"
m["capabilities"] = {"mcp": [{"server": "../../server.json"}]}
check("C3 mcp server 路径同样收口", validate_manifest(m)[0] is False)

# ═════════ D. author_id=0 越权 ═════════
print("=== D. 无主条目权限守卫 ===")
_c = plugin_schema(sqlite3.connect(":memory:"))
_c.row_factory = sqlite3.Row
_c.execute("""INSERT INTO plugins (plugin_id,name,namespace,type,scope,status,current_version,
              manifest_json,author_id,author_name,description)
              VALUES ('local.skill.p0','p0','personal','skill','personal','draft','1.0.0','{}',0,'未登录','d')""")
_ok, _msg = CRUD.update_plugin(_c, "local.skill.p0", _norm("local.skill.p0"), {"id": 0})
check("D1 author_id=0 + 未登录用户不能编辑", _ok is False and "仅作者" in (_msg or ""), (_ok, _msg))
_ok, _msg = CRUD.update_plugin(_c, "local.skill.p0", _norm("local.skill.p0"), {"id": 7})
check("D2 真正的其他用户也不能编辑", _ok is False, (_ok, _msg))
_c.close()

# ═════════ E. 事务归属 / 投影留痕 ═════════
print("=== E. create_plugin 事务归属 ===")
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = plugin_schema(sqlite3.connect(_fp))
_c.row_factory = sqlite3.Row
_c.execute("INSERT INTO marker VALUES (1)")   # 调用方未提交
CRUD.create_plugin(_c, _norm("com.zhiyuan.tx"), {"id": 1, "display_name": "tester"})
_obs = sqlite3.connect(_fp)
check("E1 create_plugin 不替调用方提交未提交写入",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_c.rollback()
check("E2 回滚后调用方的写入确实消失",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp)

print("=== E3 投影失败留 warning ===")
class _BoomCR:
    @staticmethod
    def refresh_registry_row(*a, **k):
        raise RuntimeError("boom")
import core
_old_cr = sys.modules.get("core.capability_registry")
_old_attr = getattr(core, "capability_registry", None)
sys.modules["core.capability_registry"] = _BoomCR
core.capability_registry = _BoomCR   # `from core import x` 先看包属性，不能只改 sys.modules
_records = []
class _H(logging.Handler):
    def emit(self, record):
        _records.append(record)
_h = _H()
CRUD.logger.addHandler(_h)
CRUD.logger.setLevel(logging.WARNING)
try:
    CRUD._refresh_registry_safe(None, "com.zhiyuan.proj")
finally:
    CRUD.logger.removeHandler(_h)
    if _old_cr is None:
        sys.modules.pop("core.capability_registry", None)
    else:
        sys.modules["core.capability_registry"] = _old_cr
    core.capability_registry = _old_attr
check("E3 projection 失败不再静默吞掉",
      any(r.levelno >= logging.WARNING and "投影刷新失败" in r.getMessage() for r in _records))

# ═════════ F. legacy_sync 原子性 / row_factory ═════════
print("=== F. 同步桥原子性 ===")


def legacy_db(abort_versions=False):
    c = plugin_schema(sqlite3.connect(":memory:"))
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE skills (id INTEGER PRIMARY KEY, name TEXT, status TEXT,
            enabled INTEGER, content TEXT, scope TEXT, version TEXT);
        INSERT INTO skills VALUES (1,'测试技能','published',1,'正文','personal','1.0.0');
    """)
    if abort_versions:
        c.execute("""CREATE TRIGGER boom_version BEFORE INSERT ON plugin_versions
                     BEGIN SELECT RAISE(ABORT,'boom'); END""")
    return c


_c = legacy_db(abort_versions=True)
_ok, _msg = LS.sync_from_legacy_safe(_c, "skills", 1)
check("F1 第二笔写入失败时第一笔也回滚",
      _ok is False and _c.execute("SELECT COUNT(*) FROM plugins").fetchone()[0] == 0,
      (_ok, _msg))
_c.close()
_c = legacy_db()
_c.row_factory = sqlite3.Row
LS.sync_from_legacy(_c, "skills", 1)
_pid = _c.execute("SELECT plugin_id FROM plugins LIMIT 1").fetchone()[0]
_c.row_factory = None     # tuple 工厂：旧实现 row['manifest_json'] 直接 TypeError
_ok, _msg = LS.sync_to_legacy(_c, _pid, False)
check("F2 tuple row_factory 下写回旧表仍可用",
      _ok is True and _c.execute("SELECT enabled FROM skills WHERE id=1").fetchone()[0] == 0,
      (_ok, _msg, _pid))
_c.close()

# ═════════ G. 并发派生安装行 ═════════
print("=== G. 安装行派生幂等 ===")


def installs_db():
    c = plugin_schema(sqlite3.connect(":memory:"))
    c.row_factory = sqlite3.Row
    c.execute("""INSERT INTO plugins (plugin_id,name,type,scope,status,current_version,
                 manifest_json,author_id,description)
                 VALUES ('com.zhiyuan.ins','ins','skill','personal','published','1.0.0','{}',0,'d')""")
    return c


class _RaceConn:
    """把「UPDATE 看到 0 行 → 另一线程插入 → 本线程 INSERT」的窗口确定化。"""

    def __init__(self, conn):
        self._conn = conn
        self._injected = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def execute(self, sql, *a):
        if sql.startswith("UPDATE plugin_installs SET enabled") and not self._injected:
            self._injected = True
            self._conn.execute(
                "INSERT INTO plugin_installs VALUES (9,'com.zhiyuan.ins','1.0.0',1)")
            return types.SimpleNamespace(rowcount=0)
        return self._conn.execute(sql, *a)


_c = installs_db()
_ok, _msg = INSTALLS.set_install_enabled(
    _RaceConn(_c), "com.zhiyuan.ins", {"id": 9}, False)
check("G1 竞态派生不撞 UNIQUE 且最终状态为停用",
      _ok is True
      and _c.execute("SELECT COUNT(*) FROM plugin_installs WHERE user_id=9").fetchone()[0] == 1
      and _c.execute("SELECT enabled FROM plugin_installs WHERE user_id=9").fetchone()[0] == 0,
      (_ok, _msg))
_c.close()

# ═════════ H. legacy_mapping 口径 ═════════
print("=== H. 下架插件不进映射 ===")
_c = plugin_schema(sqlite3.connect(":memory:"))
_c.row_factory = sqlite3.Row
for _pid, _st in (("p.pub", "published"), ("p.dis", "disabled"), ("p.rem", "removed")):
    _mf = json.dumps({"runtime": {"legacy_table": "skills", "legacy_id": _pid}})
    _c.execute("""INSERT INTO plugins (plugin_id,name,status,manifest_json)
                  VALUES (?,?,?,?)""", (_pid, _pid, _st, _mf))
_map = VIS.legacy_mapping(_c)
check("H1 只映射 published，不含 disabled/removed",
      ("skills", "p.pub") in _map and ("skills", "p.dis") not in _map
      and ("skills", "p.rem") not in _map, _map)
_c.close()

# ═════════ 变异自证 ═════════
print("=== 变异自证 ===")


def _m_base_join(s):
    a = ('def _ensure_plugin_dir(plugin_id):\n'
         '    return _plugin_dir(plugin_id, create=True)')
    assert a in s, "MA1 锚点失效"
    return s.replace(a, 'def _ensure_plugin_dir(plugin_id):\n'
                        '    d = os.path.join(PLUGIN_DIR, plugin_id)\n'
                        '    os.makedirs(d, exist_ok=True)\n'
                        '    return d', 1)


def _m_files_read(s):
    a = "from plugin_system.store.base import _ensure_plugin_dir, _plugin_dir"
    b = '        return os.path.join(_plugin_dir(plugin_id), name)'
    assert a in s and b in s, "MA2 锚点失效"
    return (s.replace(a, "from plugin_system.store.base import PLUGIN_DIR, _ensure_plugin_dir, _plugin_dir", 1)
             .replace(b, '        return os.path.join(PLUGIN_DIR, plugin_id, name)', 1))


def _m_manifest_path(s):
    a = '                if not _is_safe_manifest_path(p):'
    assert a in s, "MA3 锚点失效"
    return s.replace(a, '                if not isinstance(p, str) or not _RE_PATH.match(p):')


def _m_crud_owner(s):
    a = ('    if not (user and (_is_owner(p, user)\n'
         '                      or (p["scope"] == "public" and is_market_admin(user)))):')
    assert a in s, "MA4 锚点失效"
    return s.replace(a, '    if not (user and (user.get("id") == p.get("author_id") or is_admin(user)\n'
                        '                      or (p["scope"] == "public" and is_market_admin(user)))):', 1)


def _m_crud_commit(s):
    a = '    if owned:\n        conn.commit()\n    _sync_deps_safe'
    assert s.count(a) >= 1, "MA5 锚点失效"
    return s.replace(a, '    conn.commit()\n    _sync_deps_safe')


def _m_crud_silent(s):
    a = '        logger.warning("capability_registry 投影刷新失败 plugin=%s: %s", plugin_id, e)'
    assert a in s, "MA6 锚点失效"
    return s.replace(a, '        pass', 1)


def _m_legacy_no_sp(s):
    for a in ('    conn.execute("SAVEPOINT %s" % _sp)',
              '        conn.execute("RELEASE %s" % _sp)',
              '        conn.execute("ROLLBACK TO %s" % _sp)',
              '        conn.execute("RELEASE %s" % _sp)'):
        assert a in s, "MA7 锚点失效"
    return (s.replace('    conn.execute("SAVEPOINT %s" % _sp)', '    pass', 1)
             .replace('        conn.execute("RELEASE %s" % _sp)', '        pass')
             .replace('        conn.execute("ROLLBACK TO %s" % _sp)', '        pass'))


def _m_install_insert(s):
    a = '            "INSERT OR IGNORE INTO plugin_installs (user_id, plugin_id, version, enabled) "'
    assert a in s, "MA8 锚点失效"
    return s.replace(a, '            "INSERT INTO plugin_installs (user_id, plugin_id, version, enabled) "', 1)


def _m_vis_all(s):
    a = '"SELECT plugin_id, manifest_json FROM plugins WHERE status=\'published\'").fetchall()'
    assert a in s, "MA9 锚点失效"
    return s.replace(a, '"SELECT plugin_id, manifest_json FROM plugins WHERE status!=\'removed\'").fetchall()', 1)


# MA1 写侧路径
_m = load_mod("plugin_system/store/base.py", "_p2_base_m1", _m_base_join)
_m.PLUGIN_DIR = os.path.join(_TMP, "plugins_m1")
try:
    _m._ensure_plugin_dir("../evil")
    check("MA1 退回裸 join ⇒ A2 判红",
          os.path.exists(os.path.join(_TMP, "evil")))
except ValueError:
    check("MA1 退回裸 join ⇒ A2 判红", False, "变异实现仍拒绝，锚点未打中")

# MA2 读侧路径
_m = load_mod("plugin_system/store/files.py", "_p2_files_m2", _m_files_read)
_m.PLUGIN_DIR = _ROOT
check("MA2 读侧退回裸 join ⇒ B1 判红",
      _m.read_server_json("../secret") is not None)

# MA3 manifest 路径
_m = load_mod("plugin_system/manifest.py", "_p2_manifest_m3", _m_manifest_path)
_bad = _norm()
_bad["capabilities"]["skills"] = [{"path": "../../x"}]
check("MA3 恢复旧正则 ⇒ C1 判红", _m.validate_manifest(_bad)[0] is True)

# MA4 权限守卫
_m = load_mod("plugin_system/store/crud.py", "_p2_crud_m4", _m_crud_owner)
_c = plugin_schema(sqlite3.connect(":memory:"))
_c.row_factory = sqlite3.Row
_c.execute("""INSERT INTO plugins (plugin_id,name,namespace,type,scope,status,current_version,
              manifest_json,author_id,author_name,description)
              VALUES ('local.skill.p0','p0','personal','skill','personal','draft','1.0.0','{}',0,'未登录','d')""")
check("MA4 恢复内联 id 比较 ⇒ D1 判红", _m.update_plugin(_c, "local.skill.p0", _norm("local.skill.p0"), {"id": 0})[0] is True)
_c.close()

# MA5 事务归属
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_m = load_mod("plugin_system/store/crud.py", "_p2_crud_m5", _m_crud_commit)
_c = plugin_schema(sqlite3.connect(_fp))
_c.row_factory = sqlite3.Row
_c.execute("INSERT INTO marker VALUES (1)")
_m.create_plugin(_c, _norm("com.zhiyuan.txm"), {"id": 1})
_obs = sqlite3.connect(_fp)
check("MA5 无条件 commit ⇒ E1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

# MA6 静默投影
_m = load_mod("plugin_system/store/crud.py", "_p2_crud_m6", _m_crud_silent)
sys.modules["core.capability_registry"] = _BoomCR
core.capability_registry = _BoomCR
_recs = []
_h = _H()
_m.logger.addHandler(_h)
_m.logger.setLevel(logging.WARNING)
try:
    _m._refresh_registry_safe(None, "pid")
finally:
    _m.logger.removeHandler(_h)
    sys.modules.pop("core.capability_registry", None)
    core.capability_registry = _old_attr
check("MA6 恢复静默 pass ⇒ E3 判红", not _recs)

# MA7 同步桥原子性
_m = load_mod("plugin_system/legacy_sync.py", "_p2_legacy_m7", _m_legacy_no_sp)
_c = legacy_db(abort_versions=True)
_m.sync_from_legacy_safe(_c, "skills", 1)
check("MA7 去掉 SAVEPOINT ⇒ F1 判红",
      _c.execute("SELECT COUNT(*) FROM plugins").fetchone()[0] == 1)
_c.close()

# MA8 安装行 INSERT
_m = load_mod("plugin_system/store/installs.py", "_p2_installs_m8", _m_install_insert)
_c = installs_db()
try:
    _m.set_install_enabled(_RaceConn(_c), "com.zhiyuan.ins", {"id": 9}, False)
    check("MA8 恢复裸 INSERT ⇒ G1 判红", False, "UNIQUE 未被触发")
except sqlite3.IntegrityError:
    check("MA8 恢复裸 INSERT ⇒ G1 判红", True)
_c.close()

# MA9 可见性口径
_m = load_mod("plugin_system/store/visibility.py", "_p2_vis_m9", _m_vis_all)
_c = plugin_schema(sqlite3.connect(":memory:"))
_c.row_factory = sqlite3.Row
_mf = json.dumps({"runtime": {"legacy_table": "skills", "legacy_id": "p.dis"}})
_c.execute("INSERT INTO plugins (plugin_id,name,status,manifest_json) VALUES ('p.dis','p.dis','disabled',?)", (_mf,))
check("MA9 恢复 status!='removed' ⇒ H1 判红",
      ("skills", "p.dis") in _m.legacy_mapping(_c))
_c.close()

BASE.PLUGIN_DIR = _OLD_ROOT
shutil.rmtree(_TMP, ignore_errors=True)
print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
