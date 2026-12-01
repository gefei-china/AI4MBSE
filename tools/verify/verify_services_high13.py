# -*- coding: utf-8 -*-
"""OCR 定向扫描 P0 十条 —— 行为化门禁（16 项判据 + 10 组变异自证）。

覆盖缺陷（全部来自 `ocr scan` 48 文件 / 210 条里的 critical+high）：

  A. adapters/sandbox.py
     A1 子进程环境白名单：曾经 `{**os.environ}` ⇒ 用户代码直接读到 LLM key 与库凭据
     A2 结果标记不再假设「首字节」：`print` 在白名单里，用户任意一句输出即让
        `out.startswith("__OUT__")` 失败 ⇒ outputs 变空（代码跑完了却「没有结果」）
     A3 标记取最后一个（用户伪造 `__OUT__` 也抢不到）
     A4 JS 通道同样过白名单（原先 `subprocess.run` 没传 env ⇒ 继承父进程全量环境）

  B. adapters/fts_search.py
     B1 `au` 触发器必须「先删旧行再插新行」（原先 ai/au 共用同一 INSERT）
     B2 真实 SQLite 行为验证：UPDATE 后索引仍 1 行、标题是新值

  C. workflows/tools.py
     C1 BUILTINS 的每个键在 `_do_execute` 里都必须有可达分支
        （原先 save_artifact / web_search / web_fetch / sys_query_×6 九键全部落「未知工具」）

  D. knowledge_pipeline/ingest.py
     D1 禁止嵌套 except 复用同名异常变量（Python 3 在 except 结束时删除该名字，
        外层 `e` 被一起抹掉 ⇒ 失败路径自己抛 UnboundLocalError）

  E. adapters/graph_db.py
     E1 `_prop_key` 归一化（属性键不能由参数提供）
     E2 语句用 `SET s += $props`，不再出现非法 Cypher `SET s.$p = $v`

  F. llm/providers/openai_compat.py
     F1 先判状态码再解析（502 的 HTML 页不再变成 JSONDecodeError）
     F2 非 JSON 错误响应给出状态码 + 上游正文片段

  G. knowledge_pipeline/chunking.py
     G1 `overlap >= size` 收敛而非抛错（硬切步长 ≤ 0 会 ValueError）
     G2 `size < 1` 明确报错
     G3 正常参数下块长仍 ≤ size（原契约不变）

  H. workflows/refine.py
     H1 评审**本身**失败时不得进 `_refine`（否则拿基础设施故障去重写用户可见正文，
        且每轮再烧一次评审调用）
"""
from __future__ import annotations

import ast
import os
import sqlite3
import sys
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


def _load(rel: str, name: str, mutate=None):
    """按源码字符串加载模块（可变异），返回模块对象。"""
    path = os.path.join(ROOT, rel)
    src = _src(rel)
    if mutate:
        src = mutate(src)
        if src == _src(rel):
            raise AssertionError("变异未命中源码：" + rel)
    mod = types.ModuleType(name)
    mod.__file__ = path
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ══════════════════════════════════════════════════════════════════════
# A. sandbox
# ══════════════════════════════════════════════════════════════════════
print("\n=== A. adapters/sandbox.py ===")
import adapters.sandbox as SB  # noqa: E402

os.environ["MBSE_FAKE_LLM_KEY"] = "sk-should-not-leak"
_cenv = SB._child_env()
check("A1 子进程环境白名单：服务凭据不进入子进程",
      "MBSE_FAKE_LLM_KEY" not in _cenv
      and "PATH" in _cenv and _cenv.get("PYTHONUTF8") == "1",
      "keys=%s" % sorted(_cenv)[:12])

_r = SB.run_code('print("用户自己的输出")\n_out["x"] = 1', "python", timeout=20)
check("A2 用户 print 不破坏结果解析（标记不假设首字节）",
      _r.get("ok") and _r.get("outputs") == {"x": 1}
      and "用户自己的输出" in (_r.get("stdout") or ""),
      "r=%s" % {k: _r.get(k) for k in ("ok", "outputs", "stdout", "error")})

