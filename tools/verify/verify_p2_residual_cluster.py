#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_residual_cluster.py — OCR P2 第九批：图库 IRI / 出站回退 / 熔断时钟 / 权限真源。

覆盖（均为前八批未处理的 medium，不与 critical/high 重复）：
  A  图库删除 IRI 口径：Pyoxigraph / Fuseki / Mock 三后端按名删除必须与写入侧
     `ent_uri()` 同一口径（loc_key 归一 + percent-encode）；中文/含标点名称此前恒删 0。
  B  出站 API 失败回退：异常返回 None 且留 warning；「已配置但返回空结果」也只降级，
     `web_search` 仅在 ok=True 时短路，失败原因并入错误清单后继续免费链。
  C  熔断时钟：deadline 算术用 `time.monotonic()`（墙钟校时可让 OPEN 窗口提前/延后），
     假时钟状态机仍按原语义工作。
  D  插件授权可见性：管理员判定走 `base.is_admin` 真源（原内联判据漏掉 ai_studio:publish）。

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import logging
import os
import sqlite3
import sys
import time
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


CN_NAME = "热管理 A/B 分系统"     # 含中文 + 空格 + 斜杠：loc_key 归一后与裸名明显不同
ASCII_NAME = "PROBE-DEL-9"


# ══════════════ A. 图库删除 IRI 口径 ══════════════
print("=== A. 删除前缀与写入侧同口径 ===")
import adapters.graph_db as GD

_expected_prefix = GD.ent_uri(CN_NAME)
check("A0 ent_uri 已含归一与编码（不是裸名）",
      _expected_prefix.startswith(GD.NS_ENT)
      and "%E7%83%AD" in _expected_prefix and " " not in _expected_prefix,
      _expected_prefix)

w = GD.PyoxigraphWriter(use_memory=True)
w.write_triples([{"s": CN_NAME, "p": "attr", "o_value": "v"}], graph="dev")
_q_all = 'SELECT ?s ?p ?o WHERE { GRAPH ?g { ?s ?p ?o } }'
_before = len(w.query_sparql(_q_all, limit=1000))
_res = w.delete_subjects([CN_NAME], graph="dev")
_after = len(w.query_sparql(_q_all, limit=1000))
check("A1 Pyoxigraph 中文/标点名称按名删除命中",
      _res["deleted"] > 0 and _after < _before,
      "before=%d after=%d res=%s" % (_before, _after, _res))
w.write_triples([{"s": ASCII_NAME, "p": "attr", "o_value": "v"}], graph="dev")
_res2 = w.delete_subjects([GD.ent_uri(ASCII_NAME)], graph="dev")
check("A2 完整 IRI 精确删除仍有效", _res2["deleted"] > 0, _res2)
w.close()

# 端点仅是构造参数：query_sparql 被捕获桩替换，不会真的联网。
# 用 example.invalid 而非回环地址，避免 G8 把它误判成 CI 外部依赖。
_fw = GD.FusekiWriter(endpoint="http://example.invalid/sparql")
_captured = []


def _capture(query, limit=50):
    _captured.append(query)
    return []


_fw.query_sparql = _capture
_fw.delete_subjects([CN_NAME], graph="dev")
_q = _captured[0] if _captured else ""
check("A3 Fuseki 删除过滤使用编码后的 ent_uri 前缀",
      GD._iri_encode(_expected_prefix) in _q and CN_NAME not in _q, _q[:200])

_mw = GD.MockWriter()
_mw.write_triples([{"s": CN_NAME, "p": "attr", "o_value": "v"},
                   {"s": ASCII_NAME, "p": "attr", "o_value": "v"}], graph="dev")
_mres = _mw.delete_subjects([CN_NAME], graph="dev")
check("A4 MockWriter 按名删除与写入侧 ent_uri 对齐",
      _mres["deleted"] == 1 and len(_mw._data) == 1, (_mres, _mw._data))
