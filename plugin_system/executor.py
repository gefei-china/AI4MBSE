"""沙箱执行器：Skill / MCP 两类插件的最小执行（对齐设计方案 §5.1 运行时层）。

D-3（决策 C：先子进程后容器）：P0 采用「子进程隔离 + 环境裁剪 + 超时限制」，
P1 升级为容器。执行方式统一经 _run_script()：subprocess 内运行，与主进程隔离，
崩溃/死循环不影响服务。

- run_skill(plugin, args)：读取插件目录 SKILL.md（frontmatter + 正文），
  在子进程内解析并返回可执行指令包（name/description/allowed_tools/instructions）。
- run_mcp(plugin, tool, params)：读取 server.json（base_url/transport/auth/tools），
  子进程内发起 streamable_http JSON-RPC 调用（initialize → tools/call），零外部依赖。
"""
import json
import logging
import os
import subprocess
import sys
import time

from . import store

logger = logging.getLogger("mbse.plugin.executor")

# 子进程超时（秒）：网络调用放宽，本地解析收紧
SCRIPT_TIMEOUT = 20
# 2026-12-01 OCR 审查（high）：外层子进程预算必须**严格大于**内层各步之和。
# 子脚本内层超时：initialize to=8 + tools/list to=8 + tools/call to=15 ⇒ 最坏 31s
# + 解释器启动；外层 15s 会在内层还活着时把它杀掉，返回泛化的「执行超时」
# 而非结构化 fail(...)（诊断信息全丢）。40 = 31 + 启动/调度余量。
MCP_TIMEOUT = 40
# 子进程环境裁剪：仅保留最小 PATH/系统变量，剔除可能引发副作用的密钥
_SAFE_ENV = {
    "PATH": os.environ.get("PATH", ""),
    "TEMP": os.environ.get("TEMP", ""),
    "TMP": os.environ.get("TMP", ""),
    "PYTHONIOENCODING": "utf-8",
}


def _run_script(code, timeout=SCRIPT_TIMEOUT, argv=None, stdin_payload=None):
    """子进程隔离执行 python 代码。返回 {ok, stdout, stderr, error, latency_ms}。

    stdin_payload：长载荷/敏感参数经 stdin 传入，不进 sys.argv
    （2026-12-01 OCR 第十一批：argv 对同机用户可见，且 Windows/E2BIG 有长度上限）。
    argv 保留兼容旧调用；新路径一律 stdin。
    """
    t0 = time.time()
    try:
        cmd = [sys.executable, "-c", code] + (list(argv or []))
        proc = subprocess.run(
            cmd,
            # 2026-12-01 OCR P2：子进程强制 PYTHONIOENCODING=utf-8，
            # 父进程若按 GBK/cp936 locale 解码会乱码或 UnicodeDecodeError ⇒
            # 静默降级成"输出不可解析"。显式 UTF-8 + replace 与子进程同口径。
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            input=stdin_payload,
            timeout=timeout,
            env=_SAFE_ENV, cwd=os.path.dirname(os.path.abspath(__file__)),
        )
        latency = int((time.time() - t0) * 1000)
        if proc.returncode != 0:
            return {"ok": False, "stdout": proc.stdout[:2000], "stderr": proc.stderr[:2000],
                    "error": proc.stderr.strip()[-500:] or "exit code %s" % proc.returncode,
                    "latency_ms": latency}
        return {"ok": True, "stdout": proc.stdout[:4000], "stderr": proc.stderr[:1000],
                "error": "", "latency_ms": latency}
    except subprocess.TimeoutExpired:
        return {"ok": False, "stdout": "", "stderr": "", "error": f"执行超时（>{timeout}s）",
                "latency_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "stdout": "", "stderr": "", "error": str(e),
                "latency_ms": int((time.time() - t0) * 1000)}