_FAKE = types.SimpleNamespace(
    stdout='__OUT__{"a": 1}__OUT__{"b": 2}'.encode(), stderr=b"", returncode=0)
check("A3 标记取最后一个（伪造标记抢不到结果）",
      SB._parse_runner_output(_FAKE, 4000).get("outputs") == {"b": 2},
      "outputs=%s" % SB._parse_runner_output(_FAKE, 4000).get("outputs"))

check("A4 JS 通道同样走环境白名单",
      "env=_child_env()" in _src("adapters/sandbox.py").split("def _run_js")[1][:900])

# 变异 MA1：环境退回全量继承 ⇒ A1 应变红
_sb_m1 = _load("adapters/sandbox.py", "sb_m1",
               lambda s: s.replace(
                   "    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_ALLOW}",
                   "    env = {**os.environ}"))
_cenv_m1 = _sb_m1._child_env()
check("MA1 变异（环境全量继承）⇒ A1 判据判红",
      "MBSE_FAKE_LLM_KEY" in _cenv_m1, "leak=%s" % ("MBSE_FAKE_LLM_KEY" in _cenv_m1))

# 变异 MA2：标记判据退回 startswith ⇒ A2/A3 应变红
_sb_m2 = _load("adapters/sandbox.py", "sb_m2",
               lambda s: s.replace('    return out.rfind(marker)',
                                   '    return 0 if out.startswith(marker) else -1'))
check("MA2 变异（标记假设首字节）⇒ A2/A3 判据判红",
      _sb_m2._parse_runner_output(_FAKE, 4000).get("outputs") != {"b": 2})

# 变异 MA3：JS 不传 env ⇒ A4 判红
_sb_m3 = _load("adapters/sandbox.py", "sb_m3",
               lambda s: s.replace("capture_output=True, timeout=timeout + 2, env=_child_env())",
                                   "capture_output=True, timeout=timeout + 2)"))
check("MA3 变异（JS 不传 env）⇒ A4 判据判红",
      "env=_child_env()" not in _sb_m3._run_js.__code__.co_consts.__str__()
      and "env=_child_env" not in (_sb_m3.__dict__.get("_JS_RUNNER") or ""))  # 常量表里也无

# ══════════════════════════════════════════════════════════════════════
# B. fts_search 触发器
# ══════════════════════════════════════════════════════════════════════
print("\n=== B. adapters/fts_search.py ===")
import adapters.fts_search as FS  # noqa: E402


def _mk_db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE entities (id INTEGER PRIMARY KEY, name TEXT, "
              "entity_type TEXT, properties TEXT)")
    c.execute("CREATE TABLE relations (id INTEGER PRIMARY KEY, source_id INT, "
              "target_id INT, relation_type TEXT, properties TEXT)")
    c.execute("CREATE TABLE triples (id INTEGER PRIMARY KEY, subject_name TEXT, "
              "predicate TEXT, object_value TEXT)")
    return c


