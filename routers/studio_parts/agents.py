# -*- coding: utf-8 -*-
"""AI 设计工坊路由分片：Agent CRUD/测试/运行/工具绑定。

由 tools/split_router_studio.py 从 routers/studio.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**（重跑会以薄入口为输入、覆盖本目录）—— 此后本文件按普通源码维护。"""
from routers.studio_parts.shared import *


@router.post("/api/studio/agents")
def create_agent(body: AgentIn, conn=Depends(db_session), user=Depends(current_user)):
    repo = AgentRepo(conn)
    if repo.get_agent_by_name(body.name):
        return JSONResponse({"error": f"Agent 名称已存在: {body.name}"}, 400)
    data = body.model_dump()
    # 2026-10-16：新建时 hil_level 缺省归一为 L0（模型侧默认已改 None，见 models/studio.py）
    if data.get("hil_level") is None:
        data["hil_level"] = "L0"
    # 2026-11-29：kb_required 模型缺省改 None（PUT 保留既有值），新建时归一为 False。
    if data.get("kb_required") is None:
        data["kb_required"] = False
    sanitized = _sanitize_agent_meta(data)
    aid = repo.create_agent(data)
    audit(audit_user(user), "agent_create", f"创建Agent: {body.display_name} ({body.name})", conn=conn)
    # Task 12：能力字段/描述实际发生清洗时写元数据审计
    if sanitized:
        audit(audit_user(user), "agent_meta_sanitize", f"Agent {body.name} 能力/描述已清洗", conn=conn)
    return {"ok": True, "id": aid}


@router.get("/api/studio/agents/sub-candidates")
def list_sub_candidates(exclude: int = 0, conn=Depends(db_session)):
    """主 Agent 团队候选：agent_role='sub' 且启用的 Agent（exclude=当前编辑的 Agent id）。"""
    return AgentRepo(conn).sub_candidates(exclude)


@router.get("/api/studio/agents/{aid}/team")
def get_agent_team(aid: int, conn=Depends(db_session)):
    """主 Agent 团队成员列表（编辑回填用）。"""
    repo = AgentRepo(conn)
    a = repo.get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    return {"agent_id": aid, "agent_role": a.get("agent_role", "sub"),
            "team_members": repo.list_team_members(aid)}


@router.put("/api/studio/agents/{aid}/team")
def update_agent_team(aid: int, body: dict, conn=Depends(db_session), user=Depends(current_user)):
    """保存主 Agent 团队成员（全量覆盖）。

    规则：① 仅主 Agent（agent_role='main'）可设置成员；② 成员必须是子 Agent
    （不可把主 Agent 加为成员）；③ 不可自加；④ 成员必须存在且启用。
    """
    repo = AgentRepo(conn)
    a = repo.get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    if a.get("agent_role") != "main":
        return JSONResponse({"error": "子 Agent 不支持添加子 Agent（仅主 Agent 可设置团队成员）"}, 400)
    sub_ids = [int(x) for x in (body or {}).get("sub_agent_ids", [])]
    if len(set(sub_ids)) != len(sub_ids):
        return JSONResponse({"error": "团队成员存在重复"}, 400)
    for sid in sub_ids:
        if sid == aid:
            return JSONResponse({"error": "不能把自己添加为团队成员"}, 400)
        member = repo.get_agent(sid)
        if not member:
            return JSONResponse({"error": f"团队成员 #{sid} 不存在"}, 400)
        if member.get("status") != "active":
            return JSONResponse({"error": f"团队成员「{member.get('display_name')}」已停用"}, 400)
        if member.get("agent_role") != "sub":
            return JSONResponse({"error": f"「{member.get('display_name')}」是主 Agent，不能作为子 Agent 添加"}, 400)
    repo.set_team(aid, sub_ids)
    audit(audit_user(user), "agent_team_update", f"Agent#{aid} 设置团队成员 {len(sub_ids)} 个", conn=conn)
    return {"ok": True, "count": len(sub_ids)}


