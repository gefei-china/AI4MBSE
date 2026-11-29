# -*- coding: utf-8 -*-
"""AI 记忆管理仓储（2026-10-02）：agent_memory 的用户侧列表 + 删除。

## 为什么要有它（产品口径）
`agent_memory` 已积累上百条（preference / fact / experience…），三层 tier（core/recall/archival）
**真在用**（实测 58% 被访问过、单条最高 133 次），但**用户完全不可见、不可删除** ——
对齐标杆产品（ChatGPT「设置 → 个性化 → 记忆」、Claude「展示可编辑的记忆摘要」）的合规与信任
落点缺失。本模块提供「看得见 + 删得掉」的最小能力，不改动召回/注入链路。

## 两条删除语义（**刻意区分，别合并**）
- `hard_delete(id)` = 用户行使「被遗忘权」→ **真删**（`DELETE`），不可恢复。
- `soft_delete(id)` = 交给遗忘引擎的软删（`forgotten=1`，检索跳过、可 `restore`）。
处置纪律：**用户主动点删除 → 走 hard_delete**（合规语义：用户要求删除即真删）；
自动/渐进式淘汰 → 走 `soft_delete`（即 `MemoryService.forget` 的既有行为）。

## ⚠️ 老库/夹具降级（**别写死列名**）
`agent_memory` 的多数列（source / relevance / activation / access_count / forgotten / tier…）
是 `database/migrations/columns.py` **迁移补的**，老库或测试夹具可能只有最小基表。
本模块因此**按实际存在的列动态拼 SQL**，缺列时走等价降级（缺 forgotten = 全部存活；
缺 tier = 按 P1-18 规则推断展示值）。硬列列名会让老库直接 `no such column` 崩掉 —— 实测踩过。

## ⚠️ 当前无用户维度隔离（已知缺口，登记在案）
`agent_memory` 按 `agent_id`（'design'/'impact'/…）归属，**没有 user 列**（实测 `scope_type`
仅 `''` / `'project'`）。故本模块列的是**全局记忆**。多用户部署前必须补 user 维度，
否则 A 用户能看到并删除 B 用户的记忆。见 `docs/上下文-记忆-意图识别-能力评估-20261002.md` §4。
"""
import json

# 用户可见的 tier 语义（与 P1-18 分层一致）
TIER_LABELS = {
    "core": "常驻（偏好类，每轮注入）",
    "recall": "按需召回（与当前问题相关才注入）",
    "archival": "已归档（软删，检索跳过）",
}
TIER_ORDER = ("core", "recall", "archival")

# 列表/导出**希望**返回的列（按实际存在性取交集，缺列不报错）
_LIST_COLS = ("id", "agent_id", "mem_type", "content", "created_at", "source", "relevance",
              "activation", "access_count", "last_accessed_at", "forgotten", "mem_topic",
              "scope_type", "scope_id", "verify_state", "embed_version")