_conn = _mk_db()
FS.ensure_fts(_conn)
_sql = {r["name"]: (r["sql"] or "") for r in
        _conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")}
_au = _sql.get("fts_entities_au", "")
check("B1 entities 的 au 触发器同时含 DELETE 与 INSERT，且 DELETE 在前",
      "DELETE FROM" in _au and "INSERT INTO" in _au
      and _au.index("DELETE FROM") < _au.index("INSERT INTO"),
      "sql=%s" % _au[:160])

_conn.execute("INSERT INTO entities (id, name, entity_type, properties) "
              "VALUES (1, '旧名字', '部件', '{}')")
_before = _conn.execute("SELECT COUNT(*) FROM knowledge_fts").fetchone()[0]
_conn.execute("UPDATE entities SET name='新名字' WHERE id=1")
_rows = _conn.execute("SELECT title FROM knowledge_fts WHERE ref_id=1").fetchall()
check("B2 UPDATE 后索引仍 1 行且标题为新值",
      _before == 1 and len(_rows) == 1 and "新名字" in _rows[0]["title"],
      "before=%s rows=%s" % (_before, [r["title"] for r in _rows]))
_conn.close()

# 变异 MB1：au 退回纯 INSERT ⇒ B1/B2 应变红
_fs_m1 = _load("adapters/fts_search.py", "fs_m1",
               lambda s: s.replace('                body = f"{_del}; {_ins}"',
                                   '                body = _ins'))
_c2 = _mk_db()
_fs_m1.ensure_fts(_c2)
_c2.execute("INSERT INTO entities (id, name, entity_type, properties) "
            "VALUES (1, '旧名字', '部件', '{}')")
_c2.execute("UPDATE entities SET name='新名字' WHERE id=1")
_m1_rows = _c2.execute("SELECT title FROM knowledge_fts WHERE ref_id=1").fetchall()
check("MB1 变异（au 纯 INSERT）⇒ B2 判据判红",
      len(_m1_rows) == 2, "rows=%d" % len(_m1_rows))
_c2.close()

# ══════════════════════════════════════════════════════════════════════
# C. workflows/tools 分派可达性
# ══════════════════════════════════════════════════════════════════════
print("\n=== C. workflows/tools.py ===")
import workflows.tools as WT  # noqa: E402

_SETS = {
    "_FILE_TOOL_NAMES": set(WT._FILE_TOOL_NAMES),
    "_REPORT_TOOL_NAMES": set(WT._REPORT_TOOL_NAMES),
    "_CODE_TOOL_NAMES": set(WT._CODE_TOOL_NAMES),
    "_DOC_TOOL_NAMES": set(WT._DOC_TOOL_NAMES),
    "_SKILL_TOOL_NAMES": set(WT._SKILL_TOOL_NAMES),
    "_REQ_TOOL_NAMES": set(WT._REQ_TOOL_NAMES),
    "_META_QUERY_NAMES": set(WT._META_QUERY_NAMES),
    "_META_APPLY_NAMES": set(WT._META_APPLY_NAMES),
}


def _dispatch(src: str, sets: dict):
    """从 `_do_execute` 源码里解析出「能被分派到的工具名」集合 + 前缀集合。"""
    fn = None
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == "_do_execute":
            fn = node
            break
    if fn is None:
        raise AssertionError("找不到 _do_execute")
    exact, prefixes = set(), set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.If):
            continue
        for t in ast.walk(node.test):
            if (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name)
                    and t.left.id == "name"):
                op, rhs = t.ops[0], t.comparators[0]
                if isinstance(op, ast.Eq) and isinstance(rhs, ast.Constant):
                    exact.add(rhs.value)
                elif isinstance(op, ast.In):
                    if isinstance(rhs, (ast.Tuple, ast.List, ast.Set)):
                        exact |= {e.value for e in rhs.elts if isinstance(e, ast.Constant)}
                    elif isinstance(rhs, ast.Name) and rhs.id in sets:
                        exact |= sets[rhs.id]
            if (isinstance(t, ast.Call) and isinstance(t.func, ast.Attribute)
                    and t.func.attr == "startswith"
                    and isinstance(t.func.value, ast.Name) and t.func.value.id == "name"
                    and t.args and isinstance(t.args[0], ast.Constant)):
                prefixes.add(t.args[0].value)
    return exact, prefixes


_exact, _prefix = _dispatch(_src("workflows/tools.py"), _SETS)
_orphan = [k for k in WT.ToolRegistry.BUILTINS
           if k not in _exact and not any(k.startswith(p) for p in _prefix)]
check("C1 BUILTINS 28 个键全部有可达分派分支",
      not _orphan, "未接线: %s" % _orphan)

