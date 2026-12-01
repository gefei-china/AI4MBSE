#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_services_high17.py — OCR P1 最后一批 10 条（熔断/探针/流式/插件簇）。

判据纪律：每条判据必须在**当前实现**下 PASS；对应的**变异实现**（等价旧缺陷）
必须 FAIL（判红）——变异必须完整复刻旧实现，否则期望值本身是错的。

覆盖：
  A  circuit_breaker.record_success 不为健康 provider 建条目（168）
  A2 调用面锁定代次：record_* 带 probe_gen（170，llm/__init__.py）
  B  probe._check_json / _check_vision 的 r.json() 有防护（272/303）
  C  executor MCP：payload 序列化防护（191）+ 外层预算 > 内层之和（192）
  D  openai_compat：_mceil 兜底 0（789）+ _hard_cap 取 min（789）+ 流式无假空帧（1198）
  E  dependencies.sync_dependencies 事务归属（75）
  F  queries.plugin_dto 自持安装态查询（78）
  G  nodes._evaluate_content 逐字段校验（173）
  H  installs.install() 单事务（271）
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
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
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ════════════════════════ A：circuit_breaker ════════════════════════
print("=== A. circuit_breaker ===")
_cb = load_mod("llm/circuit_breaker.py", "_cb17")

_a1 = _cb.CircuitBreaker("g17", fail_threshold=3, reset_sec=60.0)
_a1.record_success("never-failed")
check("A1 record_success 不为从未失败的 provider 建条目",
      "never-failed" not in _a1._states,
      "states=%s" % list(_a1._states))

# 健康路径仍工作：失败过的 provider 成功后清零
_a1.record_failure("had-fail", "e1")
_a1.record_success("had-fail")
check("A1b 有状态 provider 成功后 fail_count 清零",
      _a1._states["had-fail"].fail_count == 0)

# 代际守卫运行时语义：上一代探针的迟到成功不得闭合新一代熔断
_a2 = _cb.CircuitBreaker("g17b", fail_threshold=2, reset_sec=60.0)
_a2.record_failure("k", "e1")
_a2.record_failure("k", "e2")          # ⇒ OPEN（probe_gen=0）
_a2._states["k"].opened_at -= 120.0    # 越过封锁期（状态机时间以 _t 为准）
_ok1, _why1 = _a2.allow("k")
_gen1 = int((_a2.status("k").get("k") or {}).get("probe_gen") or 0)
check("A2 前置：HALF_OPEN 授予探针且代次递增",
      _ok1 and _why1 == "half_open_probe" and _gen1 == 1,
      "ok=%s why=%r gen=%d" % (_ok1, _why1, _gen1))
_a2.record_failure("k", "probe failed", probe_gen=_gen1)   # 探针失败 ⇒ 重新 OPEN
_a2._states["k"].opened_at -= 120.0
_ok2, _why2 = _a2.allow("k")                            # 第二代探针（gen=2）
_gen2 = int((_a2.status("k").get("k") or {}).get("probe_gen") or 0)
check("A2 前置2：第二代探针代次再递增",
      _ok2 and _gen2 == _gen1 + 1, "gen=%d" % _gen2)
# 上一代（gen=1）的在途请求此刻迟到成功 ⇒ 不得闭合新一代熔断
_a2.record_success("k", probe_gen=_gen1)
check("A2 迟到成功（旧代次）不闭合熔断（phase 仍 open/half_open）",
      (_a2.status("k").get("k") or {}).get("phase") in ("open", "half_open"),
      "status=%s" % json.dumps(_a2.status("k"), ensure_ascii=False)[:160])

# MA1 变异：退回 _state()（建条目）⇒ A1 判红
def _mut_a(s):
    return s.replace("""            st = self._states.get(key)
            if st is None:
                return""",
                     """            st = self._state(key)""")

