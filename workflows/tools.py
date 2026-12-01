"""工具注册表（ToolRegistry）+ 真实工具执行器（ToolExecutor）。内置工具 + DB 可配置工具（MCP/Tool/Skill）合并视图。"""
import json
import logging
import re
import time
import uuid
from datetime import datetime
from typing import Any, Optional

logger = logging.getLogger("mbse.workflows.tools")
from services.tools.file_tools import exec_file_tool, FILE_TOOL_NAMES as _FILE_TOOL_NAMES  # 基础通用文件操作工具
from services.tools.report_tools import exec_report_tool, REPORT_TOOL_NAMES as _REPORT_TOOL_NAMES  # 基础通用报告导出工具
# ★ 2026-11-06（P0）：代码沙箱执行 + 文档文本提取（两个"有实现但此前没接线"的原子能力）
from services.tools.code_tools import exec_code_tool, CODE_TOOL_NAMES as _CODE_TOOL_NAMES
from services.tools.doc_tools import exec_doc_tool, DOC_TOOL_NAMES as _DOC_TOOL_NAMES
# ★ 2026-11-07（P1）：技能自带脚本的执行通道（受信脚本，独立子进程 + 包内路径限定）
from services.tools.skill_tools import exec_skill_tool, SKILL_TOOL_NAMES as _SKILL_TOOL_NAMES
# ★ 2026-11-07（P2）：元能力 + 自注册能力执行（双链路必须同序同语义）
from services.tools.meta_tools import (exec_capability_tool, META_QUERY_NAMES as _META_QUERY_NAMES,
                        META_APPLY_NAMES as _META_APPLY_NAMES)
from services.capability_runtime import is_capability as _is_capability, exec_capability as _exec_capability
# ★ 2026-11-07（P0-1）：需求条目化 / 需求条目入库
#   与 `agent/pipeline_parts/tools.py` 的对应分支**必须同序同语义** ——
#   两套分发各自存在，漏一边的后果是"直接调能跑、模型侧说没执行器"（历史踩过 3 次）。
from services.tools.requirement_itemize_tools import REQ_TOOL_NAMES as _REQ_TOOL_NAMES, exec_tool as exec_req_tool