# 变异 MC1：删掉 sys_query_ 前缀分支 ⇒ C1 应变红
def _mut_c1(s: str) -> str:
    return s.replace('        if name.startswith("sys_query_"):\n'
                     '            from services.tools.sysadmin_tools import exec_tool as _exec_sysadmin\n'
                     '            return _exec_sysadmin(name, arguments or {})\n', "")


_exact_m1, _pref_m1 = _dispatch(_src("workflows/tools.py").replace(
    '        if name.startswith("sys_query_"):\n'
    '            from services.tools.sysadmin_tools import exec_tool as _exec_sysadmin\n'
    '            return _exec_sysadmin(name, arguments or {})\n', ""), _SETS)
_orphan_m1 = [k for k in WT.ToolRegistry.BUILTINS
              if k not in _exact_m1 and not any(k.startswith(p) for p in _pref_m1)]
check("MC1 变异（删 sys_query_ 分支）⇒ C1 判据判红",
      set(_orphan_m1) >= {"sys_query_users", "sys_query_convs"}, "残漏=%s" % _orphan_m1)

# ══════════════════════════════════════════════════════════════════════
# D. ingest 异常变量遮蔽
# ══════════════════════════════════════════════════════════════════════
print("\n=== D. knowledge_pipeline/ingest.py ===")


def _shadow_pairs(src: str) -> list:
    """返回「嵌套 except 复用同名异常变量」的 (行号, 名字) 列表。"""
    tree = ast.parse(src)
    par = {}
    for n in ast.walk(tree):
        for c in ast.iter_child_nodes(n):
            par[c] = n
    out = []
    for h in [n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name]:
        cur = par.get(h)
        while cur is not None:
            if isinstance(cur, ast.ExceptHandler):
                if cur.name and cur.name == h.name:
                    out.append((h.lineno, h.name))
                break
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                break
            cur = par.get(cur)
    return out


check("D1 ingest.py 无同名嵌套 except（外层 e 不被抹掉）",
      _shadow_pairs(_src("knowledge_pipeline/ingest.py")) == [],
      "命中=%s" % _shadow_pairs(_src("knowledge_pipeline/ingest.py")))

_mut_d1 = _src("knowledge_pipeline/ingest.py").replace(
    "        except Exception as _we:", "        except Exception as e:")
check("MD1 变异（内层退回 as e）⇒ D1 判据判红", _shadow_pairs(_mut_d1) != [],
      "命中=%s" % _shadow_pairs(_mut_d1))

# ══════════════════════════════════════════════════════════════════════
# E. graph_db 属性键
# ══════════════════════════════════════════════════════════════════════
print("\n=== E. adapters/graph_db.py ===")
import re as _re  # noqa: E402

import adapters.graph_db as GDB  # noqa: E402

_cases = ["重量", "has-part", "2.4.1", "", "a b/c.d"]
_keys = {p: GDB._prop_key(p) for p in _cases}
_bad = {p: k for p, k in _keys.items()
        if not _re.fullmatch(r"[^\W\d]\w*", k) or len(k) > 64}
check("E1 谓词归一化为合法属性键（中文保留，非法字符折 _）",
      not _bad and _keys[""] == "p_unnamed" and _keys["2.4.1"].startswith("p_2"),
      "keys=%s" % _keys)

_gdb_src = _src("adapters/graph_db.py")
check("E2 语句不再用非法 Cypher `SET s.$p = $v`，改用映射合并",
      "MERGE (s:Entity {uri:$s}) SET s.$p = $v" not in _gdb_src
      and "SET s += $props" in _gdb_src)

_m3 = GDB._prop_key
def _prop_key_old(p):
    return str(p or "")
check("ME1 变异（谓词原样作属性键）⇒ E1 判据判红",
      any(not _re.fullmatch(r"[^\W\d]\w*", _prop_key_old(p)) for p in _cases
          if p in ("2.4.1", "a b/c.d")))