@router.get("/api/studio/agents/{aid}")
def get_agent(aid: int, conn=Depends(db_session)):
    a = AgentRepo(conn).get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    return a


def _rename_warnings(old_row: dict, new_name: str, new_disp: str) -> list:
    """改名影像提示：哪些东西**不会**被本次级联覆盖（代码级硬编码/内置身份）。

    数据库侧的软外键（agent_tasks / agent_memory / tool_call_logs）由
    `AgentRepo.sync_agent_name_refs` 同步掉了，这里只提示它**同步不到**的部分 ——
    不提示的话，用户以为改完就万事大吉，实际意图路由已经悄悄失配。
    """
    old_name = (old_row or {}).get("name") or ""
    if old_name == new_name:
        return []
    warns = []
    try:
        from agent.code_level_names import code_level_agent_names
        if old_name in code_level_agent_names():
            warns.append(
                f"「{old_name}」被 Python 代码硬引用（意图路由表 / 内置编排回退池），"
                f"这部分**无法自动同步** —— 改名后相关意图可能回落默认编排，请一并更新 agent/intent.py、agent/registry.py")
    except Exception:      # noqa: BLE001  提示失败不阻断改名
        pass
    if (old_row or {}).get("builtin"):
        warns.append("内置 Agent 改名风险较高：除上述代码清单外，一次性注册脚本（tools/register_*.py 的 BINDINGS）也可能按名字绑定工具")
    return warns


@router.put("/api/studio/agents/{aid}")
def update_agent(aid: int, body: AgentIn, conn=Depends(db_session), user=Depends(current_user)):
    repo = AgentRepo(conn)
    old = repo.get_agent(aid)
    if not old:
        return JSONResponse({"error": "Agent not found"}, 404)
    data = body.model_dump()
    # 2026-10-16：hil_level 缺省（None）= 保留既有值，防止未曝光该字段的调用方把
    #   L1/L2 静默降级成 L0（见 models/studio.py AgentIn.hil_level 注释）。
    if data.get("hil_level") is None:
        data["hil_level"] = old.get("hil_level") or "L0"
    sanitized = _sanitize_agent_meta(data)

    # ── 名称口径统一（2026-09-30 用户反馈 2）：name 可编辑 → 改名须联动历史软外键 ──
    new_name = (data.get("name") or "").strip()
    if not new_name:
        return JSONResponse({"error": "标识名（name）不能为空"}, 400)
    old_name = (old.get("name") or "").strip()
    if new_name != old_name:
        clash = repo.one("SELECT id, display_name FROM agents WHERE name=? AND id<>?", (new_name, aid))
        if clash:
            return JSONResponse(
                {"error": f"标识名「{new_name}」已被 Agent#{clash['id']}（{clash.get('display_name') or ''}）占用"}, 409)
    new_disp = (data.get("display_name") or "").strip() or new_name
    data["name"], data["display_name"] = new_name, new_disp

    # P0-2：字段级审计（asset_change_logs）由 repo 内 audited_update 落地，
    #   changed_by 取当前登录用户——与下行 audit_logs 动作流水的操作人同源。
    repo.update_agent(aid, data, actor=audit_user(user), source="api")
    # 级联：把历史表里当软外键存的旧名字改写为新名字（改名不同步 = 历史行全变孤儿）
    synced = repo.sync_agent_name_refs(old, new_name, new_disp)
    renamed = bool(new_name != old_name or new_disp != (old.get("display_name") or "").strip())
    if renamed:
        audit(audit_user(user), "agent_rename",
              f"Agent#{aid} 改名 {old_name or old.get('display_name')}→{new_name}"
              f"（已同步历史引用 {sum(synced.values())} 行：{synced}）", conn=conn)
    audit(audit_user(user), "agent_update", f"更新Agent#{aid}: {body.display_name}", conn=conn)
    # Task 12：能力字段/描述实际发生清洗时写元数据审计
    if sanitized:
        audit(audit_user(user), "agent_meta_sanitize", f"Agent {new_name} 能力/描述已清洗", conn=conn)
    return {"ok": True, "renamed": renamed, "synced": synced,
            "synced_total": sum(synced.values()),
            "impact": repo.count_name_refs(new_name),
            "warnings": _rename_warnings(old, new_name, new_disp)}


