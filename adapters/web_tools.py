# -*- coding: utf-8 -*-
"""web_search / web_fetch —— 联网搜索与网页正文抓取（本地工具，2026-10-17 米爸需求）。

背景：模型知识有截止日期，问「特斯拉最新的飞行汽车」这类时效性问题答不了。
本模块给 Agent 一条从互联网获取最新消息的通道（read-only，无需人工确认）。

引擎选择（2026-10-17 实测本机网络）：
- 主引擎 Bing（cn.bing.com → www.bing.com 回退）：国内可达、结果保真
  （⚠️ 必须用 urlencode 完整参数 + Accept-Language 头——实测 + 号拼接且无
  语言头时 cn.bing 会把查询截断到第一个词，搜「特斯拉 飞行汽车」只回「特」）；
- DuckDuckGo：本机代理 502 不可达（备用，通的环境自动生效）；
- 百度：本机 SSL 被中断（备用，通的环境自动生效）。

执行通道：标准库 urllib（.venv 无 requests/bs4，不引第三方）；代理跟随环境变量
（企业代理下走代理，清了 env 就直连，与平台其他出网组件同口径）。
"""
import http.cookiejar
import html as _html
import logging
import re
import urllib.parse
import urllib.request

__all__ = ["exec_tool", "WEB_TOOL_NAMES"]

WEB_TOOL_NAMES = ("web_search", "web_fetch")

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
_HEADERS = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
_TIMEOUT_S = 15

