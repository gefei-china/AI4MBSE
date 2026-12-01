"""统一种子注册入口（P1-4，2026-08-31）：收敛 5 个分散注册源为单一编排。

背景（审计结论 E4）：工具/技能/Agent 注册此前分散在 5 处：
  1. database._seed_builtin_tools        —— 内置 file_*/graph_* 等原子工具（init_db 幂等）
  2. sysadmin_tools.seed                 —— 系统管理域只读工具 + system_mgmt Agent（lifespan 调用）
  3. register_http_tools（ZHIYUAN_TOOL_DEFS + integrations/*.json）—— HTTP 集成工具（配置驱动）
  4. register_zhiyuan_tools              —— 智源旧注册（已被 http 体系迁移，保留兼容调用）
  5. register_skills                     —— 内置技能包（文件操作/行业调研/报告生成）

本模块提供：
- seed_all(conn)：一次性执行全部幂等注册（main.py lifespan 只调本入口）
- seed_http_tools(conn)：仅 HTTP 集成工具（供需要时单独刷新）
- seed_skills(conn)：仅内置技能包
- seed_sysadmin(conn)：仅系统管理工具/Agent
- seed_builtin(conn)：仅内置原子工具

全部幂等（INSERT OR IGNORE / ON CONFLICT DO UPDATE），可重复执行。
"""
import sqlite3


def seed_builtin(conn: sqlite3.Connection) -> dict:
    """内置原子工具（file_*/graph_*/report_* 等）。"""
    try:
        from database import _seed_builtin_tools
        _seed_builtin_tools(conn)
        return {"builtin_tools": "ok"}
    except Exception as e:
        return {"builtin_tools": f"skip({e})"}


def seed_sysadmin(conn: sqlite3.Connection) -> dict:
    """系统管理域只读工具 + system_mgmt Agent（幂等种子）。"""
    try:
        from services.tools.sysadmin_tools import seed as _seed_sys
        _seed_sys(conn)
        return {"sysadmin": "ok"}
    except Exception as e:
        return {"sysadmin": f"skip({e})"}


def seed_http_tools(conn: sqlite3.Connection) -> dict:
    """HTTP 集成工具（智源 5 接口 + integrations/*.json 配置驱动）。"""
    try:
        from services.tools.register_http_tools import main as _main_http
        # register_http_tools.main() 自建连接（独立 DB 连接，与传入 conn 解耦）；
        # 调用后无需传回。返回统计字符串。
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            _main_http()
        return {"http_tools": "ok", "detail": buf.getvalue().strip().splitlines()[-1] if buf.getvalue().strip() else ""}
    except Exception as e:
        return {"http_tools": f"skip({e})"}


def seed_skills(conn: sqlite3.Connection) -> dict:
    """内置技能包（文件操作/行业调研/报告生成）。"""
    try:
        from services.tools.register_skills import main as _main_skills
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            _main_skills()
        return {"skills": "ok"}
    except Exception as e:
        return {"skills": f"skip({e})"}


def seed_zhiyuan_legacy(conn: sqlite3.Connection) -> dict:
    """智源旧注册（兼容保留：已被 register_http_tools 覆盖，幂等空操作）。"""
    try:
        from services.tools.register_zhiyuan_tools import main as _main_zy
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            _main_zy()
        return {"zhiyuan_legacy": "ok"}
    except Exception as e:
        return {"zhiyuan_legacy": f"skip({e})"}


def seed_graph_db_tools(conn: sqlite3.Connection) -> dict:
    """图数据库只读工具（graph_db_query / graph_db_stats，P2 图查询消费侧）。"""
    try:
        from services.tools.register_graph_db_tools import seed as _seed_gdb
        return _seed_gdb(conn)
    except Exception as e:
        return {"graph_db_tools": f"skip({e})"}