@router.delete("/api/studio/agents/{aid}")
def delete_agent(aid: int, conn=Depends(db_session), user=Depends(current_user)):
    repo = AgentRepo(conn)
    a = repo.get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    if a.get("builtin"):
        return JSONResponse({"error": "内置 Agent 禁止删除，可「编辑」修改配置"}, 400)
    repo.delete_agent(aid)
    audit(audit_user(user), "agent_delete", f"删除Agent#{aid}", conn=conn)
    return {"ok": True}


@router.post("/api/studio/agents/{aid}/enable")
def enable_agent(aid: int, conn=Depends(db_session), user=Depends(current_user)):
    """启用 Agent（恢复参与意图路由，状态 active）。"""
    repo = AgentRepo(conn)
    if not repo.get_agent(aid):
        return JSONResponse({"error": "Agent not found"}, 404)
    repo.execute("UPDATE agents SET status='active', updated_at=CURRENT_TIMESTAMP WHERE id=?", (aid,))
    repo._sync("agents", aid)      # 2026-09-16 同步桥：旧表状态变化 → 同步 plugins
    audit(audit_user(user), "agent_enable", f"启用Agent#{aid}", conn=conn)
    return {"ok": True}


@router.post("/api/studio/agents/{aid}/disable")
def disable_agent(aid: int, conn=Depends(db_session), user=Depends(current_user)):
    """停用 Agent（不再参与意图路由，状态 disabled）。"""
    repo = AgentRepo(conn)
    if not repo.get_agent(aid):
        return JSONResponse({"error": "Agent not found"}, 404)
    repo.execute("UPDATE agents SET status='disabled', updated_at=CURRENT_TIMESTAMP WHERE id=?", (aid,))
    repo._sync("agents", aid)      # 2026-09-16 同步桥
    audit(audit_user(user), "agent_disable", f"停用Agent#{aid}", conn=conn)
    return {"ok": True}


