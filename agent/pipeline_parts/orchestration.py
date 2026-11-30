# -*- coding: utf-8 -*-
"""AgentPipeline Mixin：团队编排池、多 Agent 编排触发与 Planner 流程复用。

由 tools/split_pipeline.py 从 agent/pipeline.py 机械切分而成；⚠️ 切分脚本**已一次性执行完毕、不可重跑**—— 此后本文件按普通源码维护（方法体与其它模块一样可直接改）。"""
from .common import *
from core.audit import audit, audit_user


#: 可编排意图的**进程内**缓存：(monotonic 秒, 集合)。None = 未缓存。
#: ★ 2026-11-30 OCR 审查（medium/性能）：`_orchestrable_intents()` 每轮对话都新开一次
#:   `get_db()` 查 agents 表，而 `_needs_orchestration` 把它放在**最前面**
#:   （`len(t) < 6` 这类纯内存短路之前）⇒ 连「hi」都要开库。
#:   加 TTL 缓存后，同一进程内 30s 内的重复判定零 DB 开销。
#:   ⚠️ 代价：管理员增删 Agent 后编排触发集合**最长 30s 才生效**（agents 表是低频配置，
#:   可接受）；需要立刻生效时调 `invalidate_orchestrable_cache()`。
_ORCH_INTENTS_CACHE = {"ts": 0.0, "value": None}
_ORCH_INTENTS_TTL = 30.0


def invalidate_orchestrable_cache():
    """清空可编排意图缓存（Agent 增删改后由调用方显式触发即时生效）。"""
    _ORCH_INTENTS_CACHE["ts"] = 0.0
    _ORCH_INTENTS_CACHE["value"] = None


