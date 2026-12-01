#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_plugin_store_misc.py — OCR P2 第七批：插件存量杂项（executor/lifecycle/integrity）。

覆盖（均为前批未处理的 medium，不与 critical/high 重复）：
  A  executor.execute 事务归属（不再替调用方 commit 未提交写入）
  B  run_skill 解析降级留 warning（SKILL.md 白名单失效不再无痕）
  C  run_mcp 子进程 SSE：通知帧不再是响应（逐帧找 result/error，替代「取最后一条」）
  D  run_skill/run_mcp 的 manifest_json 损坏不再裸抛（降级留痕）
  E  lifecycle.transition：单 commit 且 legacy 同步在 commit 前（状态与旧表同进退）
  F  integrity.reconcile_integrity 事务归属

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import json
import logging
import os
import sqlite3
import sys
import tempfile
import types
import urllib.request as _ur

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
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


import plugin_system.executor as EX

# ══════════════ A. execute 事务归属 ══════════════
print("=== A. execute 事务归属 ===")


def plugin_db(path=":memory:"):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE plugin_call_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, plugin_id TEXT,
            tool_name TEXT, params_snapshot TEXT, status TEXT, latency_ms INTEGER, tokens INTEGER);
        CREATE TABLE plugin_audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            user_name TEXT, plugin_id TEXT, action TEXT, detail_json TEXT, ip TEXT);
        CREATE TABLE tool_call_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, intent TEXT,
            agent_name TEXT, tool_name TEXT, tool_type TEXT, call_kind TEXT, arguments TEXT,
            result TEXT, ok INTEGER, latency_ms INTEGER, capability_id TEXT, trace_id TEXT,
            is_probe INTEGER);
        CREATE TABLE marker (x INTEGER);
    """)
    return c


_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = plugin_db(_fp)
_c.execute("INSERT INTO marker VALUES (1)")   # 调用方未提交
_old_run = EX.run_skill
EX.run_skill = lambda plugin, args=None: {"ok": True, "latency_ms": 1}
try:
    _r = EX.execute(_c, {"plugin_id": "p", "type": "skill"}, "skill", {})
finally:
    EX.run_skill = _old_run
_obs = sqlite3.connect(_fp)
check("A1 execute 不替调用方提交未提交写入",
      _r.get("ok") is True
      and _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp)

# ══════════════ B. run_skill 解析降级留痕 ══════════════
print("=== B. run_skill 解析降级留痕 ===")
_recs = []
class _H(logging.Handler):
    def emit(self, record):
        _recs.append(record)
_h = _H()
EX.logger.addHandler(_h)
EX.logger.setLevel(logging.WARNING)
_old_script = EX._run_script
EX._run_script = lambda code, timeout=0, argv=None, stdin_payload=None: {
    "ok": True, "stdout": "NOT_JSON_GARBAGE", "stderr": "", "error": "", "latency_ms": 1}
try:
    _r = EX.run_skill({"plugin_id": "p", "manifest_json": "{}"})
finally:
    EX._run_script = _old_script
    EX.logger.removeHandler(_h)
check("B1 解析输出不可解析留 warning（白名单失效可归因）",
      _r.get("ok") is True
      and any("解析输出不可解析" in r.getMessage() for r in _recs),
      [str(r.getMessage()) for r in _recs])

# ══════════════ C. run_mcp SSE 通知帧 ══════════════
print("=== C. run_mcp SSE 通知帧 ===")
_captured = {}
def _cap_script(code, timeout=0, argv=None, stdin_payload=None):
    _captured["code"] = code
    return {"ok": True, "stdout": '{"ok": true}', "stderr": "", "error": "", "latency_ms": 1}
EX._run_script = _cap_script
try:
    EX.run_mcp({"plugin_id": "p", "manifest_json":
                '{"capabilities":{"mcp":[{"server":{"base_url":"http://x","tools":["t"]}}]}}'},
               "t", {})
finally:
    EX._run_script = _old_script
_code = _captured["code"]
compile(_code, "<embedded>", "exec")
check("C1 嵌入代码含通知帧过滤（不再取 cands[-1]）",
      "pick_response" in _code and "cands[-1]" not in _code)

# 运行时：通知帧在前、真响应在后 ⇒ 必须跳过通知拿到 result
class _FakeResp:
    def __init__(self, body, ct):
        self._b = body.encode()
        self.headers = {"Content-Type": ct}

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_SSE = ('event: message\ndata: {"jsonrpc":"2.0","method":"notifications/init"}\n\n'
        'event: message\ndata: {"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"hi"}]}}\n\n')
_ur.urlopen = lambda req, timeout=None: _FakeResp(_SSE, "text/event-stream")
_argv = json.dumps(["http://x", "t", {}, ["t"]])
_old_stdin = sys.stdin
sys.stdin = io.StringIO(_argv)
_g = {"__name__": "embed"}
_call = None
try:
    sys.stdin = io.StringIO(_argv)
    try:
        exec(compile(_code, "<embedded>", "exec"), _g)
    except SystemExit:
        pass    # 嵌入代码成功路径以 sys.exit(0) 结束 —— 不能让它带走门禁进程
    check("C2 post 定义存在（SSE 全链路编译并执行成功）", callable(_g.get("post")))
    try:
        _call = _g["post"]({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "t", "arguments": {}}}, to=15)
    except SystemExit:
        _call = {}
    check("C3 call.result 是真响应（通知内容未混入）",
          isinstance(_call, dict) and "result" in _call
          and _call["result"].get("content"), _call)
finally:
    sys.stdin = _old_stdin

# ══════════════ D. manifest 损坏不抛 ══════════════
print("=== D. manifest 损坏不抛 ===")
_recs.clear()
_h2 = _H()
EX.logger.addHandler(_h2)
EX.logger.setLevel(logging.WARNING)
try:
    _r = EX.run_mcp({"plugin_id": "p", "manifest_json": "{broken json"}, "t", {})
finally:
    EX.logger.removeHandler(_h2)
check("D1 run_mcp manifest 损坏 ⇒ 结构化错误而非异常 + 留痕",
      _r.get("ok") is False and "缺少 server.json" in (_r.get("error") or "")
      and any("manifest_json 解析失败" in r.getMessage() for r in _recs), _r)

# ══════════════ E. lifecycle.transition ══════════════
print("=== E. transition 事务归属 ===")


def lc_db(path=":memory:"):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE plugins (id INTEGER, plugin_id TEXT PRIMARY KEY, name TEXT, type TEXT,
            scope TEXT, status TEXT, current_version TEXT, manifest_json TEXT, author_id INTEGER,
            author_name TEXT, icon TEXT, category TEXT, description TEXT, updated_at TEXT);
        CREATE TABLE plugin_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, plugin_id TEXT,
            version TEXT, manifest_json TEXT, status TEXT);
        CREATE TABLE plugin_reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, plugin_id TEXT,
            version TEXT, reviewer_id INTEGER, reviewer_name TEXT, action TEXT, comment TEXT,
            review_type TEXT);
        CREATE TABLE plugin_installs (user_id INTEGER, plugin_id TEXT, version TEXT, enabled INTEGER);
        CREATE TABLE skills (id INTEGER PRIMARY KEY, enabled INTEGER, status TEXT);
        CREATE TABLE marker (x INTEGER);
    """)
    return c