class MemoryAdminRepo:
    def __init__(self, conn):
        self.conn = conn

    # ── 内部：列存在性（老库/夹具缺列时降级，零行为漂移）──
    def _cols(self) -> set:
        try:
            return {r[1] for r in self.conn.execute("PRAGMA table_info(agent_memory)")}
        except Exception:
            return set()

    def _sel_cols(self, cols: set) -> str:
        """按实际存在的列拼 SELECT 列表（缺列不报错；至少给 id）。"""
        sel = [c for c in _LIST_COLS if c in cols]
        if "tier" in cols:
            sel.append("tier")
        return ", ".join(sel) if sel else "id"

    # ── D2-b：admin 判定（**口径必须与 core/deps.require_permission 一致**）──
    @staticmethod
    def _is_admin(viewer) -> bool:
        """admin 域权限列表**非空**才算超级用户。

        ⚠️ 与 `core/deps.py:207` 完全同口径：**空列表不算管理员**——
        种子数据里所有角色都带 `"admin"` 键（设计师/知识工程师都是 `[]`），
        若把空列表当管理员，所有人都会看到全量记忆。
        """
        try:
            return bool((viewer.get("permissions") or {}).get("admin"))
        except Exception:
            return False

    @classmethod
    def _viewer_clause(cls, viewer, cols: set):
        """身份过滤子句 → (sql, params)。admin 全量；匿名只给非 user 记忆。"""
        if "scope_type" not in cols or cls._is_admin(viewer):
            return "", []
        if viewer is None:
            # ⚠️ 匿名（`auth.mode` 未强制登录时 `current_user` 返回 None）**不能**放行全量。
            #   历史写法把 viewer is None 与 admin 并列返回 ("", []) ⇒ 不登录就能
            #   列表/导出全部记忆，包括 scope_type='user' 的他人私有记忆。
            #   这里收紧成"只看公共"，与下方"无用户名 → 只看公共"同口径。
            return "(COALESCE(scope_type,'')<>'user')", []
        uid = str((viewer.get("username") or viewer.get("display_name") or "")).strip()
        if not uid:
            return "(COALESCE(scope_type,'')<>'user')", []   # 匿名/无用户名 → 只看公共
        return "(scope_type<>'user' OR scope_id=?)", [uid]

    @classmethod
    def _can_touch(cls, row, viewer) -> bool:
        """能否对该行做写操作（删/归档/恢复）。

        与 `_viewer_clause` 同口径：admin 全量；普通用户**只能动自己的 user 记忆**，
        公共记忆（project/global/空 scope）人人可动 —— 领域经验本就该共享。

        ⚠️ 2026-10-07：真实库`scope_type='user'` **0 条** ⇒ 当前恒返回 True
        （本仓还没启用按人记忆）。**这不是"隔离已生效"的证据**，
        而是「一旦启用 user 作用域，这道门就自动生效」的前置守卫。
        """
        if row is None:
            return False
        if cls._is_admin(viewer):
            return True
        try:
            st = str(row["scope_type"] or "")
            sid = str(row["scope_id"] or "")
            if st != "user":
                return True                        # 公共记忆：共享
            uid = str((viewer or {}).get("username")
                      or (viewer or {}).get("display_name") or "").strip()
            return bool(uid) and sid == uid
        except Exception:
            return False                          # 取不到字段 → 保守拒绝（不误删）

    # ── 查询 ──
    def list(self, agent_id=None, tier=None, mem_type=None, q=None,
             scope_type=None, verify_state=None,
             include_forgotten=0, limit=200, offset=0, viewer=None) -> dict:
        """分页列表 + 统计。`include_forgotten=0`（默认）只看存活记忆。

        `viewer`（D2-b2026-10-07）：**已认证用户**。非None 时按身份过滤：
        - admin（`permissions['admin']` 非空）→ 不加过滤（运维需看全量）；
        - 普通用户 → `user_scope_id` 为空时**看全部公共记忆**（本仓当前 0 条
          user 作用域，且经验类本应全局共享）；非空时**只看他自己的 user 记忆**。
        ⚠️ **服务端强制**：`viewer` 由路由从 `Depends(current_user)` 取得，
        **不接受前端传参**——否则改个 URL 就能看别人的记忆。
        """
        cols = self._cols()
        has_tier, has_fg = "tier" in cols, "forgotten" in cols
        where, args = [], []
        if not include_forgotten and has_fg:      # 无 forgotten 列 = 全部存活，不加条件
            where.append("forgotten=0")
        # D2-b：身份过滤（admin 跳过；口径见 _viewer_clause）
        _vc, _va = self._viewer_clause(viewer, cols)
        if _vc:
            where.append(_vc)
            args.extend(_va)
        if agent_id and "agent_id" in cols:
            where.append("agent_id=?")
            args.append(agent_id)
        if tier and has_tier:
            where.append("tier=?")
            args.append(tier)
        if mem_type and "mem_type" in cols:
            where.append("mem_type=?")
            args.append(mem_type)
        if scope_type and "scope_type" in cols:
            if scope_type == "__global__":
                # 前端「全局（无作用域）」：必须真正过滤空作用域。
                # ⚠️ 曾经把它改写成 "" 再走 `if scope_type` ⇒ 空值跳过过滤 ⇒ 变成「全部」。
                where.append("COALESCE(scope_type,'')=''")
            else:
                where.append("scope_type=?")
                args.append(scope_type)
        if verify_state and "verify_state" in cols:
            where.append("COALESCE(verify_state,'unverifiable')=?")
            args.append(verify_state)
        if q and "content" in cols:
            where.append("content LIKE ?")
            args.append("%" + q + "%")
        w = ("WHERE " + " AND ".join(where)) if where else ""

        total = self.conn.execute(
            "SELECT COUNT(*) FROM agent_memory " + w, args).fetchone()[0]
        # 排序：偏好/事实类优先（对用户最有意义），再按激活度与新近（缺列则逐项退让）
        order = []
        if "mem_type" in cols:
            order.append("CASE mem_type WHEN 'preference' THEN 0 WHEN 'fact' THEN 1 ELSE 2 END")
        if "activation" in cols:
            order.append("activation DESC")
        order.append("id DESC")
        rows = self.conn.execute(
            "SELECT " + self._sel_cols(cols) + " FROM agent_memory " + w
            + " ORDER BY " + ", ".join(order) + " LIMIT ? OFFSET ?",
            args + [limit, offset]).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d.setdefault("mem_type", "")
            if not has_tier:
                # 缺列时按 P1-18 的分层规则**推断**展示值（不写库）：preference→core，
                # 已遗忘→archival，其余→recall
                d["tier"] = ("core" if d.get("mem_type") == "preference"
                             else ("archival" if d.get("forgotten") else "recall"))
            d["tier_label"] = TIER_LABELS.get(d.get("tier") or "", "")
            items.append(d)
        return {"items": items, "total": total, "limit": limit, "offset": offset,
                "stats": self.stats()}

    def stats(self) -> dict:
        """总览计数 + 分布。逐列降级：缺 forgotten=全部存活；缺 tier 用 SQL 推断；缺 access_count 则 None。"""
        cols = self._cols()
        has_tier, has_fg, has_ac = "tier" in cols, "forgotten" in cols, "access_count" in cols
        one = lambda sql: self.conn.execute(sql).fetchone()[0]
        total = one("SELECT COUNT(*) FROM agent_memory")
        alive = one("SELECT COUNT(*) FROM agent_memory WHERE forgotten=0") if has_fg else total

        def _grp(expr, extra_where=""):
            return {r[0]: r[1] for r in self.conn.execute(
                "SELECT " + expr + " t, COUNT(*) FROM agent_memory WHERE 1=1" + extra_where
                + " GROUP BY t")}

        alive_where = " AND forgotten=0" if has_fg else ""
        tier_expr = ("COALESCE(tier,'')" if has_tier
                     else "CASE WHEN mem_type='preference' THEN 'core' "
                          "WHEN forgotten=1 THEN 'archival' ELSE 'recall' END")
        return {
            "total": total,
            "alive": alive,
            "forgotten": total - alive,
            "by_tier": _grp(tier_expr, alive_where) if ("mem_type" in cols or has_tier) else {},
            "by_agent": _grp("agent_id", alive_where) if "agent_id" in cols else {},
            "by_mem_type": _grp("mem_type", alive_where) if "mem_type" in cols else {},
            # by_scope_type 已移除：全仓无消费方（作用域下拉是前端写死的），
            # 每次 /api/memory/list 都白跑一次 GROUP BY。要恢复计数时再加回并接到下拉。
            "by_verify_state": (_grp("COALESCE(verify_state,'unverifiable')", alive_where)
                                if "verify_state" in cols else {}),
            # 缺列时给 None（而不是 0）——「数据不足不许报 0」是本仓既定纪律
            "accessed": (one("SELECT COUNT(*) FROM agent_memory WHERE access_count>0"
                             + alive_where) if has_ac else None),
        }

    def get(self, mid: int):
        try:
            r = self.conn.execute("SELECT * FROM agent_memory WHERE id=?", (mid,)).fetchone()
            return dict(r) if r else None
        except Exception:
            return None

    # ── 写入（三种删除/恢复语义）──
    def hard_delete(self, mid: int) -> bool:
        """用户行使被遗忘权：**真删**。返回是否确有删除。"""
        cur = self.conn.execute("DELETE FROM agent_memory WHERE id=?", (mid,))
        self.conn.commit()
        return cur.rowcount > 0

    def soft_delete(self, mid: int) -> bool:
        """软删（forgotten=1）：检索跳过、可 restore。与遗忘引擎同语义。"""
        if "forgotten" not in self._cols():
            return False        # 无该列 → 不支持软删（老库），不静默假装成功
        cur = self.conn.execute(
            "UPDATE agent_memory SET forgotten=1 WHERE id=? AND forgotten=0", (mid,))
        self.conn.commit()
        return cur.rowcount > 0

    def restore(self, mid: int) -> bool:
        """恢复软删记忆。"""
        if "forgotten" not in self._cols():
            return False
        cur = self.conn.execute(
            "UPDATE agent_memory SET forgotten=0 WHERE id=? AND forgotten=1", (mid,))
        self.conn.commit()
        return cur.rowcount > 0

    # ── 批量编辑（前端「AI 记忆」面板）────────────────────────────────────
    _EDITABLE = {
        "content": str, "agent_id": str, "mem_type": str, "tier": str,
        "scope_type": str, "scope_id": str, "mem_topic": str,
        "relevance": float, "activation": float, "verify_state": str,
        "evidence_ref": str, "evidence_note": str, "forgotten": int,
    }

    def batch_update(self, ids, updates, viewer=None) -> dict:
        """按白名单批量编辑记忆；逐条按人过滤，绝不执行越权行。"""
        cols = self._cols()
        casts = []
        for k, v in (updates or {}).items():
            if k not in self._EDITABLE or k not in cols or v is None:
                continue
            if k == "tier" and str(v) not in ("core", "recall", "archival"):
                return {"error": "tier 只能是 core/recall/archival"}
            if k == "verify_state" and str(v) not in (
                    "verified", "needs_review", "unverifiable", "contradicted"):
                return {"error": "verify_state 取值非法"}
            if k == "forgotten":
                # 先转再判：非数字要落到 400「取值无效」，不能抛 ValueError 变 500
                try:
                    if int(v) not in (0, 1):
                        return {"error": "forgotten 只能是 0/1"}
                except (TypeError, ValueError, OverflowError):
                    return {"error": "forgotten 取值无效"}
            try:
                val = self._EDITABLE[k](v)
            except (TypeError, ValueError):
                return {"error": "字段 %s 取值无效" % k}
            casts.append((k, val))
        if not casts:
            return {"error": "没有可编辑的字段（或字段在当前库不存在）"}
        upd = dict(casts)
        sets, args = [], []
        for k, val in casts:
            sets.append("%s=?" % k)
            args.append(val)
            # 正文变了 ⇒ 旧向量失效，清空后由检索侧重建
            if k == "content":
                if "embedding" in cols:
                    sets.append("embedding=NULL")
                if "embed_version" in cols:
                    sets.append("embed_version=''")
        ids = [int(x) for x in (ids or [])]
        if not ids:
            return {"updated": 0, "skipped": [], "ids": [], "fields": [k for k, _ in casts]}
        sql = "UPDATE agent_memory SET " + ", ".join(sets) + " WHERE id=?"
        # 一次取回全部目标行（原来逐条 self.get ⇒ N 次 SELECT + N 次 UPDATE）
        _ph = ",".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT * FROM agent_memory WHERE id IN (" + _ph + ")", ids).fetchall()
        by_id = {r["id"]: dict(r) for r in rows}
        touched, skipped, rejected = [], [], []
        for mid in ids:
            row = by_id.get(mid)
            if not row or not self._can_touch(row, viewer):
                skipped.append(mid)
                continue
            # scope_id 未显式给出时，回落到该行现值再判断配对
            st = str(upd.get("scope_type", row.get("scope_type") or "") or "").strip()
            sid = str(upd.get("scope_id", row.get("scope_id") or "") or "").strip()
            if st == "user" and not sid:
                rejected.append(mid)
                continue
            touched.append(mid)
        if rejected:
            return {"error": "有 %d 条记录会成为「用户级但无作用域 ID」，已整批取消；请同时指定 scope_id"
                             % len(rejected), "rejected": rejected}
        if touched:
            self.conn.executemany(sql, [args + [mid] for mid in touched])
        self.conn.commit()
        return {"updated": len(touched), "skipped": skipped, "ids": touched,
                "fields": [k for k, _ in casts]}

    def batch_hard_delete(self, ids, viewer=None) -> dict:
        """批量真删：一次查权限、一次删。等价于逐条 hard_delete，但只发 2 条 SQL。

        权限口径与单条删除一致（`_can_touch`）：无权或不存在的 id 进 skipped，不静默删。
        """
        ids = [int(x) for x in (ids or [])]
        if not ids:
            return {"deleted": 0, "skipped": [], "ids": []}
        _ph = ",".join("?" * len(ids))
        rows = self.conn.execute(
            "SELECT * FROM agent_memory WHERE id IN (" + _ph + ")", ids).fetchall()
        by_id = {r["id"]: dict(r) for r in rows}
        allowed, skipped = [], []
        for mid in ids:
            row = by_id.get(mid)
            if not row or not self._can_touch(row, viewer):
                skipped.append(mid)
                continue
            allowed.append(mid)
        if allowed:
            _aph = ",".join("?" * len(allowed))
            self.conn.execute("DELETE FROM agent_memory WHERE id IN (" + _aph + ")", allowed)
            self.conn.commit()
        return {"deleted": len(allowed), "skipped": skipped, "ids": allowed}

    def hard_delete_forgotten(self, viewer=None) -> int:
        """清除全部已软删（forgotten=1）记忆，返回条数。用于「清空已归档」。

        ⚠️ 破坏性全库操作，**仓储层自己也判一次 admin**：路由层那道的检查
        在新增调用方时极易漏掉（本仓已多次出现"路由检了、别的入口没检"）。
        `viewer=None` 保留给既有内部/运维调用（不新增调用方时应显式传身份）。
        """
        if viewer is not None and not self._is_admin(viewer):
            raise PermissionError("清除已归档记忆仅限管理员")
        if "forgotten" not in self._cols():
            return 0
        cur = self.conn.execute("DELETE FROM agent_memory WHERE forgotten=1")
        self.conn.commit()
        return cur.rowcount

    # ── 导出（用户数据可携带，合规配套）──
    def export_all(self, agent_id=None, viewer=None) -> list:
        """导出记忆 JSON。**D2-b：`viewer` 必传**（非 admin 只导出自己的 user 记忆）。

        ⚠️ 这是**泄露面最大的端点**（一次调用导出全库）⇒ 过滤**必须服务端强制**，
        路由层必须用 `Depends(current_user)` 传入已认证身份。
        """
        cols = self._cols()
        where, args = [], []
        _vc, _va = self._viewer_clause(viewer, cols)
        if _vc:
            where.append(_vc)
            args.extend(_va)
        if agent_id and "agent_id" in cols:
            where.append("agent_id=?")
            args.append(agent_id)
        w = ("WHERE " + " AND ".join(where)) if where else ""
        rows = self.conn.execute(
            "SELECT " + self._sel_cols(cols) + " FROM agent_memory " + w + " ORDER BY id",
            args).fetchall()
        return [dict(r) for r in rows]