@router.post("/api/studio/agents/{aid}/tools")
def add_agent_tool(aid: int, body: AgentToolIn, conn=Depends(db_session), user=Depends(current_user)):
    repo = AgentRepo(conn)
    if not repo.get_agent(aid):
        return JSONResponse({"error": "Agent not found"}, 404)
    # 2026-09-30（用户第 10 轮）：移除 "plugin" —— Agent 绑定能力收敛为 技能/MCP/工具 三类。
    if body.tool_type not in ("skill", "mcp", "tool"):
        return JSONResponse({"error": "tool_type 必须是 skill|mcp|tool"}, 400)
    # ── P0-2（2026-09-30）：绑定前校验「绑的东西真的存在且可用」 ──
    #   此前这里什么都不查：绑不存在的名字、绑已停用的工具、绑非法名（中文名）全都 200 成功，
    #   前台照单全收、后台静默丢弃 —— 真库里攒下的死绑定就是这么来的。
    #   校验口径取**运行时两条消费路径的交集**：
    #     ① builtin 工具经 registry 的 agent_def.tools 注入（pipeline_parts/tools.py:66-69）
    #     ② 非 builtin 经 tools.py:76 的 SQL 注入（要求 status='active'）
    #   两条都要求「名字在 tools 表里」，且②硬要求 active；builtin 同样按「停用即停用」处理，不再例外。
    _nm = (body.tool_name or "").strip()
    if not _nm:
        return JSONResponse({"error": "tool_name 必填"}, 400)
    if body.tool_type == "tool":
        # P1-4：函数名 ASCII 约束**只对 tool 类型**生效 —— tool 名会作为 OpenAI function.name
        #   发给 provider（协议硬要求 ^[a-zA-Z0-9_-]{1,64}$）；而 skill / mcp 的 tool_name 是
        #   内部标识符（可含中文，如「智源平台管理」/「AI4MBSE 领域能力（内置 MCP 供给）」），
        #   套同一套 ASCII 正则会把合法绑定判成非法 ⇒ 6 个中文名技能无法经 API 绑定、走查记为 P1-4。
        #   约束跟着"它最终被怎么用"走，而不是一刀切。
        _nerr = check_tool_name(_nm)
        if _nerr:
            return JSONResponse({"error": _nerr}, 400)
        _row = conn.execute("SELECT name, status FROM tools WHERE name=?", (_nm,)).fetchone()
        if not _row:
            return JSONResponse({"error": f"工具「{_nm}」不在工具注册表里，请先在「能力中心 · 工具与MCP」注册"}, 400)
        if (_row["status"] or "") != "active":
            return JSONResponse({"error": f"工具「{_nm}」当前为「{_row['status']}」状态，启用后才能绑定"}, 409)
    elif body.tool_type == "skill":
        # P1-3：绑定前校验技能**真的存在**（此前 skill/mcp 完全不查，绑不存在的名字静默失效）。
        # P2-2：且必须**可消费**（全局技能池口径 status='published' AND enabled=1）。
        #   agent_tools 里的技能绑定本就冗余（全局池已对所有 Agent 注入 published 技能），
        #   绑一个不可消费的技能 = 静默无效绑定（开不了却显示已绑），故直接拦下并说清原因，
        #   而非留一条看似成功、实则永不触发的记录。
        _s = conn.execute(
            "SELECT id, status, COALESCE(enabled,1) AS enabled FROM skills WHERE name=?", (_nm,)).fetchone()
        if not _s:
            return JSONResponse({"error": f"技能「{_nm}」不存在，请先创建并发布"}, 404)
        _s_status, _s_enabled = (_s["status"] or ""), int(_s["enabled"] or 0)
        if _s_status != "published" or _s_enabled != 1:
            _why = ("未发布（status=%s）" % _s_status) if _s_status != "published" else "已停用"
            return JSONResponse(
                {"error": f"技能「{_nm}」当前{_why}，发布并启用后才能绑定（否则绑定了也不会被消费）"}, 409)
    elif body.tool_type == "mcp":
        # P1-3：MCP 绑定按 server 名软引用，先校验 server 存在（离线允许，运行时 UI 会标灰）。
        _m = conn.execute("SELECT name, status FROM mcp_servers WHERE name=?", (_nm,)).fetchone()
        if not _m:
            return JSONResponse({"error": f"MCP 服务器「{_nm}」不存在，请先添加"}, 404)
    tid = repo.add_tool(aid, body.tool_type, body.tool_name)
    audit(audit_user(user), "agent_tool_bind", f"Agent#{aid} 绑定 {body.tool_type}:{body.tool_name}", conn=conn)
    return {"ok": True, "id": tid}


@router.delete("/api/studio/agents/{aid}/tools/{tid}")
def remove_agent_tool(aid: int, tid: int, conn=Depends(db_session), user=Depends(current_user)):
    AgentRepo(conn).remove_tool(aid, tid)
    audit(audit_user(user), "agent_tool_unbind", f"Agent#{aid} 解绑工具#{tid}", conn=conn)
    return {"ok": True}


