"""legacy ↔ plugins 双向同步桥（P1，2026-09-16）

背景（为什么需要它）
------------------
本系统存在两套事实源，这是既有架构约束：
  - **运行时事实源**：旧表 `skills / tools / mcp_servers / agents / prompts`
    —— pipeline、registry、agent_repo 直接读它们，AI 能否调用取决于这些表
  - **管理事实源**：`plugins` 表
    —— 能力中心（市场 / 我安装的 / 审核 / 范围分配）全部基于它

两者原先只在「迁移时」建立过一次联系，运行期互不相通，导致：
  ① 能力中心「停用 / 下架 / 删除」→ 只改 plugins → **AI 照样调用**（安全隐患）
  ② 旧表单「新建能力」→ 只写旧表 → **能力中心看不到**（管理盲区）

本模块实现双向桥，映射键沿用迁移时写入的 `manifest.runtime.legacy_table / legacy_id`。

方向与语义
----------
  sync_from_legacy(conn, table, row_id)      旧表 → plugins   （业务操作后同步管理视图）
  sync_to_legacy(conn, plugin_id, available) plugins → 旧表    （管理动作同步为运行时可用性）

⚠️ 状态字段语义差异（踩过坑，务必区分）
  - `skills`      ：可用 = status='published' **且** enabled=1
  - `tools`       ：可用 = status='active'
  - `mcp_servers` ：可用 = **enabled=1**；其 `status` 是 *连接态*（online/offline），
                    由健康巡检维护，**绝不能被管理动作覆写**
  - `agents`      ：可用 = status='active'
  - `prompts`     ：可用 = status='published'

设计约束
--------
  - **同步失败绝不阻断主流程**：调用方一律 try/except 包裹（与 store._sync_deps_safe 同思路）
  - 不删除旧表数据；plugins 侧删除只做软删（status='removed'），保留审计
"""
import json
import logging
import re
import sqlite3
from datetime import datetime

logger = logging.getLogger("mbse.plugin.legacy_sync")

# 旧表 ↔ 能力类型
TABLE_KIND = {"skills": "skill", "tools": "tool", "mcp_servers": "mcp",
              "agents": "agent", "prompts": "prompt"}
KIND_TABLE = {v: k for k, v in TABLE_KIND.items()}

# capabilities 槽位
SLOT = {"skill": "skills", "tool": "tools", "mcp": "mcp",
        "agent": "agents", "prompt": "prompts"}

# 反向写回：表 → [(列, 可用值, 不可用值)]
#   不可用值为 None 表示**下架时不改该列**（保留原值，避免破坏发布记录）。
#
#   ⚠️ 各表「不可用」的取值以既有代码为准，不能臆造：
#      tools / agents 用 'disabled'（见 database/migrations/plugins.py 的 _migrate_tool_status
#      把 deprecated/inactive 统一为 disabled；agents.py 的 disable 路由亦写 'disabled'），
#      此前误写成 'inactive' 已修正。（原注释引用 migrations.py:1273，2026-09-18 S7-3 拆包后行号失效，改为符号引用）
#   mcp_servers 只动 enabled，不动 status（status 是连接态，由健康巡检维护）；
#   skills 的可用性是 status='published' 且 enabled=1 双条件 ——
#     上架时必须一并置 published（能力中心已发布它），下架时只关 enabled。
AVAILABILITY_WRITE = {
    "skills":      [("enabled", 1, 0), ("status", "published", None)],
    "tools":       [("status", "active", "disabled")],
    "mcp_servers": [("enabled", 1, 0)],
    "agents":      [("status", "active", "disabled")],
    "prompts":     [("status", "published", "disabled")],
}

# ── 覆盖面自检（2026-09-16）──────────────────────────────────────────
# 把「新增能力类型必须同步补映射」从文档约定变成代码断言。
# 背景：管理面(plugins) 与运行面(旧表) 分离，本模块是唯一的桥。历史上新增 tool/agent/prompt
# 类型时曾漏补映射，退化成「在能力中心管了、运行时却没生效」。此自检使任何新类型在未补
# TABLE_KIND / SLOT / AVAILABILITY_WRITE 时立刻暴露，而不是等上线后才发现。
#   用法：测试里断言 legacy_sync.self_check()["ok"]；排查时直接打印它。
_BUNDLE_EXEMPT = "bundle"     # 组合类型：由 skills + mcp 槽位承载，无独立旧表