_mw.delete_subjects([ASCII_NAME], graph="dev")
check("A5 MockWriter 全部删除后无残留", not _mw._data, _mw._data)


# ══════════════ B. 出站 API 失败回退 ══════════════
print("=== B. API 抖动不短路免费搜索链 ===")
import adapters.web_tools as WT
from core import config as _cfg

_old_cfg_get, _old_open, _old_resolved = _cfg.get, WT._OPENER.open, WT._check_resolved
_logs = []
_log = logging.getLogger("mbse.web_tools")
_old_propagate = _log.propagate
_h = logging.Handler()
_h.emit = lambda rec: _logs.append(rec)
_log.addHandler(_h)
_log.propagate = False
_cfg.get = lambda section, key, default=None: ("tavily" if key == "provider" else "fake-key")
WT._check_resolved = lambda url: None


class _Boom:
    def open(self, *a, **k):
        raise OSError("api timeout")


WT._OPENER = _Boom()
try:
    _api_none = WT._api_search("test", 3)
finally:
    WT._OPENER = _old_open
    _cfg.get = _old_cfg_get
    WT._check_resolved = _old_resolved
    _log.removeHandler(_h)
    _log.propagate = _old_propagate
check("B1 API 异常返回 None（而不是 false 结果）", _api_none is None, _api_none)
check("B1b API 异常有 warning 留痕（可归因）",
      any("回落免费搜索链" in r.getMessage() for r in _logs), [r.getMessage() for r in _logs])

_old_api, _old_engines, _old_get, _old_auth = (
    WT._api_search, WT._engines, WT._get, WT._authentic)
WT._api_search = lambda q, l: {"ok": False, "result": "tavily API 返回空结果"}
WT._engines = lambda q, l: [("fake-cn", "http://x/", lambda html, lim:
                             [{"title": "t", "url": "http://x/1", "snippet": "s"}])]
WT._get = lambda url, check_whitelist=True: "<html>fake</html>"
WT._authentic = lambda items, q: True
_old_sleep = time.sleep
time.sleep = lambda n: None
try:
    _fallback = WT.web_search({"query": "test"})
finally:
    time.sleep = _old_sleep
    WT._api_search, WT._engines, WT._get, WT._authentic = (
        _old_api, _old_engines, _old_get, _old_auth)
check("B2 API 空结果不短路免费引擎链",
      _fallback["ok"] is True and "fake-cn" in _fallback["result"], _fallback)

WT._api_search = lambda q, l: {"ok": True, "result": "[tavily api · 1 条结果]"}
WT._get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应走免费链"))
try:
    _short = WT.web_search({"query": "test"})
finally:
    WT._api_search, WT._get = _old_api, _old_get
check("B3 API 成功仍短路（保真口径不变）",
      _short.get("ok") is True and "tavily api" in _short.get("result", ""), _short)


# ══════════════ C. 熔断单调钟 ══════════════
print("=== C. 熔断 deadline 用单调钟 ===")
import llm.circuit_breaker as CB

_orig_mono = CB.time.monotonic
CB.time.monotonic = lambda: 987654.25
try:
    _t_value = CB.CircuitBreaker("probe-clock")._t()
finally:
    CB.time.monotonic = _orig_mono
check("C1 _t() 取 time.monotonic（墙钟调整不影响窗口）",
      _t_value == 987654.25, _t_value)

_clock = [1.0]   # 不能从 0 起：opened_at=0.0 在现有状态机里是 falsy，夹具会假失败


class _FakeClockBreaker(CB.CircuitBreaker):
    def _t(self):
        return _clock[0]


_cb = _FakeClockBreaker("g", fail_threshold=2, reset_sec=10.0,
                        min_reset_sec=0.1, probe_timeout_sec=5.0)
_cb.record_failure("p", "down")
_cb.record_failure("p", "down")
check("C2 失败达阈值后 OPEN（假时钟状态机不回退）",
      _cb.allow("p")[0] is False)