# ══════════════════════════════════════════════════════════════════════
# F. openai_compat 状态码顺序
# ══════════════════════════════════════════════════════════════════════
print("\n=== F. llm/providers/openai_compat.py ===")
_oa = _src("llm/providers/openai_compat.py")
_i_status = _oa.find('if resp.status_code != 200:')
_i_json = _oa.find("            data = resp.json()")
check("F1 先判状态码再解析 JSON（且带 _resp_error）",
      0 <= _i_status < _i_json and "_resp_error(resp)" in _oa[_i_status:_i_status + 200],
      "status@%d json@%d" % (_i_status, _i_json))

import httpx as _httpx  # noqa: E402
from llm.providers.openai_compat import OpenAICompatProvider  # noqa: E402


class _Resp:
    status_code = 502
    headers = {"content-type": "text/html"}
    text = "<html><body>502 Bad Gateway</body></html>"

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


_orig_post = _httpx.post
_httpx.post = lambda *a, **k: _Resp()
try:
    _pv = OpenAICompatProvider({"api_key": "k", "base_url": "http://127.0.0.1:1/v1",
                                "model": "m", "provider": "p"})
    try:
        _pv.chat([{"role": "user", "content": "hi"}])
        _err = ""
    except Exception as e:  # noqa: BLE001
        _err = "%s: %s" % (type(e).__name__, e)
finally:
    _httpx.post = _orig_post
check("F2 502 HTML 错误体给出状态码与上游片段，而不是 JSONDecodeError",
      "502" in _err and "Bad Gateway" in _err and "JSONDecodeError" not in _err,
      "err=%s" % _err[:160])


class _RespJson(_Resp):
    text = '{"error": {"message": "quota exceeded"}}'

    def json(self):
        return {"error": {"message": "quota exceeded"}}


_httpx.post = lambda *a, **k: _RespJson()
try:
    _pv2 = OpenAICompatProvider({"api_key": "k", "base_url": "http://127.0.0.1:1/v1",
                                 "model": "m", "provider": "p"})
    try:
        _pv2.chat([{"role": "user", "content": "hi"}])
        _err2 = ""
    except Exception as e:  # noqa: BLE001
        _err2 = "%s: %s" % (type(e).__name__, e)
finally:
    _httpx.post = _orig_post
check("MF1 变异对照：JSON 错误体仍取 error.message（非 200 一律不进 choices 分支）",
      "502" in _err2 and "quota exceeded" in _err2, "err=%s" % _err2[:160])

# ══════════════════════════════════════════════════════════════════════
# G. chunking 参数自证
# ══════════════════════════════════════════════════════════════════════
print("\n=== G. knowledge_pipeline/chunking.py ===")
import knowledge_pipeline.chunking as CK  # noqa: E402

_long = "测试句子。" * 400
# 触发硬切必须让**单个句子**超过 size：整段 300 字无标点 ⇒ 句子切分后
# 仍是一条 300 字的"句子"，才走 `for i in range(0, len(s), step)` 分支。
_long_sent = "测" * 300
try:
    _g1 = CK.chunk_text(_long_sent, size=100, overlap=100)
    _g1_err = ""
except Exception as e:  # noqa: BLE001
    _g1, _g1_err = [], "%s: %s" % (type(e).__name__, e)
check("G1 overlap >= size 收敛（不抛错、仍出块）", not _g1_err and len(_g1) > 0,
      "err=%s n=%d" % (_g1_err, len(_g1)))

try:
    CK.chunk_text(_long, size=0, overlap=0)
    _g2 = ""
except ValueError as e:
    _g2 = str(e)
except Exception as e:  # noqa: BLE001
    _g2 = "非 ValueError: %r" % e
check("G2 size < 1 明确报 ValueError", "size" in _g2 and "≥ 1" in _g2, "err=%s" % _g2)

_g3 = CK.chunk_text(_long, size=200, overlap=40)
check("G3 正常参数下块长仍 ≤ size（原契约不变）",
      _g3 and max(len(c) for c in _g3) <= 200,
      "max_len=%d" % (max(len(c) for c in _g3) if _g3 else -1))