def uncovered_types() -> list:
    """PLUGIN_TYPES 中尚未被旧表映射覆盖的类型（bundle 除外）。"""
    try:
        from plugin_system.manifest import PLUGIN_TYPES
    except Exception:
        return []
    bad = []
    for t in PLUGIN_TYPES:
        if t == _BUNDLE_EXEMPT:
            continue
        tbl = KIND_TABLE.get(t)          # 注意：AVAILABILITY_WRITE 以「旧表名」为键，不是 kind
        if not tbl or t not in SLOT or tbl not in AVAILABILITY_WRITE:
            bad.append(t)
    return bad


def self_check(strict: bool = False) -> dict:
    """同步桥覆盖面自检。strict=True 时对未覆盖类型抛异常（供测试/CI）。"""
    bad = uncovered_types()
    if bad and strict:
        raise AssertionError(
            "legacy_sync 未覆盖能力类型：%s —— 新增类型时必须同步补 TABLE_KIND / SLOT / "
            "AVAILABILITY_WRITE，否则能力中心对该类型的管理动作不会传递到运行时"
            % ", ".join(bad))
    return {"ok": not bad, "uncovered": bad,
            "kinds": sorted(KIND_TABLE),                    # 已覆盖的能力类型
            "tables": {v: k for k, v in sorted(KIND_TABLE.items())}}   # kind -> 旧表名

LOCAL_PREFIX = "com.mbse.local."      # 本地新建能力的 id 命名空间（区别于 legacy./mbse.personal.）
AUTHOR_NAME = "本地创建"
_RE_PATH_SAFE = re.compile(r"^[a-zA-Z0-9_./-]+$")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ────────────────────────── 工具 ──────────────────────────

#: 与「类型名」同名的 slug 是退化产物，不是有意义的标识（见 _slug 注释）
_DEGENERATE_SLUGS = {"skill", "tool", "mcp", "agent", "prompt"}


def _slug(name, rid, kind):
    """旧表名 → plugins.name（须匹配 ^[a-z][a-z0-9-]{0,63}$）。

    中文名 ASCII 化后会退化成空串，此时用 `<kind>-<id>` 兜底（与迁移脚本一致）。

    ★ 2026-10-30 补一条退化判据：**slug 恰好等于某个类型名**时同样兜底。
      实测：`智源MCP工具手册` → 去掉非 ASCII 只剩 `mcp`（长度 3，能过旧判据）
      ⇒ 生成的 plugin_id 是 `com.mbse.local.skill.mcp`、`plugins.name='mcp'`。
      后果不只是难看：能力中心卡片标题取 `plugins.name`，用户看到的是一张叫
      **「mcp」** 的卡片 —— 等于"这个技能在页面上不存在"（本轮实际投诉）。
      判据取「等于类型名」而不是「长度太短」：`mcp` 作为某个 MCP server 的 slug
      是合理的，作为 **skill** 的 slug 才是退化 —— 只有与自身 kind 同族才兜底。
    """
    s = re.sub(r"[^a-z0-9-]+", "-", str(name or "").lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    if len(s) < 3 or s in _DEGENERATE_SLUGS or not re.match(r"^[a-z]", s):
        s = "%s-%s" % (kind, rid)
    return s[:60]


def _semver(v):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(v or ""))
    if m:
        return "%s.%s.%s" % (m.group(1), m.group(2), m.group(3) or "0")
    return "1.0.0"


def _desc(kind, row):
    d = (row.get("description") or "").strip()
    if d:
        return d[:1024]
    nm = (row.get("name") or "").strip()
    if kind == "prompt":
        scen = (row.get("scenario") or "").strip()
        content = (row.get("content") or "").strip()
        return ("[%s] %s" % (scen or "通用", content[:120])).strip() or ("提示词：%s" % nm)
    if kind == "mcp":
        return "MCP 服务：%s（%s）" % (nm, row.get("endpoint") or "-")
    return "%s：%s" % ({"skill": "技能", "tool": "工具", "agent": "Agent"}.get(kind, "能力"), nm)


def _category(kind, row):
    c = (row.get("category") or "").strip()
    if c:
        return c
    if kind == "agent":
        return {"main": "编排 Agent", "sub": "专业 Agent"}.get(
            (row.get("agent_role") or "").strip(), "Agent")
    return {"skill": "自定义技能", "tool": "自定义工具", "mcp": "自定义 MCP",
            "prompt": "提示词模板"}.get(kind, "自定义")


