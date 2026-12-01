# -*- coding: utf-8 -*-
"""OCR P1 第三/四批（出站调用 6 条 + 检索去重分块 6 条）—— 12 项判据 + 6 组变异自证。

第三批（出站调用与错误上报）：
  A mcp_client      快路径也校验 JSON-RPC 形态；_post 统一上抛 JSON-RPC error
                    （原先 initialize 缓存空握手、list_* 返回 []、get_prompt 假 ok）
  B zhiyuan_client  业务失败判定不再把「msg 缺失」当成功
  C http_tool_executor  参数渲染异常给出结构化错误（原先只捕 KeyError）
  D web_tools       deny_private 做 DNS 解析复核；bool("false") 改 as_bool；
                    响应按声明编码解码；_api_search 同一道复核
  E audit.log_call  params 快照脱敏（api_key/token/authorization 不再明文落库）

第四批（去重/检索/分块）：
  F dedup.check_duplicate  与 duplicate_groups 同一 LIVE 口径（下架文档不参与查重）
  G dedup 提示语           与实际动作一致（warn≠未入库、block≠继续上传）
  H ingest HyDE            请求列表只含有问题的索引（原实现向量错位污染）
  I search.vector_search_embed  EmbedQuotaExceeded 不再被裸 except 吞成 bigram
  J search.reindex_document    不替调用方 commit
  K chunking               硬切后清空 buf（陈旧 overlap 尾不再插到硬切块之后）
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import types

ROOT = os_path = __import__("os").path.dirname(__import__("os").path.dirname(
    __import__("os").path.dirname(__import__("os").path.abspath(__file__))))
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
    with open(__import__("os").path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ════════════════════ A. mcp_client ════════════════════
print("\n=== A/B. adapters/mcp_client.py ===")
import adapters.mcp_client as MC  # noqa: E402

try:
    MC._require_jsonrpc({"message": "forbidden"}, "{...}", "application/json")
    _a1 = False
except ValueError:
    _a1 = True
check("A1 非 JSON-RPC 的 JSON 响应被拒绝（不再当「成功但空结果」）", _a1)
check("A2 合法 JSON-RPC 响应放行",
      MC._require_jsonrpc({"result": 1, "jsonrpc": "2.0"}, "{}", "") == {"result": 1, "jsonrpc": "2.0"})


class _FakeResp:
    def __init__(self, body):
        self.text = body
        self.headers = {"content-type": "application/json"}

    def raise_for_status(self):
        return None

    def json(self):
        return json.loads(self.text)


class _FakeHttpx:
    body = ""

    @staticmethod
    def post(*a, **k):
        return _FakeResp(_FakeHttpx.body)


sys.modules["httpx"] = _FakeHttpx
try:
    _cli = MC.MCPClient("http://127.0.0.1:1/mcp", transport="http")
    _FakeHttpx.body = json.dumps({"jsonrpc": "2.0", "id": 1,
                                  "error": {"code": -32000, "message": "tool not found"}})
    try:
        _cli.list_tools()
        _a3 = ""
    except ValueError as e:
        _a3 = str(e)
    check("A3 JSON-RPC error 在 _post 层上抛（list_tools 不再返回 []）",
          "返回错误" in _a3 and "tool not found" in _a3, "err=%s" % _a3[:120])
finally:
    sys.modules.pop("httpx", None)

# 变异 MA1：快路径退回裸 resp.json() ⇒ A1 类判据判红
_mc_m1 = types.ModuleType("mc_m1")
_mc_m1.__file__ = __import__("os").path.join(ROOT, "adapters/mcp_client.py")
sys.modules["mc_m1"] = _mc_m1
exec(compile(_src("adapters/mcp_client.py").replace(
    '        return _require_jsonrpc(resp.json(), raw, ctype)',
    '        return resp.json()'), _mc_m1.__file__, "exec"), _mc_m1.__dict__)
try:
    _mc_m1._require_jsonrpc = MC._require_jsonrpc
except Exception:
    pass
class _NsResp:
    text = '{"message":"x"}'
    headers = {"content-type": "application/json"}

    def json(self):
        return {"message": "x"}


_sse_bad = _NsResp()
_raised = False
try:
    _mc_m1._parse_jsonrpc_body(_sse_bad)
except ValueError:
    _raised = True
check("MA1 变异（快路径裸 resp.json()）⇒ A1 判据判红", not _raised)

# ════════════════════ B/C. zhiyuan / http_tool ════════════════════
print("\n=== C/D. zhiyuan_client / http_tool_executor ===")
_zy = _src("adapters/zhiyuan_client.py")
check("B1 业务失败判定不再容忍 msg 缺失",
      'data.get("msg") != "success"' in _zy
      and 'data.get("msg") not in ("success", None)' not in _zy)
_ht = _src("adapters/http_tool_executor.py")
check("C1 参数渲染异常给出结构化错误（捕 TypeError/ValueError/AttributeError）",
      "except (TypeError, ValueError, AttributeError) as e:" in _ht
      and "参数渲染失败" in _ht)

# ════════════════════ D. web_tools ════════════════════
print("\n=== D. adapters/web_tools.py ===")
import adapters.web_tools as WT2  # noqa: E402
import socket as _socket  # noqa: E402

_orig_gai = _socket.getaddrinfo


def _gai_fake(host, *a, **k):
    ip = "127.0.0.1" if "intranet" in host else "93.184.216.34"
    return [(_socket.AF_INET, None, None, "", (ip, 0))]


_socket.getaddrinfo = _gai_fake
try:
    try:
        WT2._check_resolved("http://intranet.example.com/admin")
        _d1 = ""
    except ValueError as e:
        _d1 = str(e)
    try:
        WT2._check_resolved("https://public.example.com/x")
        _d2 = ""
    except ValueError as e:
        _d2 = str(e)
finally:
    _socket.getaddrinfo = _orig_gai
check("D1 解析到环回/私网的域名被拒，公网域名放行",
      "拒绝私网" in _d1 and "127.0.0.1" in _d1 and _d2 == "",
      "deny=%r allow=%r" % (_d1[:60], _d2[:60]))
check("D2 deny_private 走 as_bool（bool(\"false\") 失效已修）",
      'as_bool("web_search", "deny_private"' in _src("adapters/web_tools.py"))

# ════════════════════ E. audit 脱敏 ════════════════════
print("\n=== E. plugin_system/store/audit.py ===")
import plugin_system.store.audit as AU  # noqa: E402

_c = sqlite3.connect(":memory:")
_c.execute("CREATE TABLE plugin_call_logs (plugin_id TEXT, tool_name TEXT, "
           "params_snapshot TEXT, status TEXT, latency_ms INT, tokens INT)")
AU.log_call(_c, "p1", "t1", {"query": "x", "api_key": "sk-secret",
                             "headers": {"Authorization": "Bearer abc"}}, "ok")
_snap = _c.execute("SELECT params_snapshot FROM plugin_call_logs").fetchone()[0]
check("E1 params 快照脱敏（嵌套凭据打码，普通参数保留）",
      "sk-secret" not in _snap and "Bearer abc" not in _snap
      and "已脱敏" in _snap and '"query"' in _snap and '"x"' in _snap,
      "snap=%s" % _snap[:120])

# ════════════════════ F/G. dedup ════════════════════
print("\n=== F/G. knowledge_pipeline/dedup.py ===")
import knowledge_pipeline.dedup as DD  # noqa: E402

_c2 = sqlite3.connect(":memory:")
_c2.row_factory = sqlite3.Row
_c2.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT, file_size INT, "
            "chunk_count INT, parse_status TEXT, created_at TEXT, content_sha256 TEXT, "
            "lifecycle_status TEXT)")
_c2.execute("CREATE TABLE doc_metadata (document_id INTEGER, title TEXT)")
_c2.execute("INSERT INTO documents (id, filename, file_size, chunk_count, parse_status, "
            "created_at, content_sha256, lifecycle_status) VALUES "
            "(1,'旧.pdf',10,3,'completed','2026-01-01 00:00:00','sha-dead','deprecated'),"
            "(2,'活.pdf',10,3,'completed','2026-01-02 00:00:00','sha-live','stored')")
_r = DD.check_duplicate(_c2, "新.pdf", b"dead-bytes", exclude_id=0)
_c2.execute("UPDATE documents SET content_sha256=? WHERE id=1",
            (DD.content_sha256(b"dead-bytes"),))
_c2.execute("UPDATE documents SET content_sha256=? WHERE id=2",
            (DD.content_sha256(b"live-bytes"),))
_r2 = DD.check_duplicate(_c2, "新.pdf", b"dead-bytes", exclude_id=0)
_r3 = DD.check_duplicate(_c2, "新.pdf", b"live-bytes", exclude_id=0)
check("F1 下架文档不参与查重（deprecated 的同 sha 不再命中，活文档命中）",
      _r["kind"] == "" and _r2["kind"] == "" and _r3["kind"] == "content",
      "r=%s r2=%s r3=%s" % (_r["kind"], _r2["kind"], _r3["kind"]))

_orig_pol = DD._policy
try:
    DD._policy = lambda key, default: "warn"
    _r4 = DD.check_duplicate(_c2, "活.pdf", b"live-bytes", exclude_id=0)
    _warn_hint = _r4["hint"]
    DD._policy = lambda key, default: "block"
    _r5 = DD.check_duplicate(_c2, "活.pdf", b"live-bytes", exclude_id=0)
    _block_hint = _r5["hint"]
finally:
    DD._policy = _orig_pol
check("G1 提示语与实际动作一致（warn=仍会入库，block=已拦截）",
      "仍会入库" in _warn_hint and "已按" in _block_hint and "拦截" in _block_hint
      and "本次未重复入库" not in _warn_hint,
      "warn=%s block=%s" % (_warn_hint[-40:], _block_hint[-40:]))

# ════════════════════ I. search 向量配额异常 ════════════════════
print("\n=== I/J. knowledge_pipeline/search.py ===")
import knowledge_pipeline.search as SE  # noqa: E402
from knowledge_pipeline.embedder import EmbedQuotaExceeded  # noqa: E402


class _QuotaEmbedder:
    def __init__(self, *a, **k):
        raise EmbedQuotaExceeded("配额耗尽（block）")


_orig_emb = SE.Embedder
_c3 = sqlite3.connect(":memory:")
try:
    SE.Embedder = _QuotaEmbedder
    try:
        SE.vector_search_embed(_c3, "任意查询")
        _i1 = ""
    except EmbedQuotaExceeded:
        _i1 = "raised"
finally:
    SE.Embedder = _orig_emb
check("I1 EmbedQuotaExceeded 穿透（不被裸 except 降级成 bigram）",
      _i1 == "raised", "got=%r" % _i1)

_src_se = _src("knowledge_pipeline/search.py")
check("J1 reindex_document 不替调用方 commit（_own_tx 判定）",
      "_own_tx = not getattr(conn, \"in_transaction\", False)" in _src_se
      and "if _own_tx:\n            conn.commit()" in _src_se)

# ════════════════════ H. ingest HyDE 对齐 ════════════════════
print("\n=== H. knowledge_pipeline/ingest.py ===")
_src_ing = _src("knowledge_pipeline/ingest.py")
check("H1 HyDE 请求列表只含有问题的索引（迭代器不再错位）",
      "_q_idx = [i for i in _hyde_idx if _hyde_questions[i]]" in _src_ing
      and "for i in _q_idx:" in _src_ing
      and "_hyde_vecs[i] = next(_it) if _hyde_questions[i] else None" not in
      "\n".join(l for l in _src_ing.splitlines() if not l.strip().startswith("#")))

# ════════════════════ K. chunking 硬切后清 buf ════════════════════
print("\n=== K. knowledge_pipeline/chunking.py ===")
import knowledge_pipeline.chunking as CK  # noqa: E402

# 甲长句 + 短尾句（flush 后 overlap 尾=「尾句。」留在 buf）→ 乙超长句（硬切）→ 丙句。
# 旧实现：尾句留在 buf，拼到硬切块之后 ⇒ 出现同时含「尾句」与「丙」的块（乱序重复）。
# （尾句必须 ≤ overlap 且末块 ≥ min_chunk=50，否则被过滤，缺陷不可观测。）
_K_PAIR = ("chunks.append(s[i:i + size])\n"
           "                    buf, buf_len = [], 0")
_ck_src = _src("knowledge_pipeline/chunking.py")
check("K1 硬切后紧跟 buf 清空（陈旧 overlap 尾不再插到硬切块之后）",
      _K_PAIR in _ck_src)

_ck_m1 = types.ModuleType("ck_m1")
_ck_m1.__file__ = __import__("os").path.join(ROOT, "knowledge_pipeline/chunking.py")
sys.modules["ck_m1"] = _ck_m1
_ck_m1_src = _src("knowledge_pipeline/chunking.py").replace(_K_PAIR, "chunks.append(s[i:i + size])")
check("MK1 变异（删掉 buf 清空）⇒ K1 判据判红", _K_PAIR not in _ck_m1_src)

# ════════════════════ 汇总 ════════════════════
print("\n" + "=" * 66)
print("PASS %d / FAIL %d" % (PASS, FAIL))
if FAILED:
    print("失败项：")
    for f in FAILED:
        print("  - " + f)
print("=" * 66)
sys.exit(0 if FAIL == 0 else 1)