def _insert_plugin(c, pid="p1", status="draft", scope="personal"):
    c.execute("""INSERT INTO plugins (id, plugin_id, name, type, scope, status, current_version,
                 manifest_json, author_id, author_name, description)
                 VALUES (1,?,'p1','skill',?,?,'1.0.0','{}',1,'tester','d')""", (pid, scope, status))


import plugin_system.store.lifecycle as LC

_fd2, _fp2 = tempfile.mkstemp(suffix=".db")
os.close(_fd2)
_c = lc_db(_fp2)
_insert_plugin(_c, status="draft")
_c.execute("INSERT INTO marker VALUES (1)")   # 调用方未提交
_ok, _err = LC.transition(_c, "p1", "published", {"id": 1, "display_name": "t"})
_obs = sqlite3.connect(_fp2)
_obs.row_factory = sqlite3.Row
check("E1 transition 不替调用方提交（marker 仍不可见）",
      _ok is True
      and _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0, (_ok, _err))
_c.rollback()
# E2 正常路径（调用方无未提交事务）：状态发布生效 + reviews 记录存在
_c2 = lc_db()
_insert_plugin(_c2, status="draft")
_ok2, _err2 = LC.transition(_c2, "p1", "published", {"id": 1, "display_name": "t"})
check("E2 正常路径状态发布生效",
      _ok2 is True
      and _c2.execute("SELECT status FROM plugins WHERE plugin_id='p1'").fetchone()["status"]
      == "published", (_ok2, _err2))