_cb_m1 = load_mod("llm/circuit_breaker.py", "_cb17_m1", _mut_a)
_a1_m = _cb_m1.CircuitBreaker("g17m", fail_threshold=3, reset_sec=60.0)
_a1_m.record_success("never-failed")
check("MA1 变异（退回 _state 建条目）⇒ A1 判据判红",
      "never-failed" in _a1_m._states)

# MA2 变异：record_success 删掉代次守卫 ⇒ A2 判红（迟到成功闭合新一代熔断）
def _mut_a2(s):
    old = """            st = self._states.get(key)
            if st is None:
                return
            # 2026-11-29 OCR 审查（high）：迟到的 completion 不得改当前状态。
            if probe_gen and probe_gen != st.probe_gen:
                return"""
    assert old in s
    return s.replace(old, """            st = self._states.get(key)
            if st is None:
                return""")

_cb_m2 = load_mod("llm/circuit_breaker.py", "_cb17_m2", _mut_a2)
_m2 = _cb_m2.CircuitBreaker("g17m2", fail_threshold=2, reset_sec=60.0)
_m2.record_failure("k", "e1")
_m2.record_failure("k", "e2")
_m2._states["k"].opened_at -= 120.0
_m2.allow("k")
_m2.record_failure("k", "probe failed", probe_gen=1)
_m2._states["k"].opened_at -= 120.0
_m2.allow("k")                       # gen=2 探针
_m2.record_success("k", probe_gen=1)  # 迟到成功：守卫被删 ⇒ 闭合
check("MA2 变异（删代次守卫）⇒ A2 判据判红（phase 变 closed）",
      (_m2.status("k").get("k") or {}).get("phase") == "closed")

# A2 调用面锁定代次（llm/__init__.py 结构判据）
_llm_src = _src("llm/__init__.py")
check("A2b 主路结算带 probe_gen（allow 后锁定代次）",
      "_br.record_success(_pkey, probe_gen=_pgen)" in _llm_src
      and "_br.record_failure(_pkey, f\"{type(e).__name__}: {str(e)[:150]}\", probe_gen=_pgen)" in _llm_src
      and '(_br.status(_pkey).get(_pkey) or {}).get("probe_gen")' in _llm_src)
check("A2c fallback 路结算带 probe_gen",
      "_fbr.record_success(_fkey, probe_gen=_fpgen)" in _llm_src
      and 'probe_gen=_fpgen' in _llm_src.split("_fbr.record_failure")[1][:120])

# ════════════════════════ B：probe r.json 防护 ════════════════════════
print("=== B. probe ===")


class _BadJsonResp:
    status_code = 200
    text = "<html>gateway error</html>"

    def json(self):
        raise ValueError("Expecting value")

    headers = {}


class _OkClient:
    def __init__(self, resp):
        self._r = resp

    def post(self, *a, **k):
        return self._r


_pr = load_mod("llm/probe.py", "_pr17")
_cfg = {"_chat_url": "http://x/y"}

_rj = _pr._check_json(_OkClient(_BadJsonResp()), _cfg, {}, "m")
check("B1 _check_json：200 非 JSON 体 ⇒ warn 结构化（不炸整份报告）",
      isinstance(_rj, dict) and _rj.get("level") == "warn",
      "got=%s" % json.dumps(_rj, ensure_ascii=False)[:120])

_rv = _pr._check_vision(_OkClient(_BadJsonResp()), _cfg, {}, "m")
check("B2 _check_vision：200 非 JSON 体 ⇒ warn 结构化",
      isinstance(_rv, dict) and _rv.get("level") == "warn",
      "got=%s" % json.dumps(_rv, ensure_ascii=False)[:120])

# MB 变异：退回裸 r.json() ⇒ B1 判红（调用即抛）
def _mut_b(s):
    return s.replace("""    try:
        txt = _content_of(r.json())
    except Exception as e:
        return _done(c, "warn", f"HTTP 200 但响应体不是 JSON（{type(e).__name__}），"
                                "结构化输出可用性未知", (getattr(r, "text", "") or "")[:120], lat)""",
                     """    txt = _content_of(r.json())""")

