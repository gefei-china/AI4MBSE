"""通用列补齐迁移（_migrate_columns）。"""
import json


def _backfill_probe_marks(conn) -> None:
    """S0（2026-10-28）：把**已证实**的探针/验证噪声行标记 `is_probe=1`。

    为什么必须回填而不是"新写入打标就够了"：
        `is_probe` 默认 0 ⇒ 存量的 126 条 fake_tool、1,186 条 chat_probe 仍是 0，
        统计口径**当场没变**，等于没修（本仓已多次栽在"改了配置≠改了生效值"）。

    判据（全部来自 `core/probe_mark`，只用**确定**的假工具名与探针 intent）：
        · `tool_name IN (...)`: fake_tool / definitely_not_a_real_tool_xyzzy /
          no_such_tool_abc …… 这些名字只可能来自验证脚本；
        · `intent IN (...)`: chat_probe / probe / probe_liveness_min。
        **不按** "名字里含 test" 之类的模糊规则猜 —— 那会误伤真实工具。

    幂等：只更新 `is_probe=0 OR is_probe IS NULL` 的行，重复执行无副作用。
    """
    try:
        from core.probe_mark import PROBE_TOOL_NAMES, PROBE_TOOL_PREFIXES, PROBE_INTENTS
    except Exception as e:  # 新库首次 init 时 core 尚未可导入的极端情形：跳过，不阻断启动
        print(f"[init_db] 迁移: is_probe 回填跳过（无法导入 core.probe_mark：{e}）")
        return

    def _mark(table: str, col: str, exact: set, prefixes: tuple) -> int:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            return 0
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if "is_probe" not in cols:
            return 0
        conds, args = [], []
        if exact:
            conds.append(f"{col} IN ({','.join('?' * len(exact))})")
            args.extend(sorted(exact))
        for p in prefixes:
            conds.append(f"LOWER({col}) LIKE ?")
            args.append(f"{p}%")
        if not conds:
            return 0
        sql = (f"UPDATE {table} SET is_probe=1 "
               f"WHERE COALESCE(is_probe,0)=0 AND ({' OR '.join(conds)})")
        cur = conn.execute(sql, args)
        n = cur.rowcount or 0
        if n:
            print(f"[init_db] 迁移: {table} 回填 is_probe=1 共 {n} 行")
        return n

    _mark("tool_call_logs", "tool_name", PROBE_TOOL_NAMES, PROBE_TOOL_PREFIXES)
    _mark("llm_usage_stats", "intent", PROBE_INTENTS, ("probe",))


def _backfill_agent_roles(conn, *, code: bool = True, orch: bool = True) -> None:
    """2026-11-04：把「产码阶段 / 默认编排池」两个角色位回填成**与硬编码时完全一致**的值。

    为什么必须回填而不是"新写入打标就够了"：两列默认 0 ⇒ 存量 Agent 全是 0，
    各处读表后拿到的集合会变成**空集** —— 产码意图不再被识别为产码、编排默认池为空。
    那不叫"改了配置"，叫"当场把能力关掉了"（本仓已多次栽在"改了配置≠改了生效值"）。

    取值依据（逐条对齐搬迁前的代码常量，**不做任何"顺手优化"**）：
      · `is_code_stage`：`stream._CODE_STAGE_INTENTS` 里有 6 个名字，其中
        `multi_design` / `sysml_view_generation` 在 `agents` 表**根本不存在**（幽灵名，
        实测 0 行）⇒ 只回填真实存在的 4 个。**不回填幽灵名**：那等于把错误固化进数据。
      · `is_orch_default`：`_ORCH_AGENTS` 的 6 个名字，全部真实存在。

    幂等：只在 `COALESCE(col,0)=0` 的行上写，且**仅在两列刚建出来时**由调用方触发。
    名字查不到就跳过并打印，不静默（改名后这份名单会自然失效，届时由人决定是否补）。
    """
    CODE_STAGES = ["design", "architecture_skeleton", "view_expansion", "model_validation_repair"]
    ORCH_DEFAULT = ["requirement_analysis", "design", "impact", "review",
                    "report_generation", "knowledge_qa"]
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(agents)").fetchall()]
        if not cols:
            return
        # ★ 2026-11-07：顺序也是行为 —— `orch_default` 原来是"按行序"返回，
        #   改 DB 驱动后**行序不等于旧常量顺序**（实测变成字母序），
        #   `verify_agent_catalog` 1.6 因此判红（"零行为变化"的承诺被破坏）。
        #   ⇒ 新增 `orch_order` 把旧顺序**存进数据**，不再靠"碰巧的行序"。
        if "orch_order" in cols and orch:
            _done = 0
            for _i, _n in enumerate(ORCH_DEFAULT, 1):
                _done += conn.execute(
                    "UPDATE agents SET orch_order=? WHERE name=? AND orch_order IS NULL",
                    (_i, _n)).rowcount
            if _done:
                print(f"[init_db] 迁移: agents.orch_order 回填 {_done} 行（保持旧常量顺序）")
        for col, names in (("is_code_stage", CODE_STAGES), ("is_orch_default", ORCH_DEFAULT)):
            if not ((col == "is_code_stage" and code) or (col == "is_orch_default" and orch)):
                continue
            if col not in cols:
                continue
            done, missing = 0, []
            for n in names:
                cur = conn.execute(
                    f"UPDATE agents SET {col}=1 WHERE name=? AND COALESCE({col},0)=0", (n,))
                if cur.rowcount:
                    done += cur.rowcount
                elif not conn.execute("SELECT 1 FROM agents WHERE name=?", (n,)).fetchone():
                    missing.append(n)
            print(f"[init_db] 迁移: agents.{col} 回填 {done} 行"
                  + (f"（名单中 {len(missing)} 个名字在库中不存在，已跳过：{missing}）" if missing else ""))
    except Exception as e:  # 回填失败不阻断启动（列已在，读取侧有兜底默认）
        print(f"[init_db] 迁移: agents 角色位回填失败（不阻断启动）：{e}")


def add_column_if_missing(conn, table: str, column: str, ddl: str) -> bool:
    """幂等补列（**模块级**版，供非 `_migrate_columns` 的迁移复用）。

    为什么单独提出来：`_add` 原先只是 `_migrate_columns` 的**闭包**，
    新写的迁移函数在模块作用域调用它会 `NameError`（2026-11-10 实际撞到）。
    语义与闭包版一致：表不存在 ⇒ False（跳过），列已存在 ⇒ False，新建 ⇒ True。
    """
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            return False
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if column in cols:
            return False
        conn.execute("ALTER TABLE %s ADD COLUMN `%s` %s" % (table, column, ddl))
        print("[init_db] 迁移: %s 增加列 %s" % (table, column))
        return True
    except Exception as e:
        print("[init_db] 迁移: %s.%s 补列失败（不阻断）: %s" % (table, column, e))
        return False