class OrchestrMixin:
    """团队编排池、多 Agent 编排触发与 Planner 流程复用。"""

    # ── 编排触发的「可编排意图」边界 ──────────────────────────────
    # 2026-10-02（P1-12）：原 `_needs_orchestration` 用**硬编码 6 意图白名单**限定编排触发，
    # 用户新建的专家 Agent 无法参与自动编排。改为「读 agents 表里 enabled 且 role=sub 的
    # Agent 意图名」，只有两类**明确不编排**的意图才硬排除（黑名单），其余交给后续规则信号 /
    # 多意图 / LLM 复杂度判定。这样编排触发跟着 Agent 配置走，而不是跟着代码常量走。
    # 为什么这两类是黑名单：chat = 通用入口（本身就该直答）；system_mgmt = 系统数据查询
    #（单任务）；requirement_quality = 单交付物质量分析（execute 里有专门双通道，不编排）。
    _ORCH_EXCLUDE_INTENTS = ("chat", "system_mgmt", "requirement_quality")
    # 旧白名单 → 兜底常量：agents 表查询失败 / 结果为空时回退，保证行为不塌方。
    _ORCH_WHITELIST_FALLBACK = (
        "requirement_analysis", "design", "impact", "review", "report_generation", "knowledge_qa")

    def _orchestrable_from_rows(self, rows) -> set:
        """纯函数：从 agent 行列表推导可编排意图集合（空则回退旧白名单）。

        与 DB 读取解耦，便于单测/变异自证。语义：rows 里 role=sub 的 name 集合，排除黑名单。

        2026-11-29 OCR 审查（medium）：原 `_intents or set(FALLBACK)` 把两种情况混成一种 ——
          ① **表里没有任何 sub Agent**（旧库/未初始化/查询失败）⇒ 回退旧白名单是对的，
             否则升级后编排能力整体消失；
          ② **表里配了 sub Agent 但全被黑名单排除**（例如只配了 chat / system_mgmt）
             ⇒ 绝不能回退：那会把用户明确排除的意图重新塞回编排触发集合，
             等于用户的配置被静默推翻。
        判据因此改为「看原始行数，而不是看过滤后的结果」。
        """
        _names = {r["name"] for r in rows}
        _intents = _names - set(self._ORCH_EXCLUDE_INTENTS)
        if _intents:
            return _intents
        if _names:
            # 有配置但全被排除：尊重配置，返回空集（编排不触发）
            return set()
        return set(self._ORCH_WHITELIST_FALLBACK)

    def _orchestrable_intents(self) -> set:
        """可编排意图 = enabled 且 role=sub 的 Agent 意图名，排除入口/系统/单交付物类。

        查 agents 表（role=sub 的才是可被委派的专家 Agent；role=main 是团队负责人，不作为
        编排触发意图）。查询失败或结果为空 → 回退旧固定白名单（与历史行为一致，不塌方）。
        """
        from database import get_db
        # ★ 2026-11-30 OCR 审查（medium/性能）：TTL 内直接复用上次结果（详见模块顶部
        #   `_ORCH_INTENTS_CACHE`）。用 `is not None` 判「有缓存」而不是判空集 ——
        #   空集是**合法结果**（用户把 sub Agent 全排除），不能因此每次都重查。
        _now = time.monotonic()
        _cached = _ORCH_INTENTS_CACHE.get("value")
        if _cached is not None and (_now - float(_ORCH_INTENTS_CACHE.get("ts") or 0.0)) < _ORCH_INTENTS_TTL:
            return set(_cached)
        try:
            _conn = get_db()
            try:
                _rows = _conn.execute(
                    "SELECT name FROM agents WHERE status='active' AND agent_role='sub'"
                ).fetchall()
            finally:
                _conn.close()
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：查询失败与「表里一个 sub Agent 都没有」
            # 同形，都会静默回退旧白名单 ⇒ 用户新建的专家 Agent 不参与编排，
            # 且无法区分「没配」与「读库炸了」。降级保留，留痕。
            logger.warning("可编排意图读取失败（回退旧白名单）: %s", _e)
            _rows = []
            # 读库失败**不写缓存**：否则一次瞬时故障会把「回退白名单」钉住 30s。
            return self._orchestrable_from_rows(_rows)
        _out = self._orchestrable_from_rows(_rows)
        _ORCH_INTENTS_CACHE["ts"] = _now
        _ORCH_INTENTS_CACHE["value"] = set(_out)
        return _out

    def _orch_pool(self, conn, domain: str = "") -> list:
        """Task 5：编排候选池意图名列表（动态化：discover → fallback 旧池 → 内置常量兜底）。

        优先级：
        1) self.registry.discover(conn, domain) 的 intent 列表——discover 仅返回 enabled/active Agent
           （含未配置能力元数据 capabilities 空的存量 Agent）→ 默认行为与旧固定池等价；
        2) discover 为空时回退 self.registry.fallback_pool(domain)（Task 4 旧固定池，按 domain 宽松过滤）；
        3) 仍为空回退内置 _ORCH_AGENTS 拆分列表。
        """
        try:
            discovered = self.registry.discover(conn, domain) if conn is not None else []
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：discover 炸掉会连降两级（fallback 池 →
            # 内置常量），planner 看到的候选池与用户配置脱节，但零痕迹。降级保留，留痕。
            logger.warning("编排候选池 discover 失败（降级到 fallback 池）: %s", _e)
            discovered = []
        if discovered:
            return [d["intent"] for d in discovered if d.get("intent")]
        try:
            fb = self.registry.fallback_pool(domain)
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：本层失败 ⇒ 再降到内置常量 _ORCH_AGENTS，
            # 候选池彻底脱离 agents 表。降级保留，留痕。
            logger.warning("编排 fallback 池获取失败（降级到内置常量池）: %s", _e)
            fb = []
        if fb:
            return list(fb)
        return [x.strip() for x in self._ORCH_AGENTS.split(",") if x.strip()]

    def _orch_pool_desc_lines(self, conn, domain: str = "") -> list:
        """Task 5：编排候选池 prompt 行（带各 Agent 专长描述；无元数据仅意图名）。

        行格式：`- requirement_analysis: 需求分析Agent（专长：需求拆解/追溯）`；
        有显示名但无 capabilities 时 `- intent: 显示名`；无任何元数据时仅 `- intent`。
        供 _stream_orchestrated_flow / 下游 planner 的「可用 Agent 池」提示词拼装。
        """
        try:
            _by_intent = {d.get("intent"): d
                          for d in (self.registry.discover(conn, domain) if conn is not None else [])
                          if d.get("intent")}
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：失败后所有候选只留意图名、丢掉显示名与
            # 专长 ⇒ planner 的近义区分能力直接归零（见 _resolve_team 记的实测）。留痕。
            logger.warning("Agent 元数据装载失败（候选池退化为仅意图名）: %s", _e)
            _by_intent = {}
        lines = []
        for intent in self._orch_pool(conn, domain):
            d = _by_intent.get(intent)
            if d:
                _name = d.get("name") or intent
                _caps = [str(c) for c in (d.get("capabilities") or []) if str(c)]
                if _caps:
                    lines.append(f"- {intent}: {_name}（专长：{'/'.join(_caps)}）")
                else:
                    lines.append(f"- {intent}: {_name}")
            else:
                lines.append(f"- {intent}")
        return lines

    def _team_roster_block(self, agent_def) -> str:
        """主 Agent 团队名册注入：agent_role='main' 时，把团队成员（名/职责/专长）写入 system prompt。

        轻量联动（主/子 Agent 团队）：子 Agent 独立运行不受影响；主 Agent 作为团队负责人
        运行时可看到团队名册，便于把任务分解委派给成员并汇总。
        """
        try:
            if getattr(agent_def, "agent_role", None) != "main":
                return ""
            _intent = getattr(agent_def, "intent_name", None) or agent_def.name
            with db_conn() as _conn:
                row = _conn.execute("SELECT id FROM agents WHERE name=?", (_intent,)).fetchone()
                if not row:
                    return ""
                from repositories.agent_repo import AgentRepo as _AR
                members = _AR(_conn).list_team_members(row["id"])
            if not members:
                return "\n【团队协作】你是团队负责人，当前团队暂无成员。可向用户说明，并建议到「Agent 管理」配置团队成员后重试。\n"
            lines = []
            for m in members:
                caps = [str(c) for c in (m.get("capabilities") or []) if str(c)]
                cap_txt = "；".join(caps[:5]) if caps else ""
                lines.append(f"- {m.get('display_name') or m.get('name')}（{m.get('name')}"
                             f"{'，专长：' + cap_txt if cap_txt else ''}）")
            return ("\n【团队协作】你是团队负责人，可将任务分解并委派给以下团队成员执行，"
                    "再由你汇总校验结果：\n" + "\n".join(lines) + "\n")
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：原来 `except: return ""`。空串的语义**等于
            # 「主 Agent 没有团队」**（上面还专门为「暂无成员」写了一句给用户的提示），
            # 于是瞬时的 DB 异常 / AgentRepo 导入失败会让已配好的团队名册整块消失，
            # 且在日志上与「真没配成员」完全不可区分。降级保留（空串），但必须留痕。
            logger.warning("团队名册注入失败（按『无团队』降级，成员不可见）: %s", _e)
            return ""

    def _team_member_intents(self, agent_def) -> list:
        """主 Agent 团队成员意图名（委派候选收敛；非主 Agent 返回空列表=不限制）。"""
        try:
            if getattr(agent_def, "agent_role", None) != "main":
                return []
            _intent = getattr(agent_def, "intent_name", None) or agent_def.name
            with db_conn() as _conn:
                row = _conn.execute("SELECT id FROM agents WHERE name=?", (_intent,)).fetchone()
                if not row:
                    return []
                from repositories.agent_repo import AgentRepo as _AR
                return _AR(_conn).team_member_intents(row["id"])
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：空列表在调用方语义是**「不限制委派候选」**，
            # 与「主 Agent 没有团队成员」同形。DB 抖动一次 ⇒ 委派面从「限本团队」
            # 悄悄放宽成「全池」，没有任何痕迹。降级保留（[]），但必须留痕。
            logger.warning("团队委派候选收敛失败（退回不限制）: %s", _e)
            return []

    def _resolve_team(self, team: str) -> str | None:
        """校验团队（主 Agent）存在且启用，返回主 Agent 意图名；非法返回 None。

        ⚠️ 只返回 name，**不返回团队定义**——编排 prompt 拿不到 system_prompt /
        capabilities /各成员的 intent_keywords ⇒ planner 只能看到一串意图名，
        8 个「XX视图生成」近义成员无法区分（实测词法把「冷却回路建模」判成
        requirement_analysis）。C1 起改用 `_team_definition()` 取完整定义。
        保留本方法仅为向后兼容（多处调用点只校验合法性）。
        """
        if not team or not str(team).strip():
            return None
        try:
            with db_conn() as _conn:
                row = _conn.execute(
                    "SELECT name, agent_role, status FROM agents WHERE name=? OR display_name=?",
                    (str(team).strip(), str(team).strip())).fetchone()
                if not row:
                    return None
                if row["agent_role"] != "main" or row["status"] != "active":
                    return None
                return row["name"]
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：None = 「团队非法/不存在」⇒ 调用方按
            # 「无团队」走单 Agent。DB 抖动与「用户填了个不存在的团队」同形，
            # 用户会被告知团队无效。降级保留（None），但必须留痕。
            logger.warning("团队合法性校验失败（按『团队无效』降级）: %s", _e)
            return None

    # ── C1：完整团队定义（主 Agent prompt + 成员能力/触发词） ──────────
    def _team_definition(self, team: str) -> dict | None:
        """返回完整团队定义（含 system_prompt 与成员 capabilities/keywords），非法返回 None。

        与 `_resolve_team` 的区别：不再只回name。编排的拆解质量依赖主 Agent 的
        system_prompt（拆解规则、八视图依赖顺序）与成员 capabilities（近义区分），
        两者在此之前全部丢失。
        """
        from agent import team_router as _tr
        if not team or not str(team).strip():
            return None
        try:
            with db_conn() as _conn:
                return _tr.load_team_definition(_conn, team)
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：同 _resolve_team。这里返回 None 会让编排
            # 退化成**只有意图名的 planner**（见 _resolve_team docstring 记的实测：
            # 8 个近义成员无法区分），是「拆解质量骤降」而非「功能关闭」，尤其需要留痕。
            logger.warning("团队完整定义加载失败（planner 退化为仅意图名）: %s", _e)
            return None

    def _team_route_decision(self, user_input: str, team_def: dict, provider_id=None,
                             detected_intent: str = "") -> dict:
        """团队模式路由决策（chat / direct / orchestrate / reject）。

        2026-10-07（C3/C4/C5）：改 team 前 `team_forced=True` 无条件编排，问「你好」也跑
        一次完整 Planner-Executor。现按团队定义做四档决策，判据与实测见
        `agent/team_router.decide` docstring。
        """
        from agent import team_router as _tr
        return _tr.decide(user_input, team_def, provider_id=provider_id,
                          detected_intent=detected_intent)

    def _team_unsupported_message(self, team_def: dict, reason: str) -> str:
        """「不支持」提示：必须带团队能力清单 + 出路（不返回死胡同）。"""
        from agent import team_router as _tr
        return _tr.unsupported_message(team_def, reason)

    def _try_orchestrate_team(self, user_input: str, team_intent: str, provider_id=None,
                              attachments=None, conversation_id: int = 0,
                              team_def: dict | None = None, branch: str = "dev",
                              user: dict | None = None) -> dict | None:
        """团队模式编排：主 Agent（团队负责人）分解任务 → 分派团队成员 → 汇总。

        委派候选收敛到「团队成员 + 主 Agent 自身」最小权限池（非全量 Agent 池）；
        无成员的主 Agent 仅自身可被委派。编排异常返回 None（回落单 Agent 直行）。

        C2：`team_def` 非空时把**主 Agent system_prompt + 成员名册（带 capabilities
        与触发词）** 注入 planner 改写prompt。此前pool 只给意图名，planner 无法区分
        「结构视图生成」与「需求视图生成」，也不��道 SysML v2 八视图依赖顺序
        ⇒ 同一 query 两次拆解结果可能不同。
        """
        if not team_intent:
            return None
        try:
            from workflows import FlowExecutor
            from database import get_db
            conn = get_db()
            try:
                from repositories.agent_repo import AgentRepo as _AR
                row = conn.execute("SELECT id FROM agents WHERE name=?", (team_intent,)).fetchone()
                members = _AR(conn).team_member_intents(row["id"]) if row else []
            finally:
                conn.close()
            pool = list(dict.fromkeys(members + [team_intent])) or [team_intent]
            _kw = {}
            if team_def:
                from agent import team_router as _tr
                _blocks = []
                _sp = (team_def.get("system_prompt") or "").strip()
                if _sp:
                    _blocks.append("【主 Agent 拆解规则】\n" + _sp)
                _rb = _tr.roster_block(team_def)
                if _rb:
                    _blocks.append("【团队成员名册（含专长与触发词，agent 字段须逐字取自名册）】\n" + _rb)
                if _blocks:
                    _kw["team_prompt"] = "\n\n".join(_blocks)
            return FlowExecutor().run_planner_plan(
                goal=user_input, agents=self._ORCH_AGENTS, max_tasks=self._ORCH_MAX_TASKS,
                parallel=True, provider_id=provider_id, attachments=attachments, pool=pool,
                conversation_id=conversation_id, branch=branch, user=user,
                stage_hint=self._build_stage_hint(self.router.detect_multi(user_input)),
                # ★ 2026-11-06：编排子任务继承主 Agent 的 MCP（见 planner._planner_core 注释）
                main_agent=getattr(self, "_team_main_agent", "") or "",
                **_kw)
        except Exception as e:
            # 2026-11-29 OCR 审查（medium）：原来只写 `self._orch_error`，而全仓
            # **没有任何读取点**（只在 common 里初始化）⇒ import 断裂 / planner 接口
            # 签名变更 / DB 读失败这些**真编程错误被静默降级成「本轮不编排」**，
            # 表现为「多 Agent 编排偶发不触发」，日志里一个字都没有。
            # 降级行为保留（返回 None，走单 Agent 直答），但必须可观测。
            self._orch_error = str(e)[:150]
            logger.warning("团队编排启动失败（降级为单 Agent 直答）：%s", str(e)[:300])
            return None

    def _needs_orchestration(self, user_input: str, intent: str, forced_intent=None,
                             has_attachments: bool = False, multi=None) -> bool:
        """P0-1 复杂任务判定：多步/多交付物任务 → 自动编排；简单任务维持单 Agent。

        规则信号（先…再…/然后…/分别…并…/需求+设计+报告组合）直接命中；
        否则 LLM 复杂度判定（Mock/无 key 返回 False，确定性保持）。
        带附件时优先单 Agent 直行（附件为本轮核心依据，编排子任务易丢附件）——
        仅规则信号可触发编排，LLM 判定跳过。

        2026-09-25：新增 `multi`（`IntentRouter.detect_multi` 的结果）作为**最高优先规则信号**。
        缺口：上面那串连词规则只认「和/以及/与/且/并」，而用户最常写的是**顿号清单** ——
        「提供一段需求，进行需求分析、方案设计、代码校验」在此处被判为"不需要编排"，
        于是刚识别出的 3 阶段序列**无处可用**（识别出来了却不驱动任何决策）。
        多意图识别本身就是强得多的证据，直接采信，不再重复堆连词正则。
        """
        if forced_intent:
            return False
        t = (user_input or "").strip()
        # ★ 2026-11-30 OCR 审查（medium/性能）：噪声短路提到查库**之前**。
        #   原顺序是「先查 agents 表判意图，再判 len(t) < 6」⇒ 连「hi」「你好呀」
        #   都要开一次连接。语义不变：短文本在当前顺序下必然走到 `len(t) < 6` 返回 False，
        #   唯一例外是多意图已识别出 ≥2 阶段（那种文本不可能短到这里），故对它豁免。
        if len(t) < 6 and not (multi and len(multi.get("sequence") or []) >= 2):
            return False
        # P1-12：可编排意图从「硬编码 6 白名单」改为「agents 表 enabled+role=sub 动态推导」。
        # 语义等价于旧白名单（6 个内置专家 Agent 都是 sub），但消除了写死——新增的 sub 角色
        # Agent 自动进入可编排集合，编排触发跟着 Agent 配置走而非代码常量走。
        if intent not in self._orchestrable_intents():
            return False
        # 多意图识别（阶段连词或并列清单，≥2 个不同阶段）→ 直接编排
        if multi and len(multi.get("sequence") or []) >= 2:
            return True
        # 多 Agent 协作表达：「需求分析 + 工程建模」「建模与设计」「需求并方案」——
        # 规则信号（多步表达）→ 一律编排（无论意图/附件）
        if re.search(r"先.{0,8}(再|然后|接着)", t) \
                or re.search(r"(然后|接着|最后).{0,4}(做|生成|输出|给出|汇总)", t) \
                or re.search(r"(分别|同时).{0,6}(并|且|进行)", t) \
                or re.search(r"(需求|方案).{0,10}(设计|架构).{0,10}(报告|评审)|设计.{0,8}(报告|评审)", t):
            return True
        # 多 Agent 协作表达：「需求分析 + 工程建模」「建模与设计」「需求并方案」——
        # 同时含两个 Agent 域关键词 + 并列连词（和/并/以及/与/且）→ 触发编排
        _agent_combos = [
            ("需求分析", "建模"), ("需求分析", "设计"), ("需求分析", "架构"), ("需求分析", "方案"),
            ("需求分析", "工程建模"), ("需求分析", "方案设计"),
            ("需求", "设计"), ("需求", "架构"), ("需求", "方案"), ("需求", "建模"), ("需求", "工程建模"),
            ("分析", "设计"), ("分析", "建模"), ("分析", "方案"), ("分析", "架构"),
            ("方案设计", "需求"), ("设计", "需求"), ("建模", "需求"), ("建模", "分析"),
            ("方案设计", "建模"), ("设计", "建模"),
        ]
        if any(a in t and b in t and any(c in t for c in ("和", "以及", "与", "且", "并"))
               for a, b in _agent_combos):
            return True
        # 噪声拦截（短噪声如"hi/你好"，多 Agent 规则已在上方独立生效）
        if len(t) < 6:
            return False
        # 带附件 → 优先单 Agent 直行（附件注入 prompt 作为优先依据，最可靠）
        # 唯一例外：上述规则信号/多 Agent 已触发 → 返回 True 走编排
        if has_attachments:
            return False
        # LLM 判定仅对复合意图启用（需求分析/方案设计可能含多阶段）；
        # 单交付物意图（评审/影响/报告/知识问答）默认不编排——"生成报告"等单任务不被误判
        if intent not in ("requirement_analysis", "design"):
            return False
        try:
            from llm import llm_client
            resp = llm_client.chat([
                {"role": "system", "content": (
                    "你是任务复杂度判定器。判断用户任务是否需要多 Agent 协作"
                    "（拆分为多个子任务、由不同 Agent 顺序/并行完成，如需求分析→架构设计→冲突预检→报告生成）。"
                    "严格标准：只有当任务明确包含多个不同阶段/多个交付物时才 true；"
                    '单一交付物任务（即使篇幅长）一律 false。只输出 JSON：'
                    '{"orchestrate": true/false, "reason": "一句话理由"}，不要其他文字。')},
                {"role": "user", "content": str(t)[:500]}],
                _intent="complexity")
            raw = ((resp.get("choices") or [{}])[0].get("message", {}) or {}).get("content", "")
            d = self._parse_json_block(raw)
            return bool(d and d.get("orchestrate"))
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：复杂度探针失败 ⇒ 判「不需要编排」，
            # 与「LLM 说不用编排」同形。这正是用户问「为什么没走多 Agent」时
            # 最需要的那条线索，却原来一个字都不留。降级保留（False），留痕。
            logger.warning("复杂度判定失败（按『不编排』降级）: %s", _e)
            return False

    def _try_orchestrate(self, user_input: str, intent: str, provider_id=None, attachments=None,
                         conversation_id: int = 0, branch: str = "dev",
                         user: dict | None = None) -> dict | None:
        """P0-1 会话入口自动编排：复杂任务 → Planner-Executor（复用 FlowExecutor.run_planner_plan）。
        简单任务 / 带附件且非规则信号 / 编排异常 → 返回 None（回落单 Agent 直行）。
        附件随编排透传（子任务执行时注入，避免丢附件）。"""
        # ★ 2026-10-29：多意图结果**只算一次**并复用（判编排 + 拼 stage_hint）。
        #   此前这里只把 multi 传给 _needs_orchestration 就丢掉，而流式路径会把它拼成
        #   stage_hint 注入 planner prompt 约束"阶段序 + deps" ⇒ 两条路径口径不一致：
        #   同一句"需求分析、方案设计、代码校验"，流式会按 3 阶段排 deps，非流式不会。
        _multi = self.router.detect_multi(user_input)
        if not self._needs_orchestration(user_input, intent, has_attachments=bool(attachments),
                                        multi=_multi):
            return None
        try:
            from workflows import FlowExecutor
            from database import get_db
            # Task 5：编排池动态化——传入 discover 动态池（无 DB 元数据时降级旧固定池，行为不变）
            # 2026-11-29（ocr scan high）：连接必须显式关闭 —— 原实现把 `get_db()` 直接
            # 内联传参，`_orch_pool`/`discover` 只读不关，每个非流式编排轮漏一条连接
            # （含文件描述符与 WAL 句柄）。交给 db_conn()（commit/rollback/close 必达）。
            from database import db_conn
            with db_conn() as _conn:
                _pool = self._orch_pool(_conn)
            return FlowExecutor().run_planner_plan(
                goal=user_input, agents=self._ORCH_AGENTS, max_tasks=self._ORCH_MAX_TASKS,
                parallel=True, provider_id=provider_id, attachments=attachments, pool=_pool,
                conversation_id=conversation_id, branch=branch, user=user,
                stage_hint=self._build_stage_hint(_multi),
                # ★ 2026-11-06：同上
                main_agent=getattr(self, "_team_main_agent", "") or "")
        except Exception as e:
            # 2026-11-29 OCR 审查（medium）：同 _try_team_orchestration —— 静默降级
            # 让"编排没触发"无从归因（`_orch_error` 全仓无读取点）。保留降级 + 留痕。
            self._orch_error = str(e)[:150]
            logger.warning("编排启动失败（降级为单 Agent 直答）：%s", str(e)[:300])
            return None

    @staticmethod
    def _build_stage_hint(multi: dict | None) -> list:
        """多意图结果 → stage_hint（`{意图}（{该阶段原句}）`，与流式路径**同口径**）。

        流式路径 (`stream.py`) 用的是同一拼法；抽成静态方法是为了让两条路径不可能再漂移
        （本仓已因"两套 prompt 漂移"付出过代价，见 planner.py 里 expected_output 的注释）。
        无多意图 / 结构非法 ⇒ 返回 []（falsy，调用方不加段落 ⇒ 逐字节回到旧行为）。
        """
        tasks = (multi or {}).get("tasks") or []
        out = []
        for t in tasks:
            if not isinstance(t, dict):
                continue
            it, tx = t.get("intent"), t.get("text")
            if it and tx:
                out.append(f"{it}（{tx}）")
        if out:
            return out
        seq = (multi or {}).get("sequence") or []
        return [str(x) for x in seq]

    def _finish_orchestrated(self, orch: dict, user_input: str, conversation_id, intent: str,
                             agent_def, hil_level: str, kb_tags: list, attachments: list,
                             branch: str, slots: dict, team: str | None = None,
                             user=None) -> dict:
        """编排路径落库收尾（与 execute 主路径落库段保持一致，dry_run 语义省略：编排仅会话触发）。"""
        llm_content = orch.get("content") or ""
        # SP-R/视图联动：编排汇总内容含 SysML → 投影视图（需求图/BDD 等会话内预览）
        sysml_views = self._gen_sysml_views(llm_content, intent, user_input)
        llm_info = {
            "provider": (orch.get("llm") or {}).get("provider", "自动编排"),
            "model": "-",
            "used_mock": bool((orch.get("llm") or {}).get("used_mock", False)),
            "latency_ms": orch.get("latency_ms", 0),
        }
        tasks = ((orch.get("data") or {}).get("tasks")) or []
        # P0-1：编排成功后沉淀为可复用工作流（draft，供前端另存/画布编辑/发布）
        saved_flow_id = None
        plan_meta = [{"key": t.get("key"), "title": t.get("title"), "agent": t.get("agent"),
                      "status": t.get("status")} for t in tasks]
        try:
            from database import get_db as _gd
            _conn = _gd()
            try:
                # P0-7：按**本轮批次号**读回计划。此前写的是 run_id（流式=会话 id / 非流式=0），
                # 这里却按 conversation_id 读 → 非流式路径恒读空，"沉淀可复用工作流"静默失效。
                _run_id = int(orch.get("run_id") or conversation_id or 0)
                _plan_rows = _conn.execute(
                    "SELECT task_key, title, agent_id, config, deps, status FROM agent_tasks "
                    "WHERE run_id=? ORDER BY seq", (_run_id,)).fetchall()
                _done = [dict(r) for r in _plan_rows if r["status"] == "done"]
                if _done:
                    _goal = user_input
                    _plan_dict = []
                    for r in _plan_rows:
                        try:
                            _cfg = json.loads(r["config"] or "{}")
                        except Exception as _e:      # noqa: BLE001
                            # 2026-11-29 OCR 审查（medium）：单行 config 坏掉 ⇒ 该子任务
                            # 的 context / expected_output 双双丢失，卡片上看不出原因。
                            logger.debug("子任务 config 解析失败（context/expected_output 丢失）: %s", _e)
                            _cfg = {}
                        _plan_dict.append({"key": r["task_key"], "title": r["title"],
                                           "agent": r["agent_id"],
                                           "deps": json.loads(r["deps"] or "[]"),
                                           "context": _cfg.get("context", ""),
                                           "expected_output": _cfg.get("expected_output", "")})
            finally:
                _conn.close()
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：原来 `except: pass`。这里失败 =
            # 非流式编排卡片**没有子任务明细**（plan 行读不出来），用户只看到
            # 一段汇总文字却说不出哪一步干了什么；而后续状态聚合仍在跑。留痕。
            logger.warning("编排子任务明细读取失败（卡片缺子任务列表）: %s", _e)
        # P0-3（2026-09-19）：非流式编排路径补齐 orchestrated_status —— 与流式路径口径对齐。
        # 此前该字段只有流式路径（stream.py::_stream_orchestrated）写，非流式路径卡片缺键，
        # 同一功能两条路径行为不一致（前端徽章无从渲染）。状态由子任务执行状态聚合，
        # 再并入质量门禁（reflection 未通过 → 降级 partial；只降不升）。
        _task_status = [str(t.get("status") or "") for t in plan_meta]
        if _task_status and all(s == "done" for s in _task_status):
            _agg_status = "full"
        elif any(s == "failed" for s in _task_status) and not any(s == "done" for s in _task_status):
            _agg_status = "failed"
        else:
            _agg_status = "partial"
        _orch_reflection = (orch.get("data") or {}).get("reflection")
        try:
            from services import subtask_protocol as _sp
            _agg_status, _gate_gaps = _sp.apply_quality_gate(_agg_status, _orch_reflection)
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：质量门禁调用失败 ⇒ 缺口为空 ⇒ 状态**只升不降**，
            # reflection 判过的 partial 会被报成 full（把不合格说成合格）。留痕。
            logger.warning("质量门禁计算失败（编排状态可能虚高）: %s", _e)
            _gate_gaps = []
        # ★ 2026-10-22（P0-b/P5）：非流式路径的 partial **病因分类 + 缺口前置说明**。
        #   为什么这里**不自动重跑**：本路径没有 `_run_subtask` 的上下文快照与事件通道，
        #   重跑只能另起一次完整编排（成本翻倍且会重复汇总）——不值得。
        #   流式路径（米爸实际使用的 SSE 通道）已实现自动补齐（见 stream.py 收尾段）；
        #   此处保持**同口径地把缺口说清楚**，绝不让 partial 读起来像 full。
        _fill_verdicts = []
        try:
            from agent import partial_policy as _pp_o
            if _agg_status != "full":
                # 非流式 tasks 只带 key/title/status（无 summary）⇒ 证据弱。
                # classify 在无客观证据时判 quality（不补），正是 fail-safe 的方向。
                _fill_verdicts = [_pp_o.classify_partial(
                    {"key": m.get("key"), "title": m.get("title"),
                     "status": m.get("status")})
                    for m in plan_meta if str(m.get("status") or "") != "done"]
                _cause_txt = _pp_o.gate_summary(_fill_verdicts)
                if _cause_txt and llm_content:
                    llm_content = ("（编排状态：%s）\n%s\n\n"
                                   % (_agg_status, _cause_txt)) + llm_content
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29 OCR 审查（medium）：归因失败 ⇒ 缺口说明整段不注入 ⇒
            # partial 读起来像 full（本块注释里明写「绝不让 partial 读起来像 full」，
            # 而异常路径正好破坏了这条承诺）。留痕。
            logger.warning("partial 缺口归因失败（状态说明缺失）: %s", _e)
            _fill_verdicts = []
        # P0-3：编排产出记忆沉淀（LLM 提炼 or 规则降级，每会话限 2 次）
        # ★ 2026-11-27（用户要求）：**存了什么必须让用户看见**。
        #   非流式路径没有 SSE，故走 `card_data.memory_notice`（前端按字段渲染一行系统提示）；
        #   为此把沉淀调用**前移**到 card_data 构造之前 —— 它是纯副作用、无顺序依赖
        #   （`llm_content` 在本行之前已定稿）。这也是"同一语义两条路径同口径"的既有纪律。
        _mem_info = self._deposit_session_memory(user_input, llm_content, intent)
        _mem_notice = ""
        if _mem_info and _mem_info.get("notice") and int(conversation_id or 0):
            _mem_notice = str(_mem_info["notice"])

        card_data = json.dumps({
            "intent": intent, "agent": agent_def.name, "hil_level": hil_level,
            # 记忆沉淀告知（空串 = 本次没存 / 子任务 / 不该打扰）
            "memory_notice": _mem_notice,
            "kb_tags": kb_tags, "skill_hits": self._last_skill_hits, "slots": slots,
            "orchestrated": True, "degraded": bool(orch.get("degraded")),
            "orchestrated_status": _agg_status,   # P0-3：三态与流式路径对齐
            "quality_gate_gaps": _gate_gaps,      # P0-3：质量门禁缺口说明（前端可选用）
            # ★ 2026-10-22：病因分类（四类）+ 补跑结果，供前端/排障判断"为什么没补"。
            #   与流式路径 card_data 同名同义 —— 两条路径同口径，别再让前端按路径分支。
            "fill_causes": [{"key": v.get("key"), "cause": v.get("cause"),
                             "evidence": v.get("evidence")} for v in _fill_verdicts],
            "fill_filled": [],   # 非流式路径不做自动重跑（理由见上方注释）
            "team": team or None,   # 团队模式：主 Agent 团队负责人
            "plan": plan_meta,
            "reflection": (orch.get("data") or {}).get("reflection"),   # P0-1（T4）：反思闭环评审轨迹
            # ★ 2026-11-04：计划校验 + 重规划摘要（与流式 card_data **同名字段**，
            #   前端 `renderOrchCard` 一套渲染吃两条路径）。数据来自 `_planner_core` 的 data。
            "plan_guard": (orch.get("data") or {}).get("plan_guard"),
            "replan": (orch.get("data") or {}).get("replan") or [],
            "sysml_views": sysml_views,
            "source": "none", "confidence": 0, "graph_count": 0, "vector_count": 0,
            "used_mock": llm_info["used_mock"], "provider": llm_info["provider"],
            "saved_flow_id": saved_flow_id,   # P0-1：编排沉淀的工作流 id
            "saved_flow_name": f"自动编排·{(user_input or '')[:18]}" if saved_flow_id else None,
            # ★ 2026-10-14：**能力口径**（与 stream.py 的两条编排路径对称 ——
            #   本文件是**第三条**编排路径，此前它与另两条的 card_data 字段**不对齐**，
            #   前端按同一套渲染读不到能力口径 ⇒ 又是一个"同名能力多路径"的口子）。
            "capability_scope": {
                "mode": "subtasks_executed",
                "subtasks_executed": True,
                "structure_checks_applied": True,
                "note": "非流式编排路径；结构化能力已应用",
            },
            "exec": {"reasoning": f"自动编排：{len(plan_meta)} 个子任务由多 Agent 协作执行",
                     "agent": agent_def.name, "tools": [],
                     "subtasks": plan_meta},  # P0-2：子任务轨迹持久化
        }, ensure_ascii=False)
        # P0-5：技能使用反馈采集（非流式编排路径）
        # （记忆沉淀已前移到 card_data 构造之前，见上方 `_mem_info`）
        self._record_skill_feedback(conversation_id=int(conversation_id or 0), intent=intent, output_content=llm_content)
        msg_id = 0
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, role, content, msg_type, card_data, attachments) VALUES (?,?,?,?,NULL,?)",
                (conversation_id, "user", user_input, "text", json.dumps(attachments, ensure_ascii=False))
            )
            cursor = conn.execute(
                "INSERT INTO messages (conversation_id, role, content, msg_type, card_data) VALUES (?,?,?,?,?)",
                (conversation_id, "assistant", llm_content, "text", card_data)
            )
            msg_id = cursor.lastrowid
            _archive_artifacts(conn, conversation_id, msg_id, card_data, llm_content, intent)
            # CIA：变更影响分析快照落库（FR-CIA-3）
            # ★ 2026-11-04 补：**本路径此前完全没有归档** —— 若编排计划里含 impact 子任务，
            #   分析结果只留在消息 JSON 里，`impact_analyses` 表查不到 ⇒ "做过了但无记录"。
            #   走共享实现（与流式 `stream.py:6928` 同一判据：intent==impact /
            #   有 ok 字段 / 有 impact_nodes，含失败引导卡）。
            _archive_impact_analysis(conn, conversation_id, msg_id, card_data, user_input,
                                     created_by=audit_user(user) if isinstance(user, dict) else "未登录")
            conn.execute(
                "UPDATE conversations SET updated_at=CURRENT_TIMESTAMP, intent=? WHERE id=?",
                # ★ 2026-10-29：入库前规范化（同 stream.py，conversations.intent 只存意图标签）
                (self._intent_for_storage(intent), conversation_id)
            )
            # Audit log