class ToolRegistry:
    """工具注册表：内置工具 + DB 可配置工具（MCP/Tool/Skill）合并视图。"""

    BUILTINS = {
        "graph_retrieve": {
            "desc": "知识图谱检索（GraphRAG：实体链接 + 子图遍历 + 向量降级）",
            "handler": "rag.retrieve",
        },
        "conflict_check": {
            "desc": "冲突检测（FR-MG-3：新元素与既有元素属性冲突）",
            "handler": "conflict.detect",
        },
        "impact_analyze": {
            "desc": "变更影响分析（BFS 三层遍历，产出影响图）",
            "handler": "agent._card_impact",
        },
        "validate": {
            "desc": "模型预评审校验（规范性/一致性/合理性）",
            "handler": "agent._card_review",
        },
        "entity_create": {
            "desc": "创建知识实体（人工确认后入库）",
            "handler": "knowledge_repo.create_entity",
        },
        # 基础通用文件操作工具（系统文件读写/增删，定义见 file_tools.py，双链路共用执行器）
        "file_list": {"desc": "列出目录下的文件与子目录（参数 path:str，recursive:bool 可选）", "handler": "file_tools.exec_file_tool"},
        "file_read": {"desc": "读取文本文件内容（UTF-8，参数 path:str，max_chars:int 可选）", "handler": "file_tools.exec_file_tool"},
        "file_write": {"desc": "创建或覆盖写入文本文件（UTF-8 自动建父目录，参数 path:str, content:str；写操作）", "handler": "file_tools.exec_file_tool"},
        "file_append": {"desc": "追加文本到文件末尾（不存在则创建，参数 path:str, content:str；写操作）", "handler": "file_tools.exec_file_tool"},
        "file_mkdir": {"desc": "创建目录（参数 path:str；写操作）", "handler": "file_tools.exec_file_tool"},
        "file_delete": {"desc": "删除文件或空目录（参数 path:str，recursive:bool 可选；destructive 高风险需人工确认）", "handler": "file_tools.exec_file_tool"},
        "report_export": {"desc": "把报告内容导出为指定格式文档并落盘（参数 path/title/content 或 sections/fmt:md|docx|pdf；写操作）", "handler": "report_tools.exec_report_tool"},
        # ★ 2026-10-17（米爸能力配置）：save_artifact——AI 显式归档产物到产物库。
        #   ⚠️ 必须登记在这里：ToolRegistry.list() 对 source='builtin' 的 DB 行只认
        #   BUILTINS 字典里有的名字，不在 ⇒ 被 list() 第二段静默丢弃 ⇒
        #   /api/studio/agent-tools 候选没有它 ⇒ Agent 编辑页「绑定工具」看不到
        #   （米爸实测反馈，2026-10-17）。
        "save_artifact": {"desc": "把代码/文档全文保存为会话产物（入产物库，用户可在产物面板查看下载；参数 title:str, content:str, kind:str 可选, lang:str 可选；写操作）", "handler": "artifact_tools.exec_tool"},
        # ★ 2026-10-17（米爸需求）：联网搜索/网页抓取（⚠️ 内置工具三处登记之一——
        #   漏这里则编辑页候选看不到，见 save_artifact 的教训）
        "web_search": {"desc": "联网搜索互联网最新消息（参数 query:str, max_results:int 可选；时效性问题必用）", "handler": "web_tools.exec_tool"},
        "web_fetch": {"desc": "抓取指定网页的正文文本（参数 url:str, max_chars:int 可选）", "handler": "web_tools.exec_tool"},
        # ★ 2026-11-06：**补两个"有实现但没接线"的原子能力**（P0）
        #   ① code_exec：沙箱执行 Python/JS。`sandbox.py` 早已具备进程隔离/超时强杀/
        #      builtins+import 白名单，但从未进 tools 表 ⇒ 模型不知道它存在 ⇒
        #      "算一下、转一下、验证一下"全靠心算。
        #   ② doc_parse：PDF/DOCX/XLSX/CSV 文本提取。`.venv` 里 pypdf/pdfplumber/
        #      python-docx/openpyxl 全都在，同样没有工具包装 ⇒ 拿到 PDF 只能看文件名。
        #   ⚠️ 三处登记缺一不可（本表 / BUILTIN_DESC / _do_execute 分发），
        #      历史上 save_artifact 就漏过 BUILTIN_DESC 导致"绑了也不注入"。
        "code_exec": {"desc": "在隔离沙箱执行 Python/JS 代码（参数 code:str, language:python|js, inputs:object, timeout:number≤30）", "handler": "code_tools.exec_code_tool"},
        "doc_parse": {"desc": "提取 PDF/Word/Excel/CSV 文档正文（参数 path:str, max_chars:int, pages:str, sheets:str, max_rows:int）", "handler": "doc_tools.exec_doc_tool"},
        # ★ 2026-11-07（P1）：技能脚本执行。此前 skills.py 只注入一行「⚙ 脚本（需要时执行）」
        #   却没有任何执行入口 ⇒ 7 个技能的 scripts/*.py 是死文件。
        "skill_script_run": {"desc": "执行技能包自带脚本（参数 skill:str, script:str 默认 scripts/main.py, args:object, argv:array, timeout:number≤120）", "handler": "skill_tools.exec_skill_tool"},
        # ★ 2026-11-07（P2）：元能力
        "capability_query": {"desc": "查询能力资产（参数 kind:agent|skill|tool|capability, action:list|get|diff, target, keyword）", "handler": "meta_tools.exec_capability_tool"},
        "capability_apply": {"desc": "新增/修改/绑定/解绑/启停/删除能力资产（参数 kind, action, target, spec；走人工确认）", "handler": "meta_tools.exec_capability_tool"},
        # ★ 2026-11-07（P0-1）：需求条目化 / 条目入库
        #   ⚠️ 必须登记进 BUILTINS：`_do_execute` 对非 BUILTINS 名字会先走 HTTP/MCP 再
        #   直接返回「未知工具」，分支写在下面对**登记缺失**的名字是**不可达**的。
        "requirement_itemize": {"desc": "需求条目化 + 需求视图骨架（参数 text:原文, domain, source_ref, project；只读）", "handler": "requirement_itemize_tools.exec_tool"},
        "requirement_commit": {"desc": "需求条目入库（参数 items 或 text, gaps, project, version_id, source_ref；幂等，写操作）", "handler": "requirement_itemize_tools.exec_tool"},
        # ★ 2026-11-20（米爸报障：system_mgmt 绑定的 sys_query_* 在编辑页显示「失效绑定」）：
        #   这 6 个工具在 tools 表里 source=builtin/status=active、执行分发也早有
        #   `name.startswith("sys_query_")` 分支（agent/pipeline_parts/tools.py），
        #   却**从未登记进 BUILTINS** ⇒ ToolRegistry.list() 第一段只遍历 BUILTINS，
        #   第二段只收 source!='builtin' ⇒ 被静默丢弃 ⇒ /api/studio/agent-tools 候选没有
        #   它们 ⇒ 编辑页 orphan 逻辑把已勾的标成「失效绑定·点击取消」（UI 误报）。
        #   与 save_artifact / code_exec 漏登记是同一个坑（登记三处缺一不可）。
        "sys_query_users": {"desc": "查询用户列表（按角色/部门/状态过滤），只读", "handler": "sysadmin_tools.exec_tool"},
        "sys_query_roles": {"desc": "查询角色与成员数、权限数，只读", "handler": "sysadmin_tools.exec_tool"},
        "sys_query_perms": {"desc": "查询权限域与角色授权，只读", "handler": "sysadmin_tools.exec_tool"},
        "sys_query_audit": {"desc": "查询审计日志与最近操作轨迹，只读", "handler": "sysadmin_tools.exec_tool"},
        "sys_query_monitor": {"desc": "系统运行统计（本体/文档/会话/工具调用数），只读", "handler": "sysadmin_tools.exec_tool"},
        "sys_query_convs": {"desc": "会话统计与最近会话列表，只读", "handler": "sysadmin_tools.exec_tool"},
    }

    def __init__(self, conn=None):
        self._db_tools: list = []
        self._builtin_db_status: dict = {}  # TR-P2a：DB 中内置工具行的状态（停用/弃用生效）
        if conn is not None:
            self._load_from_db(conn)

    def _load_from_db(self, conn) -> None:
        """从 tools / mcp_servers / skills 三表加载可配置工具。"""
        # ★ 2026-12-01（OCR high）：原先一个 try 包住整个逐行循环，任意一行字段缺失
        #   （老库缺 input_schema/version/side_effect）就 IndexError 中断整个加载，
        #   后半段工具**静默消失**——表现是「工具明明绑了却不在候选里」。现在：
        #   读表失败只降级为「仅内置工具」（且留日志），单行解析失败只跳过该行。
        try:
            _rows = conn.execute("SELECT * FROM tools WHERE status='active'").fetchall()
        except Exception as e:
            _rows = []
            logger.warning("tools 表读取失败（降级为仅内置工具）：%s", str(e)[:200])
        for row in _rows:
            try:
                _schema = row["input_schema"]
                try:
                    _schema = json.loads(_schema or "{}")
                except Exception:
                    _schema = {}
                self._db_tools.append({
                    "name": row["name"],
                    "desc": row["description"],
                    "source": row["source"],
                    "mcp_server_id": row["mcp_server_id"],
                    "type": "tool",
                    "version": row["version"],
                    "side_effect": row["side_effect"],
                    "risk_level": row["risk_level"],
                    "owner": row["owner"],
                    "input_schema": _schema,
                    "health": "ok",
                })
            except Exception as e:
                logger.warning("工具行解析失败（跳过该行，其余照常加载）：%s", str(e)[:200])
        try:
            # 内置工具全状态跟踪（TR-P2a：停用/弃用的内置工具从注册表消失）
            for row in conn.execute("SELECT name, status FROM tools WHERE source='builtin'").fetchall():
                self._builtin_db_status[row["name"]] = row["status"]
        except Exception as e:
            # 读不到状态 ⇒ 停用/弃用的内置工具会「复活」。留痕让这条降级可被发现。
            logger.warning("内置工具状态读取失败（停用/弃用可能不生效）：%s", str(e)[:200])
        try:
            for row in conn.execute("SELECT * FROM mcp_servers WHERE status='online'").fetchall():
                try:
                    tool_names = json.loads(row["tools"] or "[]")
                except Exception:
                    tool_names = []
                for t in tool_names:
                    self._db_tools.append({
                        "name": t,
                        "desc": f"MCP 工具（{row['name']}）",
                        "source": "mcp",
                        "mcp_server_id": row["id"],
                        "type": "mcp",
                        "endpoint": row["endpoint"],
                        "transport": row["transport"] or "sse",
                        "health": "ok",  # TR-P2b：MCP 在线状态即健康检查结果
                    })
        except Exception:
            pass
        try:
            for row in conn.execute("SELECT * FROM skills WHERE status!='draft'").fetchall():
                self._db_tools.append({
                    "name": row["name"],
                    "desc": row["description"],
                    "source": "skill",
                    "type": "skill",
                    "skill_type": row["skill_type"],
                    "version": row["version"],
                    "content": row["content"] or "",
                })
        except Exception:
            pass

    def list(self) -> list:
        """合并内置 + DB 工具（TR-P2a：DB builtin 行优先，停用/弃用生效；无 DB 行才用 BUILTINS 兜底）。"""
        db_by_name = {t["name"]: t for t in self._db_tools if t["source"] == "builtin"}
        merged = []
        seen = set()
        for name, meta in self.BUILTINS.items():
            if name in db_by_name:
                merged.append(db_by_name[name])  # DB active 行优先（带 schema/副作用/风险/版本）
            elif self._builtin_db_status.get(name, "active") == "active":
                merged.append({
                    "name": name, "desc": meta["desc"], "source": "builtin", "type": "builtin",
                    "version": "v1.0", "side_effect": "read", "risk_level": "low",
                    "input_schema": {}, "health": "ok",
                })  # 未迁库兜底
            seen.add(name)
        for t in self._db_tools:
            if t["source"] != "builtin" and t["name"] not in seen:
                merged.append(t)
        return merged

    def get(self, name: str) -> Optional[dict]:
        for t in self.list():
            if t["name"] == name:
                return t
        return None

    def available_for(self, declared_tools: list) -> list:
        """按 Agent 声明过滤可用工具（未声明的内置工具不暴露）。"""
        available = self.list()
        if not declared_tools:
            return []
        return [t for t in available if t["name"] in declared_tools]


