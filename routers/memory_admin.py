# -*- coding: utf-8 -*-
"""AI 记忆管理 API（2026-10-02）：设置页「AI 记忆」面板的后端契约。

## 为什么要有它
`agent_memory`（跨会话长期记忆）此前**只有写入没有落点** —— 用户在界面上看不到 AI 记住了什么，
也无法删除。标杆三家（ChatGPT 设置→个性化→记忆、Claude 展示可编辑摘要 + 删除对话即删派生记忆、
Gemini）都有查看/删除/关闭。本模块补上「可见 + 可删」的最小能力（评估报告 §4 的 P0 项）。

## 端点
    GET    /api/memory/list              列表 + 统计（筛选 agent_id/tier/mem_type/q/含已归档）
    GET    /api/memory/export            导出用户记忆（JSON，数据可携带）
    DELETE /api/memory/{mid}             删除单条（**真删**，用户行使被遗忘权）
    POST   /api/memory/{mid}/forget      软删单条（forgotten=1，可恢复）
    POST   /api/memory/{mid}/restore     恢复软删
    POST   /api/memory/purge-forgotten   清除全部已软删记忆

## 权限口径（与同页一致）
照 `routers/intent_samples.py` 的既定纪律：**写端点不加权限门**，与同一块设置页上的
`PUT /api/system/config/static`（`routers/config.py`，无权限依赖）保持一致 ——
否则会出现「改配置能点、删记忆 403」的割裂。所有写操作保留 audit 留痕；
若后续要给设置页统一加门，应与 config 端点一并加（不要只加这一处）。

## ⚠️ 无用户维度隔离
`agent_memory` 无 user 列（实测 `scope_type` 仅 `''`/`project`）⇒ 本模块操作的是**全局记忆**。
多用户部署前必须补 user 维度（见仓储层 docstring 与评估报告 §4）。
"""
import os

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from core.deps import db_session, current_user, require_permission
from core.audit import audit, audit_user
from repositories.memory_admin_repo import MemoryAdminRepo

router = APIRouter(tags=["AI 记忆管理"])


@router.get("/api/memory/list")
def list_memories(agent_id: str = "", tier: str = "", mem_type: str = "", q: str = "",
                  scope_type: str = "", verify_state: str = "",
                  include_forgotten: int = 0, limit: int = 200, offset: int = 0,
                  conn=Depends(db_session), user=Depends(current_user)):
    """记忆列表 + 统计（页面顶部徽章与筛选器用它，避免前端多次请求）。

    D2-b（2026-10-07）：补 `user=Depends(current_user)`。
    ⚠️ **这不是"顺手加个参数"** —— 此前本端点**无任何身份依赖**，
    任何登录用户都能列出**全库**记忆（含他人偏好类内容）。
    过滤在 `MemoryAdminRepo._viewer_clause` 内按**已认证身份**强制执行，
    **不接受前端传参**（改 URL 也拿不到别人的）。
    """
    # 「全局（无作用域）」哨兵原样下传，由仓库层翻译成 `COALESCE(scope_type,'')=''`。
    # ⚠️ 不要在这里改写成 ""：空值会被 `if scope_type` 跳过 ⇒ 变成「全部」。
    return MemoryAdminRepo(conn).list(
        agent_id=agent_id or None, tier=tier or None, mem_type=mem_type or None,
        q=q or None, scope_type=scope_type or None, verify_state=verify_state or None,
        include_forgotten=1 if include_forgotten else 0,
        limit=max(1, min(limit, 1000)), offset=max(0, offset), viewer=user)


@router.get("/api/memory/export")
def export_memories(agent_id: str = "", conn=Depends(db_session),
                    user=Depends(current_user)):
    """导出记忆为 JSON（数据可携带，合规配套）。

    D2-b：**泄露面最大的端点**（一次调用导出全库）⇒ 强制身份过滤。
    admin 看全量；普通用户只导出自己的 user 记忆 + 公共记忆。
    """
    items = MemoryAdminRepo(conn).export_all(agent_id or None, viewer=user)
    return {"count": len(items), "items": items}