#: 会话化 opener（带 cookie）
# 2026-12-01 OCR P2（SSRF）：urllib 默认跟随 30x 重定向，而白名单/DNS 复核
# 只打在**最初**的 URL 上 —— 一个公网 URL 302 到 http://169.254.169.254/ 或
# 内网地址，就能穿透全部两道检查。重定向的每一跳必须过同一套判据。
class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """重定向逐跳复核：目标必须是公网 http(s)（deny_private 恒生效）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, why = is_allowed_url(newurl, (), True)
        if not ok:
            raise ValueError("重定向目标被拒绝（%s）：%s" % (why, str(newurl)[:200]))
        _check_resolved(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(
    _SafeRedirectHandler(),
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def is_allowed_url(url: str, allow_hosts=(), deny_private: bool = True) -> tuple[bool, str]:
    """B2-3 网络白名单判据（纯函数，零 IO）。"""
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return False, "仅允许 http/https"
        host = (parsed.hostname or "").lower()
        if not host:
            return False, "URL 无主机名"
        if deny_private:
            if host in ("localhost", "::1") or host.endswith(".localhost"):
                return False, "拒绝环回地址"
            ip = None
            try:
                import ipaddress as _ip
                ip = _ip.ip_address(host)
            except Exception:
                pass
            if ip is not None and (ip.is_loopback or ip.is_private or ip.is_link_local
                                   or ip.is_reserved or ip.is_multicast):
                return False, "拒绝私网/保留地址"
        hosts = [str(x).strip().lower() for x in (allow_hosts or ()) if str(x).strip()]
        if hosts and not any(host == h or (h.startswith("*.") and host.endswith(h[1:]))
                             for h in hosts):
            return False, "主机不在白名单"
        return True, ""
    except Exception as e:
        return False, "URL 解析失败: %s" % str(e)[:80]

def _check_resolved(url: str) -> None:
    """deny_private 的 DNS 复核：域名必须解析到公网地址。

    与 `is_allowed_url`（纯函数零 IO）分离：本函数做真实解析，只在发起请求前调用。
    """
    import ipaddress as _ip
    import socket as _socket
    host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    if not host:
        return
    try:
        infos = _socket.getaddrinfo(host, None)
    except Exception as e:
        raise ValueError("域名解析失败（%s）：%s" % (host, str(e)[:80]))
    for info in infos:
        try:
            ip = _ip.ip_address(info[4][0])
        except Exception:
            continue
        if (ip.is_loopback or ip.is_private or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            raise ValueError("拒绝私网/保留地址（%s 解析到 %s）" % (host, ip))


def _get(url: str, check_whitelist: bool = True) -> str:
    """抓取网页。`check_whitelist` 区分「用户给定的 URL」与「固定引擎 URL」。

    ★ 2026-11-18 修一个真实可用性缺陷（B2-3 引入）：白名单此前对**所有**出网
    请求生效，而 `web_search` 的引擎地址（bing / ddg / baidu）同样经由本函数
    ⇒ 一旦用户把 `allow_hosts` 设成自己要访问的域名，**搜索功能整体失效**
    （实测五个引擎全部被「主机不在白名单」拒绝，症状是"搜什么都说失败"，
    且报错指向白名单，不指向真实原因）。

    判据：引擎 URL 由 `_engines()` 用 urlencode 拼装、目标主机写死在代码里，
    不含任何用户可控的主机名 ⇒ 它不属于"白名单要约束的对象"。
    白名单的语义是「这台机器只许访问这些外部主机」，管的是**用户/模型给定的
    网址**；把内建检索源也纳进来只会自断通道。

    `deny_private` 仍对两者都生效（引擎都是公网域名，不受影响；
    但保留这条可防"有人把 base_url 配成本机"的配置漂移）。
    """
    try:
        from core import config as _cfg_nw
        _allow = _cfg_nw.get("web_search", "allow_hosts", "") or ""
        # bool("false") 是 True ⇒ 配置写 false 根本关不掉；必须走 as_bool
        _deny_private = _cfg_nw.as_bool("web_search", "deny_private", True)
    except Exception:
        _allow, _deny_private = "", True
    _hosts = [x for x in str(_allow).split(",") if x.strip()] if check_whitelist else []
    ok, why = is_allowed_url(url, _hosts, _deny_private)
    if not ok:
        raise ValueError("web_fetch 已拒绝：%s" % why)
    if _deny_private:
        # ★ 2026-12-01（OCR high）：deny_private 原先只对**字面 IP** 生效
        # （ip_address(host) 解析失败即放行），任何解析到 127.0.0.1 / 10.x /
        # 169.254.169.254 的域名都能穿透（nip.io 类服务、内网 DNS 名）。
        # 实际建立连接前先按 DNS 解析结果逐 IP 复核。
        _check_resolved(url)
    req = urllib.request.Request(url, headers=_HEADERS)
    raw = _OPENER.open(req, timeout=_TIMEOUT_S)
    body = raw.read()
    # 编码按响应声明取：强制 utf-8 + errors="ignore" 会把 GBK 页面静默解成空串
    charset = (raw.headers.get_content_charset() or "utf-8")
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _strip_tags(fragment: str) -> str:
    txt = re.sub(r"<[^>]+>", "", fragment)
    return _html.unescape(txt).strip()


def _bing_rss(xml: str, limit: int) -> list:
    """Bing 官方 RSS 输出（format=rss）：结构化、无反爬降级，主引擎首选。
    （HTML 版 b_algo 会被 Bing 对机器人流量软降级——首页塞无关结果，2026-10-17 实测。）"""
    out = []
    for it in re.findall(r"<item>(.*?)</item>", xml, re.S)[:limit]:
        tm = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", it, re.S)
        lm = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", it, re.S)
        dm = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", it, re.S)
        out.append({"title": _strip_tags(tm.group(1)) if tm else "",
                    "url": (lm.group(1).strip() if lm else ""),
                    "snippet": _strip_tags(dm.group(1))[:200] if dm else ""})
    return [x for x in out if x["url"]]


def _bing(html: str, limit: int) -> list:
    out = []
    for it in re.findall(r'<li class="b_algo"(.*?)</li>', html, re.S)[:limit]:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', it, re.S)
        if not m:
            continue
        url, title = m.group(1), _strip_tags(m.group(2))
        sm = re.search(r"<p[^>]*>(.*?)</p>", it, re.S)
        snip = _strip_tags(sm.group(1))[:200] if sm else ""
        out.append({"title": title, "url": url, "snippet": snip})
    return out


def _ddg(html: str, limit: int) -> list:
    out = []
    links = re.findall(r'<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S)
    snips = re.findall(r'<td[^>]*class="result-snippet"[^>]*>(.*?)</td>', html, re.S)
    for i, (url, title) in enumerate(links[:limit]):
        out.append({"title": _strip_tags(title), "url": url,
                    "snippet": _strip_tags(snips[i])[:200] if i < len(snips) else ""})
    return out


def _baidu(html: str, limit: int) -> list:
    out = []
    for m in re.finditer(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        out.append({"title": _strip_tags(m.group(2)), "url": m.group(1), "snippet": ""})
        if len(out) >= limit:
            break
    return out


def _engines(query: str, limit: int):
    # ⚠️ 主引擎 = Bing RSS（format=rss）：官方结构化输出、无反爬降级（2026-10-17 实测
    #   HTML 版 b_algo 会被机器人流量软降级——首页塞无关结果）。
    # ⚠️ 空格必须编码为 %20（urllib.parse.quote）：+ 号拼接曾致查询截词。
    qp = urllib.parse.quote(query)
    yield ("bing-rss", f"https://www.bing.com/search?q={qp}&format=rss", _bing_rss)
    yield ("bing", f"https://www.bing.com/search?q={qp}", _bing)
    yield ("bing-cn", f"https://cn.bing.com/search?q={qp}&mkt=zh-CN&setlang=zh-hans", _bing)
    yield ("ddg", f"https://lite.duckduckgo.com/lite?q={qp}", _ddg)
    yield ("baidu", f"https://www.baidu.com/s?wd={qp}", _baidu)


def _authentic(items: list, query: str) -> bool:
    """结果保真校验：cn.bing 对无 cookie 的程序化请求会**偶发降级**——把查询截断到
    第一个词（实测搜「特斯拉 飞行汽车」回「特」字字典，2026-10-17）。
    ⚠️ 校验必须打在**结果条目**上而非整页——降级页的相关搜索推荐区也可能含查询词，
    整页校验会误放行（实测踩坑）。条目 title/snippet 里任一 ≥2 字实词出现才算可信。"""
    terms = [w for w in re.split(r"[\s,，。？?！!]+", query) if len(w) >= 2]
    if not terms or not items:
        return bool(items)
    for it in items:
        blob = (it.get("title") or "") + (it.get("snippet") or "")
        if any(t in blob for t in terms):
            return True
    return False


def _api_search(query: str, limit: int) -> dict | None:
    """配置化的正式搜索 API 通道（免费抓取链的上一级，配了 key 就优先走）。

    config: [web_search] provider = tavily | bocha ；api_key = ...
    - tavily:  POST https://api.tavily.com/search（国际，免费档 1000 次/月）
    - bocha:   POST https://api.bochaai.com/v1/web-search（国内博查，对标 Bing API）
    未配置返回 None（静默落免费链）。API 恒保真，无降级问题。
    """
    try:
        from core import config as _cfg
        provider = str(_cfg.get("web_search", "provider", "") or "").strip().lower()
        key = str(_cfg.get("web_search", "api_key", "") or "").strip()
    except Exception:
        return None
    if not provider or not key:
        return None
    try:
        import json as _json
        if provider == "tavily":
            req = urllib.request.Request(
                "https://api.tavily.com/search",
                data=_json.dumps({"api_key": key, "query": query,
                                  "max_results": limit, "search_depth": "basic"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            _check_resolved("https://api.tavily.com/search")
            _raw = _OPENER.open(req, timeout=_TIMEOUT_S)
            data = _json.loads(_raw.read().decode(_raw.headers.get_content_charset() or "utf-8", "replace"))
            items = [{"title": r.get("title", ""), "url": r.get("url", ""),
                      "snippet": str(r.get("content", ""))[:200]}
                     for r in (data.get("results") or [])][:limit]
        elif provider == "bocha":
            req = urllib.request.Request(
                "https://api.bochaai.com/v1/web-search",
                data=_json.dumps({"query": query, "summary": True, "count": limit}).encode(),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
                method="POST")
            _check_resolved("https://api.bochaai.com/v1/web-search")
            _raw = _OPENER.open(req, timeout=_TIMEOUT_S)
            data = _json.loads(_raw.read().decode(_raw.headers.get_content_charset() or "utf-8", "replace"))
            pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
            items = [{"title": r.get("name", ""), "url": r.get("url", ""),
                      "snippet": str(r.get("summary") or r.get("snippet", ""))[:200]}
                     for r in pages][:limit]
        else:
            return None
        if not items:
            return {"ok": False, "result": f"{provider} API 返回空结果"}
        lines = [f"[{provider} api · {len(items)} 条结果]"]
        for i, it in enumerate(items, 1):
            lines.append(f"{i}. {it['title']}\n   {it['url']}"
                         + (f"\n   {it['snippet']}" if it["snippet"] else ""))
        lines.append("（信息来自互联网搜索，注意核对时效与来源）")
        return {"ok": True, "result": "\n".join(lines)}
    except Exception as e:    # noqa: BLE001
        # 2026-12-01 OCR P2：返回 None（而非 False 结果）—— 一次 API 抖动（超时/
        # 配额耗尽/key 临时失效）不应让整条可用的免费搜索链短路。调用方对 None
        # 的语义就是「API 通道本次不可用，继续走引擎链」。
        logging.getLogger("mbse.web_tools").warning(
            "%s API 调用失败（回落免费搜索链）: %s: %s",
            provider, type(e).__name__, str(e)[:120])
        return None


def web_search(args: dict) -> dict:
    """联网搜索。优先配置化 API（保真），落免费抓取链（多引擎+保真校验+退避重试）。"""
    query = str(args.get("query") or "").strip()
    if not query:
        return {"ok": False, "result": "搜索失败：query 不能为空"}
    try:
        limit = max(1, min(int(args.get("max_results") or 5), 10))
    except Exception:
        limit = 5
    _api = _api_search(query, limit)
    if _api is not None and _api.get("ok") is True:
        return _api
    _errs = []
    if _api is not None:
        # 2026-12-01 OCR P2：API「已配置但返回空结果」也是本次不可用，
        # 失败原因并入错误清单后继续走免费链（与异常分支返回 None 同语义）。
        _errs.append("api: " + str(_api.get("result") or "本次不可用")[:120])
    # 两轮引擎循环：Bing 对代理出口 IP 有**间歇性降级**（同一 URL 时好时坏，
    # 2026-10-17 实测），第一轮全败后隔 3s 重试一轮（只重试 Bing 系）。
    import time as _time
    for _round in range(2):
        for name, url, parser in _engines(query, limit):
            if _round == 1 and name not in ("bing", "bing-cn"):
                continue    # 第二轮只重试主引擎
            try:
                # 引擎地址写死在 _engines() 里、不含用户可控主机 ⇒ 不受域名白名单约束
                html = _get(url, check_whitelist=False)
                items = parser(html, limit)
                if not items:
                    _errs.append(f"{name}: 无结果")
                    continue
                if not _authentic(items, query):
                    _errs.append(f"{name}: 结果与查询不符（引擎降级）")
                    continue
                lines = [f"[{name} · {len(items)} 条结果]"]
                for i, it in enumerate(items, 1):
                    lines.append(f"{i}. {it['title']}\n   {it['url']}"
                                 + (f"\n   {it['snippet']}" if it["snippet"] else ""))
                lines.append("（信息来自互联网搜索，注意核对时效与来源）")
                return {"ok": True, "result": "\n".join(lines)}
            except Exception as e:    # noqa: BLE001
                _errs.append(f"{name}: {type(e).__name__}: {str(e)[:60]}")
        if _round == 0:
            _time.sleep(3)
    return {"ok": False,
            "result": ("搜索失败（各引擎均不可达或无结果）：" + "；".join(_errs)[:400]
                       + "。网络可能受限，请如实告知用户无法联网检索，不要编造最新消息。")}


def web_fetch(args: dict) -> dict:
    """抓取网页正文（去 script/style，按段落聚合文本）。异常不抛出。"""
    url = str(args.get("url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return {"ok": False, "result": "抓取失败：url 必须以 http(s):// 开头"}
    try:
        limit = max(500, min(int(args.get("max_chars") or 6000), 20000))
    except Exception:
        limit = 6000
    try:
        html = _get(url)
        html = re.sub(r"<(script|style|noscript|svg|nav|footer)[^>]*>.*?</\1>", " ", html,
                      flags=re.S | re.I)
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        title = _strip_tags(title_m.group(1))[:120] if title_m else ""
        paras = [_strip_tags(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", html, re.S)]
        paras = [p for p in paras if len(p) >= 20]
        body = "\n".join(paras)[:limit] if paras else _strip_tags(html)[:limit]
        if not body.strip():
            return {"ok": False, "result": "抓取成功但未提取到正文（页面可能是纯脚本渲染），可换搜索结果里的其他链接。"}
        return {"ok": True, "result": f"[{title or url}]\n{body}"}
    except Exception as e:    # noqa: BLE001
        return {"ok": False, "result": f"抓取失败: {type(e).__name__}: {str(e)[:150]}（网络受限或页面不可达，请如实说明）"}


_HANDLERS = {"web_search": web_search, "web_fetch": web_fetch}


def exec_tool(name: str, arguments: dict | None = None) -> dict:
    """统一入口（对齐 file_tools.exec_file_tool 风格）：异常不抛出，返回 {"ok", "result"}。"""
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"ok": False, "result": f"未知联网工具: {name}"}
    try:
        return handler(arguments or {})
    except Exception as e:    # noqa: BLE001
        return {"ok": False, "result": f"联网工具执行失败: {str(e)[:200]}"}


WEB_TOOL_DEFS = [
    {"name": "web_search",
     "description": ("联网搜索互联网最新消息（多引擎：Bing→DuckDuckGo→百度自动回退）；"
                     "参数 query:str, max_results:int 可选(默认5)；时效性问题（最新/今天/新闻）必用"),
     "version": "v1.0", "side_effect": "read", "risk_level": "low",
     "input_schema": {"type": "object",
                      "properties": {"query": {"type": "string", "description": "搜索关键词"},
                                     "max_results": {"type": "integer", "description": "返回条数，默认5"}},
                      "required": ["query"]}},
    {"name": "web_fetch",
     "description": ("抓取指定网页的正文文本（去脚本/样式，提取段落）；"
                     "参数 url:str, max_chars:int 可选(默认6000)；配合 web_search 的结果链接深读"),
     "version": "v1.0", "side_effect": "read", "risk_level": "low",
     "input_schema": {"type": "object",
                      "properties": {"url": {"type": "string", "description": "网页地址"},
                                     "max_chars": {"type": "integer", "description": "正文截断长度，默认6000"}},
                      "required": ["url"]}},
]