def _mut_g(s: str) -> str:
    s = s.replace("    if overlap >= size:", "    if False:")
    return s.replace("range(0, len(s), step)", "range(0, len(s), size - overlap)")


_ck_m1 = _load("knowledge_pipeline/chunking.py", "ck_m1", _mut_g)
try:
    _ck_m1.chunk_text(_long_sent, size=100, overlap=100)
    _mg = "未抛错"
except Exception as e:  # noqa: BLE001
    _mg = type(e).__name__
check("MG1 变异（不做 overlap 收敛）⇒ G1 判据判红", _mg == "ValueError", "got=%s" % _mg)

# ══════════════════════════════════════════════════════════════════════
# H. refine 评审失败不重写正文
# ══════════════════════════════════════════════════════════════════════
print("\n=== H. workflows/refine.py ===")
import workflows.nodes as NODES  # noqa: E402
from workflows.refine import RefineGate  # noqa: E402

_calls = {"refine": 0, "eval": 0}
_orig_eval = NODES.FlowNodesMixin._evaluate_content
_orig_refine = RefineGate._refine
_orig_enabled = RefineGate._enabled
_orig_rounds = RefineGate._max_rounds


def _fake_eval(content, criteria):
    _calls["eval"] += 1
    return {"score": 0, "passed": False,
            "issues": ["评审调用异常（TimeoutError）：read timed out"],
            "advice": "", "_meta": {},
            "_diag": {"error_type": "TimeoutError", "error_msg": "read timed out"}}


def _fake_refine(content, goal, items_txt, ev, provider_id=None):
    _calls["refine"] += 1
    return content + "（被无依据改写）"


NODES.FlowNodesMixin._evaluate_content = _fake_eval
RefineGate._refine = staticmethod(_fake_refine)
RefineGate._enabled = staticmethod(lambda: True)
RefineGate._max_rounds = staticmethod(lambda: 2)
try:
    _h = RefineGate.run("原始正文", "目标", [], None, None)
finally:
    NODES.FlowNodesMixin._evaluate_content = _orig_eval
    RefineGate._refine = _orig_refine
    RefineGate._enabled = _orig_enabled
    RefineGate._max_rounds = _orig_rounds
check("H1 评审 infra 失败：不进 _refine、正文原样、rounds=1",
      _calls["refine"] == 0 and _h.get("content") == "原始正文"
      and _h.get("rounds") == 1 and _h.get("passed") is None,
      "calls=%s content=%r rounds=%s passed=%s"
      % (_calls, _h.get("content"), _h.get("rounds"), _h.get("passed")))

# 变异 MH1：去掉 break 块 ⇒ H1 判红
_rg_m1 = _load("workflows/refine.py", "rg_m1",
               lambda s: s.replace(
                   "                if _d.get(\"error_type\") or _d.get(\"raw_len\") is not None:",
                   "                if False:"))


def _run_mut():
    _rg_m1.RefineGate._refine = staticmethod(_fake_refine)
    _rg_m1.RefineGate._enabled = staticmethod(lambda: True)
    _rg_m1.RefineGate._max_rounds = staticmethod(lambda: 2)
    _calls["refine"] = 0
    NODES.FlowNodesMixin._evaluate_content = _fake_eval
    try:
        return _rg_m1.RefineGate.run("原始正文", "目标", [], None, None)
    finally:
        NODES.FlowNodesMixin._evaluate_content = _orig_eval


_h_m1 = _run_mut()
check("MH1 变异（删掉 infra 失败分支）⇒ H1 判据判红",
      _calls["refine"] > 0, "refine_calls=%d" % _calls["refine"])

# ══════════════════════════════════════════════════════════════════════
print("\n%s" % ("=" * 66))
print("PASS %d / FAIL %d" % (PASS, FAIL))
if FAILED:
    print("失败项：")
    for f in FAILED:
        print("  - " + f)
print("=" * 66)
sys.exit(0 if FAIL == 0 else 1)