class ToolExecutor:
    """真实工具执行器：内置工具映射到实际实现，MCP 工具走 JSON-RPC。"""

    BUILTINS = ToolRegistry.BUILTINS

    def __init__(self, conn=None):
        self.conn = conn
        self.rag = None  # 延迟实例化 GraphRAG
        self._tool_meta_cache = {}  # D2：工具容错元数据缓存（source/kind/retry_policy/fallback_to）

    def _get_rag(self):
        if self.rag is None:
            from agent import GraphRAG
            self.rag = GraphRAG()
        return self.rag

    # ── D2 工具容错：重试策略 + 降级链 ──
    def _tool_meta(self, name: str) -> dict:
        """读取工具容错元数据（重试策略/降级目标），实例级缓存（30s TTL）。

        2026-12-01 OCR P2：原缓存永不过期 ⇒ 管理端改了 tools 表的 retry_policy/
        fallback_to 后，旧 ToolExecutor 实例（长会话/常驻编排器）永远读旧值，
        表现为「配置改了但不生效」。加 30s TTL：热路径仍免查询，配置变更半分钟内生效。
        """
        _hit = self._tool_meta_cache.get(name)
        if _hit and (time.time() - _hit[1]) < 30.0:
            return _hit[0]
        meta = {"source": "", "kind": "", "retry_policy": {}, "fallback_to": ""}
        try:
            from database import get_db
            conn = self.conn or get_db()
            try:
                row = conn.execute(
                    "SELECT source, kind, retry_policy, fallback_to FROM tools WHERE name=?",
                    (name,)).fetchone()
                if row:
                    from core.tool_resilience import parse_policy
                    meta = {
                        "source": row["source"] or "",
                        "kind": row["kind"] or "",
                        "retry_policy": parse_policy(row["retry_policy"] or "{}"),
                        "fallback_to": (row["fallback_to"] or "").strip(),
                    }
            finally:
                if conn is not self.conn:
                    conn.close()
        except Exception:
            pass
        self._tool_meta_cache[name] = (meta, time.time())
        return meta

    def execute(self, name: str, arguments: dict, branch: str = "dev") -> dict:
        """执行单个工具，返回标准化结果。异常不抛出（转为 result 错误）。

        D2 容错：对 MCP/HTTP 集成工具按 retry_policy 做指数退避重试（仅瞬态失败），
        重试耗尽后按 fallback_to 降级切换，结果携带 degraded_from 标记供链路追踪。

        P0-a（2026-10-24）：补 tool_call_logs 统一调用日志。此前工作流引擎的
        工具调用**零日志**（grep 全目录无写点）⇒ 度量盲区，编排里调了什么工具
        在能力中心完全不可见。run_id 由实例化方挂 `_flow_run_id`（FlowExecutor.run_id）。
        """
        _t0 = time.time()
        meta = self._tool_meta(name)
        external = (meta["source"] == "mcp") or (meta["kind"] == "http")
        if external and meta["retry_policy"].get("max_retries", 0) > 0:
            from core.tool_resilience import retry_exec
            r, retried, _did = retry_exec(
                lambda: self._safe_execute(name, arguments or {}, branch), meta["retry_policy"])
            if retried:
                r = {**r, "retried": retried}
        else:
            r = self._safe_execute(name, arguments or {}, branch)
        # 降级链：失败且配置了 fallback_to
        if not r.get("ok") and meta["fallback_to"] and meta["fallback_to"] != name:
            # 2026-12-01 OCR P2：原实现只落 fallback 的结果 ⇒ tool_call_logs 里
            # 记的是「fallback 工具名 + fallback 的成败」，原工具**失败过这一次**
            # 这件事在日志里完全消失，故障归因与重试统计都失真。
            self._log_wf_tool_call(name, meta, r, _t0)
            r2 = self._safe_execute(meta["fallback_to"], arguments or {}, branch)
            r2 = {**r2, "degraded_from": name, "fallback_to": meta["fallback_to"]}
            self._log_wf_tool_call(meta["fallback_to"], meta, r2, _t0)
            return r2
        self._log_wf_tool_call(name, meta, r, _t0)
        return r

    def _log_wf_tool_call(self, name: str, meta: dict, result: dict, t0: float) -> None:
        """P0-a：工作流工具调用落 tool_call_logs（失败不阻断主流程）。

        tool_type 口径与主链路一致：mcp（source=mcp）/ http（kind=http）/ builtin。
        capability_id：mcp 留空（本路径未反查 server 名，不造假映射）；其余 tool:{name}
        （这些分支的前提就是 tools 表有行——BUILTINS 在 seeds 有 builtin 行）。
        入参不落库（工作流节点参数可能是敏感配置；主链路落的是脱敏后文本，
        这里取最小集——只回答"调了哪个工具、成没成、多快、属哪次编排"）。
        """
        try:
            if meta.get("source") == "mcp":
                _tt = "mcp"
            elif meta.get("kind") == "http":
                _tt = "http"
            else:
                _tt = "builtin"
            _cid = "" if _tt == "mcp" else "tool:%s" % name
            # ★ P0-3（2026-10-27）：工作流节点跑在对话链路内 ⇒ 沿用该轮 trace
            #   （**不**用 request_id 兜底出新 id —— 那会把一轮拆成两条链）。
            try:
                from core.audit import current_trace_id as _ctid_wf
                _tid = _ctid_wf()
            except Exception:
                _tid = ""
            from database import db_conn
            with db_conn() as conn:
                # S0（2026-10-28）探针标记（core/probe_mark）
                try:
                    from core.probe_mark import is_probe_tool as _ipt_wf
                    _probe_wf = _ipt_wf(name)
                except Exception:
                    _probe_wf = 0
                conn.execute(
                    "INSERT INTO tool_call_logs (intent, agent_name, tool_name, tool_type, call_kind, "
                    "arguments, result, ok, latency_ms, run_id, capability_id, trace_id, is_probe) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("workflow", "", name, _tt, "tool", "{}",
                     str(result.get("result", ""))[:2000], 1 if result.get("ok") else 0,
                     int((time.time() - t0) * 1000),
                     int(getattr(self, "_flow_run_id", 0) or 0), _cid, _tid, _probe_wf))
        except Exception:
            pass  # 观测落库失败不影响工具执行（同主链路 _log_tool_call 旁路原则）

    def _safe_execute(self, name: str, arguments: dict, branch: str) -> dict:
        try:
            return self._do_execute(name, arguments, branch)
        except Exception as e:
            return {"ok": False, "result": f"工具执行失败: {str(e)[:200]}"}

    def _do_execute(self, name, arguments, branch) -> dict:
        # ── MCP 工具：查 DB 端点 → JSON-RPC 调用 ──
        if name not in self.BUILTINS:
            # 通用 HTTP 集成工具（tools.kind='http'，配置驱动执行器——适配建模软件等外部系统，零代码接入）
            try:
                from database import get_db
                conn = get_db()
                try:
                    zrow = conn.execute(
                        "SELECT 1 FROM tools WHERE name=? AND kind='http' AND status='active'", (name,)).fetchone()
                finally:
                    conn.close()
                if zrow:
                    from adapters.http_tool_executor import exec_http_tool
                    r = exec_http_tool(name, arguments)
                    return {"ok": r.get("ok", True), "result": r.get("result", "{}")[:2000]}
            except Exception as e:
                return {"ok": False, "result": f"HTTP 集成工具调用失败: {str(e)[:200]}"}
            try:
                from database import get_db
                conn = get_db()
                try:
                    # 2026-11-29 OCR 审查（high）：原 `tools LIKE '%name%'` 在原始 JSON
                    # 文本上做子串匹配 —— `search` 命中 `web_search`、`_` 与 `%` 是
                    # LIKE 通配符、fetchone 在多命中时任意挑一台服务器。
                    # 改为解析 JSON 精确比对工具名，并确定性选第一台（按 id 排序）。
                    import json as _json
                    _cand = conn.execute(
                        "SELECT * FROM mcp_servers WHERE status='online' ORDER BY id").fetchall()
                    row = None
                    for _r in _cand:
                        try:
                            _tools = _json.loads(_r["tools"] or "[]")
                        except Exception as _e:
                            # 2026-11-29（静默兜底账本 B1）：某台 MCP 服务器的 tools
                            # 字段坏了就被跳过 ⇒ 症状是「工具名明明配了却解析不到服务器」，
                            # 没有这条日志就只能一台台手查 JSON。
                            logger.debug("MCP 服务器 tools 字段解析失败（跳过 server id=%s）: %s",
                                         _r["id"], _e)
                            continue
                        if isinstance(_tools, list) and name in _tools:
                            row = _r
                            break
                finally:
                    conn.close()
                if row:
                    from adapters.mcp_client import MCPClient
                    client = MCPClient(row["endpoint"], row["transport"] or "sse")
                    r = client.call_tool(name, arguments)
                    return {"ok": r.get("ok", True), "result": json.dumps(r, ensure_ascii=False)[:2000]}
            except Exception as e:
                return {"ok": False, "result": f"MCP 调用失败: {str(e)[:200]}"}
            return {"ok": False, "result": f"未知工具: {name}"}

        # 2026-12-01 OCR P2：`_get_rag()` 原在此处无条件执行 ⇒ file_*/report_export/
        # code_exec 等与图谱无关的内置工具也每次构造 GraphRAG（建连接、加载索引）。
        # 只有真正要检索图谱的四个分支才需要它。
        _RAG_TOOL_NAMES = {"graph_retrieve", "impact_analyze", "validate", "conflict_check"}
        rag = self._get_rag() if name in _RAG_TOOL_NAMES else None
        # ── graph_retrieve：图谱 + 向量双引擎检索 ──
        if name == "graph_retrieve":
            q = str(arguments.get("query", ""))
            r = rag.retrieve(q, branch)
            hits = r.get("chunk_hits") or r.get("entities") or []
            return {"ok": True, "result": f"图谱 {r.get('graph_count',0)} 条 / 向量 {r.get('vector_count',0)} 条："
                                          f"{[h.get('name') or str(h.get('content',''))[:60] for h in hits[:5]]}"}
        # ── impact_analyze：变更影响分析（BFS 三层）──
        if name == "impact_analyze":
            from agent import AgentPipeline
            q = str(arguments.get("query", ""))
            card = AgentPipeline()._card_impact(rag.retrieve(q, branch), branch)
            return {"ok": True, "result": f"直接影响 {card.get('direct_count',0)} 条 / 间接 {card.get('indirect_count',0)} 条"
                                          f"；关键项：{[d.get('name','') for d in (card.get('direct',[]) or [])[:3]]}"}
        # ── validate：模型预评审 ──
        if name == "validate":
            from agent import AgentPipeline
            q = str(arguments.get("query", ""))
            card = AgentPipeline()._card_review(rag.retrieve(q, branch), branch)
            return {"ok": True, "result": f"评分 {card.get('score',0)}，问题 {len(card.get('issues',[]))} 项"}
        # ── conflict_check：新元素与既有元素属性冲突检测 ──
        if name == "conflict_check":
            q = str(arguments.get("query", ""))
            r = rag.retrieve(q, branch)
            ents = r.get("entities") or []
            dup = [e.get("name") for e in ents if e.get("name") == q] or []
            return {"ok": True, "result": f"冲突检测：图谱命中 {len(ents)} 条；{'发现同名冲突: ' + str(dup[:5]) if dup else '无同名冲突（人工确认后入库）'}"}
        # ── entity_create：创建知识实体（模拟图库写入）──
        if name == "entity_create":
            from database import get_db
            eid = arguments.get("id") or "FLOW-" + uuid.uuid4().hex[:8]
            conn = get_db()
            try:
                from repositories.knowledge_repo import KnowledgeRepo
                KnowledgeRepo(conn).create_entity(
                    eid, str(arguments.get("name", "")),
                    str(arguments.get("entity_type", "部件")),
                    json.dumps(arguments.get("properties", {}), ensure_ascii=False), branch)
                conn.commit()
            finally:
                conn.close()
            return {"ok": True, "result": f"实体已创建: {eid}（{arguments.get('name','')} / {arguments.get('entity_type','部件')}）"}
        # ── file_*：基础通用文件操作（系统文件读写/增删，双链路共用 file_tools.exec_file_tool）──
        if name in _FILE_TOOL_NAMES:
            return exec_file_tool(name, arguments or {})
        # ── report_export：报告导出（内容→md/docx/pdf，双链路共用 report_tools.exec_report_tool）──
        if name in _REPORT_TOOL_NAMES:
            return exec_report_tool(name, arguments or {})
        # ── code_exec：沙箱执行（双链路共用 code_tools.exec_code_tool；只暴露 sandbox.run_code，不给 shell）──
        if name in _CODE_TOOL_NAMES:
            return exec_code_tool(name, arguments or {})
        # ── doc_parse：文档文本提取（PDF/DOCX/XLSX/CSV；路径保护复用 file_tools）──
        if name in _DOC_TOOL_NAMES:
            return exec_doc_tool(name, arguments or {})
        # ── skill_script_run：技能自带脚本执行（受信脚本；包内路径限定 + 子进程超时强杀）──
        if name in _SKILL_TOOL_NAMES:
            return exec_skill_tool(name, arguments or {})
        # ── requirement_itemize / requirement_commit：需求条目化与条目入库 ──
        #   conv 由实例挂载（FlowExecutor 注入），无则 0（无工程会话合法）
        if name in _REQ_TOOL_NAMES:
            return exec_req_tool(name, arguments or {},
                                 conversation_id=int(getattr(self, "_flow_conversation_id", 0) or 0))
        # ── 元能力：查询直读 / 提案入确认队列（批准后由 hil_service 执行）──
        if name in _META_QUERY_NAMES or name in _META_APPLY_NAMES:
            return exec_capability_tool(name, arguments or {}, ctx={
                "agent": str(getattr(self, "_flow_agent", "") or ""),
                "conversation_id": int(getattr(self, "_flow_conversation_id", 0) or 0),
                "run_id": int(getattr(self, "_flow_run_id", 0) or 0),
                "task_key": str(getattr(self, "_flow_task_key", "") or ""),
            })
        # ── web_search / web_fetch：联网检索与抓取（只读，免确认）──
        #   ⚠️ 三者此前只登记进 BUILTINS、没有分派分支 ⇒ 过得了 `name not in BUILTINS`
        #   这道闸、又匹配不到任何 `_*_TOOL_NAMES` / `_is_capability`，最终落成
        #   「未知工具」——而模型会据此去改工具名，方向完全错。本文件与
        #   `agent/pipeline_parts/tools.py` 必须同序同语义。
        if name in ("web_search", "web_fetch"):
            from adapters import web_tools as _wt
            return _wt.exec_tool(name, arguments or {})
        # ── save_artifact：AI 显式归档产物（写；conv 由 FlowExecutor 注入）──
        if name == "save_artifact":
            from services.tools import artifact_tools as _at
            return _at.exec_tool(name, arguments or {},
                                 conversation_id=int(getattr(self, "_flow_conversation_id", 0) or 0))
        # ── sys_query_*：系统管理域只读查询（用户/角色/权限/审计/监控/会话）──
        if name.startswith("sys_query_"):
            from services.tools.sysadmin_tools import exec_tool as _exec_sysadmin
            return _exec_sysadmin(name, arguments or {})
        # ── 自注册能力（source='capability'）：名字由模型起，无前缀约定，须兜底判定 ──
        try:
            if _is_capability(name):
                return _exec_capability(name, arguments or {})
        except Exception:
            pass
        return {"ok": False, "result": f"未知工具: {name}"}