# ─────────────────────────── Skill 执行器 ───────────────────────────
def run_skill(plugin, args=None):
    """Skill 插件执行：解析 SKILL.md → 返回指令包（供工坊注入上下文/执行工具）。

    SKILL.md 缺失时降级：用 manifest.description 生成最小指令包（便于 P0 无文件调试）。
    """
    plugin_id = plugin.get("plugin_id") or plugin.get("id")
    args = args or {}
    md = store.read_skill_md(plugin_id)
    if md is None:
        # 降级：清单内联描述生成指令包（P0 允许无文件创建调试）
        try:
            manifest = json.loads(plugin.get("manifest_json") or "{}")
        except Exception as e:
            # 2026-12-01 OCR P2：manifest_json 损坏时裸 loads 直接冒出 execute()
            #（违背「永不 raise」契约）；降级为空清单并留痕。
            logging.getLogger("mbse.plugin.executor").warning(
                "manifest_json 解析失败（按空清单降级）plugin=%r: %s", plugin_id, e)
            manifest = {}
        md = (
            "---\nname: %s\ndescription: %s\nallowed-tools: %s\n---\n%s"
            % (manifest.get("name", ""), manifest.get("description", ""),
               " ".join((manifest.get("permissions") or {}).get("tools", [])),
               "（该插件尚未上传 SKILL.md，使用清单 description 作为指令源）")
        )
    # 在子进程内解析 frontmatter + 正文（隔离解析失败风险；P2-2 复用 skills.parser 唯一实现）
    code = (
        "import sys, json\n"
        "sys.path.insert(0, %r)\n"
        "md = json.loads(sys.stdin.read())\n"
        "from skills.parser import parse_frontmatter\n"
        "import re\n"
        "m = re.match(r'^---\\s*\\n(.*?)\\n---\\s*\\n?(.*)$', md, re.S)\n"
        "if not m:\n"
        "    print(json.dumps({'frontmatter': {}, 'body': md.strip()}, ensure_ascii=False)); sys.exit(0)\n"
        "kv = parse_frontmatter(md)\n"
        "print(json.dumps({'frontmatter': kv, 'body': m.group(2).strip()}, ensure_ascii=False))\n"
    ) % os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = _run_script(code, timeout=8, stdin_payload=json.dumps(md, ensure_ascii=False))
    if not r["ok"]:
        return {"ok": False, "error": r["error"], "latency_ms": r["latency_ms"]}
    try:
        parsed = json.loads(r["stdout"].strip().splitlines()[-1])
    except Exception as e:
        # 2026-12-01 OCR P2：解析降级要留痕 —— 否则 SKILL.md frontmatter 失效
        #（allowed_tools 白名单丢失）表现为「限制没生效」，谁也想不到是这里。
        logger.warning("SKILL.md 解析输出不可解析（按纯正文降级）plugin=%r: %s", plugin_id, e)
        parsed = {"frontmatter": {}, "body": md[:2000]}
    return {
        "ok": True,
        "kind": "skill",
        "plugin_id": plugin_id,
        "name": parsed.get("frontmatter", {}).get("name") or plugin.get("name"),
        "description": parsed.get("frontmatter", {}).get("description", ""),
        # 2026-11-29 OCR 审查（high）：skills.parser.parse_frontmatter 把
        # `allowed-tools`/`allowed_tools` 统一归一为 `allowed_tools`，且值是 list。
        # 原代码读连字符键得到 None ⇒ 恒空列表（若键对了 .split() 还会 AttributeError），
        # 工具白名单限制被静默关掉。
        "allowed_tools": (lambda v: (
            [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list)
            else str(v or "").split()
        ))(parsed.get("frontmatter", {}).get("allowed_tools") or
           parsed.get("frontmatter", {}).get("allowed-tools") or ""),
        "instructions": parsed.get("body", "")[:6000],
        "args_received": args,
        "latency_ms": r["latency_ms"],
    }


