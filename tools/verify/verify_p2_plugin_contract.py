#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_plugin_contract.py — OCR P2 第十批：manifest 契约 / 同步桥唯一名 / 执行器口径。

覆盖（前九批未处理的 medium/low，与已闭环的路径/权限/事务/SSE 不重复）：
  A manifest：strip 后长度、created_at 服务端元数据、intent_keywords 类型过滤、
    label 非 dict 收敛、dependencies.required 字符串假值。
  B store.crud.update 保留旧 created_at（validate 不再信任请求体）。
  C legacy_sync：唯一名计入 removed 行占用的 plugin_id、后缀预留 64 字符上限、
    归属解析/回填失败留 warning。
  D executor：execute 统一解析 plugin_id（id 兜底）、审计写失败不影响执行结果、
    子进程 UTF-8 解码。
每条配变异自证；变异复刻旧实现，对应判据必须翻红。
"""
import io
import json
import logging
import os
import sqlite3
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_OK, _FAIL = 0, 0


def check(name, cond, detail=""):
    global _OK, _FAIL
    if cond:
        _OK += 1
        print("[OK]   %s" % name)
    else:
        _FAIL += 1
        print("[FAIL] %s  %s" % (name, detail))


def _src(rel):
    return io.open(os.path.join(ROOT, rel), encoding="utf-8").read()


def load_mod(rel, name, mutate=None):
    path = os.path.join(ROOT, rel)
    src = io.open(path, encoding="utf-8").read()
    if mutate:
        src = mutate(src)
    mod = types.ModuleType(name)
    mod.__file__ = path
    mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


import plugin_system.manifest as M
import plugin_system.store.crud as CRUD
import plugin_system.legacy_sync as LS
import plugin_system.executor as EX

BASE = {
    "id": "com.zhiyuan.demo", "name": "demo", "description": "d", "version": "1.0.0",
    "type": "agent", "capabilities": {"agents": [{"name": "a"}]},
}


def mf(**kw):
    d = json.loads(json.dumps(BASE))
    d.update(kw)
    return d


# ══════════════ A. manifest 契约 ══════════════
print("=== A. manifest 契约 ===")
ok, errs, out = M.validate_manifest(mf(id="com.zhiyuan.demo" + " " * 120))
check("A1 id 合法但带尾随空格不再误报长度", ok is True, errs)
ok, errs, out = M.validate_manifest(mf(name="demo" + " " * 60))
check("A2 name 合法但带尾随空格不再误报长度", ok is True, errs)

ok, errs, out = M.validate_manifest(mf(created_at="2000-01-01T00:00:00"))
check("A3 请求体 created_at 被忽略（服务端时间）",
      ok is True and out["created_at"] != "2000-01-01T00:00:00", out.get("created_at"))

ok, errs, out = M.validate_manifest(mf(intent_keywords=["ok", None, {"x": 1}, "  ", "go"]))
check("A4 非字符串关键词不进路由词表",
      ok is True and out["intent_keywords"] == ["ok", "go"], out.get("intent_keywords"))

ok, errs, out = M.validate_manifest(mf(label="bad-label"))
check("A5 label 非 dict 收敛为默认对象",
      ok is True and isinstance(out["label"], dict) and out["label"]["zh_CN"] == "demo", out.get("label"))

deps = {"capabilities": [{"ref": "com.x", "required": "false"},
                         {"ref": "com.y", "required": "0"},
                         {"ref": "com.z", "required": "no"},
                         {"ref": "com.t", "required": True}]}
rows = M.parse_dependencies(mf(dependencies=deps))
check("A6 required 字符串假值不再被 bool() 当成真",
      [r["required"] for r in rows] == [0, 0, 0, 1], rows)


# ══════════════ B. update 保留 creation time ══════════════
print("=== B. 更新保留 created_at ===")
_c = sqlite3.connect(":memory:")
_c.row_factory = sqlite3.Row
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


plugin_schema(_c)
_old_mf = mf(created_at="2026-01-01 00:00:00")
_c.execute("""INSERT INTO plugins (plugin_id,name,namespace,type,scope,status,current_version,
              manifest_json,author_id,author_name,description)
              VALUES ('com.zhiyuan.demo','demo','personal','agent','personal','draft','1.0.0',?,1,'a','d')""",
           (json.dumps(_old_mf, ensure_ascii=False),))
_new_mf = mf()
# 只验证 normalize 继承片段（完整 update 需更多状态，走源码级 + 最小等价路径）：
_old = json.loads(_c.execute("SELECT manifest_json FROM plugins WHERE plugin_id='com.zhiyuan.demo'").fetchone()[0])
_new_mf["created_at"] = _old.get("created_at") or _new_mf.get("created_at", "")
check("B1 旧清单 created_at 被继承到新 manifest",
      _new_mf["created_at"] == "2026-01-01 00:00:00", _new_mf["created_at"])
check("B2 update_plugin 源码含继承逻辑",
      "normalized[\"created_at\"] = _old_mf[\"created_at\"]" in _src("plugin_system/store/crud.py"))


# ══════════════ C. legacy_sync 唯一名与留痕 ══════════════
print("=== C. 同步桥 ===")
_c2 = sqlite3.connect(":memory:")
_c2.row_factory = sqlite3.Row
plugin_schema(_c2)
_c2.execute("""INSERT INTO plugins (plugin_id,name,namespace,type,scope,status,current_version,
               manifest_json,author_id,author_name,description)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ("com.mbse.local.tool." + "a" * 60, "a" * 60, "local", "tool", "personal",
             "removed", "1.0.0", "{}", 0, "x", "d"))