def _migrate_columns(conn):
    """幂等列迁移：CREATE TABLE IF NOT EXISTS 不会给已有表加列，
    P0-1 引入 project_id 后需对老库补列并回填默认项目（兼容既有数据）。
    """
    def _add(table: str, column: str, ddl: str) -> bool:
        """补列。**返回是否真的新建了列** —— 调用方据此决定要不要做一次性回填
        （只在"列刚建出来"时回填，避免把管理员后来的显式配置覆盖回去）。"""
        # 表尚未创建（由后续建表迁移补齐，含该列）→ 跳过列迁移（PRAGMA 对不存在表返回空列表，需先查 sqlite_master）
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not exists:
            return False
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        if column not in cols:
            # 列名加反引号：规避 SQLite 保留字（如 references）导致的 ALTER 语法错误
            conn.execute(f"ALTER TABLE {table} ADD COLUMN `{column}` {ddl}")
            print(f"[init_db] 迁移: {table} 增加列 {column}")
            return True
        return False

    _add("conversations", "project_id", "TEXT DEFAULT ''")
    _add("entities", "project_id", "TEXT DEFAULT ''")
    _add("relations", "project_id", "TEXT DEFAULT ''")
    # ── 2026-11-29 OCR 审查（medium/安全）：语义缓存作用域 ──
    # 为什么必须加（跨用户泄漏）：原表只有 query/answer，`get` 全表比余弦相似度 ⇒
    #   用户 B 问"我的项目有哪些需求"会命中用户 A 的答案。加 scope 后 get 只在同域内比较。
    # 存量行落在 '' 域（匿名），不影响既有命中，也不会被已登录用户读到。
    _add("semantic_cache", "scope", "TEXT DEFAULT ''")
    # ── P0-2 批次 2（2026-10-04）：编排检查点补列 ──
    # summary_written：与 assistant 消息同事务置 1。它是"能否只重做汇总"的唯一判据 ——
    #   崩在汇总阶段时子任务已全 done（重跑就是白烧 LLM），但若消息已落库又不能重做（会出重复消息）。
    _add("orch_checkpoints", "summary_written", "INTEGER DEFAULT 0")
    # ── P0-2a（2026-11-09）：验收规格结构化 ──
    # 为什么必须加列（生产事故，见 harness_gate.READONLY_VERIFY_TOOLS 注释）：
    #   `verify` 由 LLM 自由书写 ⇒ 761 条全是自然语言 ⇒ 旧解析器把 44% 判成 tool
    #   并**真去执行**（含写类/交互类），conv 990463 已出现「未知工具: JSON」空转。
    #   结构化字段把「用哪个工具、带什么参数」从自然语言里分离出来：
    #   有 verify_tool 才执行，没有就按人工验收（漏拦优于乱调）。
    _add("agent_todos", "verify_tool", "TEXT DEFAULT ''")
    _add("agent_todos", "verify_args", "TEXT DEFAULT ''")
    # ── P1-2b（2026-11-09）：完成态绑定机器回执 ──
    # 背景：`verify_result` 由模型自己写（conv 990541 那 4 条待办全是自述 completed、
    #   verify_tool 全空），于是"说完成就完成"，闸门只能看到 status。
    # 本列存**可核验的来源**：{"kind":"machine|claim|unknown","tool":...,"log_id":...,"at":...}。
    # 零执行：只查 tool_call_logs，不调用任何工具；skill 类注入不算（call_kind='skill' 不干活）。
    _add("agent_todos", "evidence", "TEXT DEFAULT ''")
    # ── 内容级澄清挂起（AI 建模信息不清晰 → 选择题确认，回答后续答）──
    _add("conversations", "pending_clarify", "TEXT DEFAULT ''")
    # ── 2026-10-16 R1：会话级「主 Agent」绑定（执行主体持久化）──
    # 背景：team 原先只存在于前端下拉 + localStorage（全局、不按会话分），
    #   任何不起源于该下拉的路径（澄清续答/换标签页/清缓存/新接口忘传）都会静默掉回
    #   通用问答 Agent —— 实测会话 9372：选「智源对接agent」发问，澄清续答后掉回 chat，
    #   导致该会话的 MCP 工具全部不可用。
    # 语义：会话一旦用过某主 Agent 就记在这里；请求未显式带 team 时回读它，
    #   避免"选了主 Agent 却像没选"。用户主动改选会覆盖（下拉change即写）。
    _add("conversations", "main_agent", "TEXT DEFAULT ''")
    # ── P1-3：SysML Profile 导入溯源（类型 → 来源 Profile/Stereotype）──
    _add("ontology_types", "profile_source", "TEXT DEFAULT ''")   # 来源 Profile 名
    _add("ontology_types", "profile_ref", "TEXT DEFAULT ''")      # 来源 Stereotype/metadata 元素名
    # ── P0 平台化：模型参数模板 / Skill 扩展列 / MCP 扩展列 ──
    _add("llm_providers", "model_params", "TEXT DEFAULT '{}'")          # {"temperature":0.3,"max_tokens":8192,"top_p":0.9,"frequency_penalty":null,"presence_penalty":null,"penalty_support":"auto"}
    # ── M1 记忆增强：溯源 + 相关度（MemoryService 消费）──
    _add("agent_memory", "source", "TEXT DEFAULT 'agent'")              # agent | llm_agent | rule_agent | push | flow
    _add("agent_memory", "relevance", "REAL DEFAULT 1.0")               # 相关度权重（时间衰减/语义分）
    # ── 记忆索引化（Auto Memory 对齐）：主题标签，检索先按主题过滤再语义排序 ──
    _add("agent_memory", "mem_topic", "TEXT DEFAULT ''")                # 主题标签（如"建模规范"/"链路预算方法论"）
    # ── P1-18 记忆分层（core 常驻 / recall 按需 / archival 归档，对齐 Letta 三层）──
    _add("agent_memory", "tier", "TEXT DEFAULT 'recall'")               # core | recall | archival
    # ── KB-S：Agent 级知识库消费范围（{"mode":"all_release"|"custom","branches":[],"docs":[]}）──
    _add("agents", "kb_scope", "TEXT DEFAULT '{}'")
    _add("llm_providers", "model_type", "TEXT DEFAULT 'chat'")          # chat 对话模型 | embedding 向量模型 | multimodal 多模态
    _add("llm_providers", "context_window", "INTEGER DEFAULT 8192")     # 上下文窗口（tokens）
    # ── D9 分层式多级管理：子工作流递归——父运行 id（Supervisor 树层级关联）──
    _add("flow_runs", "parent_run_id", "INTEGER DEFAULT 0")             # 0=顶层；>0=父运行 id（子流程 run）
    # ── D10 LLM 智能路由：能力标签 / 优先级 / Token 预算（8.2 模型层多模型切换与成本控制）──
    _add("llm_providers", "tags", "TEXT DEFAULT '[]'")                  # 能力标签 JSON 数组，如 ["code","chinese","fast"]
    _add("llm_providers", "priority", "INTEGER DEFAULT 0")              # 路由优先级（越大越优先，同权重按 is_default）
    _add("llm_providers", "budget_tokens", "INTEGER DEFAULT 0")         # Token 预算（0=不限；聚合 llm_usage_stats 判定耗尽）
    # ── 2026-10-31 模型档案（每个模型单独设置，供模型配置页与会话入口模型切换列表展示）──
    # 为什么单独加描述列而不是复用 tags：
    #   tags 是**机器判据**（vision 标签决定图片能不能发、路由标签决定选哪个模型），
    #   人工说明混进去会让 composeTagsFromForm 的"保留其他标签"逻辑把说明词当标签。
    #   描述只给人看（会话入口下拉里给用户判断"这个模型适合干什么"），互不污染。
    _add("llm_providers", "description", "TEXT DEFAULT ''")             # 模型描述（面向使用者的能力说明，可空）
    # ── 2026-10-31 会话维度 LLM 参数（与「模型维度=系统默认」严格分开）──
    # 语义（米爸 2026-10-31 明确）：
    #   模型维度 = 系统默认（llm_providers 那份，所有会话共用）
    #   会话维度 = 本会话的个性化设置，**只影响本会话，绝不回写 llm_providers**
    # 为什么必须存 DB 而不是前端内存：
    #   会话级设置要能"切走再切回仍在"、"刷新不丢"、"跨多轮持续生效"。
    #   放前端内存只能做到"下一次发送生效"（那是单轮语义，不是会话语义）。
    # 结构：JSON，只存**用户显式改过**的键（如 {"thinking_level":"高"}）；
    #   空 = 全部沿用系统默认 ⇒ 与改动前逐字节等价。
    _add("conversations", "llm_overrides", "TEXT DEFAULT '{}'")
    # ── P1-20 prompt caching 观测：DeepSeek 上下文磁盘缓存命中/未命中（自动缓存，命中≈1/10 价）──
    _add("llm_usage_stats", "prompt_cache_hit_tokens", "INTEGER DEFAULT 0")
    # ── P0-c（2026-10-03）LLM 调用 trace 关联三列（评估：无 conversation_id/run_id 无法下钻）──
    _add("llm_usage_stats", "conversation_id", "INTEGER DEFAULT 0")
    _add("llm_usage_stats", "run_id", "INTEGER DEFAULT 0")
    _add("llm_usage_stats", "trace_id", "TEXT DEFAULT ''")
    # ── P0-3（2026-10-09）LLM 调用失败可观测性：拆 used_mock + 加 failure_kind ──
    #为什么拆（2026-10-09 实测踩坑）：
    #   `used_mock` 这一列**同时**被两种语义写入：
    #     ①真 Mock 内容（`force_mock` 测试通道 / 未配 API Key）
    #     ②**真实调用失败**（`except` 分支记 `used_mock=1` 后`raise`，
    #       用户实际什么都没拿到）
    #   ⇒ 「哪些回答是 Mock 做的」这一问会把**所有失败调用**都算进来。
    #   我据此误判过一次（以为系统"交出了编造内容"，复核发现落库 0 行）。
    #   ⇒ 拆开：`used_mock` 只表示"内容是Mock"，`call_failed` 表示"这次调用失败了"。
    #存量行**无法回溯**（历史未区分）⇒ 一律留默认 0，**不编造**。
    _add("llm_usage_stats", "call_failed", "INTEGER DEFAULT 0")      # 1=本次调用失败（raise，未产出内容）
    # failure_kind：让"545 秒零产出"这类问题**可按列聚合**，不必逐条翻日志。
    # 取值：none | timeout | balance | quota | http_4xx | conn | other
    _add("llm_usage_stats", "failure_kind", "TEXT DEFAULT ''")
    _add("llm_usage_stats", "failure_msg", "TEXT DEFAULT ''")        # 异常摘要（截断），便于定位

    # ── P0-2（2026-10-06）工具调用日志补操作者──
    # 此前 tool_call_logs 578 行**无 user 字段** ⇒ 只能回答"哪个会话调的"，
    # 回答不了"**是谁**调的"（文章讲的「业务方追着问到底是谁改的」那个必答项）。
    # 存量 578 行无法回溯（历史未记录），统一留空——**不编造**。
    _add("tool_call_logs", "user_name", "TEXT DEFAULT ''")
    # ── B2-12（2026-10-13）编排归因三列 ──
    # 此前 2013 行工具调用**无任何编排标识** ⇒ 回答不了"这次编排里哪个子任务调的"，
    # 排障时无法把一次编排的工具调用串成一条链。存量无法回溯（历史未记录），统一留 0/''。
    _add("tool_call_logs", "run_id", "INTEGER DEFAULT 0")
    _add("tool_call_logs", "task_key", "TEXT DEFAULT ''")
    # failure_kind 复用 services/failure_class 的分类（与 agent_tasks.error_class 同一份词表）
    _add("tool_call_logs", "failure_kind", "TEXT DEFAULT ''")
    _add("llm_usage_stats", "sub_task_key", "TEXT DEFAULT ''")
    _add("llm_usage_stats", "prompt_cache_miss_tokens", "INTEGER DEFAULT 0")
    # ── P0-a（2026-10-24）能力统一注册处关联列 ──
    # tool_call_logs 已是准统一调用日志（tool/skill × builtin/mcp/http/zhiyuan），
    # 本列把它与 capability_registry 的 capability_id 口径接上，使「哪条调用属于
    # 哪个统一能力」可查。存量行由 core/capability_registry.backfill_capability_ids
    # 一次性回填（按 tool_type/tool_name 反查，查不到保留空——不造假映射）。
    _add("tool_call_logs", "capability_id", "TEXT DEFAULT ''")
    # ── P0-3（2026-10-27）任务级追溯：与 llm_usage_stats.trace_id 同源的 JOIN 键 ──
    # 走查实测：run_id 在 83.2% 的工具调用上为 0（主对话路径没有编排批次），
    # 而 llm_usage_stats 有 trace_id、tool_call_logs 没有 ⇒ 两套 id 不可 JOIN，
    # 回答不了"这一轮对话调了哪些能力、花了多少钱"。本列补上同一个 trace_id。
    # 存量行无法回溯（历史未记录）⇒ 留空，**不编造**。
    _add("tool_call_logs", "trace_id", "TEXT DEFAULT ''")
    # ── 2026-10-27（截断清单 P0-B3）：落库截断可观测 ──
    # `result` 上限 2000 → 8000，并补这两列。原 2000 是**静默**截断：
    #   我据此统计"工具结果都 ≤2000"，把 MCP 侧的数据丢失误判成"没有大结果"⇒ 诊断跑偏。
    # 存量行无法回溯（当时没记长度）⇒ 留 0（= 未知），**不编造**。
    _add("tool_call_logs", "result_len", "INTEGER DEFAULT 0")        # 原始结果字符数
    _add("tool_call_logs", "result_truncated", "INTEGER DEFAULT 0")  # 1 = result 被裁
    # 索引**必须**建在列补齐之后：老库这张表已存在且无 trace_id 列时，
    # 提前建索引会抛 `no such column: trace_id` 让 init_db 整段崩掉（实测踩过）。
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tool_logs_trace ON tool_call_logs(trace_id)")
    except Exception as e:
        print(f"[init_db] 迁移: tool_call_logs(trace_id) 索引创建失败：{e}")
    # ── S0（2026-10-28）统计口径隔离：探针标记列 + 存量确定性回填 ──────────────
    # 为什么需要（实测 @75eca26，近 7 天）：
    #   `tool_call_logs` 混入 fake_tool 126 次（失败 112、latency 记成 1.79e12 ms）、
    #   `llm_usage_stats` 里 chat_probe 占**总成本 51%** ⇒ 失败率/成本/延迟三条基线同时失真。
    # 存量回填只按**已证实的**假工具名与探针 intent（core/probe_mark 的常量）判定，
    #   拿不准的一律留 0 —— 与 retry_count / capability_id 的存量纪律一致，**不编造**。
    _add("tool_call_logs", "is_probe", "INTEGER DEFAULT 0")
    _add("llm_usage_stats", "is_probe", "INTEGER DEFAULT 0")
    _backfill_probe_marks(conn)
    # 索引**必须**建在补列与回填之后（同 trace_id 那条的约束）。
    try:
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tool_logs_probe "
                     "ON tool_call_logs(is_probe, created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lus_probe "
                     "ON llm_usage_stats(is_probe, created_at)")
    except Exception as e:
        print(f"[init_db] 迁移: is_probe 索引创建失败：{e}")

    # ── P1-5（2026-10-30）上下文利用率：**分母**必须落库 ─────────────────────
    # 没有这一列时，"prompt_tokens=27529" 无法判断是"用了 21% 窗口"还是"用了 84%"。
    # 存量行为 0（未知）—— 统计侧必须**只按有分母的行**算利用率，
    # 绝不能把 0 当分母（除零）或当成"窗口为 0"（会导致利用率恒为无穷/1.0）。
    _add("llm_usage_stats", "context_window", "INTEGER DEFAULT 0")

    # P1-27 截断诊断（思考模型 reasoning 与正文共享 max_tokens 配额）
    _add("llm_usage_stats", "finish_reason", "TEXT DEFAULT ''")
    _add("llm_usage_stats", "reasoning_tokens", "INTEGER DEFAULT 0")
    # ── P1-1b 观测落库：LLM 重试/回退（值由各调用路径写入响应 _meta，llm/__init__.py 统一取值落库）──
    _add("llm_usage_stats", "retry_count", "INTEGER DEFAULT 0")           # 重试次数（0=首次成功；流式不重试恒 0）
    _add("llm_usage_stats", "fallback_used", "INTEGER DEFAULT 0")         # 1=本次调用发生过 provider 回退
    _add("llm_usage_stats", "fallback_provider_id", "INTEGER DEFAULT 0")  # 回退后实际使用的 provider id（未回退=0）
    # ── D11 A2A 协议互通：agent_messages 携带发送方身份卡（agent_card 字段）──
    _add("agent_messages", "sender_name", "TEXT DEFAULT ''")            # A2A 发送方 Agent 名称（agent_card.name）
    _add("agent_messages", "sender_type", "TEXT DEFAULT ''")            # A2A 发送方类型（llm | tool | flow | external）
    _add("agent_messages", "sender_role", "TEXT DEFAULT ''")            # A2A 发送方角色（agent_card.role）
    # ── 意图识别增强（P0-2）：会话级 DST——当前意图 / 上轮结构化槽位（跨轮继承与合并）──
    _add("conversations", "current_intent", "TEXT DEFAULT ''")          # 最近一轮意图（轻量 DST：无强信号新输入继承）
    _add("conversations", "last_slots", "TEXT DEFAULT '{}'")            # 最近一轮 task_decompose 槽位 JSON（跨轮合并）
    # ── 上下文组装 v2（话题感知）：消息话题标签（惰性打标回写，供分话题摘要/相关历史拉回）──
    _add("messages", "topic", "TEXT DEFAULT ''")                         # 话题标签（段首用户消息前 N 字符）
    # ── 2026-10-29：反馈语义分列（quality 与 review 分离）──
    # 背景：`feedback_type` 一个字段混装了两件事 —— ①**评审动作**（approve/reject/modify，
    #   表达流程裁决）②**质量信号**（这条回答好不好）。前端曾只认 approve/reject，
    #   而 badcase/online_eval 只认 modify/wrong/corrected ⇒ 四份取值域互不相同，
    #   结果**显式负反馈 0 条**、采样队列 0 行 ⇒ 进化系统没有方向信号。
    #   （`reject` 是"评审拒绝"，不是"用户差评"，混用会让进化去修没坏的东西。）
    # 修法：质量信号单列一列，取值域见单一真源 `core/feedback_types.py`（up/down）。
    _add("messages", "quality", "TEXT DEFAULT ''")                       # 用户质量信号：up | down（空=未评价）
    _add("feedback", "quality", "TEXT DEFAULT ''")                       # 同上（历史留痕，供采样回查）
    _add("feedback", "signal_kind", "TEXT DEFAULT ''")                   # 信号类型：review | quality（显式标注语义来源）
    # ── 2026-11-06 P0：反馈处理状态机（把 toast 的空头承诺变成可追踪状态）──
    # 六列全部带 DEFAULT：存量 8 行自动读 'new'，无需回填；
    # 全仓 feedback 写入均为**显式列清单**、无 SELECT *，加列不破坏任何写入方。
    _add("feedback", "state",        "TEXT DEFAULT 'new'")                # new|sampled|proposed|promoted|verified|expired
    _add("feedback", "consumed_at",  "TEXT DEFAULT ''")                    # 首次被下游消费的时刻
    _add("feedback", "consumed_by",  "TEXT DEFAULT ''")                    # 消费方（job kind / 模块名）
    _add("feedback", "link_kind",    "TEXT DEFAULT ''")                    # badcase | online_eval | proposal | hil
    _add("feedback", "link_id",      "TEXT DEFAULT ''")                    # 下游对象 id（字符串，兼容各类主键）
    _add("feedback", "last_note",    "TEXT DEFAULT ''")                    # 最近一次状态变更的人话说明
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback'").fetchone():
        conn.execute("CREATE INDEX IF NOT EXISTS ix_fb_owner_state ON feedback(created_by, state, created_at)")
    # ── 2026-10-29：告警可处置化（alert_events）──
    # 背景（生产库实证）：328 条告警 **status 全是 'open'**，一条都没被处理；
    #   同一批规则每 30 分钟一条，累积 81 次 ⇒ 看板被同因告警淹没（告警疲劳）。
    #   根因有二：① 没有折叠（每次命中都 INSERT 新行）；② 只有 ack、**没有后续流转**
    #   （没人知道"这条到底修了没"）⇒ 告警只是"响"，不是"待办"。
    # 修法：hit_count + last_seen_at（折叠），handled_by/handled_at/note（处置留痕）。
    _add("alert_events", "hit_count", "INTEGER DEFAULT 1")               # 同因折叠计数（重复命中累加，不新增行）
    _add("alert_events", "last_seen_at", "TEXT DEFAULT ''")              # 最近一次命中时间（created_at 保留首次）
    _add("alert_events", "handled_by", "TEXT DEFAULT ''")                # 处置人
    _add("alert_events", "handled_at", "TEXT DEFAULT ''")                # 处置时间
    _add("alert_events", "note", "TEXT DEFAULT ''")                      # 处置备注（归因结论）
    # ── 2026-10-29：配置变更「改后效果」判定（config_history）──
    # 背景：P1-4 已保证"改前沙箱 A/B 证明不改坏"，但**改完有没有真的变好**没有任何回流。
    #   ⇒ 无法回答"上次那个改动到底有没有用"，改坏了也发现不了（沙箱只覆盖门禁集）。
    #   判据见 core/config_effect.py（eval_metrics 前后等长窗口对比，方向敏感）。
    _add("config_history", "effect_verdict", "TEXT DEFAULT ''")          # effective | ineffective | mixed | no_data | inconclusive
    _add("config_history", "effect_detail", "TEXT DEFAULT ''")           # 判定理由（人可读）
    _add("config_history", "effect_checked_at", "TEXT DEFAULT ''")       # 判定时间
    # ── 2026-11-06 P1：提案来源（自动触发 vs 人工）与反馈溯源 ──
    _add("config_proposals", "origin", "TEXT DEFAULT ''")                  # auto | manual
    _add("config_proposals", "source_feedback_ids", "TEXT DEFAULT '[]'")  # 触发本提案的 feedback id 列表
    _add("skills", "frontmatter", "TEXT DEFAULT '{}'")                   # SKILL.md frontmatter 原文（含 triggers/category/author）
    _add("skills", "content", "TEXT DEFAULT ''")                         # SKILL.md 指令正文
    _add("skills", "triggers", "TEXT DEFAULT '[]'")                      # 触发关键词 JSON
    _add("skills", "category", "TEXT DEFAULT ''")
    _add("skills", "package_path", "TEXT DEFAULT ''")                    # 上传技能包解压目录
    _add("skills", "updated_at", "TEXT DEFAULT CURRENT_TIMESTAMP")
    _add("skills", "source", "TEXT DEFAULT 'manual'")                    # M6：manual | ai_deposit（AI 自动沉淀草稿）
    # ── SK-RL：Skill 注册表生命周期（依赖声明 / 角色权限）──
    _add("skills", "dependencies", "TEXT DEFAULT '[]'")   # [{"name","min_version"}] 或 ["name"]；发布时校验依赖存在且已发布
    _add("skills", "allowed_roles", "TEXT DEFAULT '[]'")  # 允许调用角色（空=全部角色）
    # ── AI 建模 SysML 入库溯源：候选关联版本 / 实体记录来源版本 ──
    _add("v2g_candidates", "sysml_version_id", "INTEGER DEFAULT 0")   # >0 = AI 建模候选（关联 sysml_versions.id）
    _add("entities", "sysml_version_id", "INTEGER DEFAULT 0")         # 入库元素来源版本（AI 建模溯源）
    # ── P0-5 三元组溯源（2026-09-06）：落图回链——三元组 ↔ 构图对象双向可追溯 ──
    _add("triples", "graph_entity_id", "TEXT DEFAULT ''")    # 落图后回填：主语实体 id（type/属性三元组）
    _add("triples", "graph_relation_id", "TEXT DEFAULT ''")  # 落图后回填：关系 id（关系三元组）
    # ── 审计分支归属（2026-09-14）：图谱/推理等域事件记录操作分支，历史 Tab 按分支过滤 ──
    _add("audit_logs", "branch", "TEXT DEFAULT ''")
    # ── P1-8（2026-09-07）：本体类型生命周期与溯源列（对齐 glossary_concepts，
    # 补齐"谁在什么时候创建/修改"；replaced_by 之前仅 relation 的 constraints 有）──
    _add("ontology_types", "created_by", "TEXT DEFAULT ''")       # 创建人
    _add("ontology_types", "updated_at", "TEXT DEFAULT ''")       # 最近修改时间
    _add("ontology_types", "updated_by", "TEXT DEFAULT ''")       # 最近修改人
    _add("ontology_types", "replaced_by", "TEXT DEFAULT ''")      # 弃用后替代类型名（entity/relation/attribute 通用）
    _add("ontology_types", "deprecated_note", "TEXT DEFAULT ''")  # 弃用原因/说明
    # ── P0-1 / D1=A（2026-11-15）：上层本体（TLO）锚点 ──
    #   存 BFO 轻量子集的 local name（Object / Process / Quality /
    #   InformationContentEntity …），词表唯一真源是 core/ontology_tlo.py。
    #   为什么存 local name 而不是 IRI：本工程内部只需范畴判别；IRI 集中在
    #   ontology_tlo.tlo_iri() 一处生成，将来核对/替换 OBO 官方标识符只改一个地方。
    #   为什么不做成 ontology_types 的行：那张表是「领域类型」集合，
    #   用户的实例创建/定义域候选/图谱节点都读它，混入 BFO 范畴类会污染候选且永无实例。
    _add("ontology_types", "tlo_anchor", "TEXT DEFAULT ''")       # BFO 轻量子集 local name（空=未锚定，沿 parent 继承）
    # ── D4 Skills 分层结构：allowed_tools 白名单 + 渐进披露资源（reference/examples/scripts）──
    _add("skills", "allowed_tools", "TEXT DEFAULT '[]'")  # 工具白名单（skill 触发时限制可调用工具，空=不限制）
    _add("skills", "references", "TEXT DEFAULT '[]'")     # 参考文档清单（渐进披露，按需加载）
    _add("skills", "examples", "TEXT DEFAULT '[]'")       # 示例清单（按需加载）
    _add("skills", "scripts", "TEXT DEFAULT '[]'")        # 脚本清单（文件名列表，按需加载）
    # ── 工坊启停：Skill / MCP 启用停用（停用不参与触发/绑定/注入）──
    _add("skills", "enabled", "INTEGER DEFAULT 1")        # 1=启用 0=停用
    _add("mcp_servers", "enabled", "INTEGER DEFAULT 1")   # 1=启用 0=停用
    # ── 工坊可观测：tool_call_logs 统一调用类别（tool/skill/mcp）──
    _add("tool_call_logs", "call_kind", "TEXT DEFAULT 'tool'")
    # ── P0-5 技能使用中自改进：使用反馈采集（命中执行后聚合统计 + 最近失败备注滚动）──
    _add("skills", "use_stats", "TEXT DEFAULT '{}'")      # {"uses":n,"success":n,"fail":n,"last_used":"..."} 聚合统计
    _add("skills", "feedback_notes", "TEXT DEFAULT '[]'") # 最近 5 条失败/改进备注 [{"ts","run_id","intent","note"}]（滚动保留）
    # ── P0-4 / D2（2026-11-15）：Skill / Tool 治理元数据 ──────────────────────
    # 文章「团队维护 Skills」的硬前提：owner 决定谁负责修订、eval_set 把 Skill 接到
    # Golden Set、last_reviewed 让「闲置 / 无评估集」可判定。tools.owner 已在上方补过。
    # ⚠️ 只加列、**不建引用新列的索引**：本工程踩过「先建索引后补列」导致启动失败；
    #    将来若要建索引，必须排在这些 _add 之后（同一函数内顺序即执行顺序）。
    _add("skills", "owner", "TEXT DEFAULT ''")
    _add("skills", "eval_set", "TEXT DEFAULT ''")
    _add("skills", "last_reviewed", "TEXT DEFAULT ''")
    _add("tools", "eval_set", "TEXT DEFAULT ''")
    _add("tools", "last_reviewed", "TEXT DEFAULT ''")
    # ── TR-P0/P1：工具注册表完备化（行业标准 Tool Registry：schema/版本/副作用/风险/状态机）──
    _add("tools", "input_schema", "TEXT DEFAULT '{}'")    # JSON Schema（LLM function calling 参数定义）
    _add("tools", "version", "TEXT DEFAULT 'v1.0'")       # 语义版本 name@semver
    _add("tools", "side_effect", "TEXT DEFAULT 'read'")   # read | write | destructive（执行策略门控）
    _add("tools", "risk_level", "TEXT DEFAULT 'low'")     # low | medium | high
    _add("tools", "owner", "TEXT DEFAULT ''")             # 工具业务负责人
    _add("tools", "allowed_roles", "TEXT DEFAULT '[]'")   # TR-P3：允许调用角色（空=全部角色），运行时按当前用户角色过滤
    # ── 外部接口集成：通用 HTTP 工具（配置驱动，适配不同建模软件，零代码接入）──
    _add("tools", "kind", "TEXT DEFAULT ''")              # '' | http（通用 REST 执行器）
    _add("tools", "config", "TEXT DEFAULT '{}'")          # JSON：HTTP 调用描述（url/headers/body/data_path/timeout）
    # ── D2 工具容错：重试策略 + 降级链 ──
    _add("tools", "retry_policy", "TEXT DEFAULT '{}'")    # JSON：{"max_retries":2,"backoff_base_ms":500,"backoff_multiplier":2,"retry_on":[...]}
    _add("tools", "fallback_to", "TEXT DEFAULT ''")       # 降级工具名（主工具失败重试耗尽后自动切换）
    # ── ★ 2026-11-06：MCP 工具的副作用标注来源（自动派生 vs 人工覆写）──
    #   背景：`side_effect` 是执行策略门控的关键输入（写类工具默认不注入），
    #   但 MCP 工具从未进过 tools 表（实测 mcp_server_id=161 的行数 = 0/71）
    #   ⇒ 门控对 MCP 完全失效，42 个非只读工具被无条件全量注入。
    #   修法不是手工标注（MCP 一升级就失效，且失效方式比不标更危险：
    #   旧标注写"读"、实际已成"写"），而是 **discover 时派生 + 人工覆写受保护**：
    #     · side_effect_source='auto'   → 每次 discover 按 RULE_VERSION 重推
    #     · side_effect_source='manual' → 只更新 description/schema，绝不碰 side_effect
    #   这样"MCP 增删工具 / 语义从读变写"都能自动跟进，而人工裁决不会被脚本冲掉。
    _add("tools", "side_effect_source", "TEXT DEFAULT 'auto'")
    _add("tools", "rule_version", "INTEGER DEFAULT 0")
    _add("mcp_servers", "transport", "TEXT DEFAULT 'sse'")               # sse | stdio | http
    _add("mcp_servers", "command", "TEXT DEFAULT ''")                    # stdio 启动命令
    # ★ B5-2（2026-10-14 真流量抓到）：外部 MCP **普遍需要认证头**（如米爸提供的
    #   dev_ai_mcp：`Authorization: Bearer …`）。此前 mcp_servers **既无 headers 列、
    #   MCPIn 模型也无该字段**、探测时 headers 又是硬编码的
    #   ⇒ 实测「POST 新增返回 {"ok":true}（看起来成功），
    #      紧接着 /test 返回 `HTTP 401 invalid_token`」
    #   ⇒ **需要认证的 MCP 根本无法接入**，且失败发生在"新增成功之后"，用户只会
    #      看到"配了但用不了"。
    #   存储用 JSON 文本（与 env/args 同形态），**明文存**：
    #   MCP token 本就是"该服务自己的凭据"，与 env（同样含凭据）同一处置层级；
    #   API 出参一律**脱敏**（只回 key 名与是否已设），见 routers/studio_parts/mcp.py。
    _add("mcp_servers", "headers", "TEXT DEFAULT '{}'")               # JSON：{"Authorization":"Bearer …"}
    # ★ B5-4（2026-10-14 真流量抓到）：MCP 的**描述**此前只活在前端表单里 ——
    #   `mcp_servers` 无此列、`MCPIn` 无此字段 ⇒ 用户填的描述在保存那一刻被丢弃，
    #   下次编辑必然是空的（米爸报「描述信息也不见了」）。
    #   ⚠️ 这是「**写 A 表、读 B 表**」的另一个形态：不是读不到，是**根本没存**。
    #   与 tools/args/env/headers 同形态（TEXT 存标量），出参直出（描述非敏感）。
    _add("mcp_servers", "description", "TEXT DEFAULT ''")
    # ── P0-6（2026-10-26）：MCP 工具元数据（description + inputSchema）──
    #   `tools` 列只存名字数组（发现流程主动丢弃了 schema）⇒ 注入时 71 个工具的
    #   description 全是同一句模板、parameters 全是宽松空壳 ⇒ JIT 零区分度 + 模型无从下手。
    #   本列把丢掉的东西存回来；存量 server 需"重新发现"补齐，空值 ⇒ 完全退回旧行为。
    _add("mcp_servers", "tool_meta", "TEXT DEFAULT '[]'")
    # ── P0 语义升级：长期记忆真向量版本标记（同 document_chunks.embed_version 语义）──
    _add("agent_memory", "embed_version", "TEXT DEFAULT ''")             # 真 embedding 版本（''=bigram/未向量化）
    # ── P2 记忆认知化：遗忘引擎（激活度）+ 合并引擎（反思）──
    _add("agent_memory", "activation", "REAL DEFAULT 1.0")               # 记忆激活度（使用频率×最近访问×时效衰减）
    _add("agent_memory", "access_count", "INTEGER DEFAULT 0")            # 被检索命中的次数
    _add("agent_memory", "last_accessed_at", "TEXT DEFAULT ''")          # 最近访问时间
    _add("agent_memory", "forgotten", "INTEGER DEFAULT 0")               # 0=活跃 1=遗忘（软删，检索跳过，可恢复）
    # ── 多维作用域（对齐 mem0 四维 scope：global/project/user/agent + 复合过滤）──
    _add("agent_memory", "scope_type", "TEXT DEFAULT ''")               # '' | global | project | user | agent（'' = 存量行）
    _add("agent_memory", "scope_id", "TEXT DEFAULT ''")                 # project=projects.id / user=username / agent=intent / global 为空串
    # 作用域复合过滤索引：**必须在补列之后**建（先补列再建索引，老库才不会因缺列而崩）
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_memory'").fetchone():
        _cols_am = [r[1] for r in conn.execute("PRAGMA table_info(agent_memory)").fetchall()]
        if "scope_type" in _cols_am and "scope_id" in _cols_am:
            conn.execute("CREATE INDEX IF NOT EXISTS ix_am_scope ON agent_memory(scope_type, scope_id, forgotten)")
    # ── 记忆冲突消解（D1-A影子状态列，2026-10-07）──
    # ⚠️ **为什么用影子列而不是直接 UPDATE 旧记忆**：
    #   冲突消据本质是"判断谁对谁错"，而**判断会错**。
    #   直接 UPDATE ⇒ 错误判断不可逆（文章反方："错误更新→不可逆污染"）；
    #   影子列只标记"被谁取代"，旧内容仍在库里 ⇒ 可观察、可回退、可审计。
    # 这两列**不参与检索过滤**（召回期仲裁在 memory_recall 层做），
    # 加它们对既有行为零影响（默认 0/空 = "未被取代"）。
    _add("agent_memory", "superseded_by", "INTEGER DEFAULT 0")           # 被哪条记忆取代（0=未被取代）
    _add("agent_memory", "superseded_at", "TEXT DEFAULT ''")            # 标记时间
    # 索引同样**必须在补列之后**（与上方 ix_am_scope 同纪律）
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_memory'").fetchone():
        _cols_am2 = [r[1] for r in conn.execute("PRAGMA table_info(agent_memory)").fetchall()]
        if "superseded_by" in _cols_am2:
            conn.execute("CREATE INDEX IF NOT EXISTS ix_am_superseded ON agent_memory(superseded_by)")
    _add("mcp_servers", "args", "TEXT DEFAULT '[]'")
    _add("mcp_servers", "env", "TEXT DEFAULT '{}'")
    _add("mcp_servers", "last_check", "TEXT DEFAULT ''")
    # ── MCP-D1：协议完整性（initialize 握手 / 三原语动态发现 / 健康巡检）──
    _add("mcp_servers", "capabilities", "TEXT DEFAULT '{}'")          # initialize 返回的能力声明
    _add("mcp_servers", "protocol_version", "TEXT DEFAULT ''")        # 协商的协议版本
    _add("mcp_servers", "server_info", "TEXT DEFAULT '{}'")           # serverInfo（name/version）
    _add("mcp_servers", "resources", "TEXT DEFAULT '[]'")             # resources/list 发现的资源清单
    _add("mcp_servers", "prompts", "TEXT DEFAULT '[]'")               # prompts/list 发现的提示模板清单
    _add("mcp_servers", "last_error", "TEXT DEFAULT ''")              # 最近一次巡检失败原因
    _add("mcp_servers", "last_discover", "TEXT DEFAULT ''")           # 最近一次动态发现时间
    # ── KB-P0：分块扩展列（BM25 全文 / 章节归属）──
    _add("document_chunks", "bm25_text", "TEXT DEFAULT ''")              # 全文索引文本（含标题/章节前缀）
    _add("document_chunks", "section", "TEXT DEFAULT ''")                # 所属章节（结构感知分块）
    # ── KB-P2：图谱编辑维护（坐标持久化 / 来源标记 / 关系属性 / 编辑审计）──
    _add("entities", "graph_source", "TEXT DEFAULT 'manual'")             # manual | llm | sysml_import
    _add("entities", "graph_x", "REAL DEFAULT 0")                         # 力导向图坐标
    _add("entities", "graph_y", "REAL DEFAULT 0")
    _add("entities", "sysml_import_id", "TEXT DEFAULT ''")                # 溯源：导入批次
    _add("relations", "props", "TEXT DEFAULT '{}'")                       # 关系属性（flow 端口等）
    # ── KB-D：图谱关系元数据（审核工作流：创建人/审核人/时间/来源文档，对齐实体元数据）──
    _add("relations", "created_by", "TEXT DEFAULT ''")
    _add("relations", "reviewed_by", "TEXT DEFAULT ''")
    _add("relations", "reviewed_at", "TEXT DEFAULT ''")
    _add("relations", "source_doc", "TEXT DEFAULT ''")
    # ── KB-P4：本体约束规则（语义层：类型/关系/属性/约束 驱动图谱实例化）──
    _add("ontology_types", "constraints", "TEXT DEFAULT '{}'")            # {"required":[],"unique":[],"cardinality":"1:N","allowed_values":[]}
    _add("ontology_types", "description", "TEXT DEFAULT ''")
    _add("ontology_types", "icon", "TEXT DEFAULT ''")                      # 表情符号
    _add("ontology_types", "color", "TEXT DEFAULT '#185FA5'")              # 节点/边默认色
    _add("ontology_types", "iri", "TEXT DEFAULT ''")                       # P0-1：实体 IRI（RDF 主轴，WebProtege 对齐）
    # ── O-1：chunk↔entity 溯源链接（向量→图谱转化工作流）──
    _add("documents", "pipeline_detail", "TEXT DEFAULT '{}'")             # JSON: {parse,chunk,embed,insert} 各阶段 done/failed + error
    _add("documents", "error_msg", "TEXT DEFAULT ''")
    _add("document_chunks", "linked_entity_ids", "TEXT DEFAULT '[]'")     # JSON: 该 chunk 已入库关联实体 id
    # ── KB分支：合并请求冲突解决决策 + 文档/分块分支归属（共享+发布快照）──
    _add("merge_requests", "resolutions", "TEXT DEFAULT '{}'")            # JSON: {entity_id:{field:{pick,value}}}
    _add("merge_requests", "merge_detail", "TEXT DEFAULT '{}'")           # JSON: 合并结果（moved/updated/doc_snapshot）
    _add("documents", "branch", "TEXT DEFAULT 'dev'")
    _add("document_chunks", "branch", "TEXT DEFAULT 'dev'")
    # ── FR-KG-16 分支合并回滚：合并前 release 快照（回滚还原用）＋发布日志撤销标记 ──
    _add("merge_requests", "prev_release_snapshot", "TEXT DEFAULT '{}'")  # 合并执行前 release 实体/关系/文档快照 JSON
    _add("knowledge_publish_logs", "action", "TEXT DEFAULT 'publish'")    # publish | rollback（合并回滚留痕）
    # ── 分支版本管理 Task4：发布版本号（MR 人工填写）+ 发布日志版本标签/关联提交 ──
    _add("merge_requests", "release_version", "TEXT DEFAULT ''")          # 人工填写的发布版本号（目标为 release 时可用）
    _add("knowledge_publish_logs", "version_label", "TEXT DEFAULT ''")    # 本次发布版本号（v1/v1.1…）
    _add("knowledge_publish_logs", "commit_id", "INTEGER DEFAULT NULL")   # 关联本次发布的 merge 提交 id
    # ── 分支版本管理：分支=提交链指针（Git 式 head commit），指向该分支最新提交 id ──
    _add("branches", "head_commit", "INTEGER DEFAULT NULL")
    # ── 2026-09-29 痛点2：LLM 真摘要（空=未生成；preview 端点优先读，回退「前2块截断」旧行为）──
    _add("documents", "summary", "TEXT DEFAULT ''")
    # ── P0-2 行业对齐：chunk 域隔离（AWS Metadata Filtering / 企业分类法）──
    _add("document_chunks", "domain", "TEXT DEFAULT 'unknown'")          # sysml_norm | satellite_comms | thermal_mgmt | generic | unknown
    _add("documents", "domain", "TEXT DEFAULT 'unknown'")                # 文档级域（chunk 继承）
    _add("documents", "domain_confidence", "REAL DEFAULT 0")             # 打标置信度（<0.9 进 review 队列）
    # ── P2-1 Reverse HyDE：假设问题向量（入库生成，查询时问题对问题匹配）──
    _add("document_chunks", "hyde_questions", "TEXT DEFAULT '[]'")       # JSON: [假设问题...]
    _add("document_chunks", "hyde_embedding", "TEXT DEFAULT '[]'")       # JSON: 问题嵌入（bigram 或真向量）
    # ── P1b-2 委派协议结构化：子任务 context/expected_output（老库补列）──
    _add("agent_tasks", "context", "TEXT DEFAULT ''")
    _add("agent_tasks", "expected_output", "TEXT DEFAULT ''")
    # ── P0-7（2026-09-30）：批次归属会话。此前流式路径直接把 conversation_id 当 run_id
    #    （stream.py:34），`clear_run` 于是每轮删掉上一轮计划（实测会话 514：run=514 的 5 行被
    #    新一轮 6 行覆盖）→ 计划无历史、不可审计。现 run_id 唯一化，归属会话落本列。
    _add("agent_tasks", "conversation_id", "INTEGER DEFAULT 0")
    # ── P0 优化：自动编排结果沉淀为可复用工作流（来源标记 manual | planner_auto）──
    _add("agent_flows", "source", "TEXT DEFAULT 'manual'")
    # ── 实体抽取治理中心（抽取候选增强）：置信度 / 消歧匹配状态 / 关联实体 / 驳回原因 ──
    _add("v2g_candidates", "confidence", "REAL DEFAULT 0")                # 抽取置信度（LLM 输出或规则确定性分数，0-1）
    _add("v2g_candidates", "matching_status", "TEXT DEFAULT 'none'")      # 与已有图谱消歧匹配：none | dup_suspect | dup_high
    _add("v2g_candidates", "match_entity_id", "TEXT DEFAULT ''")          # 疑似/高度重复时关联的已有实体 ID
    _add("v2g_candidates", "reject_reason", "TEXT DEFAULT ''")            # 驳回原因（单条/批量驳回留痕）
    # ── S7 关系候选三元组：rel_source 老库补列（v2g 抽取写入依赖，新库已由建表含该列）──
    _add("v2g_candidates", "rel_source", "TEXT DEFAULT ''")               # 关系源端实体名
    # ── P0 审核队列重复治理：关系候选入库前消歧（对齐实体 P0-C 三态）──
    _add("v2g_candidates", "rel_matching_status", "TEXT DEFAULT 'none'")  # 关系候选与已有边重复匹配：none | dup_high
    _add("v2g_candidates", "rel_match_rel_id", "TEXT DEFAULT ''")         # 重复时关联的已有关系边 ID
    # ── P0-3/P0-4：知识分类（设计方法知识/设计资产）+ 生命周期发布环节 ──
    _add("entities", "knowledge_category", "TEXT DEFAULT ''")             # P0-3: 知识类别子类名（空=未分类）
    _add("entities", "published_at", "TEXT DEFAULT ''")                   # P0-4: 进入 release（发布）时间
    _add("documents", "knowledge_category", "TEXT DEFAULT ''")            # P0-3: 文档知识类别
    # ── 架构优化（Agent 编排）：agents 能力声明 / 输入输出 schema / 并发 / 版本 / 协议范围 ──
    _add("agents", "capabilities", "TEXT DEFAULT '[]'")                   # 专长标签 JSON 数组
    _add("agents", "input_schema", "TEXT DEFAULT '{}'")                   # 输入 JSON Schema
    _add("agents", "output_schema", "TEXT DEFAULT '{}'")                  # 输出 JSON Schema
    _add("agents", "max_concurrency", "INTEGER DEFAULT 2")                # 最大并发任务数
    _add("agents", "version", "TEXT DEFAULT 'v1.0.0'")                    # Agent 语义版本（老库已存在 version 则跳过）
    _add("agents", "protocol_range", "TEXT DEFAULT '>=1,<3'")             # A2A 协议版本范围
    # ── 2026-11-04：**补 v3.0 三列**（`task_domain` / `stage_order` / `intent_keywords_active`）──
    #
    # 为什么必须补在这里（实测缺口）：
    #   这三列是 v3.0 多任务域路由与六节点流水线顺序的**承载列**，
    #   但此前只由 `tools/migrate_v3_nodes.py`、`migrate_v5_pipeline_nodes.py` 等
    #   **手工脚本** ALTER 添加 —— `init_db()` 的建表语句里没有、`_migrate_columns` 里也没有。
    #   ⇒ 实测：`init_db()` 建出的空库 `agents` 只有 25 列（真库 28 列），
    #     缺 `task_domain` / `stage_order` / `intent_keywords_active`；
    #     缺 `stage_order` 会让"建模阶段意图 = stage_order IS NOT NULL"恒为空集，
    #     缺 `task_domain` 会让多任务域路由整条失效 —— 而**空库上什么都查不出来**，
    #     因为相关代码大多是 `try/except` 兜底（又一个"环境不一致、CI 却全绿"的实例）。
    #   放在这里而不是建表语句里：老库已有这三列时会自动跳过（幂等），
    #   不用重建表；新库由 `_add` 补上，与真库对齐。
    _add("agents", "task_domain", "TEXT DEFAULT 'general'")               # 任务域（modeling/impact/report/qa/system/general）
    _add("agents", "stage_order", "INTEGER")                              # 流水线位置（NULL=不属流水线）
    # ⚠️ `intent_keywords_active` 默认 **0**，不是 1 —— 实测真库 30/30 行全为 0，
    #   且**全仓代码 0 处引用该列**（`grep -rn intent_keywords_active agent/ core/` 空）。
    #   即：它是"声明了但从未接线"的字段。默认给 1 会凭空造出与真库不一致的状态，
    #   让人误以为"打开了路由开关"。保持 0 = 诚实反映现状（未接线）。
    _add("agents", "intent_keywords_active", "INTEGER DEFAULT 0")          # 预留：关键词路由开关（当前未接线）
    # ── 2026-11-04：Agent 的**流水线角色位**（把散在代码里的阶段清单收敛成表字段）──
    #
    # 背景：同一份「哪些 Agent 属于哪个阶段集合」曾硬编码在 4 处代码常量里
    #   （`session._STANDARD_INTENT_LABELS` / `stream._CODE_STAGE_INTENTS` /
    #    `intent.py` 的粒度规则提示词 / `_ORCH_AGENTS` 默认池），
    #   新增一个阶段 Agent 要改 4 个文件。与 `register_sysml_check_tools.py` 文件头的
    #   纪律相反（"策略写在 DB 里则改文本即生效"）。
    #
    # 收敛口径：**能由现有字段推导的就不加列**，只补推导不出来的两个：
    #   · `is_code_stage` —— 产码阶段。**不能**用"绑了 sysml_v2_validate"推导：
    #       实测 `design` 靠"正文里输出 ```sysml 代码块"产码，未绑任何 sysml 工具；
    #       而 `review`/`多方案生成` 绑了 validate 却不是产码阶段。工具绑定 ≠ 产码身份。
    #   · `is_orch_default` —— 默认编排池成员（无团队模式时的兜底候选）。
    #       **不能**用 `builtin=1 AND agent_role='sub'` 推导：那会多出 `chat`
    #       （兜底问答，不该被派子任务）与 `requirement_quality`，改变既有编排行为。
    #
    # 另两个集合复用**既有**事实，不加列：
    #   · 建模阶段意图 = `stage_order IS NOT NULL`（该列 2026-10 已由
    #     `tools/migrate_v5_pipeline_nodes.py` 建好并填了 8 个阶段）；
    #   · 标准意图标签 = `builtin=1 OR stage_order IS NOT NULL`。
    _new_code = _add("agents", "is_code_stage", "INTEGER DEFAULT 0")       # 1=产码阶段（视图/骨架/修复）
    _new_orch = _add("agents", "is_orch_default", "INTEGER DEFAULT 0")     # 1=默认编排池成员
    # ★ 2026-11-07：默认编排池的**顺序**。`is_orch_default` 只说"在池里"，
    #   顺序原先由代码常量给定；改成 DB 驱动后若不给顺序字段，返回顺序就变成
    #   引擎的行序（实测是字母序）⇒ 与改造前**不是同一个池**（编排默认顺序变了）。
    _new_ord = _add("agents", "orch_order", "INTEGER DEFAULT NULL")        # 1..N=池内顺序（NULL=未定）
    # ⚠️ **只在新列刚建出来时回填**：否则管理员在后台取消勾选后，下次启动会被回填逻辑重新打开
    #    （本仓已因"改了配置≠改了生效值"栽过，反向的"改了配置被悄悄改回来"同样不能有）。
    if _new_code or _new_orch or _new_ord:
        # `_new_ord` 也要触发：新加顺序列时同样需要回填，否则 orch_order 全 NULL
        # ⇒ 排序回落到名字，等于"顺序仍未迁过来"（实测本轮就是这么漏的）。
        _backfill_agent_roles(conn, code=_new_code, orch=(_new_orch or _new_ord))
    # ── 架构优化：子任务执行快照（负载 / 分派打分 / 结构化摘要 / 重试 / token 统计）──
    _add("agent_tasks", "load_snapshot", "TEXT DEFAULT '{}'")             # 分派时各 Agent 负载快照
    _add("agent_tasks", "assign_score", "REAL DEFAULT 0")                 # 分派打分
    # ★ 2026-11-26：**「分了没算」与「算了是 0 分」必须能分开**。
    #   背景：assign_score 是 `REAL DEFAULT 0`，而接线只把分数写进 config
    #   （2026-11-26 前的 642 行**全部是默认值 0.0**，从未被写入过）⇒ 看板/查询读列时
    #   看到的 0.0 与"真的算出 0 分"**完全同形**，两者本来就该给用户不同解释：
    #     · 未留痕 ⇒ 分派没走打分器（或走了旧版本）⇒ 这一格**不该被当成分数读**；
    #     · 真 0 分 ⇒ 打分器认为该 Agent 与任务不匹配（capability_match=0 且负载/成功率低）。
    #   为什么用**新增列**而不是把 assign_score 改成 NULL 默认值：
    #     改默认值不影响存量行（仍是 0.0），要区分就得 UPDATE 全部历史行 —— 那是**破坏性**
    #     且无法回头（一旦改成 NULL，就再也分不清"原本是 0"还是"没留过"）。
    #     加一列则语义天然正确：历史行取默认 0 = 未留痕（事实如此），新行由写入方置 1。
    #   ⚠️ 不要用 `load_snapshot != '{}'` 当判据（看似零成本）：那是**派生推断**，
    #     一旦将来有路径只写分数不写快照（或反之），两者就会打架；
    #     而显式布尔列是**写入方自己声明"我留痕了"**，不依赖其他列的形状。
    _new_traced = _add("agent_tasks", "assign_traced", "INTEGER DEFAULT 0")  # 1=分数确实算过并写入
    # 回填 —— **只在列刚建出来时**做一次（`_add` 的返回值就是为此设计的：
    # 见其函数注释「调用方据此决定要不要做一次性回填」）。
    # ⚠️ 不能无条件每次跑：那会反复覆盖（现在无辜，但将来若有人手工纠过某行就会被打回）。
    # 口径必须**保守**：
    #   · `assign_score > 0` ⇒ 必然是"算过并写入"（建表默认值是 0，只有写入方会给正数）⇒ 标 1；
    #   · `assign_score = 0` ⇒ **分不清**（"真算出 0 分" 还是 "从没写过、停在默认值"）
    #     ⇒ **不猜**，保持 0（未留痕）。猜成 1 就是给用户一个它并不拥有的可信度。
    if _new_traced:
        _bk = conn.execute(
            "UPDATE agent_tasks SET assign_traced=1 "
            "WHERE assign_score>0 AND COALESCE(assign_traced,0)=0").rowcount
        print("[init_db] 迁移: agent_tasks.assign_traced 回填 %d 行"
              "（仅 assign_score>0；=0 的行无法区分真 0 分与默认值，保守留未留痕）" % _bk)
    _add("agent_tasks", "summary_json", "TEXT DEFAULT '{}'")              # 结构化摘要协议结果（含 status）
    _add("agent_tasks", "retry_count", "INTEGER DEFAULT 0")               # 编排内自动重试次数
    _add("agent_tasks", "token_count", "INTEGER DEFAULT 0")               # 子任务 token 统计
    # ── B1-6（2026-10-13）失败分类：让「为什么失败 / 为什么重试」在数据层可查 ──
    # 此前 `error` 是自由文本、无结构，重试判据只有 `retry_left <= 0`（不看原因）
    # ⇒ 权限拒绝等永久失败也会被重试一次（单子任务实测 344~1155 s + 一次完整 LLM 调用）。
    # 取值见 `services/failure_class.py::ERROR_CLASSES`（8 类）。
    _add("agent_tasks", "error_class", "TEXT DEFAULT ''")                 # 失败分类（timeout/transient/permission/…）
    # ── B1-11（2026-10-13）Agent 名孤儿引用：留痕"派发当时的权威名" ──
    # ⚠️ `agent_id` 列存的**是 Agent 名而非数字 id**，且 planner 产出的大小写/空格不受约束
    #    （实测 `" DESIGN "` 能落库）。真库因此有 8 行指向已改名的 `智源平台管理`
    #    （agents 里只剩 disabled 的 `zhiyuan_mgmt`）⇒ 孤儿，那批 run 的归属信息永久丢失。
    #    本列存解析后的权威名，Agent 之后再改名也不丢证据。
    _add("agent_tasks", "agent_name_snapshot", "TEXT DEFAULT ''")      # 派发时 agents.name 权威值（查不到时回落原值）
    # ── 架构优化：HIL 确认队列补 task_key（写操作暂存绑定子任务，先查表存在再 ALTER）──
    _add("hil_confirmations", "task_key", "TEXT DEFAULT ''")
    # ── 会话列表优化（2026-10-16）：置顶/收藏（P2）—— pinned_at 非空=已置顶，存置顶时间戳 ──
    _add("conversations", "pinned_at", "TEXT DEFAULT NULL")
    # ── §06 幂等（2026-10-13）：写操作幂等键 ──
    # 此前 hil_service.py 只有一句悬空注释「# 幂等 ID 命名空间（防生成重复确认）」，
    # 而它描述的常量并不存在、queue_confirmation 是无条件 INSERT ⇒ 重复提交产出重复确认单。
    # 真库实证：6 行里 id 13/14 完全重复（agent/action/payload 全同）。
    _add("hil_confirmations", "idem_key", "TEXT DEFAULT ''")   # sha1 前 24 位；去重在代码层按窗口判定
    # ── 写前确认 HITL（2026-10-28）：统一闸 + 批准即执行所需的 8 列 ──
    # 真库实证的三个断链（缺这些列就补不上）：
    #   ① 批准后不知道走哪个执行器 ⇒ MCP 写操作全部落 else 分支「不支持自动执行」；
    #   ② 没有 result_json ⇒ 无法区分「批了但没跑」与「跑成了」，审计里看不出真相；
    #   ③ 没有 exec_idem_key ⇒ 用户点两下「批准」就执行两次写操作（重复包）。
    _add("hil_confirmations", "tool_type", "TEXT DEFAULT ''")      # local / mcp / http
    _add("hil_confirmations", "tool_call_id", "TEXT DEFAULT ''")   # 对齐前端 SSE 工具节点
    _add("hil_confirmations", "level", "TEXT DEFAULT ''")          # confirm / approve
    _add("hil_confirmations", "batch_id", "TEXT DEFAULT ''")       # 批次合并键
    _add("hil_confirmations", "batch_count", "INTEGER DEFAULT 1")  # 批次内操作数
    _add("hil_confirmations", "timeout_at", "TEXT DEFAULT ''")     # 超时时刻
    _add("hil_confirmations", "result_json", "TEXT DEFAULT ''")    # 执行回执（同时是执行幂等依据）
    _add("hil_confirmations", "exec_idem_key", "TEXT DEFAULT ''")  # 执行幂等键 sha1(conf_id+payload)
    # 批次对象清单（计划级确认卡）：实证显示计划级审批拒绝率 39% vs 逐条 3%（差 13 倍）
    # ⇒ 确认卡必须展示"这轮要动哪些东西"的摘要，而不是单条参数 JSON。
    _add("hil_confirmations", "batch_items", "TEXT DEFAULT '[]'")   # JSON 数组，合并时追加
    # ── 分支管理 GitHub 对标（P0-1/P0-2/P1-1/P1-2）：冲突重算时间戳 / MR 标题 / 驳回意见 ──
    _add("merge_requests", "conflict_updated_at", "TEXT DEFAULT ''")  # 冲突清单最近重算时间（P0-1）
    _add("merge_requests", "title", "TEXT DEFAULT ''")                 # MR 标题（缺省 source → target）
    _add("merge_requests", "review_note", "TEXT DEFAULT ''")           # 驳回意见（request changes 必填）
    # ── 分支版本管理：merge 提交双父指针（P1-2，供 ahead/behind 与三点式 diff）──
    _add("knowledge_commits", "source_branch", "TEXT DEFAULT ''")      # 合并源分支名
    _add("knowledge_commits", "source_head_commit", "INTEGER DEFAULT NULL")  # 合并时源分支 head 提交 id
    # ── P0-3：提交内容哈希（对标 G9 commit SHA；防改库篡改，审计红线场景）──
    _add("knowledge_commits", "content_hash", "TEXT DEFAULT ''")       # sha256(branch|parent_id|kind|规范化changes|规范化snapshot)
    # ── P0-2：分支保护规则（按类型默认 + 分支级覆盖；解析见 core/branch_rules.py）──
    _add("branches", "protection_rules", "TEXT DEFAULT '{}'")          # JSON: {writable,deletable,renamable,required_reviews,allow_direct_push}
    # ── 方案A（2026-09-24）：AI 建模主链统一「归一 → 写回智源 → 智源拉取」，工程入库直入捷径下线 ──
    _add("sysml_versions", "zhiyuan_imported_id", "TEXT DEFAULT ''")   # 非空=该版本已写回智源（vc#package 标识）；防重复写回 + 入口条状态展示
    # ── 方案A收尾（2026-09-24）：工程↔智源vc绑定 + 入库台账来源标记 ──
    _add("projects", "zhiyuan_vc", "TEXT DEFAULT ''")                  # 本工程在智源的版本上下文（写回/拉取按此路由；绑定即落库）
    _add("projects", "zhiyuan_project_name", "TEXT DEFAULT ''")        # 绑定的智源工程名（冗余存：选择器/回执展示 + 名称核对，防"同名不同工程"）
    _add("project_ingest_logs", "source", "TEXT DEFAULT ''")           # project_ingest=工程入库(旧捷径) | zhiyuan_pull=智源拉取（台账区分来源）
    # ⚠️ 2026-09-25：这条 UPDATE 必须**自己判表存在**。`_add()` 内部有判表守卫（表不存在就跳过加列），
    # 但紧随其后的这条裸 UPDATE 没有 → 在**没有该表**的库上（如测试用临时库）init_db 直接抛
    # `no such table: project_ingest_logs`，把整个初始化打断（实测：tests/manual_verify/verify_intent_enhance_d12.py
    # 一跑就崩，且崩在 init_db 而非被测逻辑）。判据：新库初始化不报错。
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_ingest_logs'").fetchone():
        conn.execute("UPDATE project_ingest_logs SET source='project_ingest' WHERE source='' OR source IS NULL")

    # ── B1 可观测（2026-11-18）：七表补 trace_id，串起"请求→模型→工具→审批→结果"──
    #   与 llm_usage_stats / tool_call_logs / context_audit 的 trace_id 同源
    #   （core.audit.begin_trace / current_trace_id）。索引建在 schema.py
    #   _migrate_columns 之后，不放在建表段（老库否则 no such column 启动失败）。
    _add("audit_logs", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("graph_edit_logs", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("knowledge_commits", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("harness_decisions", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("orch_run_spans", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("query_trace", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    _add("hil_confirmations", "trace_id", "TEXT DEFAULT ''")  # B1: 跨层 trace 关联
    # ── 建模工具适配层（2026-09-24 用户拍板：对接不限于智源，也支持 MagicDraw）──
    # tool_binding JSON = {"tool":"zhiyuan"|"magicdraw"|..., "ref":"vc/工程标识", "name":"工具侧工程名"}
    # 空 = 本地建模。对齐 08-31《多工程数据体现设计方案》tool_type: magicdraw/sysmlv2_api/cameo 设计。
    _add("projects", "tool_binding", "TEXT DEFAULT ''")
    # 旧 zhiyuan_vc 绑定回填为 tool_binding（zhiyuan_vc/zhiyuan_project_name 转遗留列，停止读写）
    # ⚠️ 2026-09-28：本条 UPDATE 必须与上面 project_ingest_logs 那条一样**自己判表存在** ——
    #  `_add()` 有判表守卫，裸 UPDATE 没有。实测（P1 自检夹具：只有 sysml_versions/artifacts 两张表的
    #  临时库）跑 `_migrate_columns` 直接抛 `no such table: projects`，把整个 init_db 打断，
    #  且崩在初始化而非被测逻辑。生产库有 projects 表所以从未暴露 —— 典型"只在最小库上才现形"。
    #  判据：无 projects 表的库上 init_db 不报错。
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'").fetchone():
        conn.execute(
            "UPDATE projects SET tool_binding = json_object('tool','zhiyuan','ref',trim(zhiyuan_vc),'name',trim(zhiyuan_project_name)) "
            "WHERE trim(zhiyuan_vc)<>'' AND trim(coalesce(tool_binding,''))=''")
    # ── 项目数据来源（2026-09-24 用户拍板）：本地工作空间 / 远端 SSH 连接 ──
    # source='local'  → workspace = 本地工作空间绝对路径（项目根目录，前端「选本地文件夹」写入）；
    # source='remote' → remote    = SSH 连接 JSON {display_name,host,port,auth_mode,identity_file}，
    #                   auth_mode: none（无身份验证，对应弹窗左档）| key（身份文件，须填 identity_file）。
    # 老库既有项目 source 留空 → 读取侧按 'local' 兜底（无 workspace 即「未指定」），不做数据改写。
    _add("projects", "source", "TEXT DEFAULT 'local'")
    _add("projects", "workspace", "TEXT DEFAULT ''")
    _add("projects", "remote", "TEXT DEFAULT ''")
    # ── P1-1（2026-09-28 多工程）：AI 建模写入物**定格**所属工程 ──
    # sysml_versions / artifacts 此前没有 project_id，归属只能靠
    # `v.conversation_id → c.project_id` 现算 —— 会话事后改归属，历史版本/产物会**跟着漂移**
    # （写回智源的目标工程也随之改变）。新行写入时定格，旧行留空由 JOIN 兜底。
    # ⚠️ **存量不回填**（用户拍板 2026-09-28）：历史行的归属已不可考，宁可留空走兜底，
    #    也不按当前会话归属"倒推"历史的工程。
    _add("sysml_versions", "project_id", "TEXT DEFAULT ''")
    # ── ★ 2026-11-13：`sysml_versions.subject` —— 版本链的**分组键** ──
    # 为什么必须加（真机 conv 990727 实证）：版本计数原按**会话**做
    #   `SELECT COUNT(*) FROM sysml_versions WHERE conversation_id=?` ⇒ label=v0.{n+1}。
    #   于是同一会话里两个**完全不同**的产物被串成一条修订链：
    #     v0.1 = `package '串联混动汽车运行需求'`（需求视图）
    #     v0.2 = `package '串联混动汽车用例'`（用例视图），且 v0.2 的 parent_id 指向 v0.1
    #   ⇒ 用户看到"用例视图是需求视图的 v0.2"，版本号与内容对不上。
    # 修法：按「产物主体」（`derive_subject`：package 名 → 主定义名 → …）分组计数，
    #   不同 subject 各自从 v0.1 起；parent_id 只在同 subject 内串联。
    # 存量不回填（与 project_id 同策略）：旧行留空 ⇒ 归到空 subject 组，
    #   绝不按当前内容"倒推"历史版本属于哪个产物（会制造新的错链）。
    _add("sysml_versions", "subject", "TEXT DEFAULT ''")
    _add("artifacts", "project_id", "TEXT DEFAULT ''")
    # ── 消歧可用性（2026-10-12）：把「能否参与消歧匹配」从 `term_status` 里拆出来 ──
    # 起因：`glossary_terms.term_status` 一列同时承担了两种正交语义 ——
    #   ① 术语**管理域**的生命周期（candidate/approved/admitted/deprecated/retired）；
    #   ② 该词条对**消歧域**是否可信可用。
    # 症状（实测）：`POST /api/glossary/import` 的 `_commit` 写 `admitted`，
    #   而 `_normalize_mentions` / `load_cross_ling_index` 的 SQL 过滤 `term_status='approved'`
    #   ⇒ **导入成功但对消歧完全无效**（效果为 0，且没有任何报错）。
    # 解法：加独立列表达 ②，`term_status` 回归纯 ①。
    # ⚠️ **刻意不设 DEFAULT**：NULL = 沿用旧规则（`term_status='approved'` 才参与）
    #   ⇒ 存量行行为**逐字不变**、迁移零行为变更；只有显式写 1 的行才被"提权"。
    #   消歧侧用 PRAGMA 检测该列是否存在，列不存在时自动回落到旧条件（见 entity_resolver）。
    _add("glossary_terms", "use_in_matching", "INTEGER")
    # ── 会话级运行监控（2026-10-18《运行监控选型建议 v2》实施）：关联断链补齐 ──
    # flow_runs.conversation_id：旧编排 run 归属会话。monitor 域的 logs/仪表盘一直以
    #   flow_runs 为主数据源，但该表没有会话键 ⇒ 会话级下钻在此断链。写入点
    #   workflows/persistence._ensure_run 从 core.audit.trace_context() 自动取值；
    #   存量行无法回溯（历史未记录），统一留 0 —— **不编造**（与 tool_call_logs.run_id 同纪律）。
    _add("flow_runs", "conversation_id", "INTEGER DEFAULT 0")
    # alert_events.conversation_id / request_id：告警（尤其 run 级）触发后要能一键跳到
    #   肇事会话与请求。run 级告警从 flow_runs 回读 conversation_id；request_id 取
    #   core.audit.request_context()。全局周期告警两列恒 0/''（本来就没有具体会话）。
    _add("alert_events", "conversation_id", "INTEGER DEFAULT 0")
    _add("alert_events", "request_id", "TEXT DEFAULT ''")
    # 会话下钻主查询按 conversation_id 过滤 flow_runs —— 索引必须**在补列之后**建
    # （与 ix_am_scope 同纪律：先补列再建索引，老库才不会因缺列而崩）。
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='flow_runs'").fetchone():
        _cols_fr = [r[1] for r in conn.execute("PRAGMA table_info(flow_runs)").fetchall()]
        if "conversation_id" in _cols_fr:
            conn.execute("CREATE INDEX IF NOT EXISTS ix_fr_conv ON flow_runs(conversation_id)")
    # ── P0-2（2026-10-18 自进化调研整改）：资产变更审计表 ──────────────
    # 背景：agents/prompts/skills/agent_flows 四类资产的更新路径此前只有一条
    #   audit_logs 文字流水（「更新Agent#3」），**没有字段级 diff、没有版本号** ——
    #   谁把 system_prompt 从 A 改成 B、上一版长什么样，一律不可考；自进化若要
    #   「评估每次变更的效果」，首先得能回答「上次改了什么」。
    # 形态：一行一个变更字段（field-level diff），version_from/to 记录版本跃迁；
    #   与 audit_logs 分工——后者记「谁在什么时候做了哪个动作」（不可变哈希链），
    #   本表记「这个动作具体改了什么」（可回放）。
    conn.execute("""CREATE TABLE IF NOT EXISTS asset_change_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_type TEXT NOT NULL,            -- agent | prompt | skill | agent_flow | ...（注册表扩展）
        asset_id INTEGER NOT NULL,
        asset_name TEXT DEFAULT '',          -- 变更时名称快照（改名后仍可追溯）
        field TEXT NOT NULL,                 -- 变更字段（列名）
        old_value TEXT,                      -- 变更前（超长按 asset_audit.max_value_chars 截断）
        new_value TEXT,                      -- 变更后（同上）
        version_from TEXT DEFAULT '',        -- 变更前版本
        version_to TEXT DEFAULT '',          -- 变更后版本
        changed_by TEXT DEFAULT '',          -- 操作人（audit_user）
        source TEXT DEFAULT '',              -- 变更来源（api | seed | migration ...）
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    # 索引放在建表之后（与 ix_fr_conv 同纪律：先表后索引）。
    conn.execute("CREATE INDEX IF NOT EXISTS ix_acl_asset ON asset_change_logs(asset_type, asset_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_acl_created ON asset_change_logs(created_at)")
    conn.commit()
    # ── P0-3（2026-10-18 自进化调研整改）：Bad Case 台账 ──────────────
    # 背景：LLM 调用失败/回退/截断、用户负向反馈（modify/wrong/corrected）散落在
    #   llm_usage_stats 与 feedback 两张表里，**没有汇总视图、没有处理状态** ——
    #   「哪些坏样本已修、哪些还挂着」不可考，自进化选不出「下一轮改什么」。
    # 形态：一行一个坏样本主题（kind+subject 唯一），occurrences 累加复现；
    #   status 只有人工 triage 能改（open/resolved/ignored）—— 收集默认 dry-run，
    #   与自进化「只建议不自动执行」同一纪律。
    conn.execute("""CREATE TABLE IF NOT EXISTS bad_cases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,                -- 检测器名（llm_call_failed | user_negative_feedback | llm_truncated | ...）
        subject TEXT NOT NULL,             -- 去重主体（conv:<id> | msg:<id>），同 kind 同 subject 复现只累加
        title TEXT DEFAULT '',             -- 一句话摘要（人读）
        detail TEXT DEFAULT '',            -- 证据（失败信息/反馈原文，按 badcase.max_detail_chars 截断）
        severity TEXT DEFAULT 'medium',    -- high | medium | low（检测器声明，triage 可改）
        occurrences INTEGER DEFAULT 1,     -- 复现次数（去重累加，非插新行）
        first_seen_at TEXT DEFAULT '',     -- 首次出现（判据面时间，非收集时间）
        last_seen_at TEXT DEFAULT '',      -- 最近出现
        last_src_id INTEGER DEFAULT 0,     -- 最近事件的源行水位（llm_usage_stats.id / feedback.id）：
                                            -- 同秒复现只靠时间戳分不出新旧，必须带源行 id 二元组
        status TEXT DEFAULT 'open',        -- open | resolved | ignored（人工关口）
        resolved_by TEXT DEFAULT '',       -- triage 操作人
        source TEXT DEFAULT 'collector',   -- 产生方式（collector | manual）
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_bc_kind_subject ON bad_cases(kind, subject)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_bc_status ON bad_cases(status)")
    # 防御性补列：早期版本库已建过 bad_cases（无 last_src_id）时补齐，避免通用层读列炸。
    _add("bad_cases", "last_src_id", "INTEGER DEFAULT 0")
    # ★ B2-5（2026-11-18）：记录写确认单的**发起人**，供 decide 时判「自批」。
    #   旧库无此列时 decide 侧自动跳过判定（不误拦存量流程）。
    _add("hil_confirmations", "requested_by", "TEXT DEFAULT ''")
    conn.commit()


def _migrate_run_dimension(conn):
    """run 维度下沉：把批次坐标补进**判据面**（2026-11-10）。

    为什么单独一个迁移而不是散在 _migrate_columns 里：这三列是同一件事的三个落点
    （块级归因 / 归因聚合 / 待办回执），同批加同批验，避免"只补了一处"的半成品。

    背景（实测）：编排 span 表（6,970 条 / 42 run）、`agent_tasks`、`orch_checkpoints`、
    ⚠️ 这里刻意不写 span 表的**英文表名**：`verify_orch_span` 的 S1d 判据是
      「该表名不出现在 columns.py」——它防的是"新表却走补列迁移"。
      我在注释里写了表名，一度把这条判据误伤成红（断言被自己的说明文字满足，本仓 §6.9a 同型）。
    `tool_call_logs` 都已有 run_id；但**判据层三处没有** ——
      · `context_audit` / `context_audit_summary` 只有 trace_id + conversation_id
        ⇒ 一个会话跑过多轮编排时，"这批 40 个块属于哪个 run"答不出来；
      · `agent_todos.run_id` 列虽在（DDL 有），但写入恒为 0（见 todo_store 的注释），
        于是 `machine_evidence` 只能按会话查回执 ⇒ 上一批的回执能给这一批的待办背书。

    幂等：`_add` 自带列存在性与表存在性守卫。
    """
    add_column_if_missing(conn, "context_audit", "run_id", "INTEGER DEFAULT 0")
    add_column_if_missing(conn, "context_audit_summary", "run_id", "INTEGER DEFAULT 0")
    # 子任务键：一个 run 内多子任务并发装配 prompt 时，靠它把块归到具体子任务
    add_column_if_missing(conn, "context_audit_summary", "sub_task_key", "TEXT DEFAULT ''")
    for _idx, _tbl, _col in (("ix_ca_run", "context_audit", "run_id"),
                             ("ix_cas_run", "context_audit_summary", "run_id")):
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS %s ON %s(%s)" % (_idx, _tbl, _col))
        except Exception:
            pass      # 表不存在/权限异常：索引是性能优化，不阻断
    conn.commit()


def _migrate_skill_revision_rejects(conn):
    """技能修订自检拒绝台账（2026-10-29）。

    为什么要有这张表：`SkillImprover` 新增了自检闸门（见 skill_improve.py
    的 `_verify_revision`），不合格的修订**不产出草稿**。若不落台账，
    "因为质量不合格被拒"与"没有需要修订的技能"在界面上**完全无法区分** ——
    这正是本仓反复吃过的亏（静默失败长得像没问题）。
    实测背景：修复前产出过 4830 → 453 字（-90.6%）的草稿，丢掉了多条安全护栏。

    幂等：CREATE TABLE IF NOT EXISTS。
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS skill_revision_rejects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT DEFAULT '',              -- 技能名
        reason TEXT DEFAULT '',            -- 拒绝原因（人读：破坏性压缩 / 丢失护栏 …）
        old_len INTEGER DEFAULT 0,         -- 原文字数
        new_len INTEGER DEFAULT 0,         -- 候选修订字数
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_srr_created ON skill_revision_rejects(created_at)")
    conn.commit()


def _migrate_branch_protection(conn):
    """P0-2：内置分支（release / dev / personal）保护规则默认值回填。

    幂等 + 非破坏：仅当 protection_rules 为空串或空对象时写入显式默认值，
    管理端已改过的配置一律不覆盖；branches 表或列缺失时直接跳过。
    """
    from core.branch_rules import BUILTIN_DEFAULTS
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='branches'").fetchone()
    if not exists:
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(branches)").fetchall()]
    if "protection_rules" not in cols:
        return
    filled = 0
    for name, rules in BUILTIN_DEFAULTS.items():
        row = conn.execute("SELECT protection_rules FROM branches WHERE name=?",
                           (name,)).fetchone()
        if not row:
            continue
        raw = row["protection_rules"] if hasattr(row, "keys") else row[0]
        if str(raw or "").strip() in ("", "{}"):
            conn.execute("UPDATE branches SET protection_rules=? WHERE name=?",
                         (json.dumps(rules, ensure_ascii=False), name))
            filled += 1
    if filled:
        print(f"[init_db] 迁移: branches 回填保护规则 {filled} 条")
    conn.commit()