# ─────────────────────────── MCP 执行器 ───────────────────────────
def run_mcp(plugin, tool, params=None):
    """MCP 插件执行：server.json 描述 → streamable_http JSON-RPC 调用。

    支持 transport: streamable_http / http / sse（sse 仅探测，P1 接入 sse-client）。
    子进程隔离执行，超时 15s；调用失败结构化返回（不抛异常）。
    """
    plugin_id = plugin.get("plugin_id") or plugin.get("id")
    params = params or {}
    server = store.read_server_json(plugin_id)
    if server is None:
        # 降级：manifest.capabilities.mcp[0] 内联 server 信息
        try:
            manifest = json.loads(plugin.get("manifest_json") or "{}")
        except Exception as e:
            # 2026-12-01 OCR P2：manifest_json 损坏时裸 loads 冒出 execute()；降级留痕。
            logger.warning("manifest_json 解析失败（按无 server 处理）plugin=%r: %s",
                           plugin_id, e)
            manifest = {}
        caps = manifest.get("capabilities") or {}
        mcps = caps.get("mcp") or []
        if mcps and isinstance(mcps[0], dict) and mcps[0].get("server") and isinstance(mcps[0]["server"], dict):
            server = mcps[0]["server"]
        else:
            return {"ok": False, "error": "缺少 server.json（MCP 插件需配置 base_url/tools）", "latency_ms": 0}

    base_url = server.get("base_url") or ""
    transport = server.get("transport") or "streamable_http"
    if not base_url:
        return {"ok": False, "error": "server.json 缺少 base_url", "latency_ms": 0}

    known_tools = server.get("tools") or []
    code = (
        "import sys, json, urllib.request, urllib.error, time\n"
        "base_url, tool, params, known_tools = json.loads(sys.stdin.read())\n"
        "t0 = time.time()\n"
        "def post(payload, to=12):\n"
        "    req = urllib.request.Request(base_url, data=json.dumps(payload).encode(),\n"
        "        headers={'Content-Type': 'application/json'}, method='POST')\n"
        "    with urllib.request.urlopen(req, timeout=to) as resp:\n"
        "        body = resp.read().decode('utf-8', 'replace')\n"
        "        ct = resp.headers.get('Content-Type', '')\n"
        "    return pick_response(body, ct)\n"
        "def fail(msg, **kw):\n"
        "    out = {'ok': False, 'error': str(msg)[:500], 'latency_ms': int((time.time()-t0)*1000), 'degraded': True}\n"
        "    out.update(kw); print(json.dumps(out)); sys.exit(0)\n"
        "def pick_response(body, ct):\n"
        "    # 2026-12-01 OCR P2：通知帧（只有 jsonrpc+method，无 result/error）不是响应。\n"
        "    # Streamable HTTP 服务端常在真响应前后推通知帧；原取「最后一条 data」"
        "    # 会把通知当结果（ok=True 返回通知内容）。逐帧找带 result/error 的真响应。\n"
        "    if 'text/event-stream' not in (ct or ''):\n"
        "        return json.loads(body)\n"
        "    for l in body.splitlines():\n"
        "        l = l.strip()\n"
        "        if not l.startswith('data:'):\n"
        "            continue\n"
        "        p = l[5:].strip()\n"
        "        if not p or p == '[DONE]':\n"
        "            continue\n"
        "        try:\n"
        "            o = json.loads(p)\n"
        "        except Exception:\n"
        "            continue\n"
        "        if isinstance(o, dict) and ('result' in o or 'error' in o):\n"
        "            return o\n"
        "    raise ValueError('SSE 响应中未找到可解析的 JSON-RPC 响应帧')\n"
        "try:\n"
        "    tools = known_tools\n"
        "    if not tools:\n"
        "        # P2-1：无缓存工具列表时才做 initialize+tools/list（超时分级 8s），有缓存直接 tools/call 省 2 轮握手\n"
        "        post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {\n"
        "            'protocolVersion': '2024-11-05', 'capabilities': {}, 'clientInfo': {'name': 'zhiyuan-studio', 'version': '0.1.0'}}}, to=8)\n"
        "        tools_resp = post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}, to=8)\n"
        "        tools = [t['name'] for t in tools_resp.get('result', {}).get('tools', [])]\n"
        "    if tools and tool not in tools:\n"
        "        fail('工具 %s 不在 MCP 服务器工具列表: %s' % (tool, tools), tools=tools)\n"
        "    call = post({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': tool, 'arguments': params}}, to=15)\n"
        "    # 2026-11-29 OCR 审查（high）：JSON-RPC 错误响应（有 error、无 result）\n"
        "    # 此前被 `call.get('result', call)` 包装成 ok=True 上报，MCP 工具失败\n"
        "    # 在调用方与审计里都显示为成功。error / result.isError 一律走 fail。\n"
        "    if not isinstance(call, dict) or 'error' in call:\n"
        "        fail('MCP JSON-RPC error: %s' % json.dumps(call.get('error') if isinstance(call, dict) else call,\n"
        "                                                   ensure_ascii=False)[:500], tools=tools)\n"
        "    res = call.get('result', call)\n"
        "    if isinstance(res, dict) and res.get('isError'):\n"
        "        fail('MCP 工具返回 isError: %s' % json.dumps(res, ensure_ascii=False)[:500], tools=tools)\n"
        "    print(json.dumps({'ok': True, 'result': res, 'tools': tools, 'latency_ms': int((time.time()-t0)*1000), 'degraded': False}, ensure_ascii=False)); sys.exit(0)\n"
        "except urllib.error.HTTPError as e:\n"
        "    fail('HTTP %s: %s' % (e.code, e.read().decode('utf-8','replace')[:500]))\n"
        "except Exception as e:\n"
        "    fail(e)\n"
    )
    payload = [base_url, tool, params, known_tools]
    # 2026-12-01 OCR 审查（medium）：params 里混入非 JSON 序列化值（datetime/bytes…）
    # 会让这里直接抛 TypeError，违背「永不 raise、只回结构化结果」的函数契约。
    try:
        _argv = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as e:
        return {"ok": False, "error": f"工具参数不可 JSON 序列化: {str(e)[:200]}",
                "latency_ms": 0}
    r = _run_script(code, timeout=MCP_TIMEOUT, stdin_payload=_argv)
    if not r["ok"]:
        return {"ok": False, "error": r["error"], "latency_ms": r["latency_ms"]}
    try:
        out = json.loads(r["stdout"].strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "error": "执行器输出不可解析", "stdout": r["stdout"][:500], "latency_ms": r["latency_ms"]}
    out["kind"] = "mcp"
    out["plugin_id"] = plugin_id
    out["tool"] = tool
    return out


