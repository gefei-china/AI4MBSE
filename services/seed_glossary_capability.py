"""能力域词汇表种子（P2-3，2026-08-31 审计落地）：Skill/Tool/MCP/Plugin/Agent 术语归一。

⚠️ 2026-12-01（services 定向扫描 high）：本模块原先是**模块级副作用脚本** ——
import 即连 `sqlite3.connect("mbse.db")` 写库，而仓库根的兼容垫片
`seed_glossary_capability.py` 正是 `from services import ... as _impl` ⇒
任何 `import seed_glossary_capability`（含测试/工具）都会真的写一次库；且
`"mbse.db"` 是相对路径，写进的是**当前工作目录**，可能凭空造一个空库。
现改为：词表常量 + `seed(conn)` 纯逻辑 + `main(db_path)` 显式入口，
`__main__` 才执行；库路径默认取 `core.config` 的 database.path。
"""
import sqlite3

TERMS = [
    ("技能", "Skill", 2, "方法论包：skill.md 指令 + scripts + 工具白名单；Agent 按 triggers 触发注入"),
    ("Skill", "Skill", 2, "方法论包：skill.md 指令 + scripts + 工具白名单；Agent 按 triggers 触发注入"),
    ("工具", "Tool", 2, "原子能力：file_*/graph_*/sys_query_* 等，带 side_effect(读/写/破坏) 分级"),
    ("Tool", "Tool", 2, "原子能力：file_*/graph_*/sys_query_* 等，带 side_effect(读/写/破坏) 分级"),
    ("MCP", "MCP", 2, "外部连接：server.json 描述 base_url/transport/tools，streamable_http JSON-RPC"),
    ("MCP 服务器", "MCP", 2, "外部连接：server.json 描述 base_url/transport/tools，streamable_http JSON-RPC"),
    ("插件", "Plugin", 2, "市场分发单元：Plugin = Skill/MCP 统一抽象（type=skill|mcp|bundle），版本化+权限+审计"),
    ("Plugin", "Plugin", 2, "市场分发单元：Plugin = Skill/MCP 统一抽象（type=skill|mcp|bundle），版本化+权限+审计"),
    ("Agent", "Agent", 2, "编排者：绑定 Tool/Skill/MCP 三类能力，HIL L0-L2 分级，主/子团队两级"),
    ("能力中心", "能力中心", 2, "原「AI 设计工坊」：Agent / 技能 / 工具与 MCP / 插件市场 统一管理入口"),
    ("AI 设计工坊", "能力中心", 2, "原「AI 设计工坊」：Agent / 技能 / 工具与 MCP / 插件市场 统一管理入口"),
    ("插件库", "能力中心", 2, "旧导航名：现并入「能力中心」（Agent/技能/工具与MCP/插件市场）"),
    ("插件市场", "插件市场", 2, "公共市场（plugins 表 scope=public 单一事实源），支持审核/安装/置顶/审计"),
    ("技能包", "Skill 包", 2, "ZIP 技能包：skill.md + scripts/ + references/，白名单解析不自动执行"),
    ("草稿箱", "技能草稿箱", 2, "AI 自动沉淀(ai_deposit)/自改进(ai_improve) 技能草稿的审核入口"),
]

#: 兼容旧名（原先模块级就是 `terms`，外部若曾引用不至于断）
terms = TERMS


def seed(conn) -> int:
    """把能力域词条幂等写入给定连接，返回本次插入行数（不提交、不关连接）。"""
    cur = conn.executemany(
        "INSERT OR IGNORE INTO glossary (user_term, canonical_term, domain, intent, boost, "
        "description, kind, active, provenance) VALUES (?,?,?,?,?,?,?,?,?)",
        [(t[0], t[1], "能力中心", "能力导航", t[2], t[3], "sys", 1, "seed-capability-terms")
         for t in TERMS])
    return int(cur.rowcount or 0)


def main(db_path: str | None = None) -> int:
    """显式入口：打开库 → 种子 → 打印统计。未知库路径时才回退 `mbse.db`。"""
    if not db_path:
        try:
            from core.config import get as _cfg_get
            db_path = _cfg_get("database", "path")
        except Exception:
            db_path = "mbse.db"
    conn = sqlite3.connect(db_path)
    try:
        n = seed(conn)
        conn.commit()
        rows = conn.execute(
            "SELECT user_term, canonical_term FROM glossary WHERE domain='能力中心'").fetchall()
        print("能力域词条插入:", n, "条")
        print("现有能力域词条:", len(rows))
        return n
    finally:
        conn.close()


if __name__ == "__main__":
    main()