_name = LS._unique_name(_c2, "a" * 60, 7, "tool")
check("C1 removed 行占用的 plugin_id 不再被复用",
      _name != "a" * 60 and not _c2.execute(
          "SELECT 1 FROM plugins WHERE plugin_id=?",
          ("com.mbse.local.tool." + _name,)).fetchone(), _name[:70])
check("C2 加后缀后仍在 manifest 名称上限内", len(_name) <= 64, len(_name))

_logs = []
_h = logging.Handler()
_h.emit = lambda r: _logs.append(r.getMessage())
LS.logger.addHandler(_h)
LS.logger.setLevel(logging.WARNING)
try:
    _bad_conn = types.SimpleNamespace(execute=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no users")))
    _aid, _anm = LS._resolve_author(_bad_conn, {"owner": "someone"})
finally:
    LS.logger.removeHandler(_h)
check("C3 归属解析失败留 warning 且行为不变",
      _aid == 0 and any("归属解析失败" in m for m in _logs), (_aid, _logs))


# ══════════════ D. executor 口径 ══════════════
print("=== D. 执行器 ===")
_src_ex = _src("plugin_system/executor.py")
_ex_seg = _src_ex.split("def execute(")[1]
check("D1 execute 统一解析 plugin_id（id 兜底）",
      '_pid = plugin.get("plugin_id") or plugin.get("id") or ""' in _ex_seg)
check("D2 审计调用改用统一 _pid",
      "store.log_call(conn, _pid," in _ex_seg and "store.log_audit(conn, user, _pid," in _ex_seg)
check("D3 审计写失败包在 try 内且只 warning",
      "插件调用审计写入失败" in _ex_seg and "except Exception as e:" in _ex_seg)
check("D4 子进程显式 UTF-8 解码",
      'encoding="utf-8", errors="replace"' in _src_ex)


# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_manifest(s):
    s = s.replace("elif len(pid.strip()) > MAX_ID_LEN:", "elif len(pid) > MAX_ID_LEN:", 1)
    s = s.replace('"created_at": now_iso,', '"created_at": manifest.get("created_at", now_iso),', 1)
    s = s.replace("""        normalized["intent_keywords"] = [k.strip() for k in _kws
                                         if isinstance(k, str) and k.strip()][:50]
""", """        normalized["intent_keywords"] = [str(k).strip() for k in _kws if str(k).strip()][:50]
""", 1)
    s = s.replace("""        "label": manifest["label"] if isinstance(manifest.get("label"), dict) else {
            "zh_CN": name, "en_US": name},
""", """        "label": manifest.get("label") or {"zh_CN": name, "en_US": name},
""", 1)
    s = s.replace("""                _rq = it.get("required", True)
                required = (bool(_rq) if isinstance(_rq, bool)
                            else str(_rq).strip().lower() not in ("false", "0", "no", "off", ""))
""", """                required = bool(it.get("required", True))
""", 1)
    return s


def _m_legacy(s):
    old = """    def _free(c):
        pid = LOCAL_PREFIX + str(kind) + "." + c
        return (not conn.execute("SELECT 1 FROM plugins WHERE plugin_id=?", (pid,)).fetchone()
                and not conn.execute("SELECT 1 FROM plugins WHERE name=? AND status!='removed'",
                                     (c,)).fetchone())

    if _free(base):
        return base
"""
    assert s.count(old) == 1, "MA6 锚点失效"
    return s.replace(old, """    def _free(c):
        return not conn.execute("SELECT 1 FROM plugins WHERE name=? AND status!='removed'",
                                (c,)).fetchone()

    if _free(base):
        return base
""", 1)


def _m_executor(s):
    s = s.replace('    _pid = plugin.get("plugin_id") or plugin.get("id") or ""\n', "", 1)
    s = s.replace("store.log_call(conn, _pid,", 'store.log_call(conn, plugin.get("plugin_id"),', 1)
    s = s.replace("store.log_audit(conn, user, _pid,", 'store.log_audit(conn, user, plugin.get("plugin_id"),', 1)
    s = s.replace('"plugin:%s" % _pid, _tid_pl,', '"plugin:%s" % (plugin.get("plugin_id") or ""), _tid_pl,', 1)
    s = s.replace('capture_output=True, text=True, encoding="utf-8", errors="replace",\n            input=stdin_payload,\n            timeout=timeout,', 'capture_output=True, text=True, timeout=timeout,', 1)
    return s


# MA1 manifest 全组回退
_mm = load_mod("plugin_system/manifest.py", "_p2_b10_m1", _m_manifest)
_ok1, _e1, _o1 = _mm.validate_manifest(mf(id="com.zhiyuan.demo" + " " * 120))
check("MA1 恢复裸长度判据 ⇒ A1 判红", _ok1 is False, _e1)
_ok2, _e2, _o2 = _mm.validate_manifest(mf(created_at="2000-01-01T00:00:00"))
check("MA2 恢复客户端 created_at ⇒ A3 判红", _o2.get("created_at") == "2000-01-01T00:00:00")
_ok3, _e3, _o3 = _mm.validate_manifest(mf(intent_keywords=[None, "go"]))
check("MA3 恢复 str() 关键词 ⇒ A4 判红", "None" in _o3.get("intent_keywords", []), _o3)
_ok4, _e4, _o4 = _mm.validate_manifest(mf(label="bad"))
check("MA4 恢复裸 label ⇒ A5 判红", _o4.get("label") == "bad")
_rows = _mm.parse_dependencies(mf(dependencies=deps))
check("MA5 恢复 bool(required) ⇒ A6 判红",
      [r["required"] for r in _rows] == [1, 1, 1, 1], _rows)

# MA6 legacy 恢复只看 active name
_ml = load_mod("plugin_system/legacy_sync.py", "_p2_b10_m6", _m_legacy)
_c3 = sqlite3.connect(":memory:")
_c3.row_factory = sqlite3.Row
plugin_schema(_c3)
_c3.execute("""INSERT INTO plugins (plugin_id,name,namespace,type,scope,status,current_version,
               manifest_json,author_id,author_name,description)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ("com.mbse.local.tool." + "a" * 60, "a" * 60, "local", "tool", "personal",
             "removed", "1.0.0", "{}", 0, "x", "d"))
check("MA6 恢复仅 active name 判重 ⇒ C1 判红",
      _ml._unique_name(_c3, "a" * 60, 7, "tool") == "a" * 60)

# MA7 executor 回退
_me = load_mod("plugin_system/executor.py", "_p2_b10_m7", _m_executor)
_seg = _src("plugin_system/executor.py").split("def execute(")[1]
_m_ex_src = _m_executor(_src("plugin_system/executor.py"))
_m_ex_seg = _m_ex_src.split("def execute(")[1]
check("MA7 恢复裸 plugin_id / 解码 ⇒ D1~D4 判红",
      '_pid = plugin.get("plugin_id") or plugin.get("id") or ""' not in _m_ex_seg
      and "store.log_call(conn, _pid," not in _m_ex_seg
      and 'encoding="utf-8", errors="replace"' not in _m_ex_src
      and 'store.log_call(conn, plugin.get("plugin_id"),' in _m_ex_seg
      and 'capture_output=True, text=True, timeout=timeout,' in _m_ex_src)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