# P0-b（2026-10-03 审计差距评估）：审计写入统一走 core.audit.audit() ——
#   此前此处直插 audit_logs 只有 5 列，绕过溯源上下文（IP/UA/request_id）与哈希链，
#   且归属写死「王工」（不可信）。改由统一入口写入，与其余 200+ 条审计同一口径。
            audit(audit_user(user), "llm_chat",
                  f"会话#{conversation_id} · 自动编排（{len(tasks)}子任务）· 意图:{intent}", conn=conn)
            # 话题打标：落库后立即打标（含刚插入的当前轮消息）
            try:
                self._tag_topics(conn, conversation_id)
            except Exception as _e:                      # noqa: BLE001
                # 2026-11-29 OCR 审查（medium）：原来 `except: pass`。打标失败 ⇒
                # 该轮消息不进话题索引（后续「按话题召回」漏这一轮）。只留痕，不改行为。
                logger.debug("[topic-tag] 话题打标失败（该轮不进话题索引）: %s", _e)
        return {
            "message_id": msg_id, "intent": intent, "agent": agent_def.name, "hil_level": hil_level,
            "kb_tags": kb_tags, "skill_hits": self._last_skill_hits, "slots": slots,
            "content": llm_content, "card": json.loads(card_data), "orchestrated": True,
            "plan": tasks, "degraded": bool(orch.get("degraded")),
            "sysml_views": sysml_views,
            "llm": llm_info,
            "retrieval": {"source": "none", "route": "none", "confidence": 0,
                          "graph_count": 0, "vector_count": 0, "attachment_used": False},
            "attachments_info": {"parsed": 0, "skipped": [], "consumed": 0},
            "matched_flows": [],
        }


    # ★ 2026-11-05：`_save_planner_flow` / `_try_reuse_planner_flow` 及复用匹配辅助
    #   （`_REUSE_GENERIC_WORDS` / `_reuse_generic_set` / `_bigrams` / `_reuse_generic_only`）
    #   随画布工作流一并移除 —— 它们读写的是 `agent_flows`（画布流程定义），
    #   而画布已明确舍弃。编排主链路本身（`_planner_core` / `_run_task` / TaskQueue）
    #   **完全不依赖这些函数**：回落原 LLM 规划路径，行为与"复用未命中"时一致。