@router.put("/api/memory/batch")
def batch_update_memory(body: dict, conn=Depends(db_session), user=Depends(current_user),
                        _u=Depends(require_permission("memory", "manage"))):
    """批量编辑记忆元数据/正文；只改白名单字段，逐条按人过滤。

    body: {"ids":[1,2], "updates":{"mem_type":"fact","tier":"recall", ...}}
    改 content 会同时清空 embedding / embed_version，交给下一轮检索重建向量。
    """
    ids = (body or {}).get("ids") or []
    updates = (body or {}).get("updates") or {}
    if not isinstance(ids, list) or not ids:
        return JSONResponse({"error": "ids 必须是非空数组"}, 400)
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        return JSONResponse({"error": "ids 必须是整数数组"}, 400)
    if len(ids) > 1000:      # 与列表页上限一致；防止一次 IN (...) 撑爆 SQLite 变量上限
        return JSONResponse({"error": "单次最多编辑 1000 条"}, 400)
    if not isinstance(updates, dict) or not updates:
        return JSONResponse({"error": "updates 必须是非空对象"}, 400)
    repo = MemoryAdminRepo(conn)
    res = repo.batch_update(ids, updates, viewer=user)
    if res.get("error"):
        return JSONResponse({"error": res["error"]}, 400)
    audit(audit_user(user), "memory_batch_update",
          "批量编辑 %d 条记忆 ids=%s fields=%s" % (res.get("updated", 0), ids[:20], list(updates)),
          conn=conn)
    return {"ok": True, **res}


@router.post("/api/memory/batch/delete")
def batch_delete_memory(body: dict, conn=Depends(db_session), user=Depends(current_user),
                        _u=Depends(require_permission("memory", "manage"))):
    """批量**真删**记忆；一次请求删完，避免前端逐条发 N 次 DELETE。

    body: {"ids":[1,2,3]}
    权限口径与单条删除一致：逐条 `_can_touch`，无权/不存在的进 skipped。
    ⚠️ 用 POST 而非 DELETE：`DELETE /api/memory/{mid}` 已注册，`batch` 会被当成 mid 解析成 422。
    """
    ids = (body or {}).get("ids") or []
    if not isinstance(ids, list) or not ids:
        return JSONResponse({"error": "ids 必须是非空数组"}, 400)
    try:
        ids = [int(x) for x in ids]
    except (TypeError, ValueError):
        return JSONResponse({"error": "ids 必须是整数数组"}, 400)
    if len(ids) > 1000:
        return JSONResponse({"error": "单次最多删除 1000 条"}, 400)
    res = MemoryAdminRepo(conn).batch_hard_delete(ids, viewer=user)
    audit(audit_user(user), "memory_batch_delete",
          "批量删除 %d 条记忆 ids=%s" % (res.get("deleted", 0), ids[:20]), conn=conn)
    return {"ok": True, **res}


@router.delete("/api/memory/{mid}")
def delete_memory(mid: int, conn=Depends(db_session), user=Depends(current_user),
                  _u=Depends(require_permission("memory", "manage"))):
    """**真删**单条记忆（用户行使被遗忘权；不可恢复）。

    D2-b：补 `memory:manage` 权限门 + **按人过滤**。
    ⚠️ 此前无门 ⇒ 任何登录用户可删任意记忆（含他人偏好）。
    过滤口径与 list/export 一致：普通用户只能删自己的 user 记忆；
    admin 可删全部（运维职责）。
    """
    repo = MemoryAdminRepo(conn)
    row = repo.get(mid)
    if not row:
        return JSONResponse({"error": "记忆不存在"}, 404)
    if not repo._can_touch(row, user):
        return JSONResponse({"error": "无权操作该记忆（仅可操作自己的记忆）"}, 403)
    repo.hard_delete(mid)
    audit(audit_user(user), "memory_delete",
          "删除记忆#%d(%s): %s" % (mid, row.get("agent_id") or "", (row.get("content") or "")[:40]),
          conn=conn)
    return {"ok": True, "id": mid}