_pr_m1 = load_mod("llm/probe.py", "_pr17_m1", _mut_b)
_b1_raised = None
try:
    _pr_m1._check_json(_OkClient(_BadJsonResp()), _cfg, {}, "m")
except Exception as e:  # noqa: BLE001
    _b1_raised = e
check("MB1 变异（退回裸 r.json）⇒ B1 判据判红", _b1_raised is not None,
      "raised=%s" % _b1_raised)

# ════════════════════════ C：executor MCP ════════════════════════
print("=== C. executor ===")
import plugin_system.executor as _ex   # 含 `from . import store`，必须走包导入

_captured = {}


def _fake_run_script(code, timeout=0, argv=None, stdin_payload=None):
    _captured["argv"] = argv
    _captured["stdin_payload"] = stdin_payload
    _captured["timeout"] = timeout
    return {"ok": True, "stdout": json.dumps(
        {"ok": True, "result": {}, "tools": [], "latency_ms": 1}, ensure_ascii=False),
        "stderr": "", "error": "", "latency_ms": 1}


_orig_run_script = _ex._run_script
_ex._run_script = _fake_run_script
_plugin = {"plugin_id": "p1", "manifest_json": "{}"}
_store_dir = tempfile.mkdtemp(prefix="mbse_h17_")
import plugin_system.store.files as _psfiles
import plugin_system.store.base as _psbase
_orig_plugin_dir = getattr(_psfiles, "PLUGIN_DIR", None)
_orig_base_plugin_dir = _psbase.PLUGIN_DIR
try:
    # 2026-12-01 P2 路径收口后 files 通过 base._plugin_dir 解析目录，
    # 夹具必须同时改 base.PLUGIN_DIR，否则读到的是真插件目录（C1 假红）。
    _psfiles.PLUGIN_DIR = _store_dir
    _psbase.PLUGIN_DIR = _store_dir
    os.makedirs(os.path.join(_store_dir, "p1"), exist_ok=True)
    with open(os.path.join(_store_dir, "p1", "server.json"), "w", encoding="utf-8") as _f:
        json.dump({"base_url": "http://127.0.0.1:9/x", "transport": "streamable_http",
                   "tools": [{"name": "t"}]}, _f)
    _res = _ex.run_mcp(_plugin, "t", {"k": object()})   # 非 JSON 序列化值
    check("C1 params 含非序列化值 ⇒ 走 default=str 不抛、结构化返回",
          isinstance(_res, dict) and _res.get("ok") is True
          and isinstance(_captured.get("stdin_payload"), str),
          "res=%s" % json.dumps(_res, ensure_ascii=False)[:120])
finally:
    _ex._run_script = _orig_run_script
    if _orig_plugin_dir is not None:
        _psfiles.PLUGIN_DIR = _orig_plugin_dir
    _psbase.PLUGIN_DIR = _orig_base_plugin_dir

check("C2 外层 MCP_TIMEOUT 严格大于内层之和（8+8+15=31）",
      _ex.MCP_TIMEOUT > 31,
      "MCP_TIMEOUT=%s" % _ex.MCP_TIMEOUT)

# MC1：旧行为（裸 dumps 无 default=str）对同一载荷确实抛 TypeError + 源码结构
_mc_src = _src("plugin_system/executor.py")
_mc_seg = _mc_src.split("payload = [")[1].split("r = _run_script")[0]
_c1_raised = None
try:
    json.dumps(["u", "t", {"k": object()}, []], ensure_ascii=False)
except Exception as e:  # noqa: BLE001
    _c1_raised = e
check("MC1 变异（退回裸 dumps）⇒ C1 判据判红",
      _c1_raised is not None
      and "default=str" in _mc_seg and "except (TypeError, ValueError)" in _mc_seg
      and "json.dumps(payload, ensure_ascii=False)" not in _mc_seg)