def seed_sysml_check_tools(conn: sqlite3.Connection) -> dict:
    """SysML v2 校验工具 + 修复编排 Skill（2026-09-19：AI 建模自校验闭环）。

    注册 `sysml_v2_validate` 工具、绑定建模 Agent、写入「SysML v2 校验与修复」技能。
    幂等；`register_sysml_check_tools.main()` 自建连接（与传入 conn 解耦，同 seed_http_tools）。
    """
    try:
        from services.tools.register_sysml_check_tools import main as _main_sc
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            _main_sc()
        return {"sysml_check_tools": "ok"}
    except Exception as e:
        return {"sysml_check_tools": f"skip({e})"}


def seed_all(conn: sqlite3.Connection) -> dict:
    """统一种子编排：内置工具 → 系统管理 → HTTP 集成 → 技能包 → 智源旧注册 → 图数据库工具
    → SysML 校验工具+技能 → **能力统一注册处全量对齐（P0-a）**。

    main.py lifespan 只调用本函数（替代原先分散的 sysadmin_tools.seed 调用）。
    单项失败不阻断其余（容错），返回各源结果字典供日志审计。
    """
    results = {}
    results.update(seed_builtin(conn))
    results.update(seed_sysadmin(conn))
    results.update(seed_http_tools(conn))
    results.update(seed_skills(conn))
    results.update(seed_zhiyuan_legacy(conn))
    results.update(seed_graph_db_tools(conn))
    results.update(seed_sysml_check_tools(conn))
    # ── P0-a（2026-10-24）：capability_registry 全量对齐放在所有能力注册之后 ──
    # 顺序约束：必须先有源表行、后投影。reconcile 幂等，每次启动重跑无副作用。
    try:
        from core import capability_registry as _cr
        results.update({"capability_registry": _cr.reconcile_capability_registry(conn)})
        results.update({"capability_backfill": _cr.backfill_capability_ids(conn)})
    except Exception as e:
        results.update({"capability_registry": f"skip({e})"})
    # ── P0-a：告警规则预置（10+1 条，metric 白名单制，幂等按 name 判存在）──
    results.update({"alert_rules": seed_alert_rules(conn)})
    try:
        conn.commit()
    except Exception as e:                    # noqa: BLE001
        # ★ 2026-12-01（services 定向扫描 high）：commit 失败 = 本轮经 conn 做的
        #   所有写入（内置工具/系统管理/能力对账/告警规则）全部回滚。原实现
        #   `except: pass` 让返回的审计字典仍然报 ok —— 台账撒谎比失败更糟。
        #   不抛出（lifespan 不应因此起不来），但错误必须出现在结果里。
        import logging
        logging.getLogger(__name__).error("种子里程碑提交失败，本轮写入未落盘: %s", e)
        results["_commit_error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    return results


# ── P0-a 告警规则预置（2026-10-24，设计见 docs/P0-a-度量收口详细设计 §3.4）──
# 引擎是 metric 白名单制：规则行只是数据，metric 必须在
# core/alert_evaluator.GLOBAL_METRICS 且有供数，否则永不触发也永不报错
# （"假实现"同型缺陷）。门禁 verify_capability_registry 断言这条不变式。
_ALERT_RULES = [
    # (name, metric, operator, threshold, level, status)
    ("登录失败突增（1h≥5次）", "auth_login_failed_1h", ">=", 5, "warning", "active"),
    ("成本突增（今日超昨日同期3倍）", "cost_today_vs_yday", ">=", 3, "warning", "active"),
    ("LLM 延迟劣化（1h P95>30s）", "llm_p95_latency_1h", ">", 30000, "warning", "active"),
    ("审计链破损", "audit_chain_ok", "<", 1, "critical", "active"),
    ("BadCase 积压（open≥5）", "badcase_open_count", ">=", 5, "warning", "active"),
    ("身份拒绝/认证异常突增（1h≥20次）", "auth_failed_1h", ">=", 20, "warning", "active"),
    ("LLM 失败率突增（1h>5%）", "llm_fail_rate_1h", ">", 5, "warning", "active"),
    ("编排批次停滞（非终态>30min）", "orch_stale_runs", ">=", 1, "warning", "active"),
    ("HIL 确认队列积压（超24h>3）", "hil_pending_old24h", ">", 3, "warning", "active"),
    ("检索质量下滑（低质占比>40%/h，代理口径）", "rag_low_quality_rate_1h", ">", 40, "warning", "active"),
    # 代理口径尚未校准（confirmed 集误判率≈68%），建而 paused——在位不造噪音，
    # P0-b 意图评测落库后校准阈值再激活。
    ("意图误判上升（误判率>50%，代理口径，待校准）", "intent_mismatch_rate", ">", 50, "warning", "paused"),
    # ── P0-b（2026-10-25）生产回流 R12-R14 ──
    # R12 积压：pending≥20 告警。阈值与 online_eval 模块默认 backlog_alert=20
    #   同源（单源采样 batch=20/窗口 30 天，真库低置信单源 ~819 行 ⇒ 20 条
    #   积压即说明人工标注节奏跟不上采样节奏，回流管道堵了）。
    ("在线评测积压（待标注≥20）", "eval_backlog_pending", ">=", 20, "warning", "active"),
    # R13 回流停滞：7 日零转正。**规则行无法表达「且 backlog>0」组合条件** ⇒
    #   阈值设 0 + 算子 <（promoted_7d<0 永不成立）⇒ 恒不触发；实际判据由
    #   evolution_report 的 _act_online_eval 行动源承担（组合条件在代码里判），
    #   规则行在位只为「指标有人看、面板有显示」。这是 alert_rules  schema 的
    #   已知边界（无组合条件列），不硬造：宁可规则恒静默，也不制造假告警。
    ("在线评测回流停滞（7日零转正，组合判据见 evolution_report）", "eval_promoted_7d", "<", 0, "info", "active"),
    # R14 自动评覆盖率：可评样本中 auto_score 非 NULL 占比 <50% 告警。
    #   分母为 0 时供数发 None ⇒ 评估器跳过（空队列不是 0% 覆盖，不误报）。
    ("在线评测自动评覆盖不足（<50%）", "eval_auto_coverage", "<", 50, "warning", "active"),
]

# 存量规则修正（一次性，幂等按旧 name 匹配）：原"登录失败突增（1h≥3次）"
# 的 metric=auth_failed_1h 实际 99.8% 统计的是身份拒绝（auth_identity_reject
# 491 条 vs auth_login failed 1 条）⇒ 更名+调阈值，语义归位给新的
# auth_login_failed_1h（真·登录失败，R1）。
_ALERT_RULE_LEGACY_FIX = (
    "登录失败突增（1h≥3次）",           # 旧 name（匹配用）
    "身份拒绝/认证异常突增（1h≥20次）",  # 新 name
    20,                                  # 新阈值（原 3 太灵：38 条告警全它）
)


def seed_alert_rules(conn: sqlite3.Connection) -> dict:
    """P0-a：预置告警规则（10 条体系化 + 1 条存量口径修正；P0-b 起 +3 条回流）。幂等。"""
    try:
        old_name, new_name, new_th = _ALERT_RULE_LEGACY_FIX
        cur = conn.execute(
            "UPDATE alert_rules SET name=?, threshold=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE name=?", (new_name, new_th, old_name))
        fixed = cur.rowcount or 0
        added = 0
        for name, metric, op, th, level, status in _ALERT_RULES:
            exists = conn.execute("SELECT 1 FROM alert_rules WHERE name=?",
                                  (name,)).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO alert_rules (name, metric, operator, threshold, level, status) "
                "VALUES (?,?,?,?,?,?)", (name, metric, op, th, level, status))
            added += 1
        return {"fixed_legacy": fixed, "added": added, "total_defined": len(_ALERT_RULES)}
    except Exception as e:
        return {"error": str(e)[:200]}


if __name__ == "__main__":
    from database import get_db
    c = get_db()
    r = seed_all(c)
    c.close()
    for k, v in r.items():
        print(f"  {k}: {v}")