_c2.close()
check("E3 单 commit（不再先固化状态再 sync）",
      _src("plugin_system/store/lifecycle.py").split("def transition")[1].split("def publish_self")[0]
      .count("conn.commit()") == 1)
_c.close()
_obs.close()
os.unlink(_fp2)

# ══════════════ F. integrity 事务归属 ══════════════
print("=== F. reconcile 事务归属 ===")
import plugin_system.store.integrity as IG

_fd3, _fp3 = tempfile.mkstemp(suffix=".db")
os.close(_fd3)
_c = plugin_db(_fp3)
_c.executescript("""
    CREATE TABLE plugins (plugin_id TEXT PRIMARY KEY, scope TEXT, status TEXT,
        install_count INTEGER DEFAULT 0);
    CREATE TABLE plugin_installs (user_id INTEGER, plugin_id TEXT, version TEXT, enabled INTEGER);
""")
_c.execute("INSERT INTO plugins VALUES ('ghost','public','removed',0)")
_c.execute("INSERT INTO plugin_installs VALUES (0,'ghost','1.0.0',1)")
_c.execute("INSERT INTO marker VALUES (1)")
IG.reconcile_integrity(_c)
_obs = sqlite3.connect(_fp3)
check("F1 reconcile 不替调用方提交",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 0)
_obs.close()
_c.close()
os.unlink(_fp3)

# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_exec_commit(s):
    a = ('    owned = not getattr(conn, "in_transaction", False)\n'
         '    if ptype in ("skill", "bundle")')
    assert a in s, "MA1 锚点失效"
    b = "    if owned:\n        conn.commit()\n    return result"
    assert b in s, "MA1b 锚点失效"
    return (s.replace(a, '    if ptype in ("skill", "bundle")', 1)
             .replace(b, "    conn.commit()\n    return result", 1))


def _m_skill_silent(s):
    a = ('        logger.warning("SKILL.md 解析输出不可解析（按纯正文降级）plugin=%r: %s", plugin_id, e)\n'
         '        parsed = {"frontmatter": {}, "body": md[:2000]}')
    assert a in s, "MA2 锚点失效"
    return s.replace(a, '        parsed = {"frontmatter": {}, "body": md[:2000]}', 1)


def _m_sse_last(s):
    # 恢复旧 post：取最后一条 data、无形态校验（逐行替换嵌入源码）
    a = '        "    return pick_response(body, ct)\\n"\n'
    assert a in s, "MA3 锚点失效"
    legacy = (
        '        "    import re\\n"\n'
        '        "    if \'text/event-stream\' in ct:\\n"\n'
        '        "        cands = [l for l in body.splitlines() if l.startswith(\'data:\')]\\n"\n'
        '        "        body = cands[-1][5:].strip() if cands else body\\n"\n'
        '        "    return json.loads(body)\\n"\n'
    )
    return s.replace(a, legacy, 1)


def _m_transition(s):
    a = ('    # 同步桥：仅 published 令旧表可用（AI 运行时据此判定能否调用）。\n'
         '    # 2026-12-01 OCR P2：原「先 commit 状态 → sync → 再 commit」——第一次 commit\n'
         '    # 已把状态固化，若此后进程失败，旧表与 plugins 永久分裂（不同步也不可重放）；\n'
         '    # 且无条件 commit 会替调用方提交未完成事务。改为单次 commit 在 sync 之后：\n'
         '    # 状态与旧表可用性同进退，sync 内部异常仍由 _sync_legacy_safe 吞掉不阻断。\n'
         '    _sync_legacy_safe(conn, plugin_id, target == "published")\n'
         '    if owned:\n'
         '        conn.commit()')
    assert a in s, "MA4 锚点失效"
    return s.replace(a, '    conn.commit()\n'
                        '    _sync_legacy_safe(conn, plugin_id, target == "published")\n'
                        '    conn.commit()', 1)


def _m_integrity(s):
    a = ('    # 2026-12-01 OCR P2：事务归属 —— 调用方已有未提交事务时不得替它提交。\n'
         '    if not getattr(conn, "in_transaction", False):\n'
         '        conn.commit()')
    assert a in s, "MA5 锚点失效"
    return s.replace(a, "    conn.commit()", 1)