def execute(conn, plugin, tool, params=None, user=None):
    """统一入口：按插件类型分发执行，并写 plugin_call_logs（审计闭环 P0）。

    P0-a（2026-10-24）：同时写 tool_call_logs 统一调用日志（call_kind='plugin'）。
    此前沙箱试运行只写 plugin_call_logs——而生产路径的读取方全在 tool_call_logs
    ⇒ 试运行流量在能力度量里不可见，plugin_call_logs 也就成了 0 行孤表。
    两表并存：plugin_call_logs 保留（向后兼容），统一度量以 tool_call_logs 为准。
    """
    ptype = plugin.get("type") or "bundle"
    # 2026-12-01 OCR P2：run_skill/run_mcp 用 plugin_id or id 解析 ID，
    # execute 原只用 plugin_id ⇒ 只传 id 的调用方日志/审计/capability_id 全成 NULL。
    _pid = plugin.get("plugin_id") or plugin.get("id") or ""
    t0 = time.time()
    # 2026-12-01 OCR P2：事务归属入口锁定 —— 调用方已有未提交事务时不得替它提交。
    owned = not getattr(conn, "in_transaction", False)
    if ptype in ("skill", "bundle") and (tool in ("skill", "skill/run", "") or ptype == "skill"):
        result = run_skill(plugin, params)
    else:
        result = run_mcp(plugin, tool, params)
    latency = result.get("latency_ms", int((time.time() - t0) * 1000))
    # 2026-12-01 OCR P2：审计写失败（锁库/缺表）不得吞掉已算出的执行结果 ——
    # 原实现直接抛异常冒泡到路由变 500。失败只 warning 留痕，结果照常返回。
    try:
        store.log_call(conn, _pid, tool or ptype, params,
                       "success" if result.get("ok") else "error", latency)
        store.log_audit(conn, user, _pid, "run",
                        {"tool": tool or ptype, "ok": result.get("ok")})
    except Exception as e:
        logger.warning("插件调用审计写入失败 plugin=%r: %s", _pid, e)
    try:
        # ★ P0-3（2026-10-27）：沙箱试跑是**独立请求**（无对话轮次）⇒ request_id 作 trace。
        try:
            from core.audit import current_trace_id as _ctid_pl
            _tid_pl = _ctid_pl(fallback_request=True)
        except Exception:
            _tid_pl = ""
        # S0（2026-10-28）探针标记（core/probe_mark）：沙箱试跑的假工具不能污染失败率
        try:
            from core.probe_mark import is_probe_tool as _ipt_pl
            _probe_pl = _ipt_pl(tool or ptype)
        except Exception:
            _probe_pl = 0
        conn.execute(
            "INSERT INTO tool_call_logs (intent, agent_name, tool_name, tool_type, call_kind, "
            "arguments, result, ok, latency_ms, capability_id, trace_id, is_probe) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("plugin_sandbox", "", str(tool or ptype), "plugin", "plugin", "{}",
             str(result.get("result") or result.get("error") or "")[:2000],
             1 if result.get("ok") else 0, latency,
             "plugin:%s" % _pid, _tid_pl,
             # S0（2026-10-28）探针标记（core/probe_mark）
             _probe_pl))
    except Exception:
        pass  # 统一度量落库失败不影响沙箱执行与既有审计
    if owned:
        conn.commit()
    return result