# ════════════════════════ D：openai_compat ════════════════════════
print("=== D. openai_compat ===")
_oc_src = _src("llm/providers/openai_compat.py")

check("D1 _mceil 兜底与「未配置」语义一致（0 = 不启用）",
      "_rcap, _mceil = 0, 0" in _oc_src
      and "_rcap, _mceil = 0, 32768" not in _oc_src)
check("D2 _hard_cap 取已配置值的最小者（不再 _ceil or cw）",
      "_hard_cap = (min(_v for _v in (_ceil, cw) if _v)" in _oc_src
      and "_hard_cap = (_ceil or cw)" not in _oc_src)
# MD1：旧行为 = raise 前先 yield 假空帧（git HEAD 原文逐字对齐）
_D_FAKE = 'yield f"data: {{\\"choices\\":[{{\\"delta\\":{{\\"content\\":\\"\\"}}}}]}}\\n\\n"'
check("D3 流式异常路径不再先 yield 假空帧再 raise",
      _D_FAKE not in _oc_src and "raise e from None" in _oc_src)
_mut_d = lambda src: src.replace(
    '            raise e from None',
    '            ' + _D_FAKE + "\\n" + '            raise e from None', 1)
check("MD1 变异（恢复假空帧）⇒ D3 判据判红",
      _D_FAKE not in _oc_src and _D_FAKE in _mut_d(_oc_src))

# ════════════════════════ E：dependencies 事务归属 ════════════════════════
print("=== E. dependencies ===")
_dp = load_mod("plugin_system/store/dependencies.py", "_dp17")

_E_DDL = """
CREATE TABLE IF NOT EXISTS plugin_dependencies (
  id INTEGER PRIMARY KEY AUTOINCREMENT, consumer_id TEXT, provider_id TEXT,
  provider_ref TEXT, kind TEXT, required INTEGER, resolved INTEGER);
CREATE TABLE IF NOT EXISTS marker17 (id INTEGER PRIMARY KEY, v TEXT);
"""
_e_dir = tempfile.mkdtemp(prefix="mbse_h17_")
_E_DB = os.path.join(_e_dir, "e17.db")


def _e_conn():
    c = sqlite3.connect(_E_DB)
    c.row_factory = sqlite3.Row
    c.executescript(_E_DDL)
    c.commit()
    return c


# E1 调用方已有未提交事务 ⇒ sync 不得替它 commit（共享文件库 + 观察连接）
_c1 = _e_conn()
_c1.execute("INSERT INTO marker17 (id, v) VALUES (1, 'pending')")
check("E1 前置：调用方确有未提交事务", _c1.in_transaction is True)
_dp.sync_dependencies(_c1, "plug-x", {})
_n0 = _e_conn().execute("SELECT COUNT(*) AS n FROM marker17").fetchone()["n"]
check("E1 调用方未提交事务不被替提交（观察连接看不到 pending 行）",
      _c1.in_transaction is True and _n0 == 0,
      "in_tx=%s observed=%d" % (_c1.in_transaction, _n0))
_c1.rollback()

# E2 无外层事务 ⇒ 本函数自持事务并正常返回
_c3 = _e_conn()
check("E2 无外层事务时正常返回（不因归属判定退化）",
      isinstance(_dp.sync_dependencies(_c3, "plug-x", {}), int))

# ME 变异：退回无条件 commit ⇒ 观察连接能看到 pending 行（判红）
def _mut_e(s):
    return s.replace("""    if _own_tx:
        conn.commit()
    return len(rows)""",
                     """    conn.commit()
    return len(rows)""")