_clock[0] = 11.0
_ok, _reason = _cb.allow("p")
check("C3 封锁期后 HALF_OPEN 只放一个探针",
      _ok is True and _reason == "half_open_probe", (_ok, _reason))
check("C4 第二个请求被挡（同一探针在飞）", _cb.allow("p")[0] is False)
_gen = _cb.status("p")["p"]["probe_gen"]
_cb.record_success("p", _gen)
check("C5 正确代次成功 ⇒ CLOSED",
      _cb.status("p")["p"]["phase"] == "closed", _cb.status("p"))


# ══════════════ D. 插件授权可见性管理员真源 ══════════════
print("=== D. grant_visible 用 base.is_admin ===")
import plugin_system.store.queries as Q

_conn = sqlite3.connect(":memory:")
_conn.row_factory = sqlite3.Row
_conn.execute("CREATE TABLE plugin_grants (plugin_id TEXT, target_type TEXT, target_id TEXT)")
_conn.execute("INSERT INTO plugin_grants VALUES ('p1', 'role', 'r1')")


def _user(perms, role="other", dept="d"):
    return {"id": 1, "permissions": perms, "role_name": role, "department": dept}


_publisher = _user({"ai_studio": ["publish"]})
_plain = _user({})
_super = _user({"admin": ["ops_manage"]})
check("D1 内容级管理员（ai_studio:publish）可见受限授权",
      Q.grant_visible(_conn, "p1", _publisher) is True)
check("D2 普通角色不可见受限授权",
      Q.grant_visible(_conn, "p1", _plain) is False)
check("D3 超级管理员可见受限授权",
      Q.grant_visible(_conn, "p1", _super) is True)
check("D4 角色/部门命中仍放行",
      Q.grant_visible(_conn, "p1", _user({}, role="r1")) is True
      and Q.grant_visible(_conn, "p1", _user({}, dept="d")) is False)
_conn.execute("INSERT INTO plugin_grants VALUES ('p2', 'all', '')")
check("D5 target_type=all 恒可见",
      Q.grant_visible(_conn, "p2", _plain) is True)


# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_graph_pyx(s):
    old = "                prefix = ent_uri(s)\n"
    assert s.count(old) == 2, "MA1 锚点失效（应命中 Pyoxigraph + Fuseki 两处）"
    return s.replace(old, "                prefix = NS_ENT + loc_key(s)\n", 1)


def _m_graph_mock(s):
    old = """        targets = {str(s) if str(s).startswith(NS_ENT) else ent_uri(s)
                   for s in subjects}
"""
    assert s.count(old) == 1, "MA2 锚点失效"
    return s.replace(old, """        targets = {str(s) for s in subjects}
""")


def _m_api_caller(s):
    old = """    if _api is not None and _api.get("ok") is True:
"""
    assert s.count(old) == 1, "MA3 锚点失效"
    return s.replace(old, """    if _api is not None:
""")


def _m_clock(s):
    old = "        return time.monotonic()\n"
    assert s.count(old) == 1, "MA4 锚点失效"
    return s.replace(old, "        return time.time()\n")


def _m_perm(s):
    old = """    # 2026-12-01 OCR P2：管理员放行必须走 `base.is_admin` 真源 —— 原内联
    # `bool(permissions["admin"])` 比真源窄（ai_studio:publish 的创作者按真源
    # 是内容级管理员，这里却看不见受限授权条目，与其可编辑/可删除矛盾）。
    _adm = is_admin(user)
"""
    assert s.count(old) == 1, "MA5 锚点失效（grant_visible 内唯一）"
    return s.replace(old, """    # 变异：恢复内联口径（漏掉 ai_studio:publish 内容级管理员）
    _adm = bool((user or {}).get("permissions")
                and (user["permissions"].get("admin")))
""")