@router.post("/api/memory/{mid}/forget")
def forget_memory(mid: int, conn=Depends(db_session), user=Depends(current_user),
                  _u=Depends(require_permission("memory", "manage"))):
    """软删（forgotten=1）：检索跳过、可 restore。D2-b：同 delete 加门 + 按人过滤。"""
    repo = MemoryAdminRepo(conn)
    row = repo.get(mid)
    if not row:
        return JSONResponse({"error": "记忆不存在或已归档"}, 404)
    if not repo._can_touch(row, user):
        return JSONResponse({"error": "无权操作该记忆（仅可操作自己的记忆）"}, 403)
    if not repo.soft_delete(mid):
        return JSONResponse({"error": "记忆不存在或已归档"}, 404)
    audit(audit_user(user), "memory_forget", "归档记忆#%d" % mid, conn=conn)
    return {"ok": True, "id": mid}


@router.post("/api/memory/{mid}/restore")
def restore_memory(mid: int, conn=Depends(db_session), user=Depends(current_user),
                   _u=Depends(require_permission("memory", "manage"))):
    """恢复软删记忆。D2-b：同 delete 加门 + 按人过滤。"""
    repo = MemoryAdminRepo(conn)
    row = repo.get(mid)
    if not row:
        return JSONResponse({"error": "记忆不存在或未归档"}, 404)
    if not repo._can_touch(row, user):
        return JSONResponse({"error": "无权操作该记忆（仅可操作自己的记忆）"}, 403)
    if not repo.restore(mid):
        return JSONResponse({"error": "记忆不存在或未归档"}, 404)
    audit(audit_user(user), "memory_restore", "恢复记忆#%d" % mid, conn=conn)
    return {"ok": True, "id": mid}


@router.post("/api/memory/purge-forgotten")
def purge_forgotten(conn=Depends(db_session), user=Depends(current_user),
                    _u=Depends(require_permission("memory", "manage"))):
    """清除全部已软删（forgotten=1）记忆，返回清除条数。

    ⚠️ D2-b：**这是全局破坏性操作**（不可逆、影响所有人），故**限 admin**
    ——普通用户即使有 `memory:manage` 也不放行，避免误清他人归档。
    """
    if not MemoryAdminRepo._is_admin(user):
        return JSONResponse({"error": "清理全部已归档记忆仅限管理员"}, 403)
    n = MemoryAdminRepo(conn).hard_delete_forgotten(viewer=user)
    audit(audit_user(user), "memory_purge", "清除已归档记忆 %d 条" % n, conn=conn)
    return {"ok": True, "deleted": n}


# ───────────────────────── 离线 Dreaming（P0-1，2026-11-11）─────────────────────────
# 设计取舍（与 `core/memory_dream.py` 的硬纪律一致）：
#   1. preview 只读：不写任何表、不调 LLM，产出**独立候选包**；
#   2. apply 必须**显式带 fingerprint**，服务端重跑一次 dream 比对 —— 输入变了就拒绝。
#      这既防"预览后库里又被写入导致按旧判断落库"，也防客户端回传被篡改的候选包；
#   3. apply **只接受 memory_ids 白名单**，逐条人工挑选，不提供"全部应用"；
#   4. 落库只改 verify_state / evidence_ref，**不改 content**（影子语义，可回退）。
@router.get("/api/memory/dream/preview")
def dream_preview(note_limit: int = 80, include_wiki: int = 0, include_index: int = 0,
                  conn=Depends(db_session), user=Depends(current_user)):
    """只读对账：返回候选包摘要 + 可选 wiki / 索引。

    ⚠️ 候选里 `contradicted` = 流水里有反证（需人工判断是否真错），
    `verified` = 流水关键词重合且无否定。两者都**不自动生效**。
    """
    from services.memory_dream import dream
    _limit = max(10, min(int(note_limit), 300))
    pkg = dream(conn, note_limit=_limit)
    cands = []
    for c in pkg.get("candidates") or []:
        if c.get("action") == "correct":
            cands.append({"memory_id": c.get("memory_id"), "state": c.get("state"),
                          "claim": c.get("claim"), "evidence_ref": c.get("evidence_ref"),
                          "reason": c.get("reason"), "confidence": c.get("confidence")})
    out = {"fingerprint": pkg["fingerprint"], "input_sha256": pkg["input_sha256"],
           "created_at": pkg["created_at"], "stats": pkg["stats"],
           "metrics": pkg["metrics"], "candidates": cands,
           # ★ 必须回显：fingerprint 含 note_ids，故 apply 必须用**同一个扫描窗口**
           #   重跑才能比对。不回显的话调用方无从知道该传什么，实测踩过
           #   "preview 传 300、apply 用默认 80 ⇒ fingerprint 永远不一致"。
           "note_limit": _limit,
           "read_only": True,
           "note": "候选需人工逐条挑选后调 /api/memory/dream/apply；不会自动生效"}
    if include_wiki:
        out["wiki"] = {"pages": pkg["wiki"]["pages"],
                       "dangling_links": pkg["wiki"]["dangling_links"],
                       "wiki_chars": pkg["wiki"]["wiki_chars"],
                       "source_chars": pkg["wiki"]["source_chars"]}
    if include_index:
        out["index"] = {"lines": pkg["index"]["lines"], "bytes": pkg["index"]["bytes"],
                        "text": pkg["index"]["text"]}
    return out


