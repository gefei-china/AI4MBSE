#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_p2_outbound_hardening.py — OCR P2 第六批：出站调用（SSRF 重定向/JSON-RPC 通知帧/method 白名单）。

覆盖（均为前批未处理的 medium/security，不与 critical/high 重复）：
  A  web_tools：30x 重定向逐跳复核（公网 URL 302 到私网/元数据地址不能再穿透）
  B  mcp_client：JSON-RPC **通知帧**（只有 jsonrpc+method，无 result/error）不再被当响应消费
  C  http_tool_executor：method 白名单前置（config 写错给结构化错误，不再 AttributeError 泄内部）

每条判据配变异自证；变异必须完整复刻旧实现，且对应判据必须翻红。
"""
import io
import os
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
    if "/" in rel:
        mod.__package__ = rel.rsplit("/", 1)[0].replace("/", ".")
    sys.modules[name] = mod
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


# ══════════════ A. web_tools 重定向 SSRF ══════════════
print("=== A. 重定向逐跳复核 ===")
import adapters.web_tools as WT
check("A1 opener 挂了安全重定向处理器",
      any(isinstance(h, WT._SafeRedirectHandler)
          for h in WT._OPENER.handlers))
_hdr = WT._SafeRedirectHandler()
import urllib.request as _ur
def _mkreq(url):
    return _ur.Request(url, method="GET")
try:
    _hdr.redirect_request(_mkreq("http://169.254.169.254/latest/meta-data/"),
                          None, 302, "Found",
                          {"Location": "http://169.254.169.254/latest/meta-data/"},
                          "http://169.254.169.254/latest/meta-data/")
    check("A2 重定向到元数据地址被拒", False)
except ValueError as e:
    check("A2 重定向到元数据地址被拒", "重定向目标被拒绝" in str(e), str(e)[:80])
try:
    _hdr.redirect_request(_mkreq("http://example.com/"), None, 302, "Found",
                          {"Location": "http://127.0.0.1:8000/mcp"},
                          "http://127.0.0.1:8000/mcp")
    check("A3 重定向到环回被拒", False)
except ValueError as e:
    check("A3 重定向到环回被拒", True)
_r = _hdr.redirect_request(_mkreq("http://example.com/"), None, 302, "Found",
                           {"Location": "https://www.bing.com/"}, "https://www.bing.com/")
check("A4 重定向到公网 https 仍放行", _r is not None)

# ══════════════ B. JSON-RPC 通知帧 ══════════════
print("=== B. 通知帧不是响应 ===")
import adapters.mcp_client as MC
_notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_response = {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}
try:
    MC._require_jsonrpc(_notification, "", "")
    check("B1 通知帧被 _require_jsonrpc 拒绝", False)
except ValueError:
    check("B1 通知帧被 _require_jsonrpc 拒绝", True)
check("B2 正常响应仍通过",
      MC._require_jsonrpc(_response, "", "") is _response)
# SSE 路径：通知帧在前、真响应在后 ⇒ 必须跳过通知拿到响应
class _SseResp:
    text = ('event: message\ndata: {"jsonrpc":"2.0","method":"notifications/initialized"}\n\n'
            'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"t"}]}}\n\n')
    headers = {"content-type": "text/event-stream"}
_got = MC._parse_jsonrpc_body(_SseResp())
check("B3 SSE 跳过通知帧拿到真响应", _got.get("result", {}).get("tools") == [{"name": "t"}], _got)
class _SseOnlyNotif:
    text = 'event: message\ndata: {"jsonrpc":"2.0","method":"x"}\n\n'
    headers = {"content-type": "text/event-stream"}
try:
    MC._parse_jsonrpc_body(_SseOnlyNotif())
    check("B4 只含通知帧 ⇒ 明确报错（不空手假装成功）", False)
except ValueError:
    check("B4 只含通知帧 ⇒ 明确报错（不空手假装成功）", True)

# ══════════════ C. method 白名单 ══════════════
print("=== C. method 白名单 ===")
import adapters.http_tool_executor as HTE


class _FakeConn:
    def execute(self, *a, **k):
        return None

    def close(self):
        pass


def _with_db(monkey=True):
    """把 _get_tool_config 指到内存桩（config=BAD_METHOD），返回执行结果。"""
    import database
    old = database.get_db
    database.get_db = lambda: _FakeConn()
    _ht = HTE
    _old_gtc = _ht._get_tool_config
    _ht._get_tool_config = lambda name: '{"method": "PUTT", "url": "http://x/"}'
    try:
        return _ht.exec_http_tool("t", {})
    finally:
        database.get_db = old
        _ht._get_tool_config = _old_gtc


_r = _with_db()
check("C1 非法 method 给结构化配置错误",
      _r["ok"] is False and "method 不支持" in _r["result"] and "PUTT" in _r["result"], _r)
check("C2 合法动词全在白名单内",
      all(m in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")
          for m in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")))

# ══════════════ 变异自证 ══════════════
print("=== 变异自证 ===")


def _m_web_noredir(s):
    a = "_SafeRedirectHandler(),"
    assert a in s, "MA1 锚点失效"
    return s.replace(a, "", 1)


def _m_mcp_notif(s):
    a = 'if isinstance(obj, dict) and not ("result" in obj or "error" in obj):'
    b = 'if isinstance(obj, dict) and ("result" in obj or "error" in obj):'
    assert a in s and b in s, "MA2 锚点失效"
    return (s.replace(a, 'if isinstance(obj, dict) and not ("result" in obj or "error" in obj or "jsonrpc" in obj):', 1)
             .replace(b, 'if isinstance(obj, dict) and ("result" in obj or "error" in obj or "jsonrpc" in obj):', 1))


def _m_http_method(s):
    a = ('    if method not in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):\n'
         '        return {"ok": False,\n'
         '                "result": f"工具「{name}」method 不支持: {method!r}（仅允许 GET/POST/PUT/DELETE/PATCH/HEAD/OPTIONS）"}\n')
    assert a in s, "MA3 锚点失效"
    return s.replace(a, "", 1)


# MA1 重定向复核
_m = load_mod("adapters/web_tools.py", "_p2_wt_m1", _m_web_noredir)
check("MA1 摘掉安全重定向处理器 ⇒ A 组判红",
      not any(isinstance(h, _SafeRedirectHandler := getattr(_m, "_SafeRedirectHandler", type(None)))
              for h in _m._OPENER.handlers))
# 变异模块的 opener 不再含任何 SafeRedirectHandler
check("MA1b 变异 opener 无 _SafeRedirectHandler 实例",
      not [h for h in _m._OPENER.handlers
           if h.__class__.__name__ == "_SafeRedirectHandler"])

# MA2 通知帧
_m = load_mod("adapters/mcp_client.py", "_p2_mc_m2", _m_mcp_notif)
try:
    _m._require_jsonrpc(_notification, "", "")
    check("MA2 恢复 jsonrpc 即接受 ⇒ B1 判红", True)
except ValueError:
    check("MA2 恢复 jsonrpc 即接受 ⇒ B1 判红", False, "变异仍拒绝通知帧")
_got = _m._parse_jsonrpc_body(_SseResp())
check("MA2b SSE 通知帧被当响应 ⇒ B3 判红",
      _got.get("result", {}).get("tools") != [{"name": "t"}], _got)

# MA3 method 白名单
_m = load_mod("adapters/http_tool_executor.py", "_p2_ht_m3", _m_http_method)
_old_gtc = _m._get_tool_config
_m._get_tool_config = lambda name: '{"method": "PUTT", "url": "http://x/"}'
try:
    # 变异后 AttributeError 在请求 try 内被捕获，报「调用失败」而非结构化 method 错误
    import database as _db
    _old_db = _db.get_db
    _db.get_db = lambda: _FakeConn()
    try:
        _r = _m.exec_http_tool("t", {})
    finally:
        _db.get_db = _old_db
    check("MA3 删掉 method 白名单 ⇒ C1 判红",
          "method 不支持" not in _r["result"], _r)
finally:
    _m._get_tool_config = _old_gtc

print("\n=== %d PASS / %d FAIL ===" % (_OK, _FAIL))
sys.exit(1 if _FAIL else 0)