# MA1 图库：恢复未编码裸前缀 ⇒ 中文按名删除重新失效
_mg = load_mod("adapters/graph_db.py", "_p2_b9_gd_m1", _m_graph_pyx)
_mw2 = _mg.PyoxigraphWriter(use_memory=True)
_mw2.write_triples([{"s": CN_NAME, "p": "attr", "o_value": "v"}], graph="dev")
_mres2 = _mw2.delete_subjects([CN_NAME], graph="dev")
check("MA1 恢复裸 loc_key 前缀 ⇒ A1 判红",
      _mres2["deleted"] == 0, _mres2)
_mw2.close()

# MA2 Mock 恢复裸名称比较
_mg2 = load_mod("adapters/graph_db.py", "_p2_b9_gd_m2", _m_graph_mock)
_mmock = _mg2.MockWriter()
_mmock.write_triples([{"s": CN_NAME, "p": "attr", "o_value": "v"}], graph="dev")
check("MA2 Mock 恢复裸名比较 ⇒ A4 判红",
      _mmock.delete_subjects([CN_NAME], graph="dev")["deleted"] == 0)

# MA3 API 调用方恢复「非 None 即短路」
_mw = load_mod("adapters/web_tools.py", "_p2_b9_wt_m3", _m_api_caller)
_mw._api_search = lambda q, l: {"ok": False, "result": "tavily API 返回空结果"}
_mw._engines = lambda q, l: [("fake-cn", "http://x/", lambda html, lim: [{"title": "t"}])]
_mw._get = lambda *a, **k: "<html>fake</html>"
_mw._authentic = lambda items, q: True
_old_sleep = time.sleep
time.sleep = lambda n: None
try:
    _mut_fallback = _mw.web_search({"query": "test"})
finally:
    time.sleep = _old_sleep
check("MA3 恢复非 None 即返回 ⇒ B2 判红",
      _mut_fallback.get("ok") is False, _mut_fallback)

# MA4 恢复墙钟
_mcb = load_mod("llm/circuit_breaker.py", "_p2_b9_cb_m4", _m_clock)
_orig_mono = _mcb.time.monotonic
_mcb.time.monotonic = lambda: 987654.25
try:
    _mut_t = _mcb.CircuitBreaker("m")._t()
finally:
    _mcb.time.monotonic = _orig_mono
check("MA4 恢复 time.time ⇒ C1 判红", _mut_t != 987654.25, _mut_t)

# MA5 恢复内联管理员判据
_mq = load_mod("plugin_system/store/queries.py", "_p2_b9_q_m5", _m_perm)
check("MA5 恢复内联判据 ⇒ D1 判红",
      _mq.grant_visible(_conn, "p1", _publisher) is False)


def _m_api_exc(s):
    old = '''        logging.getLogger("mbse.web_tools").warning(
            "%s API 调用失败（回落免费搜索链）: %s: %s",
            provider, type(e).__name__, str(e)[:120])
        return None
'''
    assert s.count(old) == 1, "MA6 锚点失效"
    return s.replace(old, '''        return {"ok": False, "result": f"{provider} API 调用失败"}
''')


_mw6 = load_mod("adapters/web_tools.py", "_p2_b9_wt_m6", _m_api_exc)
_logs6 = []
_h6 = logging.Handler()
_h6.emit = lambda rec: _logs6.append(rec)
_log.addHandler(_h6)
_log.propagate = False
_cfg.get = lambda section, key, default=None: ("tavily" if key == "provider" else "fake-key")
_mw6._check_resolved = lambda url: None
_mw6._OPENER = _Boom()
try:
    _mut_api = _mw6._api_search("test", 3)
finally:
    _mw6._OPENER = _old_open
    _cfg.get = _old_cfg_get
    _log.removeHandler(_h6)
    _log.propagate = _old_propagate
check("MA6 恢复 false 结果且无留痕 ⇒ B1/B1b 判红",
      _mut_api is not None and not _logs6, (_mut_api, _logs6))

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