@router.post("/api/memory/dream/apply")
def dream_apply(body: dict, conn=Depends(db_session), user=Depends(current_user),
                _u=Depends(require_permission("memory", "manage"))):
    """HIL 审批后落库：只把白名单里的 `correct` 候选写成 verify_state。

    body: {"fingerprint": "...", "memory_ids": [1,2], "note_limit": 80,
           "approved_by": "可选"}
    `note_limit` **必须与 preview 时一致**（默认 80）：fingerprint 含被扫描的
    笔记 id 集合，窗口不同则指纹必然不一致。响应里回显 `note_limit_used` 便于排查。
    拒绝条件（任一）：无 fingerprint / fingerprint 与当前重跑结果不一致 /
    memory_ids 为空 / 候选里没有该 id 的 correct 项。
    """
    from services.memory_dream import dream, apply_candidates
    fp = str((body or {}).get("fingerprint") or "").strip()
    ids = (body or {}).get("memory_ids") or []
    try:
        ids = [int(x) for x in ids]
    except Exception:
        return JSONResponse({"error": "memory_ids 必须是整数数组"}, 400)
    if not fp:
        return JSONResponse({"error": "缺少 fingerprint（先调 /dream/preview）"}, 400)
    if not ids:
        return JSONResponse({"error": "memory_ids 不能为空：不提供「全部应用」"}, 400)
    # 必须用与 preview 相同的扫描窗口重跑（fingerprint 含 note_ids，
    # 窗口不同则指纹必然不一致 ⇒ 调用方会莫名其妙一直被拒）。
    _limit = max(10, min(int((body or {}).get("note_limit") or 80), 300))
    pkg = dream(conn, note_limit=_limit)
    if pkg["fingerprint"] != fp:
        return JSONResponse({"error": "输入已变化（fingerprint 不一致），请重新预览后再审批",
                             "current_fingerprint": pkg["fingerprint"],
                             "note_limit_used": _limit,
                             "hint": "apply 必须带与 preview 相同的 note_limit"}, 409)
    picked = [c for c in pkg["candidates"]
              if c.get("action") == "correct" and c.get("memory_id") in ids]
    if not picked:
        return JSONResponse({"error": "所选 id 在本次候选中没有可落库项"}, 400)
    pkg["candidates"] = picked
    res = apply_candidates(conn, pkg, hil_approved=True,
                           approved_by=str((body or {}).get("approved_by") or
                                           audit_user(user) or ""))
    audit(audit_user(user), "memory_dream_apply",
          "Dreaming 落库 %d 条（fingerprint=%s，ids=%s）" %
          (res.get("applied", 0), fp[:12], ids[:20]), conn=conn)
    return {"ok": res.get("ok"), "applied": res.get("applied"),
            "reason": res.get("reason"), "fingerprint": fp,
            "skipped_ids": [i for i in ids if i not in {c.get("memory_id") for c in picked}]}


@router.get("/api/memory/dream/wiki")
def dream_wiki(topic: str = "", conn=Depends(db_session), user=Depends(current_user)):
    """编译后的记忆 wiki 页面（L2→L3）。不带 topic 时返回页名清单，避免一次吐全文。"""
    from services.memory_dream import dream, load_wiki_page
    # 优先读落盘版本（`persist` 过就是同一份），没有则现编译
    if topic:
        md = load_wiki_page(topic)
        if md:
            return {"topic": topic, "markdown": md, "exists": True, "source": "disk"}
        pages = dream(conn)["wiki"]["pages"]
        return {"topic": topic, "markdown": pages.get(topic, ""),
                "exists": topic in pages, "source": "compiled"}
    pages = dream(conn)["wiki"]["pages"]
    return {"topics": sorted(pages), "count": len(pages),
            "note": "带 ?topic=<页名> 取该页 markdown"}