@router.post("/api/studio/agents/{aid}/test")
def test_agent(aid: int, body: dict | None = None, conn=Depends(db_session)):
    """Agent 试运行（P1 完整版）：给定 query → 模拟意图识别 + 绑定解析 + Skill 触发检测 + prompt 预览（不调 LLM）。"""
    repo = AgentRepo(conn)
    a = repo.get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    query = (body or {}).get("query", "")
    bound = repo.bound_tools_for(aid)
    tools_resolved = [{"type": t["type"], "name": t["name"]} for t in bound]

    # P1: 意图识别模拟（用全局 router + DB agents 关键词）
    from agent import AgentPipeline
    pipe = AgentPipeline()
    pipe._load_db_agents()
    routed_intent = pipe.router.detect(query) if query else a["name"]

    # P1: Skill 触发检测（命中 triggers → 注入完整指令）
    skill_hits, skill_lists = [], []
    for t in bound:
        if t.get("type") != "skill":
            continue
        trg = [str(x).lower() for x in (t.get("triggers") or [])]
        hit = bool(query) and any(x and x in query.lower() for x in trg)
        if hit:
            skill_hits.append(t["name"])
            # D4：命中技能追加渐进披露清单（references/examples/scripts）与工具白名单，与 agent._build_skill_prompt 对齐
            _prog = ""
            _rr = [str(x) if isinstance(x, str) else str(x.get("title") or x.get("path") or x)
                   for x in (t.get("references") or [])]
            _ee = [str(x) if isinstance(x, str) else str(x.get("title") or x.get("path") or x)
                   for x in (t.get("examples") or [])]
            _ss = [str(x) for x in (t.get("scripts") or [])]
            if _rr:
                _prog += f"\n📄 参考文档（需要时按需读取）：{'；'.join(_rr[:5])}"
            if _ee:
                _prog += f"\n📝 示例（需要时按需读取）：{'；'.join(_ee[:5])}"
            if _ss:
                _prog += f"\n⚙ 脚本（需要时执行）：{'；'.join(_ss[:5])}"
            _at = [str(x) for x in (t.get("allowed_tools") or [])]
            if _at:
                _prog += f"\n🔒 工具白名单（仅可调用）：{', '.join(_at)}"
            skill_lists.append(f"【Skill 已触发：{t['name']}】\n{t.get('content','')[:200]}{_prog}")
        else:
            skill_lists.append(f"- {t['name']}：{t.get('desc','') or t.get('content','')[:60]}")

    # SP-O：预览用角色块（DB system_prompt 优先；空则内置角色化提示词）
    from agent import AgentRegistry as _AR
    _sp = (a.get("system_prompt") or "").strip()
    if not _sp:
        _b = _AR.DEFINITIONS.get(a["name"])
        _sp = _b.system_prompt if _b else "你是网络总体MBSE设计助手。"
    prompt_preview = (
        f"{_sp}\n"
        f"当前意图：{routed_intent}（Agent: {a.get('display_name')}，"
        f"HIL 人机协作级别：{a.get('hil_level','L0')}）。\n"
        f"可用工具：{', '.join(t['tool_name'] for t in a.get('tools',[])) or '无（纯问答直出）'}。\n"
        + ("\n绑定技能：\n" + "\n".join(skill_lists) + "\n" if skill_lists else "")
        + f"输出规范：正文一律用自然语言描述，不要展示任何需求/实体编号。"
    )
    return {
        "agent": a["display_name"],
        "routed_intent": routed_intent,
        "hil_level": a["hil_level"],
        "tools": tools_resolved,
        "tool_count": len(tools_resolved),
        "skill_hits": skill_hits,
        # D4：渐进披露清单在 prompt 后部，放宽截断确保 📄📝⚙🔒 在试运行预览可见
        "system_prompt_preview": prompt_preview[:2000],
        "hint": "绑定工具将按此列表注入 LLM 工具集；命中 triggers 的 Skill 注入完整指令",
    }


