"""M3 多 Agent 任务队列：agent_tasks 表的通用访问层（Planner-Executor / Manager 共用）。

状态机：planned → ready（依赖就绪）→ running → done | failed | blocked | canceled
- create_plan：从 LLM 计划批量建任务
- ready_tasks / claim / complete / fail：执行器消费
- release_deps：任务完成后按依赖解锁下游任务（DAG 拓扑推进）
- handoff：结构化移交（summary + metadata），对齐 Hermes Kanban 语义的最小实现
"""
import json
import logging
import threading

_ALLOC_LOCK = threading.Lock()   # P0-7：批次号分配互斥（本仓单进程 uvicorn，进程内锁即足够）


def resolve_agent_name(conn, raw) -> str:
    """★ 2026-10-13（B1-11）：把计划里写的 Agent 名解析成 `agents.name` 的**权威写法**。

    **为什么需要**（真库实证，口径 2026-10-12 只读）：`agent_tasks.agent_id` 存的
    **不是数字 id，而是 Agent 名**，而 planner 产出的大小写/空格不受约束
    （实测 `" DESIGN "` 能落库）。真库因此出现 **8 行指向 `智源平台管理`**，
    而 `agents.name` 里只有 `zhiyuan_mgmt`（且已 disabled）—— **孤儿引用**。
    后果：`agent_tasks` 是"这批编排当初派给了谁"的唯一存证，孤儿化后该信息永久丢失。

    口径：
      · 只认 `status='active'` 的 Agent —— **已 disabled 的不算在役权威名**。
        （否则改名过渡期新旧两名都算"存在"，孤儿检不出来。）
      · 比对时两侧都 `strip().lower()`，命中后返回**库里的原样写法**（权威值）。
      · **先按 `name` 精确匹配，再按 `display_name` 兜底**（2026-11-04 加，与
        `AgentRegistry.resolve()` 同口径）。不加兜底时两条路径结论相反 —— 规划器能派、
        落库却整批中止，实测 78 行历史数据正是显示名写法。
      · 查不到 → 返回 `""`，由调用方回落原值（不写空、不丢信息、不抛错）。
    """
    if raw is None:
        return ""
    name = str(raw).strip()
    if not name:
        return ""
    try:
        row = conn.execute(
            "SELECT name FROM agents WHERE LOWER(TRIM(name))=LOWER(?) AND status='active' LIMIT 1",
            (name,)).fetchone()
        # ★ 2026-11-26：按名取值要兼容**裸连接**（无 row_factory ⇒ tuple）。
        #   实测：门禁/脚本用 `sqlite3.connect(...)` 拿到 tuple ⇒ `row["name"]` 抛 TypeError
        #   ⇒ 被本函数的 except 吞掉 ⇒ 返回 `""` ⇒ 调用方 `create_plan(strict=True)`
        #   抛「计划引用了无法解析的 Agent」——**错误信息把人指向"Agent 不在表里"，
        #   而真因是"连接没设 row_factory"**。这种误导比报错本身更贵（实测排查了一整轮）。
        #   用下标兜底：两种连接都取得到值，且不改变任何既有语义。
        _nm = None
        if row is not None:
            try:
                _nm = row["name"]
            except (TypeError, IndexError, KeyError):
                _nm = row[0]
        if _nm:
            return str(_nm)
        # ★ 2026-11-04：**display_name 兜底**，与 `AgentRegistry.resolve()` 同口径。
        #
        #   起因（真库实证）：`agent_tasks.agent_id` 里有 78 行是 `工程建模方案设计Agent`
        #   —— 那是 `design` 的**显示名**。而 `AgentRegistry.resolve()` 上一轮已加
        #   display_name 兜底（能解析），本函数却没加 ⇒ **同一个名字在两条路径上结论相反**：
        #   规划器能派（resolve 通），落库却整批中止（create_plan 抛 ValueError）。
        #   口径分裂比两边都严格更糟 —— 它让"为什么这次编排没跑"无从解释。
        #
        #   安全性：实测 `display_name` 全库无重名、且与任何 `name` 无跨字段冲突
        #   ⇒ 反查唯一，不会误命中。优先级**低于** name（先按 name 精确匹配）。
        row = conn.execute(
            "SELECT name FROM agents WHERE LOWER(TRIM(display_name))=LOWER(?) "
            "AND status='active' LIMIT 1",
            (name,)).fetchone()
        if row is not None:
            # ★ 2026-12-01（services 定向扫描 high）：裸 sqlite3 连接（无
            #   row_factory，门禁脚本就是这种）取不到 `row["name"]`，会抛
            #   TypeError 被外层 except 吞成 ""，随后 strict 计划整批中止。
            #   与上面 name 查询同型：先按键取，失败退回元组下标。
            try:
                _dn = row["name"]
            except (TypeError, IndexError, KeyError):
                _dn = row[0]
            if _dn:
                return str(_dn)
    except Exception:
        return ""
    return ""