def is_available(table, row):
    """旧表行在运行时是否可用（口径与各消费方 SQL 的 WHERE 严格一致）。"""
    if table == "skills":
        return str(row.get("status")) == "published" and int(row.get("enabled") or 0) == 1
    if table == "tools":
        return str(row.get("status")) == "active"
    if table == "mcp_servers":
        return int(row.get("enabled") or 0) == 1
    if table == "agents":
        return str(row.get("status")) == "active"
    if table == "prompts":
        return str(row.get("status")) == "published"
    return True


def derive_status(table, row):
    """旧表行 → plugins.status。**「未发布」绝不能被折叠成「已停用」**。

    ★ 2026-11-20 修（用户实测："新建的技能显示已停用、没有启用入口、却有停用按钮"）：
      旧实现是 `"published" if available else "disabled"` —— 把**未发布（draft）**与
      **发布后被停用（disabled）**压成同一个值。两者对用户是完全不同的下一步：
        · draft    → 下一步是「发布」（作者自己就能做，免审核）
        · disabled → 下一步是「恢复」（管理员/作者按 scope 决定，且它曾经是发布的）
      压平之后能力中心只能显示"已停用"，而 KPI 上的动作按钮取的是**安装启用态**
      （installed_enabled=True）⇒ 用户看到"已停用 + 停用按钮"、找不到任何"启用/发布"，
      陷入死胡同。状态与可执行动作必须**同源派生**，这是本次的判据。
    """
    if is_available(table, row):
        return "published"
    _st = str(row.get("status") or "").strip().lower()
    # 草稿族：旧表里可能是 draft / draft_revision（AI 沉淀的修订草稿）
    if _st in ("draft", "draft_revision"):
        return "draft"
    if _st == "rejected":
        return "rejected"
    return "disabled"


def _resolve_author(conn, row):
    """旧表 `owner`（用户名或显示名）→ (author_id, author_name)。

    ★ 2026-11-20：此前新建能力一律 `author_id=0`，导致 `plugin_dto.is_mine` 对**创建者本人**
      也恒为 False ⇒ can_edit / can_delete / can_publish_self 全灭，卡片上只剩「卸载」，
      用户看到的是"我自己建的东西，我什么都不能改"。归属必须落到真实用户。
      解析不到（历史数据 owner 为空 / 用户已删）时保持 0/「本地创建」，不编造归属。
    """
    who = str(row.get("owner") or "").strip()
    if not who:
        return 0, AUTHOR_NAME
    try:
        r = conn.execute(
            "SELECT id, COALESCE(NULLIF(display_name,''), username) AS nm FROM users "
            "WHERE username=? OR display_name=? LIMIT 1", (who, who)).fetchone()
    except Exception as e:
        # 2026-12-01 OCR P2：归属解析失败曾完全静默 —— 创建者看到"什么都不能改"
        # 却无从归因；保持 0/默认值的行为不变，但必须留 warning。
        logger.warning("owner 归属解析失败（按本地创建处理）owner=%r: %s", who, e)
        return 0, AUTHOR_NAME
    if not r:
        return 0, AUTHOR_NAME
    # 用下标而非列名：调用方 conn 的 row_factory 可能是 sqlite3.Row 也可能是 tuple，
    # 下标两种都成立（列名访问在 tuple 上会抛异常，被外层 except 吞掉 ⇒ 归属又丢了）。
    return int(r[0]), str(r[1] or who)


def find_plugin_by_legacy(conn, table, row_id, include_removed=False):
    """按 runtime.legacy_table / legacy_id 反查 plugins.plugin_id。

    2026-11-29 OCR 审查（high）：默认仍跳过 removed（保持既有调用语义），
    但 upsert 重建路径须 include_removed=True 才能复活旧行；否则 _unique_name
    也跳过 removed ⇒ 生成相同 plugin_id ⇒ INSERT 撞 UNIQUE，被 safe 包装吞掉，
    该能力永久无法在能力中心重新出现。
    """
    sql = "SELECT plugin_id, manifest_json FROM plugins"
    if not include_removed:
        sql += " WHERE status!='removed'"
    cur = conn.execute(sql)
    for r in cur.fetchall():
        # 兼容 sqlite3.Row / tuple / dict 三种 row_factory（调用方各有一种）。
        pid = r["plugin_id"] if hasattr(r, "keys") else r[0]
        mf = r["manifest_json"] if hasattr(r, "keys") else r[1]
        try:
            rt = (json.loads(mf or "{}").get("runtime") or {})
        except Exception:
            continue
        if rt.get("legacy_table") == table and str(rt.get("legacy_id")) == str(row_id):
            return pid
    return ""