@router.post("/api/studio/agents/{aid}/run")
def run_agent(aid: int, body: dict | None = None, conn=Depends(db_session)):
    """优化3：Agent 真实运行（可观测验证）。给定 query → 完整执行管线（意图识别+检索+LLM+工具），
    返回运行结果（content/llm 元信息/工具调用/耗时），供验证 Agent 效果。不落会话消息。"""
    import time as _time
    from agent import AgentPipeline
    repo = AgentRepo(conn)
    a = repo.get_agent(aid)
    if not a:
        return JSONResponse({"error": "Agent not found"}, 404)
    query = (body or {}).get("query", "")
    if not query:
        return JSONResponse({"error": "query 必填"}, 400)

    pipe = AgentPipeline()
    pipe._load_db_agents()
    t0 = _time.time()
    # 复用 execute 管线（execute 内部会 detect 意图并路由；provider 用 Agent 指定模型）
    # dry_run=True：验证运行不落会话消息/审计，仅返回结果供效果验证
    effective_provider = a.get("model_provider_id") or None
    result = pipe.execute(query, 0, "dev", effective_provider, [], dry_run=True)
    latency = int((_time.time() - t0) * 1000)
    # 工具调用明细（本次运行期间落库的最新日志）
    logs = AgentRepo(conn).rows(
        "SELECT tool_name, tool_type, ok, latency_ms, result FROM tool_call_logs "
        "WHERE intent=? ORDER BY id DESC LIMIT 8", (a["name"],)
    )
    return {
        "agent": a["display_name"],
        "routed_intent": result.get("intent"),
        "hil_level": result.get("hil_level"),
        "content": result.get("content", ""),
        "llm": result.get("llm", {}),
        "tool_calls": logs,
        "retrieval": result.get("retrieval", {}),
        "total_latency_ms": latency,
    }


@router.get("/api/studio/tool-logs")
def list_tool_logs(agent: str = "", call_kind: str = "", tool_type: str = "",
                   ok: int = -1, limit: int = 20, page: int = 0, conn=Depends(db_session)):
    """优化1：工具调用可观测——最近调用日志（时间/Agent/工具/参数/结果/耗时/成败）。

    支持筛选：agent（按 Agent 展示名精确匹配）、call_kind（tool/skill）、
    tool_type（builtin/mcp/http/zhiyuan）、ok（1=成功 0=失败）。
    page>0 时返回 {items,total,page,page_size} 分页结构（与 v2g candidates 对齐），
    page=0 保持向后兼容返回纯列表（limit 截断）。
    """
    limit = max(1, min(limit, 100))
    where, args = [], []
    if agent:
        where.append("agent_name=?"); args.append(agent)
    if call_kind:
        where.append("call_kind=?"); args.append(call_kind)
    if tool_type:
        where.append("tool_type=?"); args.append(tool_type)
    if ok in (0, 1):
        where.append("ok=?"); args.append(ok)
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    if page > 0:
        total = AgentRepo(conn).scalar("SELECT COUNT(*) FROM tool_call_logs" + cond, tuple(args)) or 0
        rows = AgentRepo(conn).rows(
            "SELECT * FROM tool_call_logs" + cond + " ORDER BY id DESC LIMIT ? OFFSET ?",
            tuple(args + [limit, (page - 1) * limit]))
        return {"items": rows, "total": total, "page": page, "page_size": limit}
    rows = AgentRepo(conn).rows(
        "SELECT * FROM tool_call_logs" + cond + " ORDER BY id DESC LIMIT ?",
        tuple(args + [limit]))
    return rows


@router.get("/api/studio/agent-tools")
def list_agent_tools(conn=Depends(db_session)):
    """工具注册表视图：内置工具 + MCP/Tool/Skill 可配置工具合并。"""
    return ToolRegistry(conn).list()


@router.get("/api/studio/mcp-tools/catalog")
def mcp_tools_catalog(conn=Depends(db_session)):
    """Layer 1 · Catalog：所有在线 MCP 工具名 + 一句话描述（模型用轻量 search_tools 检索）。"""
    return AgentRepo(conn).mcp_catalog()


@router.get("/api/studio/mcp-tools/{tool_name}/inspect")
def mcp_tools_inspect(tool_name: str, conn=Depends(db_session)):
    """Layer 2 · Inspect：单工具完整定义（按需加载，进 context 前先查，避免工具膨胀）。"""
    info = AgentRepo(conn).mcp_inspect(tool_name)
    if not info:
        return JSONResponse({"error": f"工具未找到: {tool_name}"}, 404)
    return info