@router.post("/api/memory/dream/persist")
def dream_persist(conn=Depends(db_session), user=Depends(current_user),
                  _u=Depends(require_permission("memory", "manage"))):
    """把当前编译出的 wiki 页落盘到 `data/memory_wiki/`，返回写入文件清单。"""
    from services.memory_dream import dream, persist_wiki
    pkg = dream(conn)
    res = persist_wiki(pkg["wiki"])
    audit(audit_user(user), "memory_dream_persist",
          "记忆 wiki 落盘 %d 页（fingerprint=%s）" %
          (res.get("written", 0), pkg["fingerprint"][:12]), conn=conn)
    return {"ok": res.get("errors") == 0, "fingerprint": pkg["fingerprint"],
            "written": res.get("written"), "errors": res.get("errors"),
            "dir": res.get("dir"), "files": (res.get("files") or [])[:50]}


@router.get("/api/memory/notes")
def memory_notes(kind: str = "", status: str = "", q: str = "", limit: int = 100,
                 conn=Depends(db_session), user=Depends(current_user)):
    """统一 notes 视图（P1-3）：把 8 类分裂台账按同一套字段读出来。

    `v_memory_notes` 是只读视图；本端点只做过滤与截断，不写。
    """
    sql = "SELECT * FROM v_memory_notes WHERE 1=1"
    args: list = []
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if status:
        sql += " AND status=?"
        args.append(status)
    if q:
        sql += " AND claim LIKE ?"
        args.append("%" + q + "%")
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, min(int(limit), 500)))
    try:
        rows = [dict(r) for r in conn.execute(sql, args).fetchall()]
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": "视图不可用：%s" % exc}, 503)
    return {"count": len(rows), "items": rows}


# ⚠️ 注册顺序纪律：`/api/memory/{mid}` 必须排在所有**单段静态** GET 路由之后。
# Starlette 按注册顺序匹配，`{mid}` 编译成 `[^/]+`；若排在前面，
# `/api/memory/notes` 会先命中它、再因 mid 转 int 失败返回 422（笔记接口不可达）。
# 新增单段静态 GET（如 /api/memory/xxx）时，请放在本函数之后。
@router.get("/api/memory/{mid}")
def memory_detail(mid: int, conn=Depends(db_session), user=Depends(current_user)):
    """单条记忆详情（列表字段的子集不够用时，前端详情面板消费）。"""
    repo = MemoryAdminRepo(conn)
    row = repo.get(mid)
    if not row:
        return JSONResponse({"error": "记忆不存在"}, 404)
    if not repo._can_touch(row, user):
        return JSONResponse({"error": "无权查看该记忆（仅可查看自己的 user 记忆）"}, 403)
    return row


@router.get("/api/memory/transcript/search")
def transcript_search(q: str, limit: int = 20, conn=Depends(db_session),
                      user=Depends(current_user)):
    """L1 流水检索（P0-2）。trigram 命中优先，短词自动走 LIKE 兜底。"""
    if not (q or "").strip():
        return {"error": "q 不能为空", "items": []}
    from adapters.transcript_fts import search_transcripts
    return {"q": q, "items": search_transcripts(conn, q, limit=max(1, min(int(limit), 50)))}


@router.get("/api/memory/dream/ab-report")
def dream_ab_report(conn=Depends(db_session), user=Depends(current_user)):
    """读回双臂影子评测报告（`tools/eval/eval_memory_dream_ab.py` 产出）。

    `metrics()` 里的 `memory_hit_rate` / `tokens_per_question` 是 None
    （表示"这个 API 当次没测"）；本端点给出**离线实测**值并带时间戳与口径说明。
    报告不存在 ⇒ 明确回 not_measured，不拿 0 冒充"没变化"。
    """
    import json as _json
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "memory_dream_ab.json")
    if not os.path.exists(path):
        return {"measured": False, "reason": "not_measured",
                "hint": "运行 tools/eval/eval_memory_dream_ab.py 生成"}
    try:
        with open(path, encoding="utf-8") as f:
            r = _json.load(f)
    except Exception as exc:  # noqa: BLE001
        return {"measured": False, "reason": "%s: %s" % (type(exc).__name__, exc)}
    r["measured"] = True
    return r