def build_manifest(kind, row, table, row_id):
    """旧表行 → 合法 manifest（与迁移脚本同构，id/name 用本地命名空间）。"""
    name = (row.get("name") or "").strip()
    slug = _slug(name, row_id, kind)
    caps = {v: [] for v in SLOT.values()}
    if kind == "skill":
        caps["skills"] = [{"path": "SKILL.md"}]
    elif kind == "tool":
        caps["tools"] = [{"name": name}]        # tool 必须声明运行时工具名（P0 校验要求）
    elif kind == "mcp":
        caps["mcp"] = [{"server": "server.json"}]
    elif kind == "agent":
        caps["agents"] = [{"name": name}]
    elif kind == "prompt":
        caps["prompts"] = [{"name": name}]
    return {
        "id": LOCAL_PREFIX + kind + "." + slug,
        "name": slug,
        "label": {"zh_CN": name, "en_US": slug, "category": _category(kind, row)},
        "description": _desc(kind, row),
        "version": _semver(row.get("version")),
        "type": kind,
        "author": {"name": AUTHOR_NAME},
        "icon": "",
        "license": "Proprietary",
        "capabilities": caps,
        "dependencies": {},
        "permissions": {"tools": [], "models": {"enabled": kind == "agent", "llm": kind == "agent"},
                        "storage": {"enabled": False}, "network": {"domains": []}},
        "runtime": {"legacy_table": table, "legacy_id": row_id},
        "resource": {},
    }


def _unique_name(conn, base, row_id, kind):
    """确保 plugins.name 唯一（DB 与应用层都要求）。冲突时加 id 后缀。"""
    # 2026-12-01 OCR P2：真实唯一键是 plugin_id（plugins 表 UNIQUE），
    # 且软删行仍占用它；原实现只看 active name ⇒ 同名 slug 被 removed 行占住时
    # INSERT 撞 UNIQUE，被 safe 包装吞掉，能力永久无法重新出现。
    def _free(c):
        pid = LOCAL_PREFIX + str(kind) + "." + c
        return (not conn.execute("SELECT 1 FROM plugins WHERE plugin_id=?", (pid,)).fetchone()
                and not conn.execute("SELECT 1 FROM plugins WHERE name=? AND status!='removed'",
                                     (c,)).fetchone())

    if _free(base):
        return base
    # 名称契约上限 64；_slug 已截到 60，追加后缀必须**先为后缀预留空间**再截 base，
    # 否则生成 65+ 字符 ⇒ validate_manifest 拒绝，同步静默失败。
    suffix = "-%s" % row_id
    if len(suffix) > 20:
        suffix = suffix[:20]
    stem = base[:max(1, 64 - len(suffix))]
    cand = stem + suffix
    if _free(cand):
        return cand
    i = 2
    while True:
        sfx2 = "%s-%d" % (suffix, i)
        cand = base[:max(1, 64 - len(sfx2))] + sfx2
        if _free(cand):
            return cand
        i += 1


# ────────────────────────── 方向 A：旧表 → plugins ──────────────────────────