# ══════════════════════════════════════════════════════════════════════
# 能力关系图谱（Agent ↔ 技能 / MCP / 工具）—— 2026-10-30
# 判据全部在 `services/capability_graph.py`（单一真源，可被门禁与脚本共用）。
# 这里只做"把真源端出来"，不重复实现任何规则。
# ══════════════════════════════════════════════════════════════════════
@router.get("/api/studio/agents/{aid}/bindings")
def list_agent_bindings(aid: int, only_problems: int = 0, conn=Depends(db_session)):
    """某 Agent 的全部绑定 + **是否生效** + 原因。

    回答的是"配置里绑了 16 条，运行时真的有几条会进上下文"：
    这也是编辑页那句「已绑定 N」之外**必须**给出的信息 —— 只有 N 没有 M，
    用户永远不知道有没有死绑定。
    """
    from services import capability_graph as _cg
    got = _cg.agent_bindings(conn, aid, only_problems=bool(only_problems))
    if not got:
        return JSONResponse({"error": "Agent not found"}, 404)
    return got


@router.get("/api/studio/bindings/audit")
def bindings_audit(conn=Depends(db_session)):
    """全量体检：179 条绑定按状态归类 + 失效清单 + 停用的 Agent。"""
    from services import capability_graph as _cg
    return _cg.audit(conn)


@router.get("/api/studio/bindings/usage")
def bindings_usage(kind: str, name: str, conn=Depends(db_session)):
    """反向关系：**谁在用这个能力**（停用/卸载前的影响面）+ 它到底被调过没有。

    ⚠️ `usage.call_count=0` 不等于"坏了"：它只说明能力中心度量里没记录到调用
       （可能是刚上线、或从未被触发），与"绑定失效"是两个维度。
    """
    from services import capability_graph as _cg
    if kind not in ("skill", "mcp", "tool"):
        return JSONResponse({"error": "kind 必须是 skill/mcp/tool"}, 400)
    return _cg.usage_of(conn, kind, name)


@router.get("/api/studio/bindings/usage-map")
def bindings_usage_map(conn=Depends(db_session)):
    """{kind: {name: 绑定 Agent 数}} —— 批量标注用（能力中心卡片一次取全）。"""
    from services import capability_graph as _cg
    return _cg.usage_map(conn)


@router.post("/api/studio/bindings/judge")
def bindings_judge(body: dict, conn=Depends(db_session)):
    """2026-11-20：编辑 Agent **勾选绑定时**的即时预检（尚未落库的候选）。

    与 /agents/{aid}/bindings 的区别：那个只判"已保存"的绑定；这里判的是用户此刻
    在编辑弹窗里正要勾选的候选，回答"这条绑上去会不会生效、要不要就地处理"。

    判据仍走 services/capability_graph.judge_binding（单一真源），前端不重算。
    入参 {"items":[{"kind":"mcp","name":"xxx"}, ...]}
    返回 {"results":[{"kind","name","state","effective","reason","hint","actions",...}]}
    其中 actions 是 _fix_actions 生成的"就地处理"动作（无 binding_id ⇒ 不含解绑）。
    """
    from services import capability_graph as _cg
    items = (body or {}).get("items") or []
    results = []
    for it in items:
        if not isinstance(it, dict):
            continue
        kind = it.get("kind")
        name = it.get("name")
        if kind not in ("skill", "mcp", "tool") or not name:
            continue
        # 候选尚未落库：bind_enabled=1、agent_status=active（只判目标能力本身是否可用）
        j = _cg.judge_binding(conn, kind, name, agent_status="active", bind_enabled=1)
        j["state_label"], j["level"] = _cg.STATE.get(j["state"], (j["state"], "muted"))
        # 就地处理动作：agent_id=0（未保存），故不会生成依赖 agent 的解绑/启用 Agent，
        # 只保留"启用目标 / 测试 MCP 连通"这类与目标能力直接相关的动作。
        j["actions"] = _cg._fix_actions(0, j)
        results.append(j)
    return {"results": results}