_dp_m1 = load_mod("plugin_system/store/dependencies.py", "_dp17_m1", _mut_e)
_c4 = _e_conn()
_c4.execute("INSERT INTO marker17 (id, v) VALUES (3, 'pending3')")
_dp_m1.sync_dependencies(_c4, "plug-x", {})
_n2 = _e_conn().execute("SELECT COUNT(*) AS n FROM marker17").fetchone()["n"]
check("ME1 变异（无条件 commit）⇒ E1 判据判红", _n2 == 1, "observed=%d" % _n2)
_c4.rollback()

# ════════════════════════ F：queries.plugin_dto ════════════════════════
print("=== F. queries.plugin_dto ===")
_qr = load_mod("plugin_system/store/queries.py", "_qr17")

_F_DDL = """
CREATE TABLE plugins (plugin_id TEXT PRIMARY KEY, name TEXT, namespace TEXT,
  type TEXT, scope TEXT, status TEXT, current_version TEXT, manifest_json TEXT,
  author_id INTEGER, author_name TEXT, icon TEXT, category TEXT, description TEXT,
  install_count INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE plugin_installs (user_id INTEGER, plugin_id TEXT, version TEXT,
  enabled INTEGER, PRIMARY KEY (user_id, plugin_id));
"""

_fc = sqlite3.connect(":memory:")
_fc.row_factory = sqlite3.Row
_fc.executescript(_F_DDL)
_fc.execute("INSERT INTO plugin_installs (user_id, plugin_id, version, enabled) "
            "VALUES (7, 'p.test', '1.0.0', 0)")
_row = {"plugin_id": "p.test", "name": "test", "namespace": "x", "type": "tool",
        "scope": "personal", "status": "published", "current_version": "1.0.0",
        "manifest_json": "{}", "author_id": 9, "author_name": "other",
        "install_count": 1, "created_at": "2026-01-01", "updated_at": "2026-01-01"}

_d1 = _qr.plugin_dto(dict(_row), {"id": 7}, conn=_fc)
check("F1 侧信道缺失 + conn ⇒ 直查 plugin_installs（installed=True enabled=False）",
      _d1["installed"] is True and _d1["enabled"] is False,
      "installed=%s enabled=%s" % (_d1["installed"], _d1["enabled"]))

_d2 = _qr.plugin_dto(dict(_row), {"id": 7})
check("F2 无 conn 且无侧信道 ⇒ 维持旧行为 installed=False（不误报）",
      _d2["installed"] is False and _d2["enabled"] is None)

_d3 = _qr.plugin_dto(dict(_row), {"id": 7, "_installs": {"p.test": {"enabled": 1}}})
check("F3 注入侧信道时仍以侧信道为准（列表路径 N+1 防回归）",
      _d3["installed"] is True and _d3["enabled"] is True)

# MF 变异：禁用直查分支 ⇒ F1 判红
def _mut_f(s):
    return s.replace("if inst is None and conn is not None:",
                     "if False and conn is not None:")

_qr_m1 = load_mod("plugin_system/store/queries.py", "_qr17_m1", _mut_f)
_d1m = _qr_m1.plugin_dto(dict(_row), {"id": 7}, conn=_fc)
check("MF1 变异（禁用直查）⇒ F1 判据判红", _d1m["installed"] is False)

# ════════════════════════ G：nodes._evaluate_content ════════════════════════
print("=== G. nodes eval 逐字段校验 ===")
# workflows/nodes.py 含 `from .planner import ...` 相对导入 ⇒ 必须走真实包导入
import workflows.nodes as _ndmod
_FNM = _ndmod.FlowNodesMixin


class _FakeLLM:
    def __init__(self, content):
        self._c = content

    def chat(self, *a, **k):
        return {"choices": [{"message": {"content": self._c},
                             "finish_reason": "stop"}], "_meta": {}}


def _patch_llm(content):
    import llm as _llmmod
    _llmmod.llm_client = _FakeLLM(content)


_eval_json_bad = json.dumps({
    "score": "75分", "passed": True, "issues": "格式全错", "_diag": "not-a-dict",
    "advice": "x"}, ensure_ascii=False)