def sync_from_legacy(conn, table, row_id):
    """旧表行 upsert 到 plugins（供旧表单 CRUD 后调用）。返回 (ok, 说明)。"""
    kind = TABLE_KIND.get(table)
    if not kind:
        return False, "不支持的表: %s" % table
    row = conn.execute("SELECT * FROM %s WHERE id=?" % table, (row_id,)).fetchone()
    pid = find_plugin_by_legacy(conn, table, row_id, include_removed=True)

    # 旧表行已删除 → plugins 侧软删，保持两侧一致
    if row is None:
        if pid:
            conn.execute("UPDATE plugins SET status='removed', updated_at=? WHERE plugin_id=?",
                         (_now(), pid))
            return True, "旧表行不存在，已同步软删 plugins"
        return False, "旧表行不存在"
    d = dict(row)

    available = is_available(table, d)
    status = derive_status(table, d)      # 不用 available 二元折叠，见 derive_status 注释
    scope = "public" if str(d.get("scope") or "").lower() == "public" else "personal"
    desc = _desc(kind, d)
    cat = _category(kind, d)

    if pid:
        # 更新：同步可读字段（name 不变，避免破坏引用）
        mf_row = conn.execute("SELECT manifest_json FROM plugins WHERE plugin_id=?", (pid,)).fetchone()
        mf = json.loads((mf_row["manifest_json"] if mf_row else "") or "{}")
        mf["description"] = desc
        mf.setdefault("label", {})
        mf["label"]["zh_CN"] = (d.get("name") or "").strip() or mf["label"].get("zh_CN", "")
        mf["label"]["category"] = cat
        mf["version"] = _semver(d.get("version"))
        if kind == "agent":
            role = (d.get("agent_role") or "").strip()
            if role in ("main", "sub"):
                mf["agent_role"] = role
        rt = mf.setdefault("runtime", {})
        rt["legacy_table"] = table
        rt["legacy_id"] = row_id
        # 2026-11-29 OCR 审查（medium）：原更新路径推进 current_version 却不插
        # plugin_versions 行 ⇒ 版本历史断链，回滚/审计按版本取 manifest 时缺行。
        # 与 crud.update_plugin 同口径：版本号变了就补一条版本记录（幂等）。
        _new_ver = mf["version"]
        try:
            _has_ver = conn.execute(
                "SELECT 1 FROM plugin_versions WHERE plugin_id=? AND version=?",
                (pid, _new_ver)).fetchone()
            if not _has_ver:
                conn.execute(
                    "INSERT INTO plugin_versions (plugin_id, version, manifest_json, status) "
                    "VALUES (?,?,?,?)",
                    (pid, _new_ver, json.dumps(mf, ensure_ascii=False),
                     "published" if status == "published" else "submitted"))
        except Exception as _e:                          # noqa: BLE001
            # 2026-11-29（静默兜底账本 B2）：「同步桥不阻断主流程」是既有纪律，
            # 但连一行日志都没有 ⇒ 版本记录（plugin_versions）漏写时，
            # 表现是「历史版本页少了一条」，谁也想不到是这里吞掉的。
            logger.warning("版本记录写入失败（同步桥降级，主流程继续）: %s", _e)
        conn.execute(
            "UPDATE plugins SET description=?, category=?, status=?, scope=?, current_version=?, "
            "manifest_json=?, updated_at=? WHERE plugin_id=?",
            (desc, cat, status, scope, _new_ver,
             json.dumps(mf, ensure_ascii=False), _now(), pid))
        # ★ 2026-11-20：历史行 author_id=0（本地创建时未记归属）→ 现在能解析到 owner 就回填。
        #   只回填 0/空，**不覆盖已有归属**（可能是管理员代建、或已转移）。
        try:
            _aid, _anm = _resolve_author(conn, d)
            if _aid > 0:
                conn.execute(
                    "UPDATE plugins SET author_id=?, author_name=? WHERE plugin_id=? "
                    "AND (author_id IS NULL OR author_id=0)", (_aid, _anm, pid))
        except Exception as e:
            logger.warning("归属回填失败（同步桥降级，主流程继续）plugin=%s: %s", pid, e)
        return True, "已更新 %s" % pid

    # 新建：构造合法 manifest 并入库
    mf = build_manifest(kind, d, table, row_id)
    mf["name"] = _unique_name(conn, mf["name"], row_id, kind)
    mf["id"] = LOCAL_PREFIX + kind + "." + mf["name"]
    if kind == "agent":
        role = (d.get("agent_role") or "").strip()
        if role in ("main", "sub"):
            mf["agent_role"] = role
    # 复用契约层校验（非法则不同步，避免脏数据进管理视图）
    try:
        from plugin_system.manifest import validate_manifest
        okv, errs, normalized = validate_manifest(mf)
        if not okv:
            return False, "manifest 校验失败: " + "; ".join(errs)
    except Exception as e:
        return False, "校验异常: %s" % e

    _aid, _anm = _resolve_author(conn, d)
    # 2026-12-01 OCR P2：三笔写入（plugins / plugin_versions / plugin_installs）此前
    # 各自独立，第二或第三笔失败会留下「有能力卡但没版本/没安装行」的半套数据，
    # 且 sync_from_legacy_safe 只把异常转成 False，不回滚第一笔。用 SAVEPOINT
    # 整体包裹（不 commit，尊重调用方事务），失败即回到进入本函数前的状态。
    _sp = "sp_legacy_sync_create"
    conn.execute("SAVEPOINT %s" % _sp)
    try:
        conn.execute(
            """INSERT INTO plugins (plugin_id, name, namespace, type, scope, status, current_version,
               manifest_json, author_id, author_name, icon, category, description)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (normalized["id"], normalized["name"], "personal", normalized["type"], scope, status,
             normalized["version"], json.dumps(normalized, ensure_ascii=False),
             _aid, _anm, normalized.get("icon", ""), cat, desc))
        conn.execute(
            "INSERT INTO plugin_versions (plugin_id, version, manifest_json, status) VALUES (?,?,?,?)",
            (normalized["id"], normalized["version"],
             json.dumps(normalized, ensure_ascii=False), "published" if available else "submitted"))
        # 写一条系统级安装记录（user_id=0）：与 55 条内置能力的处理一致，
        # 使 list_mine 的 `EXISTS(... user_id IN (?,0))` 命中 ——
        # 否则本地新建的能力 author_id=0 不属于任何人、scope=personal 又不进市场，
        # 会在能力中心「市场」和「我安装的」两个区都看不到（管理盲区）。
        conn.execute(
            "INSERT OR IGNORE INTO plugin_installs (user_id, plugin_id, version, enabled) "
            "VALUES (0,?,?,1)",
            (normalized["id"], normalized["version"]))
        conn.execute("RELEASE %s" % _sp)
    except Exception:
        conn.execute("ROLLBACK TO %s" % _sp)
        conn.execute("RELEASE %s" % _sp)
        raise
    return True, "已创建 %s" % normalized["id"]


# ────────────────────────── 方向 B：plugins → 旧表 ──────────────────────────

def sync_to_legacy(conn, plugin_id, available):
    """把 plugins 的可用性写回旧表（供能力中心启停/下架/删除后调用）。

    只动「可用性开关」，不碰旧表的业务字段（名称/正文/绑定关系）。
    无 legacy 映射的插件（纯插件能力）直接跳过 —— 不具备写回目标。
    """
    row = conn.execute("SELECT manifest_json FROM plugins WHERE plugin_id=?", (plugin_id,)).fetchone()
    if not row:
        return False, "插件不存在"
    try:
        # row_factory 不保证是 sqlite3.Row：tuple 工厂下 row["manifest_json"]
        # 会 TypeError，而该读取位于 try 之外 ⇒ 整个同步桥抛 500。
        mf = row["manifest_json"] if hasattr(row, "keys") else row[0]
        rt = (json.loads(mf or "{}").get("runtime") or {})
    except Exception:
        rt = {}
    table, lid = rt.get("legacy_table"), rt.get("legacy_id")
    if not table or not lid:
        return False, "无 legacy 映射，跳过"
    pairs = AVAILABILITY_WRITE.get(table)
    if not pairs:
        return False, "不支持的表: %s" % table
    sets, params = [], []
    for col, on_v, off_v in pairs:
        if available:
            sets.append("%s=?" % col)
            params.append(on_v)
        elif off_v is not None:       # 下架且该列需要改；off_v=None 表示保留原值
            sets.append("%s=?" % col)
            params.append(off_v)
    if not sets:
        return False, "无需要写入的列"
    params.append(lid)
    cur = conn.execute("UPDATE %s SET %s WHERE id=?" % (table, ", ".join(sets)), params)
    if not cur.rowcount:
        return False, "旧表记录不存在: %s:%s" % (table, lid)
    return True, "已写回 %s:%s available=%s" % (table, lid, available)


# ────────────────────────── 安全包装（供调用方使用）──────────────────────────

def sync_from_legacy_safe(conn, table, row_id):
    """外层包装：任何异常都吞掉，绝不阻断主业务流程。"""
    try:
        return sync_from_legacy(conn, table, row_id)
    except Exception as e:
        return False, "sync_from_legacy 异常: %s" % e


def sync_to_legacy_safe(conn, plugin_id, available):
    try:
        return sync_to_legacy(conn, plugin_id, available)
    except Exception as e:
        return False, "sync_to_legacy 异常: %s" % e