@router.get("/api/memory/stats/weekly")
def memory_weekly(days: int = 7, dup_sim: float = 0.95, conn=Depends(db_session),
                  user=Depends(current_user)):
    """记忆周报（P2，2026-11-27）：存量结构 + 重复率 + 命中率 + tier 流动 + 技能聚类候选。

    **只读**，不触发任何维护动作（要跑维护请提交 `memory_maintain` 作业）。

    ⚠️ 三个数字的口径必须一起看，单独一个都能读反：
      · `dup_rate.rate` 是"近重复对数 ÷ 可召回行"，`sampled=true` 时只算了最近 N 行；
      · `hit_rate.rate` 是**覆盖率**（有访问证据的行占比），不是召回准确率；
      · `flow.by_kind` 依赖 `memory_events` 埋点，**自 2026-11-27 起才有**，
        窗口内为 0 可能是"还没跑过维护"，不一定是"没有流动"。
    """
    from services.memory_stats import weekly
    return weekly(conn, days=days, dup_sim=dup_sim)


@router.get("/api/memory/stats/topics")
def memory_topic_clusters(min_n: int = 3, min_access: int = 5, limit: int = 10,
                          conn=Depends(db_session), user=Depends(current_user)):
    """经验聚类候选（P2「经验聚类成技能」的输入面）：同主题下多条高频经验。

    只给**候选**，不自动生成技能草稿 —— 技能沉淀走 `services.skill_deposit.py`（LLM 判 + 人工审）。
    聚类的键是 `mem_topic`（既有 Auto Memory 主题索引），不是向量聚类：主题边界比 k-means 稳，
    而 k 需要"技能质量"判据来标定，本工程还没有。
    """
    from services.memory_stats import topic_clusters, _recallable
    rows = _recallable(conn)
    try:
        types = {int(r[0]): (r[1] or "") for r in conn.execute(
            "SELECT id, mem_type FROM agent_memory")}
        for r in rows:
            r["_mem_type"] = types.get(int(r["id"]), "")
    except Exception:
        pass
    return {"clusters": topic_clusters(rows, min_n=min_n, min_access=min_access, limit=limit),
            "rows": len(rows),
            "note": "候选仅作技能草稿的输入；生成仍需人工确认（skill_deposit 的 draft 态）"}


@router.post("/api/memory/retention/sweep")
def retention_sweep(older_than_days: int = 90, conn=Depends(db_session),
                    user=Depends(current_user)):
    """只读盘点超龄流水（P2）。**不写库**；要真归档须再调 /apply 并带 confirm。"""
    from core.memory_retention import sweep
    return sweep(conn, older_than_days=max(1, int(older_than_days)))


@router.post("/api/memory/retention/apply")
def retention_apply(body: dict, conn=Depends(db_session), user=Depends(current_user),
                    _u=Depends(require_permission("memory", "manage"))):
    """按计划把超龄行归档到 transcript_archive 再从主表移除（可 restore）。

    body: {"confirm": true, "older_than_days": 90}
    未带 confirm=true 一律拒绝 —— 这是对 L1 底账的写操作。
    """
    from core.memory_retention import sweep, archive_then_delete_expired
    if not (body or {}).get("confirm"):
        return JSONResponse({"error": "L1 底账写操作需 confirm=true"}, 400)
    days = int((body or {}).get("older_than_days") or 90)
    plan = sweep(conn, older_than_days=days)
    if plan.get("skipped"):
        return JSONResponse({"error": "部分流水表不可读", "skipped": plan["skipped"]}, 503)
    out = {}
    for table in (plan.get("tables") or {}):
        out[table] = archive_then_delete_expired(conn, table=table, days=days)
    total = sum(v.get("removed", 0) for v in out.values())
    audit(audit_user(user), "memory_retention_apply",
          "流水冷归档 %d 行（>%d 天）" % (total, days), conn=conn)
    return {"ok": True, "removed": total, "detail": out}