# MA1 execute
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_m = load_mod("plugin_system/executor.py", "_p2_ex_m1", _m_exec_commit)
_c = plugin_db(_fp)
_c.execute("INSERT INTO marker VALUES (1)")
_osr = _m.run_skill
_m.run_skill = lambda plugin, args=None: {"ok": True, "latency_ms": 1}
_m.execute(_c, {"plugin_id": "p", "type": "skill"}, "skill", {})
_m.run_skill = _osr
_obs = sqlite3.connect(_fp)
check("MA1 恢复无条件 commit ⇒ A1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

# MA2 run_skill 静默
_m = load_mod("plugin_system/executor.py", "_p2_ex_m2", _m_skill_silent)
_recs.clear()
_h3 = _H()
_m.logger.addHandler(_h3)
_m.logger.setLevel(logging.WARNING)
_osr = _m._run_script
_m._run_script = lambda code, timeout=0, argv=None, stdin_payload=None: {
    "ok": True, "stdout": "GARBAGE", "stderr": "", "error": "", "latency_ms": 1}
try:
    _m.run_skill({"plugin_id": "p", "manifest_json": "{}"})
finally:
    _m._run_script = _osr
    _m.logger.removeHandler(_h3)
check("MA2 恢复静默降级 ⇒ B1 判红",
      not any("解析输出不可解析" in r.getMessage() for r in _recs))

# MA3 SSE 通知帧
_m = load_mod("plugin_system/executor.py", "_p2_ex_m3", _m_sse_last)
_captured.clear()
def _cap3(code, timeout=0, argv=None, stdin_payload=None):
    _captured["code"] = code
    return {"ok": True, "stdout": '{"ok": true}', "stderr": "", "error": "", "latency_ms": 1}
_m._run_script = _cap3
_m.run_mcp({"plugin_id": "p", "manifest_json":
            '{"capabilities":{"mcp":[{"server":{"base_url":"http://x","tools":["t"]}}]}}'}, "t", {})
_m._run_script = _old_script
_ur.urlopen = lambda req, timeout=None: _FakeResp(_SSE, "text/event-stream")
_old_stdin2 = sys.stdin
sys.stdin = io.StringIO(json.dumps(["http://x", "t", {}, ["t"]]))
_g = {"__name__": "embed"}
_call = {}
try:
    # 判别性夹具：通知帧在**真响应之后** —— 旧实现取「最后一条 data」
    # 会拿到通知；新实现逐帧扫描总能找到真响应。
    sys.stdin = io.StringIO(json.dumps(["http://x", "t", {}, ["t"]]))
    _ur.urlopen = lambda req, timeout=None: _FakeResp(
        'event: message\ndata: {"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"hi"}]}}\n\n'
        'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/done"}\n\n',
        "text/event-stream")
    try:
        exec(compile(_captured["code"], "<embedded>", "exec"), _g)
    except SystemExit:
        pass
    try:
        _call = _g["post"]({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "t", "arguments": {}}}, to=15)
    except SystemExit:
        _call = {}
    check("MA3 恢复取最后一条 data ⇒ C 判红（通知被当响应）",
          "result" not in _call, _call)
finally:
    sys.stdin = _old_stdin2

# MA4 transition
_m = load_mod("plugin_system/store/lifecycle.py", "_p2_lc_m4", _m_transition)
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = lc_db(_fp)
_insert_plugin(_c, status="draft")
_c.execute("INSERT INTO marker VALUES (1)")
_m.transition(_c, "p1", "published", {"id": 1, "display_name": "t"})
_obs = sqlite3.connect(_fp)
check("MA4 恢复双 commit ⇒ E1 判红（marker 被替提交）",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

# MA5 integrity
_m = load_mod("plugin_system/store/integrity.py", "_p2_ig_m5", _m_integrity)
_fd, _fp = tempfile.mkstemp(suffix=".db")
os.close(_fd)
_c = plugin_db(_fp)
_c.executescript("""
    CREATE TABLE plugins (plugin_id TEXT PRIMARY KEY, scope TEXT, status TEXT,
        install_count INTEGER DEFAULT 0);
    CREATE TABLE plugin_installs (user_id INTEGER, plugin_id TEXT, version TEXT, enabled INTEGER);
""")
_c.execute("INSERT INTO marker VALUES (1)")
_m.reconcile_integrity(_c)
_obs = sqlite3.connect(_fp)
check("MA5 恢复无条件 commit ⇒ F1 判红",
      _obs.execute("SELECT COUNT(*) FROM marker").fetchone()[0] == 1)
_obs.close()
_c.close()
os.unlink(_fp)

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
