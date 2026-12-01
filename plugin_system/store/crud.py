"""写路径：能力创建与清单更新（版本记录、依赖索引联动）。"""
import json
import logging

logger = logging.getLogger("mbse.plugin.store.crud")

from plugin_system.store.base import (
    EDITABLE_STATUSES,
    STATUS_LABELS,
    _ensure_plugin_dir,
    _is_owner,
    _now,
    is_market_admin,
)
from plugin_system.store.dependencies import _sync_deps_safe
from plugin_system.store.queries import get_plugin


def _refresh_registry_safe(conn, plugin_id):
    """P0-a（2026-10-24）：插件创建/更新后刷新 capability_registry 单行投影。
    失败绝不阻断业务（同 _sync_deps_safe 旁路原则）。"""
    try:
        from core import capability_registry as _cr
        _cr.refresh_registry_row(conn, "plugins", plugin_id)
    except Exception as e:
        # 投影失败不阻断业务，但不能静默：否则能力注册表的行与 plugins 事实源
        # 永久漂移，页面上看不到刚创建的插件却查不到原因。
        logger.warning("capability_registry 投影刷新失败 plugin=%s: %s", plugin_id, e)


def create_plugin(conn, normalized, user, scope="personal", status="draft"):
    """创建插件（manifest 已校验）。返回 (ok, plugin, error)。"""
    owned = not conn.in_transaction
    plugin_id = normalized["id"]
    if get_plugin(conn, plugin_id, include_removed=True):
        return False, None, f"插件 id 已存在: {plugin_id}"
    # 2026-11-29 OCR 审查（high）：原注释称「同一作者下 name 唯一（个人空间隔离）」，
    # 但实现一直是**全局唯一** —— get_plugin_by_name() 亦按 name 取首行、DB 无 UNIQUE。
    # 判据与注释打架时应以既有实现为准：改成按作者唯一会让按名查找产生歧义，
    # 属真回归。故修正注释与错误文案，使其与真实口径一致（全局唯一）。
    exist = conn.execute(
        "SELECT id FROM plugins WHERE name=? AND status!='removed'", (normalized["name"],)).fetchone()
    if exist:
        return False, None, f"插件 name 已被占用: {normalized['name']}（全平台唯一）"
    author_name = (user or {}).get("display_name") or (user or {}).get("username") or "未登录"
    author_id = (user or {}).get("id") or 0
    _ensure_plugin_dir(plugin_id)
    conn.execute(
        """INSERT INTO plugins
           (plugin_id, name, namespace, type, scope, status, current_version, manifest_json,
            author_id, author_name, icon, category, description)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (plugin_id, normalized["name"], "personal", normalized["type"], scope, status,
         normalized["version"], json.dumps(normalized, ensure_ascii=False),
         author_id, author_name, normalized.get("icon", ""), _category_of(normalized),
         normalized["description"]))
    conn.execute(
        """INSERT INTO plugin_versions (plugin_id, version, manifest_json, status)
           VALUES (?,?,?,?)""",
        (plugin_id, normalized["version"], json.dumps(normalized, ensure_ascii=False),
         "published" if status in ("published",) else "submitted"))
    if owned:
        conn.commit()
    _sync_deps_safe(conn, plugin_id, normalized)
    _refresh_registry_safe(conn, plugin_id)
    return True, get_plugin(conn, plugin_id), None


def _category_of(normalized):
    label = normalized.get("label") or {}
    cat = label.get("category", "")
    return cat or "未分类"


def update_plugin(conn, plugin_id, normalized, user):
    """更新清单（可编辑状态见 EDITABLE_STATUSES；版本号变化则新建版本记录）。

    2026-09-16 修复：
      ① 状态白名单从 (draft, rejected) 放宽到 EDITABLE_STATUSES，
         兑现"个人已发布可改"的原有承诺（此前 published 恒被拒，错误文案自相矛盾）。
      ② 补 store 层权限纵深防御：仅作者或管理员（router 层已有同样守卫）。
    """
    owned = not conn.in_transaction
    p = get_plugin(conn, plugin_id)
    if not p:
        return False, "插件不存在"
    # 2026-11-29 OCR 审查（medium）：normalized["id"] 与 URL plugin_id 不一致时，
    # 后续 UPDATE 按 plugin_id 落行但 manifest_json 里写的是另一个 id，
    # 两处事实源永久分裂。路由只传 URL 参数，不会自动校验，故在 store 层堵住。
    if normalized.get("id") and normalized["id"] != plugin_id:
        return False, f"manifest id 与插件 id 不一致：{normalized['id']} != {plugin_id}"
    # 2026-12-01 OCR P2：校验器不再信任请求体的 created_at，更新时从旧清单继承，
    # 否则每次 PUT 都把创建时间重写成"现在"，溯源时间线失真。
    try:
        _old_mf = json.loads(p["manifest_json"] or "{}")
        if _old_mf.get("created_at"):
            normalized["created_at"] = _old_mf["created_at"]
    except Exception:
        pass
    # 首道守卫：作者 / 系统管理员 / （public 时）市场管理员 —— 顺序很重要：
    # 市场管理员既非作者也未必满足 is_admin，须在 public 分支前放行，
    # 再由下方 public 专属检查决定其能否直改（作者/设计师在此被拒）。
    # 2026-12-01 OCR P2（security）：原内联比较 `user["id"] == p["author_id"]`
    # 在两边都是 0/缺失时会把「未登录/无主内置条目」判成作者 ⇒ 越权编辑。
    # _is_owner 要求两侧都非零，且保留 admin 判定。
    if not (user and (_is_owner(p, user)
                      or (p["scope"] == "public" and is_market_admin(user)))):
        return False, "仅作者或管理员可编辑该能力"
    if p["status"] not in EDITABLE_STATUSES:
        return False, (f"当前状态「{STATUS_LABELS.get(p['status'], p['status'])}」不允许编辑"
                       f"（审核中与已删除不可改）")
    # 2026-09-17（P1，市场治理收权）：已上架（public）能力的内容修改仅市场管理员可直改。
    # 此前作者可直改上架能力的 manifest —— 等于绕过审核向全市场推送新版本。
    # 作者合规路径：请市场管理员撤回上架（scope→personal）→ 正常编辑 →
    # 重新 apply_share 走上架审核。
    if p["scope"] == "public" and not is_market_admin(user):
        return False, ("已上架市场的能力内容修改需市场管理员操作（避免绕过审核向全市场推新版）；"
                       "请联系管理员撤回上架后修改，再重新申请上架审核")
    # 2026-11-29 OCR 审查（high）：create_plugin 有 name 唯一校验，update 却无 ——
    # 用户可建临时插件再改名撞上既有（含公共市场）插件，plugins.name 无 DB UNIQUE，
    # get_plugin_by_name() 取首行 ⇒ 永久歧义。用与 create 相同的全局口径补齐，
    # 但排除自身（否则自己改名成自己的当前名会被误判冲突）。
    new_name = normalized.get("name")
    if new_name and new_name != p["name"]:
        clash = conn.execute(
            "SELECT plugin_id FROM plugins WHERE name=? AND status!='removed' AND plugin_id<>?",
            (new_name, plugin_id)).fetchone()
        if clash:
            return False, f"插件 name 已被占用: {new_name}"
    old_v = p["current_version"]
    new_v = normalized["version"]
    # 版本只能增（同版本原地更新不产生新版本记录；版本号变更需 semver 更大或全新）
    if new_v != old_v:
        # 2026-11-29 OCR 审查（medium）：原只查「该版本没出现过」，不校验大小，
        # 于是 2.0.0 → 1.0.0 被接受，current_version 倒退、历史升序不变量被破坏。
        def _vtuple(v):
            try:
                return tuple(int(x) for x in str(v).split(".")[:3])
            except (TypeError, ValueError) as _e:
                # 2026-11-29（静默兜底账本 B1）：非 semver 的版本串在这里被当成
                # (0,) 参与比较 —— 结果可能是「版本号看着没变但被判更小」，
                # 而用户只看到「必须大于当前版本」，不知道是格式问题。
                logger.debug("版本串无法解析为数字段（按 (0,) 参与比较）: %r (%s)", v, _e)
                return (0,)
        if _vtuple(new_v) <= _vtuple(old_v):
            return False, f"新版本 {new_v} 必须大于当前版本 {old_v}（版本只增不减）"
        exist = conn.execute(
            "SELECT id FROM plugin_versions WHERE plugin_id=? AND version=?", (plugin_id, new_v)).fetchone()
        if exist:
            return False, f"版本 {new_v} 已存在（版本只增不删）"
        conn.execute(
            "INSERT INTO plugin_versions (plugin_id, version, manifest_json, status) VALUES (?,?,?,?)",
            (plugin_id, new_v, json.dumps(normalized, ensure_ascii=False),
             "published" if p["status"] in ("published",) else "submitted"))
    conn.execute(
        """UPDATE plugins SET name=?, type=?, manifest_json=?, current_version=?,
           icon=?, category=?, description=?, updated_at=?
           WHERE plugin_id=?""",
        (normalized["name"], normalized["type"], json.dumps(normalized, ensure_ascii=False),
         new_v, normalized.get("icon", ""), _category_of(normalized),
         normalized["description"], _now(), plugin_id))
    if owned:
        conn.commit()
    _sync_deps_safe(conn, plugin_id, normalized)
    _refresh_registry_safe(conn, plugin_id)
    return True, None