class TaskQueue:
    """SQLite 持久化任务队列（零外部依赖，SQLite 连接由调用方传入）。"""

    STATUSES = ("planned", "ready", "running", "done", "failed", "blocked", "canceled")

    # ── 计划落库 ──
    @staticmethod
    def validate_plan(plan: list) -> dict:
        """★ 2026-10-13（B1-8）：落库前校验依赖图 —— 返回 {"ok", "reason", "cycle", "self_loop"}。

        为什么必须校验：原实现只把 `deps` 里**不存在的 key** 过滤掉，
        **不检出环**。一旦 LLM 产出 A→B→A（或 t1 依赖 t1），运行期后果是
        `ready_tasks` 永远返回空 → 主循环 `break` → **整批静默阻塞**，
        既不报错也无日志（用户只看到"什么都没发生"）。
        环是 planner 最常见的结构错误之一（多阶段任务里"生成→校验→回修"极易被写成环）。

        判据（Kahn 拓扑排序，O(V+E)）：
          · `self_loop`：任务依赖自己；
          · `cycle`：**存在环**（等价于拓扑排序后剩余节点非空）。
        ⚠️ 只做**检测与报错**，不静默改图（静默删边等于替 LLM 猜意图，
        且会让"为什么这条依赖没了"无从追溯 —— 那正是本条要修的病）。
        """
        try:
            rows = [t for t in (plan or []) if isinstance(t, dict)]
        except Exception:
            rows = []
        if not rows:
            return {"ok": False, "reason": "empty_plan", "cycle": [], "self_loop": []}

        keys = [str(t.get("key") or "") for t in rows]
        kset = set(keys)
        # 空 key：无法参与拓扑，单独报错（否则它会被当独立节点，依赖永远悬空）
        if any(not k for k in keys):
            return {"ok": False, "reason": "empty_key", "cycle": [], "self_loop": []}
        # 重复 key：后写的会覆盖先写的，且依赖语义不可解析
        if len(kset) != len(keys):
            dup = sorted({k for k in keys if keys.count(k) > 1})
            return {"ok": False, "reason": "duplicate_key", "cycle": [], "self_loop": dup}

        # 自环
        self_loop = sorted({str(t.get("key")) for t in rows
                            if str(t.get("key") or "") in {str(d) for d in (t.get("deps") or [])}})
        if self_loop:
            return {"ok": False, "reason": "self_loop", "cycle": [], "self_loop": self_loop}

        # 邻接表 + 入度（只计**本计划内存在**的依赖；外部 key 已被 create_plan 过滤）
        adj = {k: [] for k in keys}
        indeg = {k: 0 for k in keys}
        for t in rows:
            k = str(t.get("key") or "")
            for d in (t.get("deps") or []):
                ds = str(d)
                if ds in adj:          # 外部依赖不进图（与 create_plan 的过滤口径一致）
                    adj[ds].append(k)
                    indeg[k] += 1

        # Kahn：反复弹出入度 0 的节点；剩余即环内节点
        queue = [k for k in keys if indeg[k] == 0]
        seen = 0
        while queue:
            cur = queue.pop()
            seen += 1
            for nxt in adj[cur]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    queue.append(nxt)
        if seen < len(keys):
            remain = sorted([k for k in keys if indeg[k] > 0])
            return {"ok": False, "reason": "cycle", "cycle": remain, "self_loop": []}
        return {"ok": True, "reason": "", "cycle": [], "self_loop": []}

    @staticmethod
    def create_plan(conn, run_id: int, plan: list, assigned_by: str = "planner",
                    conversation_id: int = 0, *, strict: bool = True) -> int:
        """plan: [{key, title, agent, task_type, config, deps, seq, context, expected_output}] → 批量写入。

        依赖校验：deps 仅保留本计划内存在的 key（防脏数据导致永久阻塞）。
        P1b-2：context/expected_output 一并落库（委派协议结构化，子 Agent 执行时注入）。
        P0-7：conversation_id 记录批次归属会话（run_id 已唯一化，不再复用会话 id）。
        B1-8（2026-10-13）：**先跑 `validate_plan` 检环**（strict=True 时抛 ValueError）。
        ⚠️ 抛异常而不是打日志继续：环会让 `ready_tasks` 恒空 → 主循环 break → 整批静默阻塞，
        那种失败在界面上完全不可见。宁可让这一次编排明确失败，也不能"看起来在跑但什么都没做"。
        ⚠️ `strict=False` 保留旧行为（直接落库），供需要"尽力而为"的历史路径/门禁脚本显式选择。
        """
        if strict:
            _vd = TaskQueue.validate_plan(plan)
            if not _vd.get("ok"):
                raise ValueError(
                    "计划依赖图非法（reason=%s cycle=%s self_loop=%s），已中止落库以避免静默阻塞"
                    % (_vd.get("reason"), _vd.get("cycle"), _vd.get("self_loop")))
            # ★ 2026-10-29（P0-1）：**Agent 名必须能解析到在役 Agent**，否则中止落库。
            #
            #   为什么与"依赖环"同等严格：名字解析不到时，执行期 `registry.get()` 会
            #   回落 `通用问答Agent`（tools=0）—— 任务照跑、状态照标 done，但**一个工具都
            #   没调**。实测（2026-10-29 真库）287 个任务里 69 个（24%）如此，且降级任务
            #   的成功率 74% 与正常任务 78% 几乎相同 ⇒ **指标层面完全看不出来**。
            #   宁可让这一次编排明确失败、把坏名字摆到脸上，也不要"跑完了但什么都没做"。
            #
            #   空 agent 名**不算错**：执行期 `forced_intent=None` 会走意图识别，
            #   这是编排的合法用法（planner 只给任务不给主体）。
            _unresolved = []
            for _t in plan:
                _raw = str(_t.get("agent") or "").strip()
                if _raw and not resolve_agent_name(conn, _raw):
                    if _raw not in _unresolved:
                        _unresolved.append(_raw)
            if _unresolved:
                raise ValueError(
                    "计划引用了无法解析的 Agent：%s（不在 agents 表，或 status!='active'）。"
                    "已中止落库 —— 若照常执行，这些子任务会静默降级为「通用问答Agent」"
                    "（无任何工具），产出看似成功实则未调用工具。"
                    "请改用当前在役的 Agent 名后重试。" % "、".join(_unresolved))
        plan_keys = {t.get("key") for t in plan}
        # ★ 2026-11-09（P0-1 兜底留痕）→ 2026-11-17 升级为**确定性兜底**：
        #   缺 `expected_output` 的任务必须**可见**，且**不再静默落空**。
        #   为什么从"只警告"升级：prompt 里「每个任务都要写 expected_output」早就在
        #   （planner.py:619），但 11 月真库仍有 24.2% 空 —— 且空置任务失败率 11.1%
        #   vs 非空 2.1%（**5.3 倍**，n=186）。原因有二：
        #     ① prompt **自相矛盾**：示例行写「(可空)」、要求行写「必填」——
        #        同一字段两处口径不一致（本仓反复踩过的形态），模型按"可空"省略；
        #     ② 落库只警告不修 ⇒ 静默省略一路穿透到子任务（build_subtask_context
        #        对空值**整行不输出**"- 期望产出"）⇒ 子任务在无验收依据下裸跑。
        #   兜底在本函数（**所有**建计划入口的唯一收口）：缺失不阻断（质量问题非非法计划），
        #   但从 title 推导一条最小可核查的完成标准，保证子任务至少"知道要交付成什么样"。
        #   ⚠️ 判空必须**同时看 config**：委派协议字段可能被上游收进 config
        #      （planner.py「收进 config，随任务落库透传」），只看顶层会把"config 有、
        #      顶层无"误判成缺 ⇒ 兜底文本覆盖真实完成标准，反而**劣化**注入
        #      （子任务注入处 `tk.get() or cfg.get()` 列优先）。
        _noexp = []
        for t in plan:
            _cfg_eo = ""
            try:
                _cfg_eo = str((t.get("config") or {}).get("expected_output") or "").strip()
            except Exception:
                _cfg_eo = ""
            if not (str(t.get("expected_output") or "").strip() or _cfg_eo):
                _noexp.append(str(t.get("key") or "?"))
                _title = str(t.get("title") or "").strip() or str(t.get("key") or "未命名任务")
                t["expected_output"] = (
                    "完成标准（planner 缺省，落库时兜底生成）："
                    "完成「%.60s」并交付可独立核查的结果；"
                    "若存在无法完成的部分，显式说明缺口与原因，不得静默略过。" % _title)
        if _noexp:
            logging.getLogger("mbse.planner").warning(
                "计划质量：%d/%d 个子任务缺 expected_output，已兜底生成最小完成标准：%s",
                len(_noexp), len(plan), ",".join(_noexp[:8]))
        n = 0
        # ★ 2026-11-26：列存在性探测（**一次**，循环外）。
        #   为什么需要：`assign_score` / `load_snapshot` 是后续 `_migrate_*` 补的列，
        #   而本函数的调用方**不只有生产库** —— 门禁/测试会自建最小表
        #   （`verify_expected_output_backstop` 就是这样，它建的表没有这两列）。
        #   加列依赖后若直接 INSERT，那些自建表全部 `no such column` 崩掉
        #   （实测：rc=1，报 `table agent_tasks has no column named assign_score`）。
        #   ⇒ 缺列时退回旧版 INSERT，但**必须留 warning**：
        #      静默退回就是"分派留痕又不生效了却没人知道"，正是不该再犯的形态。
        _has_trace_cols = True
        # ★ 2026-11-26：`assign_traced` 是本轮新增的**可区分性标记**列
        #   —— 「算了是 0 分」与「根本没算」在 `assign_score REAL DEFAULT 0` 上完全同形。
        #   把它单独探测（而不是并进 _has_trace_cols）：老库/自建夹具表可能只补了前两列，
        #   此时仍能写分数、只是不能标记「有留痕」—— 降级但**不丢数据**。
        _has_traced_flag = True
        try:
            _tcols = {_r[1] for _r in conn.execute("PRAGMA table_info(agent_tasks)")}
            _has_trace_cols = ("assign_score" in _tcols and "load_snapshot" in _tcols)
            _has_traced_flag = "assign_traced" in _tcols
        except Exception:
            _has_trace_cols = False
            _has_traced_flag = False
        if not _has_trace_cols:
            logging.getLogger("mbse.planner").warning(
                "agent_tasks 缺 assign_score/load_snapshot 列 ⇒ 本次分派留痕**只写 config**，"
                "看板读列将拿不到分数。自建表请补齐这两列；生产库跑 database.init_db()。")
        elif not _has_traced_flag:
            logging.getLogger("mbse.planner").warning(
                "agent_tasks 缺 assign_traced 列 ⇒ 分数会写但**无法与『算了是 0 分』区分**"
                "（看板会把未留痕显示成 0 分）。请跑 database.init_db() 补列。")
        for t in plan:
            deps = [d for d in (t.get("deps") or []) if d in plan_keys]
            # ★ B1-11：把 Agent 名解析成权威写法再落库，并**额外存一份快照**。
            #   `_resolved_name` 为空 ⇒ planner 写的名字在 agents 里查不到（改名/下线/拼错），
            #   回落原值保信息（探针数据常引用已下线的名字，不能直接吞掉）。
            #   快照 `agent_name_snapshot` 是"派发当时的权威名"，Agent 之后再改名也留痕 ——
            #   它是回答文章工程要点③「这次为什么得出这个结果」的依据。
            try:
                _resolved_name = resolve_agent_name(conn, t.get("agent"))
            except Exception:
                _resolved_name = ""
            _agent_name = _resolved_name or str(t.get("agent") or "")
            # ★ 2026-11-26 真机验证查出的缺陷：`assign_score` / `load_snapshot` **两列从未被写过**。
            #
            #   证据（真机，非静态分析）：
            #     · `SELECT assign_score, COUNT(*) GROUP BY assign_score` ⇒ 全表 642 行**都是 0.0**
            #       （0.0 是建表默认值 `REAL DEFAULT 0`，不是算出来的分）；
            #     · `config LIKE '%capability_match%'` ⇒ 367 行有值。
            #   ⇒ 接线（`assignment_integration._assign_load_aware`）只把分数写进 **config**，
            #     而本函数的 INSERT **根本没有这两列** ⇒ 列停留默认值。
            #   为什么这很坏：stream.py:859 的注释白纸黑字写着「打分留痕（assign_score /
            #     load_snapshot 落库）—— 此前这两列 0/222 有值」，可**声称的目标至今没达成**；
            #     而看板/查询读的是**列**（有类型、有索引），读到的永远是 0.0
            #     ⇒ 「这次为什么派给它」在生产数据上依然无法回答。
            #   ⚠️ 门禁 F 组抓不到：它直接调 `_assign_load_aware` 看 config，**不经过落库**。
            #      （这正是「单元级绿、真机不生效」的形态，所以本轮真机验证才有价值。）
            #
            #   修法：config 是唯一真源，两列是**派生投影**（从 config 提升，不重复计算）。
            #   取不到就保持列默认值，不写假值（缺数据要看得见，不能伪造成 0 分）。
            _cfg_for_cols = {}
            try:
                _raw_cfg = t.get("config")
                if isinstance(_raw_cfg, str):
                    # ⚠️ 原实现是 `json.dumps(t.get("config") or {})`：入参若是**字符串**
                    #   （调用方自己 json 过的），落库会**二次编码** ⇒ 存成带引号的 JSON 字符串，
                    #   下游 `json.loads(cfg)` 拿到的是 str 而不是 dict ⇒ `.get()` 抛
                    #   AttributeError，多数消费点包在 try 里 ⇒ **静默丢配置**。
                    #   实测（tmp/probe_taskqueue_cols.py 的 t3 用例）确实复现。
                    #   故在此归一化：字符串解析成 dict；解析失败的非 JSON 文本进 `_raw` 保留信息。
                    try:
                        _cfg_for_cols = json.loads(_raw_cfg) or {}
                    except Exception:
                        _cfg_for_cols = {"_raw": _raw_cfg}
                    if not isinstance(_cfg_for_cols, dict):
                        _cfg_for_cols = {"_raw": _raw_cfg}
                elif isinstance(_raw_cfg, dict):
                    _cfg_for_cols = dict(_raw_cfg)
            except Exception:
                _cfg_for_cols = {}
            _col_score = _cfg_for_cols.get("assign_score")
            _col_load = _cfg_for_cols.get("load_snapshot")
            _row_head = (run_id, t.get("key", ""), t.get("title", ""), _agent_name,
                         _resolved_name or _agent_name,
                         t.get("task_type", "agent"), json.dumps(_cfg_for_cols, ensure_ascii=False),
                         json.dumps(deps, ensure_ascii=False),
                         "ready" if not deps else "planned", assigned_by, t.get("seq", 0),
                         (t.get("context") or "")[:1000], (t.get("expected_output") or "").strip()[:500],
                         int(conversation_id or 0))
            if _has_trace_cols:
                # ★ 2026-11-26：`assign_traced` 标记「这次分派真的算过分」。
                #   判据用「config 里确实带了分数」而不是「分数不等于 0」——
                #   后者会把"真 0 分"误标成未留痕，正好反了本列存在的意义。
                #   ⚠️ 脏值（字符串 "not-a-number"）也记 0：它**没有产生有效分数**，
                #      记成 1 会让看板把 0.0 当"算出来的 0 分"显示（伪造可信度）。
                _traced = 1 if isinstance(_col_score, (int, float)) else 0
                _cols = ("run_id, task_key, title, agent_id, agent_name_snapshot, "
                         "task_type, config, deps, status, assigned_by, seq, context, "
                         "expected_output, conversation_id, assign_score, load_snapshot")
                _vals = _row_head + (
                    # REAL 列：只接受数值；字符串/None 走默认 0.0（不把脏值静默转成有效分）
                    (float(_col_score) if isinstance(_col_score, (int, float)) else 0.0),
                    # TEXT 列：快照原样存 JSON（缺失时存 '{}'，与默认值一致）
                    (json.dumps(_col_load, ensure_ascii=False)
                     if isinstance(_col_load, dict) else "{}"))
                if _has_traced_flag:
                    _cols += ", assign_traced"
                    _vals = _vals + (_traced,)
                conn.execute(
                    "INSERT INTO agent_tasks (%s) VALUES (%s)"
                    % (_cols, ",".join("?" * len(_vals))), _vals)
            else:
                # 兼容分支：表没有这两列（自建夹具表）⇒ 只写旧字段，已在上面留 warning
                conn.execute(
                    "INSERT INTO agent_tasks (run_id, task_key, title, agent_id, agent_name_snapshot, "
                    "task_type, config, deps, status, assigned_by, seq, context, expected_output, "
                    "conversation_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    _row_head)
            n += 1
        conn.commit()
        if conversation_id:
            TaskQueue.prune_runs(conn, int(conversation_id))
        return n

    # ── P0-7：批次号分配与保留策略 ──
    @staticmethod
    def new_run_id(conn) -> int:
        """分配新的编排批次号（全局唯一、单调递增，进程内互斥）。

        P0-7：此前流式路径把 conversation_id 当 run_id、非流式路径恒传 0 —— 两者都让
        `clear_run` 在下一轮把上一轮计划整批删掉（实测会话 514：run=514 的 5 行被新一轮
        6 行覆盖）。改为独立批次号后，计划历史可回溯。
        """
        with _ALLOC_LOCK:
            row = conn.execute("SELECT COALESCE(MAX(run_id), 0) + 1 FROM agent_tasks").fetchone()
            return int((row[0] if row else 1) or 1)

    @staticmethod
    def prune_runs(conn, conversation_id: int, keep: int = 0) -> int:
        """保留某会话最近 N 次编排，清理更早的**终态**批次（防 agent_tasks 无界增长）。

        保守策略：含 running/ready/planned 的批次一律不动；失败静默（清理不是关键路径）。
        keep<=0 时读 config `delegation.keep_runs_per_conversation`（缺省 50）。
        """
        if not conversation_id:
            return 0
        if keep <= 0:
            try:
                from core import config as _cfg
                keep = int(_cfg.get("delegation", "keep_runs_per_conversation", 50) or 50)
            except Exception:
                keep = 50
        if keep <= 0:
            return 0
        try:
            # 用列下标取值：调用方连接可能未设 row_factory
            rows = conn.execute(
                "SELECT run_id, MAX(id) mx, "
                "SUM(CASE WHEN status IN ('running','ready','planned') THEN 1 ELSE 0 END) live "
                "FROM agent_tasks WHERE conversation_id=? GROUP BY run_id ORDER BY mx DESC",
                (int(conversation_id),)).fetchall()
            stale = [r[0] for r in rows[keep:] if not r[2]]
            if not stale:
                return 0
            q = ("DELETE FROM agent_tasks WHERE conversation_id=? AND run_id IN (%s)"
                 % ",".join("?" * len(stale)))
            conn.execute(q, tuple([int(conversation_id)] + stale))
            conn.commit()
            return len(stale)
        except Exception as _e:
            print("[task_queue] prune_runs 跳过：%s" % str(_e)[:120], flush=True)
            return 0

    @staticmethod
    def clear_run(conn, run_id: int) -> None:
        """清空某次运行的旧任务（重复运行前调用，防残留）。"""
        try:
            conn.execute("DELETE FROM agent_tasks WHERE run_id=?", (run_id,))
            conn.commit()
        except Exception:
            pass

    # ── 读取 ──
    @staticmethod
    def tasks(conn, run_id: int) -> list:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM agent_tasks WHERE run_id=? ORDER BY seq, id", (run_id,)).fetchall()]

    @staticmethod
    def ready_tasks(conn, run_id: int, *, defer_optional: bool = False) -> list:
        """全部就绪（依赖已 done）任务，按 seq 排序。

        `defer_optional=True`（2026-11-04，供「提前收敛」使用）：
        **若同批里既有必需任务又有非必需任务，本轮只派必需任务**，把非必需任务留到下一边界。

        为什么需要（实测，不是理论）：早停的判据是「必需全 done ⇒ 取消剩余非必需」，
        而检查点只在**每批派发前**。扇出型计划里（可选任务与最后一个必需任务**并列**
        依赖同一个上游），两者会落在**同一批**：等必需任务跑完时，可选任务**已经跑完了**
        ⇒ 早停永远无事可做（上一轮流式验证能生效，只是因为那个计划的可选任务在链尾）。
        推迟一轮就能让早停真正省下这些工作。

        安全性：
          · 只推迟**本轮**，不是不跑；没有必需任务可跑时**返回全部**就绪任务（不会死锁）；
          · 默认 `False` ⇒ **关掉早停时行为逐字节不变**。
        """
        rows = conn.execute(
            "SELECT * FROM agent_tasks WHERE run_id=? AND status IN ('planned','ready') ORDER BY seq, id",
            (run_id,)).fetchall()
        done = {r["task_key"] for r in conn.execute(
            "SELECT task_key FROM agent_tasks WHERE run_id=? AND status='done'", (run_id,)).fetchall()}
        out = []
        for r in rows:
            deps = json.loads(r["deps"] or "[]")
            if not deps or all(d in done for d in deps):
                out.append(dict(r))
        if defer_optional and len(out) > 1:
            def _required(t) -> bool:
                c = t.get("config")
                if isinstance(c, str):
                    try:
                        c = json.loads(c or "{}")
                    except Exception:
                        c = {}
                return bool((c or {}).get("required")) if isinstance(c, dict) else False

            _req = [t for t in out if _required(t)]
            if _req:                      # 有必需任务 ⇒ 本轮只派它们
                return _req
        return out

    @staticmethod
    def pending_count(conn, run_id: int) -> int:
        """本批次**仍需推进**的任务数（非终态）。

        ⚠️ 2026-11-04 修：原来只排除 `'canceled'`（**一个 L**），而 `TaskQueue.cancel`
        写入的是 `'cancelled'`（**两个 L**，见 `TERMINAL_STATUSES`）—— 于是**已取消的
        任务仍被算作"待处理"**。后果：`_planner_core` 的主循环 `while pending_count>0`
        在提前收敛取消剩余任务后，靠"ready_tasks 为空 ⇒ block 剩余 ⇒ break"才勉强退出，
        多空转一轮；任何依赖 `pending_count==0` 判"这批跑完了"的调用方都会**永远等不到**。

        两种拼写都排除：历史库里既有 `'canceled'`（早期 job 体系口径）也有 `'cancelled'`
        （`agent_tasks` 现行口径），只改一边就会在跨表/跨版本时再次分裂。
        """
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM agent_tasks WHERE run_id=? "
            "AND status NOT IN ('done','failed','canceled','cancelled')",
            (run_id,)).fetchone()
        return row["n"] if row else 0

    # ── 状态推进 ──
    @staticmethod
    def claim(conn, task_id: int) -> None:
        """把任务标为执行中（planned/ready → running）。

        ★ 2026-10-13（B1-3）：首次被真实调用（此前零调用点，running 态库内 0 行）。
        **补 `commit()` 是必需的，不是风格问题**：conn 是编排主循环与 worker 线程**共用**的
        连接，python-sqlite3 在 UPDATE 时会隐式开事务；不提交则事务悬挂，
        主循环的心跳/pending_count 被拖住 → 实测 G1「活跃产出不误杀」判红
        （子任务持续吐 token 却被判 "timeout（1s 无产出）"）。
        本类其余状态推进（complete/fail/block/retry/resolve）**均带 commit**，claim 原本是唯一例外。
        """
        conn.execute(
            "UPDATE agent_tasks SET status='running', updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('planned','ready')",
            (task_id,))
        conn.commit()

    @staticmethod
    def _result_keep_chars() -> int:
        """子任务结果落库保留上限（字符）。2026-09-20 由硬编码 4000 改为可配置。

        原硬编码 4000 会把超过 4,000 字符的交付物**静默截尾**（会话 368 实测 t2/t3 恰好卡在
        4000 = 被截断），而汇总环节还会再切一刀 → 两层截断叠加，交付物在报告里"整体缺结论"。
        保留上限本身仍有必要（防单行结果撑爆库），故只做「配置化 + 抬高默认」，不去掉。
        """
        from core import config as _cfg
        try:
            v = int(_cfg.get("delegation", "subtask_result_keep_chars", 20000) or 20000)
        except Exception:
            v = 20000
        return v if v > 0 else 0        # <=0 = 不限长

    @staticmethod
    def complete(conn, task_id: int, result: str = "", metadata: dict | None = None,
                 latency_ms: int = 0) -> None:
        """完成任务 + 结构化 handoff metadata（summary/artifacts/score）。"""
        _keep = TaskQueue._result_keep_chars()
        _res = result if _keep <= 0 else result[:_keep]
        conn.execute(
            "UPDATE agent_tasks SET status='done', result=?, metadata=?, latency_ms=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (_res, json.dumps(metadata or {}, ensure_ascii=False), latency_ms, task_id))
        conn.commit()

    @staticmethod
    def fail(conn, task_id: int, error: str = "") -> None:
        """标记失败，并**结构化记录失败分类**（★ 2026-10-13 B1-6）。

        为什么顺带分类：`error` 是自由文本，事后无法统计"哪类失败最多 / 哪些白重试了"。
        `error_class` 落库后，"这个任务为什么失败、该不该重试"才在数据层可回答。
        ⚠️ 分类器不可用时**不阻断失败流程**（error_class 留空），且不会把 error 吞掉。
        """
        _cls = ""
        try:
            from services import failure_class as _fc
            _cls = _fc.classify(error, ok=False)
        except Exception:
            _cls = ""
        try:
            conn.execute(
                "UPDATE agent_tasks SET status='failed', error=?, error_class=?, "
                "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (error[:500], _cls, task_id))
            conn.commit()
        except Exception:
            # 极老库可能尚无 error_class 列 ⇒ 退回不分类的写入，保证失败仍被记录
            try:
                conn.execute(
                    "UPDATE agent_tasks SET status='failed', error=?, "
                    "updated_at=CURRENT_TIMESTAMP WHERE id=?", (error[:500], task_id))
                conn.commit()
            except Exception:
                pass

    @staticmethod
    def block(conn, task_id: int, error: str = "") -> None:
        """失败但依赖下游继续（弱失败）→ blocked（人工可介入恢复）。"""
        conn.execute(
            "UPDATE agent_tasks SET status='blocked', error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (error[:500], task_id))
        conn.commit()

    # ── 取消（★ 2026-10-14 批次四 #19：健壮性）────────────────────────────
    # 为什么现在才做（真实账单，不是理论风险）：
    #   真库实测有 1 个 run（run_id=530）**卡在 `phase=planned` 已 10 天**、
    #   `summary_written=0`、4 条 agent_tasks 悬着 —— **没有任何手段中止它**。
    #   崩溃/超时能区分"从未开始 / 跑到一半"，但**无法主动收敛**。

    #: 终态集合 —— 这些状态的任务**不再受取消影响**（取消不复活已完成的事）
    TERMINAL_STATUSES = ("done", "failed", "cancelled")

    @staticmethod
    def is_cancel_requested(conn, task_id: int) -> bool:
        """★ 协作式中止探针：worker 在**每次产出后**调它，命中即停止继续执行。

        ⚠️ **为什么是"协作式"而不是 kill 线程**：
          Python 无法安全杀死线程（`PyThreadState_SetAsyncExc` 在本仓踩过坑），
          而编排的子任务正在持有 LLM 流式连接、DB 事务、文件句柄 ——
          强杀会造成**资源泄漏 + 事务悬挂**（比不取消更糟）。
        ⇒ 正确做法是"落一个意图 + worker 在安全点自行收敛"。
        ⇒ 代价：正在飞行中的那一次 LLM 调用会跑完（无法中断），
          但**之后的步骤全部跳过** ⇒ 从"永远卡住"变成"最多多等一轮"。
        """
        try:
            row = conn.execute(
                "SELECT status FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return bool(row) and str(row["status"]) == "cancelled"
        except Exception:
            # ⚠️ 探针**绝不能抛**：它跑在 worker 的产出热路径上，
            # 抛异常会把"取消功能"变成"新的崩溃源"。
            return False

    @staticmethod
    def cancel(conn, task_id: int, reason: str = "", origin: str = "") -> bool:
        """取消单个任务（非终态 → cancelled），返回是否真的改动了。

        ⚠️ **幂等**：对已 cancelled 的再调返回 False（不报错、不重复改）。
        ⚠️ **不碰终态**：done/failed 的任务**取消不了** —— 否则"取消"会变成
          "把已完成的事改成没做"，那比不做更危险。
        ★ 2026-11-15 P0-6：取消也是**终态**，必须写 error_class，否则
          「失败/取消任务」里有一整类永远没有归因（真库实测 30 行全空）。
          归因取 services.failure_class.classify_terminal（单一真源）。
        ★ 2026-12-03：新增 `origin`，`"orphan"` = 系统判定失活（reaper 回收）
          ⇒ error_class 写 `orphan` 而非 `interrupted`，使孤儿记录在统计上可剔除。
          默认空串 ⇒ 旧调用点行为不变。
        """
        _msg = (reason or "用户取消")[:500]
        _cls = "orphan" if str(origin or "").strip().lower() == "orphan" else "interrupted"
        try:
            from services.failure_class import classify_terminal as _ct
            _cls = _ct("cancelled", _msg, origin=origin)
        except Exception:
            pass
        _ph = ",".join("?" * len(TaskQueue.TERMINAL_STATUSES))
        try:
            cur = conn.execute(
                "UPDATE agent_tasks SET status='cancelled', error=?, error_class=?, "
                "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status NOT IN (%s)" % _ph,
                (_msg, _cls, task_id) + TaskQueue.TERMINAL_STATUSES)
            conn.commit()
            return bool(cur.rowcount)
        except Exception:
            # 极老库可能尚无 error_class 列 ⇒ 退回不分类的写入，保证取消仍生效
            try:
                cur = conn.execute(
                    "UPDATE agent_tasks SET status='cancelled', error=?, "
                    "updated_at=CURRENT_TIMESTAMP WHERE id=? AND status NOT IN (%s)" % _ph,
                    (_msg, task_id) + TaskQueue.TERMINAL_STATUSES)
                conn.commit()
                return bool(cur.rowcount)
            except Exception:
                try:
                    conn.commit()
                except Exception:
                    pass
                return False

    @staticmethod
    def cancel_run(conn, run_id: int, reason: str = "", origin: str = "") -> int:
        """★ 取消**整批**编排（run 维度），返回被取消的任务数。

        为什么需要 run 维度：用户点"停止"时，他看到的是**一个会话在跑**，
        不是"4 个 task_id"。逐任务取消要求前端先知道全部 task_id —— 不现实。
        ⇒ 同时把 checkpoint 标成 `cancelled`，让该 run 不再出现在"可恢复"清单里
          （否则下次进来它又会被人看到并重试）。

        :param origin: `"orphan"` = reaper 回收（系统判定失活）⇒ error_class 写
            `orphan`；空/`"user"` = 人为取消 ⇒ `interrupted`。
            ★ 2026-12-03：真库 103 条 `interrupted` 绝大多数是孤儿回收，
            与用户主动取消混在一列，导致失败率指标失真。
        """
        _msg = (reason or "用户取消整批")[:500]
        _cls = "orphan" if str(origin or "").strip().lower() == "orphan" else "interrupted"
        try:
            from services.failure_class import classify_terminal as _ct
            _cls = _ct("cancelled", _msg, origin=origin)
        except Exception:
            pass
        _ph = ",".join("?" * len(TaskQueue.TERMINAL_STATUSES))
        try:
            cur = conn.execute(
                "UPDATE agent_tasks SET status='cancelled', error=?, error_class=?, "
                "updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND status NOT IN (%s)" % _ph,
                (_msg, _cls, run_id) + TaskQueue.TERMINAL_STATUSES)
            n = int(cur.rowcount or 0)
            conn.commit()
        except Exception:
            # 极老库降级：不分类也要把整批取消成功
            try:
                cur = conn.execute(
                    "UPDATE agent_tasks SET status='cancelled', error=?, "
                    "updated_at=CURRENT_TIMESTAMP WHERE run_id=? AND status NOT IN (%s)" % _ph,
                    (_msg, run_id) + TaskQueue.TERMINAL_STATUSES)
                n = int(cur.rowcount or 0)
                conn.commit()
            except Exception:
                try:
                    conn.commit()
                except Exception:
                    pass
                n = 0
        # 同步 checkpoint（失败不影响任务取消结果 —— 任务已收，checkpoint 只是可见性）
        try:
            conn.execute(
                "UPDATE orch_checkpoints SET phase='cancelled', updated_at=CURRENT_TIMESTAMP "
                "WHERE run_id=? AND phase NOT IN ('done','failed','cancelled')", (run_id,))
            conn.commit()
        except Exception:
            pass
        return n

    @staticmethod
    def reap_stuck_runs(conn, older_than_minutes: int = 30, reason: str = "") -> list:
        """★ 卡住的 run **自动收敛**（reaper）：长时间无推进的非终态 run 标为 cancelled。

        为什么需要它（B1-3 之后 `running` 态真的有数据了）：
          `orch_checkpoints.updated_at` 由 worker 每轮 touch（`every_s=5.0`）——
          **进程被杀/机器休眠时它就永远不再更新** ⇒ 该 run 永远停在"可恢复"清单里，
          用户每次进来都看到它、每次都不知道能不能重试。
        ⇒ 超过 `older_than_minutes` 无推进 ⇒ 判定为"已死" ⇒ 自动收敛。

        ⚠️ **默认 30 分钟是保守值**：必须大于单次编排的正常时长
          （真库观测：run 530/531/532 的正常耗时在 7~66 分钟量级）。
          ⇒ 调太小会把"正在跑但慢"误杀成 cancelled。
        ⚠️ 判据用 `updated_at`（最后推进时刻）**而非 created_at**：
          前者才代表"还活着吗"。

        ⚠️⚠️ **不要求该 run 下还有非终态任务**（2026-10-14 实测发现并修）：
          原实现加了 `EXISTS(... status NOT IN 终态)` 才收敛
          ⇒ **真库 run 530 恰好不符合**：它的 4 条任务**全是 `failed`（终态）**，
          而 checkpoint 卡在 `phase=planned`、`summary_written=0`
          —— 用户看到的是"这条任务还挂着"，但按原条件它**永远不会被回收**。
          ⇒ 去掉该 EXISTS 条件：判断"是否卡住"只看 checkpoint 自身的推进时刻，
          任务状态**不参与**（任务的终态与否，与"这条 run 是否还在被人看得见"无关）。
        """
        _ph = ",".join("?" * len(TaskQueue.TERMINAL_STATUSES))
        rows = conn.execute(
            "SELECT run_id FROM orch_checkpoints "
            "WHERE phase NOT IN ('done','failed','cancelled') "
            "AND updated_at IS NOT NULL "
            "AND updated_at <= datetime('now', ?) ORDER BY run_id",
            ("-%d minutes" % max(1, int(older_than_minutes)),)).fetchall()
        out = []
        for r in rows:
            rid = int(r["run_id"])
            n = TaskQueue.cancel_run(conn, rid, reason or ("停滞超过 %d 分钟，自动收敛"
                                                           % older_than_minutes),
                                     origin="orphan")
            out.append({"run_id": rid, "cancelled_tasks": n})
        return out

    # ── DAG 推进 ──
    @staticmethod
    def retry(conn, task_id: int) -> None:
        """P2 人工重试：blocked/failed → ready（重新进入执行队列，清错误）。"""
        # ★ 2026-11-15 P0-6：重排队必须清掉上一轮的 error_class，
        #   否则旧失败标签会污染新一轮（orch_checkpoint.apply_resume 早已这么写）。
        try:
            conn.execute(
                "UPDATE agent_tasks SET status='ready', error='', error_class='', "
                "updated_at=CURRENT_TIMESTAMP WHERE id=?", (task_id,))
        except Exception:
            conn.execute(
                "UPDATE agent_tasks SET status='ready', error='', "
                "updated_at=CURRENT_TIMESTAMP WHERE id=?", (task_id,))
        conn.commit()

    @staticmethod
    def resolve(conn, task_id: int, note: str = "") -> None:
        """P2 人工确认完成：blocked → done（结果标注人工介入），并解锁下游依赖。"""
        row = conn.execute("SELECT task_key, run_id FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
        conn.execute(
            "UPDATE agent_tasks SET status='done', metadata=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (json.dumps({"resolved_by": "human", "note": note or "人工确认完成"}, ensure_ascii=False), task_id))
        conn.commit()
        if row:
            TaskQueue.release_deps(conn, row["run_id"], row["task_key"])

    @staticmethod
    def release_deps(conn, run_id: int, task_key: str) -> list:
        """task_key 完成后，解锁依赖它的任务（deps 全部 done → ready）。返回被解锁的任务 key 列表。"""
        done = {r["task_key"] for r in conn.execute(
            "SELECT task_key FROM agent_tasks WHERE run_id=? AND status='done'", (run_id,)).fetchall()}
        unlocked = []
        rows = conn.execute(
            "SELECT id, task_key, deps FROM agent_tasks WHERE run_id=? AND status='planned'", (run_id,)).fetchall()
        for r in rows:
            deps = json.loads(r["deps"] or "[]")
            if deps and all(d in done for d in deps):
                conn.execute("UPDATE agent_tasks SET status='ready', updated_at=CURRENT_TIMESTAMP WHERE id=?", (r["id"],))
                unlocked.append(r["task_key"])
        conn.commit()
        return unlocked

    # ── 汇总 ──
    @staticmethod
    def summary(conn, run_id: int) -> dict:
        """运行级汇总：按状态计数 + 各任务 handoff 视图（供 Manager/Planner 汇总消费）。"""
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM agent_tasks WHERE run_id=? GROUP BY status", (run_id,)).fetchall()
        counts = {r["status"]: r["n"] for r in rows}
        items = [dict(r) for r in conn.execute(
            "SELECT task_key, title, agent_id, status, result, metadata, error, latency_ms "
            "FROM agent_tasks WHERE run_id=? ORDER BY seq, id", (run_id,)).fetchall()]
        return {"counts": counts, "total": len(items), "items": items}