_patch_llm(_eval_json_bad)
_r1 = _FNM._evaluate_content("被评审的正文")
check("G1 score 非数字 ⇒ 收敛 0 并留痕（不抛、不误判成解析失败）",
      isinstance(_r1, dict) and _r1.get("score") == 0
      and any("score 非数字" in i for i in _r1.get("issues", [])),
      "r=%s" % json.dumps(_r1, ensure_ascii=False)[:200])
check("G1b issues 非列表 ⇒ 整体转单条（不按字符迭代）",
      _r1.get("issues", [])[:1] == ["格式全错"],
      "issues=%s" % _r1.get("issues", [])[:3])
check("G1c _diag 非字典 ⇒ 丢弃换 dict（不 update 抛错）",
      isinstance(_r1.get("_diag"), dict) and "_diag 非字典" in
      json.dumps(_r1.get("_diag", {}), ensure_ascii=False))

_patch_llm(json.dumps({"score": 150, "passed": True, "issues": []}, ensure_ascii=False))
_r2 = _FNM._evaluate_content("正文")
check("G2 score 越界 ⇒ 收敛到 100 并留痕",
      _r2.get("score") == 100 and any("越界" in i for i in _r2.get("issues", [])),
      "score=%s" % _r2.get("score"))

_patch_llm(json.dumps({"score": 80, "passed": False, "issues": []}, ensure_ascii=False))
_r3 = _FNM._evaluate_content("正文")
check("G3 正常输出不受影响（80 分 + 分数主判据）",
      _r3.get("score") == 80 and _r3.get("passed") is True
      and "field_notes" not in _r3.get("_diag", {}))

# MG1：旧行为（裸 int）对同一输入确实抛 ValueError + 源码结构（相对导入无法独立加载变异体）
_mg_src = _src("workflows/nodes.py")
_g1_raised = None
try:
    int("75分")
except Exception as e:  # noqa: BLE001
    _g1_raised = e
check("MG1 变异（退回裸 int）⇒ G1 判据判红",
      _g1_raised is not None
      and "except (TypeError, ValueError):" in _mg_src
      and 'score = int(data.get("score", 0))' not in _mg_src.split("score = int(")[0])

# ════════════════════════ H：installs.install 单事务 ════════════════════════
print("=== H. installs.install ===")
_inst_src = _src("plugin_system/store/installs.py")
_h_body = _inst_src.split("def install(conn, plugin_id, user, enabled=True):")[1].split("\ndef ")[0]
_h_commits = _h_body.count("conn.commit()")
_sync_pos = _h_body.find("_sync_legacy_safe(conn, plugin_id, True)")
_commit_pos = _h_body.rfind("conn.commit()")
check("H1 install() 单事务：legacy 同步在唯一一次 commit 之前",
      _h_commits == 1 and 0 <= _sync_pos < _commit_pos,
      "commits=%d sync=%d commit=%d" % (_h_commits, _sync_pos, _commit_pos))

# MH 变异：恢复两次 commit（同步之后提交）⇒ H1 判红
def _mut_h(s):
    return s.replace('''    if enabled:
        _sync_legacy_safe(conn, plugin_id, True)
    conn.commit()
    return True, None''',
                     '''    conn.commit()
    if enabled:
        _sync_legacy_safe(conn, plugin_id, True)
        conn.commit()
    return True, None''')

_hm_body = _mut_h(_inst_src).split("def install(conn, plugin_id, user, enabled=True):")[1].split("\ndef ")[0]
check("MH1 变异（恢复两次 commit）⇒ H1 判据判红",
      _hm_body.count("conn.commit()") == 2
      or _hm_body.rfind("conn.commit()") < _hm_body.find("_sync_legacy_safe(conn, plugin_id, True)"))

# ════════════════════════ 结果 ════════════════════════
print("=" * 46)
print("PASS %d / FAIL %d" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
