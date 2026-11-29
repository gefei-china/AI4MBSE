"""对话域：/api/conversations, /api/messages, /api/upload"""
import os
import time
import uuid
import json
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, UploadFile, File, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from core.deps import db_session, current_user
from core.config import STATIC_DIR
from core import runtime_state as _runtime_state   # 2026-10-30：关闭/并发闸/墙钟
from core import conversation_queue as _convq      # 2026-11-26：同会话串行轮次队列
from database import db_conn   # B2-11：事件落库用**独立连接**（请求级 conn 在流式循环里会抢写锁）
from repositories.conversation_repo import ConversationRepo, conv_visible_to
from repositories.studio_repo import StudioRepo
from agent import get_pipeline
from core.audit import audit, audit_user
from models import ConvIn, ChatIn, ConvProjectIn

router = APIRouter(tags=["对话"])


def _classify_abort(acc_exec, client_gone, fail_reason, last_event):
    """★ 2026-11-06：把「本轮没产出正文」的**真实原因**分类出来。

    为什么必须做：旧文案统一写「连接中断或服务端异常」，把三类完全不同的故障
    说成同一句话 —— 实测 conv 990485 14:54 那轮其实是**被路由到「通用问答Agent」**
    （intent=chat / route=inherit，该 Agent 没有工程工具与上下文），用户看到的却是
    "连接中断或服务端异常"，于是误以为服务重启了。**误导性提示比没有提示更贵**：
    它会把排查引向"网络/进程"这条错路。

    返回 (code, 中文原因)。code 同时写进 card_data.exec.abort_reason 供事后检索。
    """
    agent = str((acc_exec or {}).get("agent") or "")
    tools = (acc_exec or {}).get("tools") or []
    if client_gone:
        return ("client_gone",
                "本轮是**你的浏览器这边先断开**（切换会话 / 关闭页面 / 网络掉线）后收口的，"
                "不是服务崩溃，也不是服务重启")
    if fail_reason:
        return ("exception", "服务端抛出异常并已中止：`%s`" % str(fail_reason)[:120])
    if ("通用问答" in agent) or (agent.strip().lower() in ("chat", "chatagent")):
        return ("route_chat",
                "本轮被判定为**闲聊/通用问答**，执行主体落到了「%s」——它没有本会话主 Agent 的"
                "工程工具与上下文，因此生成阶段拿不到可写的内容。**这是路由判定问题，不是网络中断。**"
                % (agent or "通用问答Agent"))
    if not tools:
        return ("no_tool_no_output",
                "执行主体「%s」本轮没有调用任何工具，也没能产出正文"
                "（通常是能力不足或上游模型空响应），**不是网络中断**" % (agent or "未知"))
    # ★ 2026-11-19（conv 999999937）：旧口径把所有无 done 的流统一说成
    #   "服务端没有发出结束信号"，但真库同时存在「tool run 已发、tool done 未发」
    #   的事实现象 —— 这说明执行线程是在工具/上游 LLM 调用途中被关闭或取消的，
    #   不是"服务端忘了发 done"。必须区分，否则用户以为改个结束帧就能修好。
    if last_event == "tool":
        _running = [t for t in tools if isinstance(t, dict) and "ok" not in t]
        if _running:
            _names = [str(t.get("name") or "?") for t in _running[:3]]
            return ("tool_inflight_abort",
                    "工具调用「%s」已开始但本轮没收到它的完成回执（最后事件：tool）——"
                    "执行线程是在工具/上游模型调用途中被关闭或取消的，"
                    "不是模型没有输出；工具结果可能已在后台完成但未被本轮消费。"
                    % "、".join(_names))
    return ("no_terminal_frame",
            "执行流在「%s」之后结束，且未收到 done/error 终态帧；"
            "通常是请求任务被取消或上游调用被中断（不是模型没有执行）。"
            % (last_event or "无"))


def _finalize_key_for_turn(conn, conv_id):
    """本轮固化幂等键（FINALIZE_KEY_UNIQUE_ROUTER_V1）：会话末条 user 消息 id。

    两条固化路径（服务端 SSE 兜底 / 前端 /messages/partial）各自独立调用，
    只要属于同一轮用户消息就必得同一个键；配合 messages.finalize_key 唯一索引，
    DB 层保证同一轮只有一条固化消息落库 —— 跨连接竞态在此被彻底消除。
    user 消息在固化之前已落库，WAL 下 MAX(id) 取值稳定。取不到时返回 ''（不参与唯一约束）。
    """
    try:
        r = conn.execute(
            "SELECT COALESCE(MAX(id),0) AS m FROM messages WHERE conversation_id=? AND role='user'",
            (conv_id,)).fetchone()
        uid = int((r[0] if r else 0) or 0)  # 索引访问：兼容 sqlite3.Row 与 tuple
        return "%s:%d" % (conv_id, uid) if uid > 0 else ""
    except Exception:
        return ""

# ── 附件上传能力与格式白名单（2026-11-26 重构）────────────────────────────────
# 旧实现两个问题：
#   ① 图片无条件收 —— 当前模型不支持视觉时，图在 _prepare_attachment_vision 被丢弃，
#      模型.Answer 变成「没收到任何附件」。用户明明传了，却被告知没传。
#   ② .zip 等格式在白名单里，但既不能解析入库也不能内联注入 —— 收了等于白收。
# 现在按「能力 + 格式」两类确定性判据在**上传入口**拦截，前后端共用同一份结论：
#   GET /api/upload/capabilities?model_id=… → 能力与格式清单（前端渲染/预检）
#   POST /api/upload?model_id=…             → 真正执行同一判据（不可被前端绕过）
# 图片放行 = vision.enabled(true) AND 所选模型声明视觉能力；二者缺一即拒。
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
# 可直接内联进会话正文的文本格式（与 history.py::_load_attachment_text 的解码分支同口径）
TEXT_INLINE_EXTS = {".txt", ".md", ".csv", ".json", ".xml", ".log", ".sysml", ".yaml", ".yml"}
# 可入文档库并走知识库引用的格式（与 knowledge_pipeline/extract.py::extract_text_ex 同口径）
DOC_INGEST_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                   ".txt", ".md", ".csv", ".json", ".xml", ".yaml", ".yml", ".log"}
# 只在会话内联、不走入库（extract_text_ex 不认 .sysml，但 history.py 能直接解码）
INLINE_ONLY_EXTS = {".sysml"}
ALLOWED_EXTS = IMAGE_EXTS | DOC_INGEST_EXTS | INLINE_ONLY_EXTS
SUPPORTED_FORMATS = sorted(ALLOWED_EXTS)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20MB


def upload_capabilities(provider_id=None, conn=None) -> dict:
    """当前上传能力的**唯一真源**：模型是否可看图 + 各格式桶 + 可操作原因。

    与 agent/pipeline_parts/history.py::_prepare_attachment_vision 使用同一组判据
    （core.config.vision.enabled + llm.provider_supports_vision），不允许两套口径。
    返回给前端渲染菜单提示，并在 POST /api/upload 里再次执行 —— 前端提示与后端行为
    必须先天地一致，否则就退回「界面说能传、传上去模型看不见」的老问题。
    """
    from core import config as _cfg
    from llm import resolve_provider_cfg, provider_supports_vision
    from knowledge_pipeline import ocr as _ocr

    enabled = bool(_cfg.as_bool("vision", "enabled", False))
    cfg = resolve_provider_cfg(provider_id, conn=conn)
    vision_ok = provider_supports_vision(cfg)
    model_name = (cfg.get("name") or cfg.get("model_name")
                  or (f"provider#{cfg.get('id')}" if cfg.get("id") else "当前模型"))
    # ★ 2026-11-28：图片上传不再只有「视觉模型」一条路。文档库图片走
    # knowledge_pipeline.ocr（RapidOCR 离线 ONNX）；会话里模型不直接看图时复用
    # 同一引擎 + 同一套质量门禁，把图片转成正文文本注入，口径与文档库一致。
    # 复用 extract.ocr_enabled 作总开关：关掉它 = 两条 OCR 路径同时关闭。
    #
    # ★ 2026-11-29（审查 #5）：只在**没有视觉通道**时才探测 OCR。
    #   `_ocr.available()` 首次调用会真正加载 ~46MB ONNX 引擎（~0.28s）并常驻；
    #   本接口是页面加载 / 每次切模型（force=true）都会打的热点 GET，
    #   视觉通道可用时 OCR 完全用不上，不该被这次探测拖上引擎。
    vision_mode = bool(enabled and vision_ok)
    ocr_ok = bool((not vision_mode)
                  and _cfg.as_bool("extract", "ocr_enabled", True)
                  and _ocr.available()[0])
    ocr_mode = bool((not vision_mode) and ocr_ok)
    if vision_mode:
        reason = ""
    elif ocr_mode:
        reason = (f"当前模型「{model_name}」不直接看图；图片将复用文档库的 OCR 转成文本随消息提供。"
                  "若要看图本身，可切换到勾选了「支持图片理解」的模型并开启视觉通道。")
    elif not enabled:
        reason = ("视觉通道未启用，且文档 OCR 不可用，已禁止上传图片。"
                  "可开启视觉通道，或恢复 extract.ocr_enabled 后重试。")
    elif not vision_ok:
        reason = (f"当前模型「{model_name}」未声明图片理解能力，且文档 OCR 不可用。"
                  "可切换到勾选了「支持图片理解」的模型，或恢复 OCR 能力。")
    else:
        # 逻辑上不可达（enabled/vision_ok/ocr 的组合已被上面四支穷尽）。
        # 真走到这里说明判据被改坏了，明确报出来，不要给一句含糊的兜底文案。
        reason = (f"图片能力判定异常：视觉通道已开启且模型「{model_name}」声明支持看图，"
                  "但能力判定仍不可用，请检查 vision.enabled 与 provider_supports_vision 口径。")
    return {
        "vision_enabled": enabled,
        "provider_vision": vision_ok,
        # None = 未探测（视觉通道已覆盖，无需加载 OCR 引擎）；False/True = 实际探测结果
        "ocr_available": (None if vision_mode else ocr_ok),
        "image_mode": "vision" if vision_mode else ("ocr" if ocr_mode else "none"),
        "model_name": str(model_name),
        "image_upload_allowed": bool(vision_mode or ocr_mode),
        "image_reason": reason,
        "image_formats": sorted(IMAGE_EXTS),
        "document_formats": sorted(DOC_INGEST_EXTS | INLINE_ONLY_EXTS),
        "supported_formats": SUPPORTED_FORMATS,
    }


def _resolve_work_branch(conn, branch: str | None) -> str:
    """AI 建模输出侧工作分支：默认 dev；校验分支存在且为可写分支。

    已发布(release)分支或分支不存在 → 回落 dev（输出侧安全默认，杜绝写入 release）。
    """
    want = (branch or "dev").strip() or "dev"
    try:
        row = conn.execute("SELECT branch_type FROM branches WHERE name=?", (want,)).fetchone()
        if row is None or row["branch_type"] == "release":
            return "dev"
    except Exception:
        return "dev"
    return want


def _own_conv(conn, conv_id: int, user) -> dict:
    """★ 2026-10-13（B1-9）：取会话并校验归属，**不可见即 404**（不是 403）。

    为什么是 404 而不是 403：403 等于告诉调用方"这个 id 存在、只是你没权限"，
    仍可用于**探测他人会话是否存在**（枚举 conv_id）。404 对外表达"没这个资源"，
    是归属隔离的常规做法。
    ⚠️ 口径见 `repositories/conversation_repo.py::conv_visible_to`（三条，米爸 2026-10-13 确认）：
      历史无归属会话对所有人可见 / 匿名本机模式放行全部 / 其余严格按 user_id。
    """
    row = ConversationRepo(conn).get_conversation(conv_id)
    if not conv_visible_to(row, user):
        raise HTTPException(status_code=404, detail="会话不存在")
    return row or {}


@router.get("/api/conversations")
def list_conversations(conn=Depends(db_session),
                       project_id: str | None = Query(None),
                       limit: int | None = Query(None, ge=1, le=1000),
                       offset: int = Query(0, ge=0),
                       user=Depends(current_user)):
    """★ B1-9：按 user_id 收窄 + 支持按当前工程收窄 + 游标分页（2026-10-16 P1 后端）。

    · `project_id` **不传** = 不按项目过滤（保留"未分组任务"列表的现状用法）；
      传空串 `?project_id=` = 只看未分组会话；传具体值 = 只看该项目的会话。
      前端「当前工程」切换时带上该参数即可实现"关联到项目的基于项目过滤"。
    · `limit`/`offset` 为可选游标分页（默认全量，向后兼容 renderGnavProjects）。
    """
    return ConversationRepo(conn).list_conversations(
        user=user, project_id=project_id, limit=limit, offset=offset)


@router.get("/api/conversations/search")
def search_conversations(q: str = Query("", min_length=0),
                         conn=Depends(db_session),
                         user=Depends(current_user)):
    """列表搜索（P1）：标题/意图/消息正文模糊匹配，返回未分组+项目内全部命中（置顶优先由前端再排）。"""
    if not (q or "").strip():
        return []
    return ConversationRepo(conn).search_conversations(user=user, q=(q or "").strip())


@router.post("/api/conversations")
def create_conversation(conv: ConvIn, conn=Depends(db_session),
                        user=Depends(current_user)):
    """新建会话。归属语义（2026-09-28 多工程 P0-2）：

    · 请求显式给 `project_id` → 归入该项目（左侧「项目 → ＋ 新建任务」/ 顶部新建任务带当前工程）；
    · **不给 → 空串 = 无工程会话**，这是**合法状态**：知识检索 / 问答这类会话本就不读写工程，
      不该被静默塞进某个工程（用户 2026-09-28 口径）；
    · ⚠️ **不再回落** `settings.default_project_id` —— 它是全局单行、不分标签页，
      多标签并发时会被后切换的一方覆盖，导致先开的那个标签页新建会话**错归属**（断点②）。
      「当前工程」现在是前端**页面级**状态，随请求显式带上。
    """
    repo = ConversationRepo(conn)

    # ★ 2026-11-19 P0-B：提交幂等 —— 同 client_request_id 的重放不新建会话。
    #   原子占位：SQLite 请求级事务串行，两个并发重放只有一个 INSERT 成功；
    #   抢不到的一方读回已占位的 conv_id（可能为 0=对方事务未提交 ⇒ 409 让前端重试）。
    _rid = str(getattr(conv, "client_request_id", "") or "").strip()
    if _rid:
        try:
            _ph = conn.execute(
                "INSERT OR IGNORE INTO client_request_dedup(request_id, conv_id) VALUES(?,0)",
                (_rid,))
            _won = (_ph.rowcount or 0) > 0
            if not _won:
                _hit = conn.execute(
                    "SELECT conv_id FROM client_request_dedup WHERE request_id=?",
                    (_rid,)).fetchone()
                _cid_hit = int((_hit[0] if _hit else 0) or 0)
                if _cid_hit:
                    _row = repo.get_conversation(_cid_hit) or {}
                    try:
                        from core.write_log import wrote as _wlog
                        _wlog("conv_create_replay", conv_id=_cid_hit, client_rid=_rid[:16])
                    except Exception:
                        pass
                    return {"id": _cid_hit, "title": _row.get("title") or conv.title,
                            "project_id": str(_row.get("project_id") or ""),
                            "idempotent_hit": True}
                raise HTTPException(status_code=409, detail="该提交正在处理中，请稍候重试")
        except HTTPException:
            raise
        except Exception as _ide:
            # 幂等表缺失（老库未跑 init_db）时**降级**为原行为，不阻断建会话
            import logging as _idl
            _idl.getLogger("mbse.idempotency").warning("幂等占位失败（降级直建）：%s", _ide)
            _rid = ""
    # ★ B1-9：归属取当前登录用户，不再硬编码 `1`。
    #   原写法 `create_conversation(conv.title, conv.intent, 1, ...)` 把所有新会话都记到
    #   user_id=1（王工）名下 —— 归属隔离若不改这里会**当场失效**（谁建的都算他的）。
    #   匿名/本机模式（user is None）沿用 1，与改动前一致（口径②：私有化单用户不受阻）。
    _uid = int((user or {}).get("id") or 1)
    cid = repo.create_conversation(conv.title, conv.intent, _uid,
                                   project_id=conv.project_id)
    if _rid:
        try:
            conn.execute("UPDATE client_request_dedup SET conv_id=? WHERE request_id=?",
                         (cid, _rid))
        except Exception as _idu:
            import logging as _idl
            _idl.getLogger("mbse.idempotency").warning("幂等回填失败：%s", _idu)
    try:
        from core.write_log import wrote as _wlog
        _wlog("conv_create", conv_id=cid, client_rid=(_rid[:16] or "-"))
    except Exception:
        pass
    row = repo.get_conversation(cid) or {}
    _pid = str(row.get("project_id") or "")
    audit(audit_user(user), "conversation_create",
          f"新建对话: {conv.title}" + (f"（项目 {_pid}）" if _pid else "（未关联工程）"), conn=conn)
    return {"id": cid, "title": conv.title, "project_id": _pid}


@router.post("/api/conversations/{conv_id}/project")
def set_conversation_project(conv_id: int, body: ConvProjectIn,
                             conn=Depends(db_session), user=Depends(current_user)):
    """把会话归入项目（**收敛入口**）：无工程会话 → 归属某项目；传空串 = 解除归属。

    为什么单开一个端点而不是塞进 PATCH（重命名）：归属变更是**独立动作**，需要独立审计留痕，
    且它要校验项目是否存在（不能把会话挂到一个不存在的 id 上，那会变成孤儿归属）。
    ★ B1-9：先校验会话归属（越权改他人会话的归属 = 越权移动别人的资产）。
    """
    repo = ConversationRepo(conn)
    _own_conv(conn, conv_id, user)
    pid = (body.project_id or "").strip()
    if pid:
        from repositories.project_repo import ProjectRepo
        if not ProjectRepo(conn).get_project(pid):
            return JSONResponse({"error": "项目不存在"}, 400)
    if not repo.set_conversation_project(conv_id, pid):
        return JSONResponse({"error": "Conversation not found"}, 404)
    _old = str((repo.get_conversation(conv_id) or {}).get("project_id") or "")
    audit(audit_user(user), "conversation_project_set",
          f"会话#{conv_id} 归属变更: {_old or '未关联工程'} → {pid or '未关联工程'}", conn=conn)
    return {"ok": True, "id": conv_id, "project_id": pid}


@router.patch("/api/conversations/{conv_id}")
def rename_conversation(conv_id: int, body: dict = None, conn=Depends(db_session),
                        user=Depends(current_user)):
    """会话重命名 / 置顶（V2.3 优化：会话管理 + 2026-10-16 P2 收藏）。

    ★ B1-9：校验归属（此前任何 conv_id 都能改名）。body 支持：
      · {"title": "..."}            重命名
      · {"pinned": true|false}      置顶 / 取消置顶
      · 二者可同时给（dict 解析，与文件内多数端点一致）。
    """
    repo = ConversationRepo(conn)
    _own_conv(conn, conv_id, user)
    body = body or {}
    out: dict = {"id": conv_id}
    if body.get("title"):
        repo.rename_conversation(conv_id, str(body["title"]))
        out["title"] = str(body["title"])
    if body.get("pinned") is not None:
        repo.set_pinned(conv_id, bool(body["pinned"]))
        out["pinned"] = bool(body["pinned"])
    if len(out) <= 1:   # 只含 id，无任何有效字段
        return JSONResponse({"error": "无可更新字段（title / pinned）"}, 400)
    if "title" in out:
        audit(audit_user(user), "conversation_rename", f"重命名对话#{conv_id}: {out['title']}", conn=conn)
    if "pinned" in out:
        audit(audit_user(user), "conversation_pin",
              f"对话#{conv_id} {'置顶' if out['pinned'] else '取消置顶'}", conn=conn)
    return out


@router.get("/api/conversations/{conv_id}/llm-settings")
def get_conv_llm_settings(conv_id: int, provider_id: Optional[int] = Query(None),
                          conn=Depends(db_session), user=Depends(current_user)):
    """读「本会话 × 该模型」的 LLM 参数设置。

    ★ 2026-11-01 语义修正（米爸）：
      「会话中的设置是按照（会话+模型）维度来设置的，
        不是一个会话中所有模型按照同一套设置控制」
      ⇒ 本接口必须知道**哪个模型**：`?provider_id=71`。
        不传时按会话绑定/默认模型兜底，并在响应里回传 `provider_id` 让前端确认。

    响应同时返回：
      · `overrides`        该模型的会话级覆盖
      · `all_overrides`    全部模型各自的覆盖（前端切换模型时不必再请求一次）
      · `system_default`   **该模型**的系统默认（供界面显示"跟随默认=多少"）

    ⚠️ 只读 `conversations.llm_overrides`，**不碰 llm_providers**。
    """
    _own_conv(conn, conv_id, user)
    repo = ConversationRepo(conn)
    conv = repo.get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, 404)

    # 解析"这次问的是哪个模型"：显式 provider_id > 会话绑定 > 默认 chat 模型
    eff_pid = None
    row = None
    try:
        if provider_id:
            row = conn.execute("SELECT * FROM llm_providers WHERE id=?", (int(provider_id),)).fetchone()
            eff_pid = int(provider_id)
        if not row and conv.get("provider_id"):
            row = conn.execute("SELECT * FROM llm_providers WHERE id=?",
                               (int(conv["provider_id"]),)).fetchone()
        if not row:
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE status='active' AND model_type<>'embedding' "
                "AND is_default=1 ORDER BY priority DESC, id ASC LIMIT 1").fetchone()
        if row:
            eff_pid = row["id"]
    except Exception:
        pass

    ov = repo.get_llm_overrides(conv_id, eff_pid)
    all_ov = repo.get_llm_overrides_all(conv_id)
    sys_default = {}
    if row:
        try:
            mp = json.loads((row["model_params"] or "{}")) if row["model_params"] else {}
            sys_default = {
                "provider_id": row["id"], "provider_name": row["name"],
                "thinking_level": mp.get("thinking_level") or mp.get("thinking_mode") or "模型默认",
                "thinking_control": mp.get("thinking_control") or "tier",
                "context_window": row["context_window"], "max_tokens": row["max_tokens"],
                "temperature": row["temperature"],
            }
        except Exception:
            pass
    return {"conv_id": conv_id, "provider_id": eff_pid, "overrides": ov,
            "all_overrides": all_ov, "system_default": sys_default}


@router.put("/api/conversations/{conv_id}/llm-settings")
def set_conv_llm_settings(conv_id: int, body: dict = None, conn=Depends(db_session),
                          user=Depends(current_user)):
    """写「本会话 × 该模型」的 LLM 参数（只写 conversations，**不回写模型配置**）。

    body：
      · {"provider_id": 71, "thinking_level": "高"|"中"|"低"|"关闭"|""}
      · {"provider_id": 71, "context_window": 1048576|0}  0 = 跟随系统默认
      · {"provider_id": 71, "max_tokens": 8192|0}
      · {"provider_id": 71, "temperature": 0.1|null}
      · {"provider_id": 71, "clear": true}   只清**该模型**的覆盖
      · {"clear_all": true}                  清空本会话**所有模型**的覆盖

    ★ 2026-11-01：`provider_id` 必填（`clear_all` 除外）。
      语义是（会话+模型）维度 —— 不传 provider_id 就退化成"整个会话一套"，那是要修正的旧语义，
      所以**宁可报 400 也不静默按会话维度写**（静默写错比报错难查得多）。

    为什么"逐键恢复"而不是整体覆盖：
      用户可能只想把思考强度改回默认、上下文仍保持自定义。
      整体覆盖会把他没提的键一起抹掉（"我就想复位一个，结果全丢了"）。
    """
    _own_conv(conn, conv_id, user)
    repo = ConversationRepo(conn)
    if not repo.get_conversation(conv_id):
        return JSONResponse({"error": "Conversation not found"}, 404)
    body = body or {}

    if body.get("clear_all"):
        repo.set_llm_overrides_all(conv_id, {})
        audit(audit_user(user), "conversation_llm_settings_clear",
              f"会话#{conv_id} 清除全部模型的会话参数", conn=conn)
        return {"ok": True, "conv_id": conv_id, "overrides": {}, "all_overrides": {}}

    pid = body.get("provider_id")
    try:
        pid = int(pid) if pid is not None else None
    except (TypeError, ValueError):
        pid = None
    if not pid:
        return JSONResponse(
            {"error": "provider_id 必填（会话参数是「会话 + 模型」维度，不能只按会话设置）"}, 400)

    if body.get("clear"):
        repo.set_llm_overrides(conv_id, pid, {})
        # set_llm_overrides 传空 dict 时会把桶里所有键删掉 ⇒ 需要显式清空该桶
        repo.clear_llm_overrides_for(conv_id, pid)
        audit(audit_user(user), "conversation_llm_settings_clear",
              f"会话#{conv_id} 模型#{pid} 清除会话参数", conn=conn)
        return {"ok": True, "conv_id": conv_id, "provider_id": pid, "overrides": {}}

    cur = repo.get_llm_overrides(conv_id, pid)
    # 只接受白名单键，防止前端塞任意字段进这个 JSON
    _K = ("thinking_level", "context_window", "max_tokens", "temperature")
    for k in _K:
        if k not in body:
            continue
        v = body.get(k)
        if v is None or v == "" or v == 0:
            cur.pop(k, None)            # 传空/0 ⇒ 该键恢复系统默认
        else:
            if k == "thinking_level":
                # 2026-11-01 增「开启」：toggle（按开关）模式下的有效值
                if v not in ("关闭", "开启", "低", "中", "高", "模型默认"):
                    return JSONResponse({"error": "thinking_level 取值非法"}, 400)
                if v == "模型默认":
                    cur.pop(k, None)
                else:
                    cur[k] = v
            elif k == "context_window":
                try:
                    iv = int(v)
                except (TypeError, ValueError):
                    return JSONResponse({"error": "context_window 必须是整数"}, 400)
                if not (512 <= iv <= 2000000):
                    return JSONResponse({"error": "context_window 需在 512 ~ 2000000 之间"}, 400)
                cur[k] = iv
            elif k == "max_tokens":
                try:
                    iv = int(v)
                except (TypeError, ValueError):
                    return JSONResponse({"error": "max_tokens 必须是整数"}, 400)
                if iv <= 0:
                    cur.pop(k, None)
                else:
                    cur[k] = iv
            elif k == "temperature":
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    return JSONResponse({"error": "temperature 必须是数字"}, 400)
                if not (0 <= fv <= 2):
                    return JSONResponse({"error": "temperature 需在 0 ~ 2 之间"}, 400)
                cur[k] = fv
    repo.set_llm_overrides(conv_id, pid, cur)
    audit(audit_user(user), "conversation_llm_settings",
          f"会话#{conv_id} 模型#{pid} 设置参数: {json.dumps(cur, ensure_ascii=False)}", conn=conn)
    return {"ok": True, "conv_id": conv_id, "provider_id": pid, "overrides": cur}


@router.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: int, conn=Depends(db_session),
                        user=Depends(current_user)):
    """删除会话：级联清理消息与反馈（V2.3 优化：会话管理）。

    ★ B1-9：删除是**破坏性且不可逆**的操作（messages/feedback/artifacts 级联清理），
    此前只要猜到 conv_id 就能删别人的会话 —— 本次加归属校验（不可见即 404）。
    """
    repo = ConversationRepo(conn)
    _own_conv(conn, conv_id, user)
    repo.delete_conversation(conv_id)
    # ★ 2026-11-27：必须复用请求级 conn —— repo.delete_conversation 已在本连接开了写事务，
    #   另开连接会自己等自己 30s（真机实测删会话超时）。
    _convq.drop_conv(conv_id, conn=conn)
    # P1-4（2026-10-02）：级联清理该会话的工具结果 offload（会话没了，全文引用失去意义）
    # ★ 2026-11-02：必须传入请求连接 conn —— 上面的 repo.delete_conversation 已在本连接
    #   开了写事务（未提交）；不传 conn 时 cleanup 会开第二条连接抢写锁 = 自己等自己
    #   busy_timeout=30s（实测每次删除静默挂 30+ 秒，前端表现「点删除没反应」）。
    try:
        from agent.pipeline_parts import tool_offload as _to
        _to.cleanup_conversation(conv_id, conn=conn)
    except Exception:
        pass  # 级联清理失败不阻断删除主流程（offload 由 TTL 兜底）
    audit(audit_user(user), "conversation_delete", f"删除对话#{conv_id}", conn=conn)
    return {"ok": True}


@router.get("/api/upload/capabilities")
def upload_capabilities_api(model_id: int | None = Query(None),
                            conn=Depends(db_session), u=Depends(current_user)):
    """上传能力查询：前端据此禁用图片入口、填充 accept 与提示，不靠本地模型名猜测。"""
    return upload_capabilities(model_id, conn)


@router.post("/api/upload")
def upload_file(file: UploadFile = File(...), model_id: int | None = Form(None),
                conn=Depends(db_session), u=Depends(current_user)):
    """通用附件/图片上传（V2.3 优化：会话窗口富输入）。落盘 static/uploads/,返回可访问 URL。
    AI 建模：文档类附件自动进入文档管理（解析→分块→向量化→落库），逻辑同文件管理上传；
    响应携带 doc_id/parse_status/chunk_count/kb，前端据此展示入库状态。
    注意：必须为同步 def —— db_session 连接在线程池创建,async 端点跨线程使用会抛 sqlite3.ProgrammingError。
    ★ 2026-10-23：补 current_user 依赖 —— 此前上传归属恒为「未登录」，审计不可追责。
    ★ 2026-11-26：上传入口执行能力门禁 —— 不支持的图片直接 400（不再"收下后丢弃"），
      不支持的格式直接 400 并列出支持清单。"""
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXTS:
        return JSONResponse({
            "error": (f"不支持的文件类型 {ext or '(无扩展名)'}；支持："
                      + "、".join(SUPPORTED_FORMATS)),
            "code": "UNSUPPORTED_FORMAT",
            "supported_formats": SUPPORTED_FORMATS,
        }, 400)
    caps = upload_capabilities(model_id, conn)
    if ext in IMAGE_EXTS and not caps["image_upload_allowed"]:
        return JSONResponse({
            "error": caps["image_reason"],
            "code": "IMAGE_NOT_ALLOWED",
            "capabilities": caps,
        }, 400)
    try:
        # ⚠️ 2026-11-29 修复（ocr scan high）：原来 `read()` 先把整个文件读进内存，
        #   再比较大小 ⇒ 超大文件在返回 413 之前已被完整缓冲，可用来做内存耗尽型 DoS。
        #   多读 1 字节即可判定"超限"，无需把文件收全。
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
    except Exception as e:
        return JSONResponse({"error": f"读取文件失败: {e}"}, 400)
    if len(content) > MAX_UPLOAD_BYTES:
        return JSONResponse({"error": "文件超过 20MB 上限"}, 413)
    if not content:
        return JSONResponse({"error": "空文件"}, 400)
    name = f"{uuid.uuid4().hex[:12]}{ext}"
    upload_dir = os.path.join(STATIC_DIR, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    with open(os.path.join(upload_dir, name), "wb") as f:
        f.write(content)

    inline_supported = ext in (TEXT_INLINE_EXTS | IMAGE_EXTS)
    resp = {
        "url": f"/static/uploads/{name}",
        "filename": file.filename,
        "size": len(content),
        "is_image": ext in IMAGE_EXTS,
        # mode 让前端按「实际消费方式」提示，而不是上传完再猜：
        #   image_vision      → 图像已可随消息送入视觉模型
        #   image_ocr         → 模型不直接看图，发送时用文档库同一套 OCR 转成正文文本
        #   document_inline   → 文本可直接注入正文
        #   document_ingested → 已入文档库，靠知识引用消费（不一定能内联读全文）
        "mode": ("image_vision" if (ext in IMAGE_EXTS and caps["image_mode"] == "vision") else
                 ("image_ocr" if ext in IMAGE_EXTS else
                  ("document_inline" if ext in TEXT_INLINE_EXTS else "document_ingested"))),
        "inline_supported": inline_supported,
        "capabilities": caps,
    }
    # ── AI 建模：文档类附件自动进入文档管理（解析→分块→向量化→落库）──
    # 逻辑与「文件管理上传」完全一致（ingest_upload_document 共用入口）；
    # 图片附件不入库（image_ocr 在会话发送时按需 OCR，不写向量库、不污染检索）。
    # 失败不阻断附件主流程。
    if ext in DOC_INGEST_EXTS:
        try:
            from knowledge_pipeline import ingest_upload_document
            file_type = file.filename.split(".")[-1] if "." in file.filename else ""
            kb = ingest_upload_document(conn, file.filename, file_type, content,
                                        uploaded_by=audit_user(u), branch="global")
            resp["doc_id"] = kb.get("doc_id")
            resp["parse_status"] = kb.get("parse_status")
            resp["chunk_count"] = kb.get("chunk_count", 0)
            resp["kb"] = kb
            if kb.get("parse_status") == "failed":
                audit(audit_user(u), "file_upload",
                      f"附件入库文档管理失败: {file.filename} → {kb.get('error', '')[:120]}", conn=conn)
        except Exception as e:
            audit(audit_user(u), "file_upload",
                  f"附件入库文档管理异常(不阻断附件): {file.filename} → {str(e)[:120]}", conn=conn)
    audit(audit_user(u), "file_upload", f"上传附件: {file.filename} ({len(content)}B)", conn=conn)
    return resp


@router.get("/api/conversations/{conv_id}/messages")
def get_messages(conv_id: int, limit: int | None = None, before_id: int | None = None,
                 conn=Depends(db_session), user=Depends(current_user)):
    """会话消息列表。

    性能分页（P0 修复：长会话全量返回导致前端一次性渲染数千条消息、页面卡死）：
    - limit：只返回最近 limit 条（默认不传=全量，兼容旧调用）
    - before_id：向上翻页游标，只返回 id < before_id 的消息，配合 limit 逐批加载更早消息
    返回体：{messages: [...], total: 会话消息总数}（结构升级，前端已同步适配）

    ★ B1-9：加归属校验 —— 此前任何 conv_id 都能读到**别人会话的全部消息内容**，
    这是本次修复里数据暴露面最大的一个端点。
    """
    _own_conv(conn, conv_id, user)
    repo = ConversationRepo(conn)
    msgs = repo.list_messages(conv_id, limit=limit, before_id=before_id)
    total = repo.count_messages(conv_id)
    # 2026-09-25：带上「是否仍有待澄清」——前端据此决定历史澄清卡是**可作答**还是只读摘要。
    # 此前只读：刷新/重开会话后澄清卡变成一行文字、没有任何作答入口（用户反馈"没有输入入口"），
    # 而服务端 pending_clarify 还挂着 → 用户只能靠打新消息继续，且挂起状态永不清除。
    pending = None
    row = conn.execute("SELECT pending_clarify FROM conversations WHERE id=?", (conv_id,)).fetchone()
    if row and (row["pending_clarify"] or ""):
        try:
            import json as _pj
            pending = _pj.loads(row["pending_clarify"])
        except Exception:
            pending = None
    # 2026-10-16 R1：带上会话级绑定的主 Agent（main_agent），前端 selectConv 据此回填
    #   `window._convMainAgent`，使"这个会话一直由同一个主 Agent 执行"在刷新/切换会话后也成立
    #   （此前只靠 localStorage，与库里真实绑定易漂移）。空串=本会话从未绑定（待用户在发起时选）。
    main_agent = ""
    try:
        _ma = conn.execute("SELECT main_agent FROM conversations WHERE id=?", (conv_id,)).fetchone()
        main_agent = (_ma["main_agent"] or "") if _ma else ""
    except Exception:
        pass
    return {"messages": msgs, "total": total, "pending_clarify": pending,
            "main_agent": main_agent}


# RECOVERY_ENDPOINT_V1 断线恢复端点（2026-11-19）：对标 Dify「断线不致命」。
# 前端 SSE 流异常且无 done/error 终态时调本端点，按 finalize_key 取回本轮已固化内容，
# 避免让用户误以为「什么都没生成、只能从头重跑」。只读、不触发生成、无副作用。
@router.get("/api/conversations/{conv_id}/recovery")
def get_turn_recovery(conv_id: int, conn=Depends(db_session), user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # B1-9 归属校验：不可见即 404

    def _stream_run_info():
        """本轮帧日志 run 的对外摘要（**任何分支都要带**，含 found=False）。

        为什么不能只在"已固化"分支给：固化是节流/收口行为，进程被强杀或固化条件
        不满足时，用户看过的内容**只在帧日志里**。若此时 `found=False` 且不给
        run 信息，前端就没有任何入口把这些内容取回来 —— 又回到"刷新全没了"。
        """
        try:
            from services.run_frame_store import latest_run as _latest_run
            _sr = _latest_run(conn, conv_id) or {}
        except Exception:
            _sr = {}
        return {"stream_run_id": int(_sr.get("run_id") or 0),
                "stream_last_seq": int(_sr.get("last_seq") or 0),
                "stream_status": str(_sr.get("status") or ""),
                "stream_truncated": int(_sr.get("truncated") or 0)}

    key = _finalize_key_for_turn(conn, conv_id)
    if not key:
        return dict({"found": False, "reason": "no_user_turn"}, **_stream_run_info())
    row = None
    try:
        row = conn.execute(
            "SELECT id, content, card_data, msg_type FROM messages "
            "WHERE conversation_id=? AND role='assistant' AND finalize_key=? "
            "ORDER BY id DESC LIMIT 1", (conv_id, key)).fetchone()
    except Exception:
        return dict({"found": False, "reason": "query_failed"}, **_stream_run_info())
    if not row:
        return dict({"found": False, "reason": "no_finalized_message"}, **_stream_run_info())
    # 结构化中断原因（取自 P2 前移落库的 abort_reason）
    abort_code, abort_detail = "", ""
    try:
        _card = json.loads(row["card_data"] or "{}")
        _ex = (_card.get("exec") or {}) if isinstance(_card, dict) else {}
        abort_code = str(_ex.get("abort_reason") or "")
        abort_detail = str(_ex.get("abort_detail") or "")
    except Exception:
        pass
    # 编排 run_id：从本轮 stream 事件里取（若有），供前端跳「从检查点续跑」
    run_id = 0
    try:
        _r = conn.execute(
            "SELECT run_id FROM orch_stream_events WHERE conversation_id=? "
            "AND run_id>0 ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone()
        run_id = int(_r["run_id"] or 0) if _r else 0
    except Exception:
        pass
    # ★ 2026-11-19 方案B：**帧日志 run**（与本轮生成一一对应，可重放已生成内容）。
    #   与上面 `orchestrated_run_id` 是两个不同口径，**不可互换**：
    #     · orchestrated_run_id = 编排批次（agent_tasks.run_id）→ 只对编排轮有意义，
    #       前端拿它去调「从检查点续跑」；
    #     · stream_run_id       = 本轮帧日志（run_sessions.run_id）→ 每一轮都有，
    #       前端拿它去调 `/api/runs/{id}/frames` 把"当时滚过的内容"重建出来。
    return dict({"found": True, "message_id": int(row["id"]), "key": key,
                 "content": row["content"] or "", "msg_type": row["msg_type"] or "text",
                 "abort_reason": abort_code, "abort_detail": abort_detail,
                 "orchestrated_run_id": run_id}, **_stream_run_info())


# RECOVERY_ENDPOINT_V1 的补充口径（2026-11-19，方案B P1）：`/recovery` 之前只在
# 「本轮已固化落库」时才有东西可给。但固化是**节流/收口行为**，而进程被强杀、
# 或固化条件不满足时，用户看过的内容只在帧日志里 ⇒ 必须让前端知道"这轮有 run"，
# 才能给出「回放已生成内容」的入口。故 `/recovery` 的**每个分支**（含 found=False）
# 都带 `stream_run_id/last_seq/status/truncated` —— 这四个字段由 `_stream_run_info()` 统一给。


def _own_run(conn, run_id: int, user) -> dict:
    """run 归属校验：不可见即 404（与会话同一口径，见 `_own_conv`）。"""
    from services.run_frame_store import get_run
    run = get_run(conn, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    _own_conv(conn, int(run.get("conversation_id") or 0), user)
    return run


def _collect_frames(conn, run_id, after_seq=0, limit=4000):
    """按页读完某 run 的帧（`reconstruct` 需要全量，不能用单页）。"""
    from services.run_frame_store import read_frames as _read
    out, cursor, page = [], int(after_seq or 0), 800
    while len(out) < limit:
        rows = _read(conn, run_id, cursor, page)
        if not rows:
            break
        out.extend(rows)
        cursor = int(rows[-1]["seq"])
        if len(rows) < page:
            break
    return out[:limit]


# 方案B P1：帧日志回放（**只读**，绝不触发生成、绝不重放工具副作用）。
# 两种用法：
#   ① `last_event_id` 空 = 从头重建整段输出（前端刷新/重开时用，天然无重复：
#      它是"替换"而不是"追加"，见 12-chatsend.js 的 `_renderRunReplay`）；
#   ② 带游标 = 只取"我还没看过的部分"（SSE `id:` 行/`X-Last-Event-ID` 头，
#      为 P2 的"断线后台继续、重连接着冒字"预留；P1 阶段生成仍随连接停止）。
@router.get("/api/conversations/{conv_id}/live-run")
def conversation_live_run(conv_id: int, conn=Depends(db_session), user=Depends(current_user)):
    """刷新重载后探测：本会话是否有**正在后台续跑**的生成轮（第二档断连续跑）。

    返回 ``{active, run_id, last_seq, status}``：
      * active=True  ⇒ 前端应带游标调 ``/api/runs/{run_id}/subscribe`` 续显；
        这条 run 因刷新转了后台，LLM/工具还在跑、帧还在落库，**绝不能重发消息重跑流程**。
      * active=False ⇒ 没有后台续跑（本轮已自然结束 / 主动停止 / 未开启），
        前端按正常历史消息渲染即可。

    判据（缺一不可）：
      ① 帧日志开关开启；② 该会话最新 run 的 status='running'（未收口）；
      ③ owner_pid 是**本进程**（跨进程残留由启动 reap 已清，这里再挡一层）；
      ④ 该 run 确实登记在 detached registry（内存）—— 排除"别处还在正常流式"的误判。
    """
    from core.config import get as _cfg_get
    from services.run_frame_store import latest_run as _latest
    from services.detached_stream import get_registry as _get_reg
    out = {"active": False, "run_id": 0, "last_seq": 0, "status": ""}
    try:
        _own_conv(conn, int(conv_id), user)
        if not _cfg_get("session_resume", "enabled", True):
            return out
        if not _cfg_get("run_stream", "enabled", True):
            return out
        run = _latest(conn, int(conv_id)) or {}
        rid = int(run.get("run_id") or 0)
        if not rid:
            return out
        reg = _get_reg()
        # 该 run 必须在内存 registry 里（本进程断连转后台的那一条）
        d = reg.get(rid)
        if d is None or int(d.conv_id) != int(conv_id):
            return out
        if str(run.get("status") or "") != "running":
            return out
        out = {"active": True, "run_id": rid,
               "last_seq": int(run.get("last_seq") or 0),
               "status": "running"}
    except Exception:
        pass
    return out


@router.get("/api/runs/{run_id}/frames")
def get_run_frames(run_id: int, last_event_id: str = Query(""),
                   limit: int = Query(4000, ge=1, le=20000),
                   reconstruct: int = Query(1),
                   conn=Depends(db_session), user=Depends(current_user)):
    run = _own_run(conn, run_id, user)
    from services.run_frame_store import parse_last_event_id, reconstruct_from_frames
    after = parse_last_event_id(last_event_id)
    rows = _collect_frames(conn, run_id, after, limit)
    frames = []
    for r in rows:
        try:
            payload = json.loads(r["payload"] or "{}")
        except Exception:
            payload = {"_raw": str(r["payload"])[:500]}
        frames.append({"seq": int(r["seq"]), "type": r["event_type"], "data": payload})
    out = {"run_id": int(run_id), "status": run.get("status") or "",
           "cancel_reason": run.get("cancel_reason") or "",
           "last_seq": int(run.get("last_seq") or 0),
           "truncated": int(run.get("truncated") or 0),
           "message_id": int(run.get("message_id") or 0),
           "conversation_id": int(run.get("conversation_id") or 0),
           "frames": frames}
    if reconstruct:
        rec = reconstruct_from_frames(rows if after == 0 else _collect_frames(conn, run_id, 0, limit))
        out["reconstructed"] = {"content": rec["content"], "exec": rec["exec"],
                                "last_seq": rec["last_seq"]}
    return out


@router.get("/api/runs/{run_id}/subscribe")
async def subscribe_run(run_id: int, request: Request,
                        last_event_id: str = Query(""),
                        tail: int = Query(1),
                        max_wait_s: float = Query(0),
                        conn=Depends(db_session), user=Depends(current_user)):
    """按游标重放帧，run 仍在跑时可继续等待新帧（SSE）。

    ⚠️ **重放是纯展示**：帧里的 tool result 直接渲染，绝不重新调用工具 ——
    这是"续传不产生第二次副作用"的根本原因（配合 `tool_idempotency` 双保险）。
    """
    _own_run(conn, run_id, user)
    from services.run_frame_store import (parse_last_event_id, prepare_frame_replay,
                                          frame_sse, read_frames as _read, get_run as _get)
    from core.config import get as _cfg_get
    _cursor = parse_last_event_id(last_event_id or request.headers.get("x-last-event-id") or "")
    _poll = float(_cfg_get("run_stream", "tail_poll_s", 0.4) or 0.4)
    _maxw = float(max_wait_s or 0) or float(_cfg_get("run_stream", "tail_max_s", 60) or 60)

    # ★ 2026-11-23：订阅即"认领" —— 续 activity 时钟，阻止 detach grace 到期收口。
    #   放在循环内（每次 poll 都 touch）：页面开着就一直续，页面关了连接断开自然停。
    from services.detached_stream import get_registry as _get_reg
    _reg = _get_reg()

    async def _gen():
        yield "retry: 3000\n\n"
        _cur = _cursor
        _t0 = time.monotonic()
        _ping_at = _t0
        _meta = {}
        while True:
            _reg.touch(run_id)          # 有人在看 ⇒ 后台续跑继续，不要 60s 收口
            try:
                with db_conn() as _c:
                    _run = _get(_c, run_id) or {}
                    _rows = _read(_c, run_id, _cur, 400)
            except Exception:
                _run, _rows = {}, []
            if _rows:
                for _r in _rows:
                    yield frame_sse(run_id, _r["seq"], _r["event_type"], _r["payload"])
                    _cur = int(_r["seq"])
                continue
            _plan = prepare_frame_replay(_cur, _run.get("status"), _run.get("last_seq"),
                                         tail=bool(tail))
            # ★ 2026-11-24：决策了就必须执行 —— prepare_frame_replay 对「游标超尾」
            #   （客户端 seq > 服务端 max_seq，典型：进程重启后帧未落全 / 脏游标）的
            #   处置是 resume_from_seq=0 从头回放，但本循环此前只读了 plan["tail"]，
            #   从未应用 resume_from_seq ⇒ _cur 保持超前值，一行帧都读不到，
            #   直接 run_end —— 用户视角就是"点了恢复，什么都没续上"。
            #   真实案例 run 65：游标 65-28 > last_seq 24，24 帧回放全部漏掉。
            if _plan.get("replay") and int(_plan.get("resume_from_seq") or 0) < _cur:
                _cur = max(0, int(_plan["resume_from_seq"]))
                continue    # 回到循环头按新游标重读帧（_cur 递增，不会死循环）
            if not _meta:
                _meta = {"run_id": int(run_id), "status": _run.get("status") or "",
                         "last_seq": int(_run.get("last_seq") or 0),
                         "truncated": int(_run.get("truncated") or 0),
                         "mode": _plan["mode"], "cursor_ahead": int(bool(_plan["cursor_ahead"])),
                         "conversation_id": int(_run.get("conversation_id") or 0)}
                yield ("event: run_meta\ndata: "
                       + json.dumps(_meta, ensure_ascii=False) + "\n\n")
            if not _plan["tail"]:
                break
            if (time.monotonic() - _t0) >= _maxw:
                break
            await asyncio.sleep(max(0.05, _poll))
            if (time.monotonic() - _ping_at) > 5.0:
                _ping_at = time.monotonic()
                yield ": ping\n\n"
        yield ("event: run_end\ndata: " + json.dumps(
            {"run_id": int(run_id), "status": (_meta.get("status") or ""),
             "last_seq": int(_cur), "waited_s": round(time.monotonic() - _t0, 2)},
            ensure_ascii=False) + "\n\n")

    return StreamingResponse(_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})



def _turn_overrides(body) -> dict:
    """**仅单轮临时**的覆盖（`ChatIn.o_*`，程序调用才用，界面已不用）。

    ★ 2026-11-01 语义再修正（米爸）：会话设置是「**会话 + 模型**」维度，
      必须在**确定了实际用哪个 provider 之后**才读得到正确的桶。
      而路由层此刻还不知道（`provider_id` 可能为空，真实值要等意图识别后的
      `registry.get_provider_id(intent)`）⇒ 会话设置的读取**下沉到 execute/stream**。
      本函数只负责单轮临时值，避免在路由层读错模型。
    """
    ov = {}
    try:
        if (body.o_think or "").strip():
            ov["thinking_level"] = body.o_think.strip()
        if body.o_context and int(body.o_context) > 0:
            ov["context_window"] = int(body.o_context)
        if body.o_max_tokens and int(body.o_max_tokens) > 0:
            ov["max_tokens"] = int(body.o_max_tokens)
        if body.o_temperature is not None:
            ov["temperature"] = float(body.o_temperature)
    except Exception:
        return {}
    return ov


def _session_overrides(conn, conv_id: int, provider_id) -> dict:
    """读该**会话 × 该模型**的持久设置（`{}` = 全部沿用系统默认）。"""
    if not conv_id:
        return {}
    try:
        return ConversationRepo(conn).get_llm_overrides(int(conv_id), provider_id) or {}
    except Exception:
        return {}


@router.post("/api/conversations/{conv_id}/chat")
def chat(conv_id: int, body: ChatIn, conn=Depends(db_session), user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    conv = ConversationRepo(conn).get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, 404)

    branch = _resolve_work_branch(conn, body.branch)
    # P1-31（2026-10-09，多用户并发）：**每请求新建 Pipeline**，不用模块级单例。
    # 实测依据（`tools/verify/verify_pipeline_concurrency.py`）：
    #   8 线程并发下共享单例的请求级字段被覆盖 **7/8**；
    #   每请求新建为 **0/8**。构造成本仅 ≈0.001 ms，可忽略。
    # ⚠️ 必须在**函数体内**取实例，不能提到模块级（那就又变回单例了）。
    _pipe = get_pipeline()
    result = _pipe.execute(body.message, conv_id, branch, body.provider_id, body.attachments or [],
                           forced_intent=body.intent_override or None, skill_name=body.skill_name or None,
                           team=body.team or None,
                           ui_intent_override=body.intent_override or "",
                           scope_id=body.scope_id, scope_ids=body.scope_ids, scope=body.scope,
                           # 2026-11-01：只传**单轮临时**；会话设置（会话×模型维度）
                           # 由 execute 在确定 effective_provider 之后自己读，否则会读错模型桶
                           overrides=_turn_overrides(body),
                           user=user)
    return result


@router.post("/api/conversations/{conv_id}/chat/stream")
async def chat_stream(conv_id: int, body: ChatIn, conn=Depends(db_session),
                      user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """AI 输出流式（V2.3.2 优化）。SSE 事件流：stage 阶段 / token 增量 / done 结果 / error。

    ⚠️ **2026-10-04（P0-1）由 `def` 改为 `async def`** —— 此处原有一段注释断言
    "必须用同步 def + 同步生成器：db_session 连接在线程池创建，流式生成器在
    StreamingResponse 线程中执行 SQLite 读写，同步路径无跨线程问题"。
    **该论断的结论是错的**，已更正：
      · 同步 `def` 端点返回同步生成器时，Starlette 用 `iterate_in_threadpool` 消费，
        **每产出一帧都要占一次线程池线程**；而单轮编排实测 344~1155 s、
        anyio 线程池上限 40 ⇒ 约 30 个并发 SSE 就会打满线程池，
        **连与 SSE 无关的普通读接口也一起排队**。
      · 同步 SQLite 并不是理由：内部阻塞由 `iter_with_heartbeat_async` 的
        **自建 daemon 线程**承担，主协程只在 `await queue.get()` 处让出 ——
        SQLite 读写仍发生在 worker 线程（与 `check_same_thread=False` 的既有设置一致），
        并没有跑到 event loop 上。
    保留同步版 `iter_with_heartbeat`（flows.py 在用），两者语义一致、并存。
    """
    conv = ConversationRepo(conn).get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "Conversation not found"}, 404)

    import json as _json
    work_branch = _resolve_work_branch(conn, body.branch)

    # ── P1-3（2026-10-03 降级显式化）：任务开始前快照 LLM 降级累计计数 ──
    # 判据为什么用**累计数差值**而不是瞬时值 `stats.last_used_mock`：
    # 编排链路的子任务跑在 ThreadPoolExecutor 里、`llm_client` 是**进程单例**，
    # 瞬时值会被并发批次互相覆盖（最后一个子任务的状态冒充整批的状态）。
    # 累计计数只增不减 ⇒ 差值即"本轮实际发生过几次降级"，语义严格。
    # ⚠️ 已知局限：单例计数与多会话并发共存时会互相计入（偏保守，宁可多报不可漏报）；
    #    彻底隔离需 request-scoped 上下文（依赖入口带 conversation_id），留作后续。
    from core.sse import snapshot as _snap, degrade_delta as _delta
    from llm import llm_client as _llm_singleton   # 延迟导入：避免路由加载期即连库

    def _degrade_snapshot() -> dict:
        return _snap(getattr(_llm_singleton, "stats", {}) or {})

    _degrade_base = _degrade_snapshot()

    # ── P0-b（2026-10-25）会话级 trace：M1 挂载点 ──────────────────────
    # 为什么建在这里（execute_stream 体内之前）：conversation span 要覆盖
    # **用户感知的端到端**（含 SSE 心跳包装/降级告知），且 flush 需在流尾
    # finally 用独立连接做（请求级 conn 在流式循环里抢写锁 —— 同 _evbuf 刷库）。
    # tracer 经 _tracer= 显式传进 execute_stream（跨线程边界不能靠 ContextVar
    # 继承：pipeline 生成器跑在 sse worker 线程，与事件循环不同上下文）；
    # execute_stream 入口再 set 进 ContextVar 供 M3/M4/M5 同线程可见。
    # 开关 services.orch_span._enabled()（orch_span.enabled）→ 全链路零开销。
    from services.orch_span import ConversationTracer as _ConvTracer
    _tracer = _ConvTracer(conv_id)
    _tracer.begin_conversation()
    _conv_meta = {}   # done 帧里回填 intent/route（闭 span 时写入 meta）

    # ── 2026-11-23 第二档：断连续跑的进程级状态（提到 chat_stream 层级，
    #    让内层 _frames 构造与外层 event_stream 都能闭包访问）─────────────
    from services.detached_stream import get_registry as _get_reg, should_detach as _should_detach
    from core.config import get as _det_cfg
    _reg = _get_reg()
    _det_enabled = bool(_det_cfg("session_resume", "enabled", True))
    _det_grace = float(_det_cfg("session_resume", "detach_grace_s", 60) or 60)
    _reg.clear_stopped(conv_id)   # 新一轮：作废旧停止标记
    # ★ core/sse 的 detach 判定结果回传标记：内层 aclose(_frames) 时 core/sse 的
    #   finally 会判定 detach 并回调这里置 True；内层 finally 据此跳过断连收口
    #   （run 终态交给后台 on_done 写 done），避免 run 被误标 cancelled。
    _detach_claimed = [False]
    # ★ run_id 用 cell 在内层 _fr_open 建 run 后回写 —— chat_stream 层级看不到
    #   内层局部变量 _fr_run_id（曾在 _detach_decide 里直接引用它 ⇒ NameError ⇒
    #   判定被 core/sse 的 except 吞掉 ⇒ 刷新仍走 client_gone，实测两次踩此坑）。
    _det_run_id = [0]

    def _detach_decide():
        """core/sse 断连时调用：判定是否续跑，成立则回传标记供内层收口避让。"""
        _ok = _should_detach(_reg.consume_stopped(conv_id), _det_enabled, _det_run_id[0])
        if _ok:
            _detach_claimed[0] = True
        return _ok

    def _detach_mark_done(rid, cid):
        """后台排空到 DONE（整轮生成自然结束）→ 写 run 终态 done 并注销 registry。"""
        try:
            from services.run_frame_store import finish_run as _fr_fin
            with db_conn() as _dc:
                _fr_fin(_dc, int(rid), "done", "detached_natural")
        except Exception as _e:
            print("[detach] conv=%s run=%s 写终态失败：%r" % (cid, rid, _e), flush=True)
        try:
            _cur = _reg.get(int(rid))
            if _cur:
                _cur.reason = "natural"
            _reg.unregister(int(rid))
        except Exception:
            pass
        print("[detach] conv=%s run=%s 后台整轮完成，run=done" % (cid, rid), flush=True)

    def _detach_mark_cancelled(rid, cid):
        """后台排空被 /interrupt 或 grace 取消 → 写 run=cancelled，绝不写 done。"""
        try:
            _cur = _reg.get(int(rid))
            _reason = (_cur.reason if _cur and _cur.reason else "detached_cancelled")
            from services.run_frame_store import finish_run as _fr_fin
            with db_conn() as _dc:
                _fr_fin(_dc, int(rid), "cancelled", _reason)
        except Exception as _e:
            print("[detach] conv=%s run=%s 写 cancelled 终态失败：%r" % (cid, rid, _e), flush=True)
        try:
            _reg.unregister(int(rid))
        except Exception:
            pass
        print("[detach] conv=%s run=%s 后台被取消，run=cancelled（reason=%s）"
              % (cid, rid, locals().get("_reason", "?")), flush=True)

    def _on_detach(task, rid, cid):
        """SSE 包装器转入后台排空时回调：登记 task + 启动 grace watcher。"""
        _reg.register(int(rid), int(cid), task, None)
        d = _reg.get(int(rid))
        if d is not None:
            d.watcher = _detach_start_watcher(rid, cid, _det_grace)
        print("[detach] conv=%s run=%s 转后台续跑 grace=%.0fs"
              % (cid, rid, _det_grace), flush=True)

    def _detach_start_watcher(rid, cid, grace_s):
        """每条脱离 run 起一个 watcher：grace 内无订阅认领则收口。

        ★ 2026-11-24（run 68 实证：cancel_reason=grace_expired 但 3 秒后照样产出
          10,175 字正文）：**只 `task.cancel()` 是假停** —— 它停的只是"排空队列的
          drain task"，真正跑 LLM 的 worker 不受影响，于是出现
          「run 记账为取消（算失败）+ 正文照常落库（算成功）」的账实不符，
          而 grace 本意正是"用户走了就别再烧 token"。
          修法：到期时走**与 /interrupt 同一套协作式停止** ——
            ① `mark_stopped(conv_id)`：断连判定据此不再续跑；
            ② 取消已登记的子任务（`agent.orch_interrupt`），让 worker 在产出热路径上收敛；
            ③ 再 `task.cancel()` 停 drain。
          诚实说明：协作式停止的代价是"正在飞行的那一次 LLM 调用会跑完"
          （见 orchestration.py:286 的既有说明），所以**末尾仍可能出现少量正文**；
          这类"收口时已产出内容"的 run 由 `run_frame_store.reap_stale_runs` 的
          「有 assistant 消息 ⇒ 补 done」判据做会计纠正，不会污染成功率。
        """
        async def _watch():
            try:
                while True:
                    await asyncio.sleep(min(5.0, max(1.0, grace_s / 12.0)))
                    cur = _reg.get(int(rid))
                    if cur is None:
                        return                      # 已自然完成 / 已被停止
                    if _reg.expired_ids(grace_s):
                        if cur.task is not None:
                            cur.reason = "grace_expired"
                            # ① 写停止标记（最高优先级，防断连判定又续跑）
                            try:
                                _reg.mark_stopped(int(cid))
                            except Exception:
                                pass
                            # ② 协作式停子任务，让 worker 热路径收敛
                            try:
                                from agent.orch_interrupt import (active_run as _act,
                                                                  request_interrupt as _req_int)
                                with db_conn() as _gc:
                                    _ar = _act(_gc, int(cid))
                                if _ar:
                                    with db_conn() as _gc2:
                                        _req_int(_gc2, int(_ar["run_id"]),
                                                 reason="grace_expired")
                                    print("[detach] conv=%s run=%s grace 到期：已协作式停子任务 %s"
                                          % (cid, rid, _ar["run_id"]), flush=True)
                            except Exception as _e_st:
                                print("[detach] conv=%s run=%s grace 协作停止跳过：%r"
                                      % (cid, rid, _e_st), flush=True)
                            # ③ 停 drain
                            print("[detach] conv=%s run=%s grace=%.0fs 到期，收口"
                                  % (cid, rid, grace_s), flush=True)
                            cur.task.cancel()
                        return
            except asyncio.CancelledError:
                pass
        return asyncio.create_task(_watch())

    async def _event_stream_inner(deadline_ts=0.0, run_id_cell=None):
        # P1-2：首帧声明重连间隔（SSE 协议字段），并立刻产一帧心跳，
        # 让 nginx/网关在本轮第一个 LLM 请求发出前就看到"连接活跃"。
        yield "retry: 3000\n\n"
        yield ": connected\n\n"
        # P1-31（2026-10-09，多用户并发）：**每请求新建 Pipeline**（同 chat 端点）。
        # ⚠️ 建在生成器**体内**而非模块级/外层—— 建在外层等于每次请求建一个，
        #    但若提到模块级就退回单例了；建在体内保证「一个 SSE 连接 = 一个实例」。
        _pipe = get_pipeline()
        # ★★ 2026-11-19 方案B P0（RUN_STREAM_TEE_V1）：**本轮帧日志 run**。
        #   为什么建在这里：这是"一个 SSE 连接 = 一个 Pipeline 实例"的同一处，
        #   run 的生命周期与本轮生成严格一致（生成结束 = run 收口），
        #   而帧日志是**断线重连重放的唯一真源**（`services/run_frame_store.py`）。
        #   与 `orch_stream_events` 的分工：那张表只有 stage/tool（排障用），
        #   本 run 记全类型（含合帧后的 token/reasoning），用来把"已经滚过去的内容"
        #   在重连/刷新后原样重建出来。
        #   开关 `run_stream.enabled`（默认 True）；置 False ⇒ 不建 run、不写帧，
        #   行为逐字节回到改动前（连 SSE 帧都不会多出 `id:` 行）。
        #   ⚠️ 任何异常都只是"没有帧日志"，绝不影响本轮生成。
        _fr_run_id = 0
        _fr_tee = None
        _fr_closed = [False]

        def _fr_open():
            nonlocal _fr_run_id, _fr_tee
            try:
                from core.config import get as _fr_cfg
                if not _fr_cfg("run_stream", "enabled", True):
                    return
                from services.run_frame_store import new_run as _fr_new, FrameTee as _FrTee
                with db_conn() as _frc:
                    _fr_run_id = _fr_new(_frc, conv_id, {"branch": work_branch})
                # ★ 2026-11-23：回写 run_id 到 cell，供 chat_stream 层级的 detach 判定读取
                _det_run_id[0] = int(_fr_run_id)
                if run_id_cell is not None:
                    try:
                        run_id_cell[0] = int(_fr_run_id)
                    except Exception:
                        pass
                print("[run_stream] conv=%s run=%s 帧日志已开" % (conv_id, _fr_run_id), flush=True)
                _fr_tee = _FrTee(
                    _fr_run_id, conv_id, conn_factory=db_conn,
                    max_frames=int(_fr_cfg("run_stream", "max_frames", 2000) or 2000),
                    flush_frames=int(_fr_cfg("run_stream", "flush_frames", 40) or 40),
                    flush_interval_s=float(_fr_cfg("run_stream", "flush_interval_s", 0.4) or 0.0),
                    coalesce=bool(_fr_cfg("run_stream", "coalesce_tokens", True)))
            except Exception:
                _fr_run_id, _fr_tee = 0, None

        def _fr_close():
            """帧日志收口：落残留帧 + 写终态 + 把本轮落库消息与 run 对齐。

            幂等（`_fr_closed`），且在 `_client_gone` 早退**之前**调用 ——
            断连正是最需要帧日志的场景，早退后再收口等于白记。
            """
            if _fr_closed[0]:
                return
            # ★ 2026-11-23：detach 成功时 run 终态与 tee 收口交给后台 on_done，
            #   这里必须完全跳过 —— 否则内层断连收口会把 run 误标 cancelled/client_gone，
            #   与后台继续跑、稍后写 done 冲突（用户实测：刷新后任务被终止的假象）。
            if _detach_claimed[0]:
                print("[detach] conv=%s run=%s 内层收口让位给后台（detach 已认领）"
                      % (conv_id, _fr_run_id), flush=True)
                _fr_closed[0] = True
                return
            _fr_closed[0] = True
            if not _fr_run_id:
                return
            try:
                if _fr_tee is not None:
                    _fr_tee.close()
                if _client_gone:
                    _st, _rn = "cancelled", "client_gone"
                elif _fail_reason:
                    _st, _rn = "error", _fail_reason
                elif _last_event == "done":
                    _st, _rn = "done", "ok"
                else:
                    _st, _rn = "cancelled", "no_terminal_frame"
                from services.run_frame_store import finish_run as _fr_fin
                with db_conn() as _frc2:
                    # 本轮实际落库的 assistant 消息（用「本轮开始后的消息基线」判定，
                    # 不依赖各插入路径自觉回填 —— 见 run_frame_store.finish_run 的说明）
                    _mid = 0
                    try:
                        _mr = _frc2.execute(
                            "SELECT MAX(id) AS m FROM messages WHERE conversation_id=? "
                            "AND role='assistant' AND id>?",
                            (conv_id, int(_start_msg_id or 0))).fetchone()
                        _mid = int((_mr["m"] if _mr else 0) or 0)
                    except Exception:
                        _mid = 0
                    _fr_fin(_frc2, _fr_run_id, _st, _rn, _mid)
                print("[run_stream] conv=%s run=%s status=%s reason=%s frames=%s last_seq=%s%s"
                      % (conv_id, _fr_run_id, _st, _rn,
                         getattr(_fr_tee, "_stored", 0), getattr(_fr_tee, "last_seq", 0),
                         " truncated=1" if getattr(_fr_tee, "truncated", False) else ""),
                      flush=True)
            except Exception:
                pass      # 帧日志收口失败绝不影响用户可见结果

        _fr_open()

        # ⚠️ 客户端已断开标志：GeneratorExit 期间**禁止再 yield**
        # （CPython 会抛 "generator ignored GeneratorExit"，且该异常发生在收尾路径，
        #  比断连本身更难排查）。下面的 finally 必须先判这个标志才能补发降级告知。
        _client_gone = False
        _frames = None
        # ── B2-11 事件落库用的缓冲与状态（建在生成器体内，每请求独立）──
        # `_evbuf` 收 stage/tool 帧；`_orch_run_id[0]` 收到 done 后才拿到真批次号；
        # `_ev_flushing` 防同一次流里重复刷库（done 之后还有 token 帧时会再进循环）。
        _evbuf = []
        _evbuf_max = 200
        _orch_run_id = [0]
        _ev_flushing = False
        _et = None
        _maxr = 0
        _SER_TYPES = ("stage", "tool")
        _terminal = False   # P1-32：本流是否已发过 done/error（终态哨兵）
        # ★★★ 2026-11-06：**本轮消息基线 id** —— 收口兜底固化的幂等判据必须用它，
        #   不能用「库里最后一条是不是 assistant」。
        #   事故（conv 990485，用户报「发消息没反应」）：连发两条（5974「显出P1样板」/5975「先出 P1 样板」），
        #   两次 `POST /chat/stream` 都 200，**但一条 assistant 都没落库**。
        #   真因：发之前库里最后一条正好是**上一轮**的 assistant（5973）
        #   ⇒ 旧判据 `_lastrow.role == 'assistant'` 认定"本轮已固化" ⇒ 直接跳过兜底
        #   ⇒ 用户看到的是"消息发出去了，什么都没回来"（静默失败，最难查的一类）。
        #   新判据只表达一个事实：**本轮开始之后**有没有新增 assistant 行。
        _start_msg_id = 0
        try:
            with db_conn() as _bc:
                _br = _bc.execute(
                    "SELECT COALESCE(MAX(id), 0) AS m FROM messages WHERE conversation_id=?",
                    (conv_id,)).fetchone()
                _start_msg_id = int((_br["m"] if _br else 0) or 0)
        except Exception:
            _start_msg_id = 0
        # ── S1（2026-10-29）失败归因：把"为什么失败"变成可查的事实 ────────────
        # 背景（实测 @75eca26）：近 7 天 conversation span 有 73 条 error，
        #   `meta_json` 全为 `{}` —— 一条都说不出原因。这里补三个**可观测**的维度：
        #   · `_fail_reason`：失败类别（枚举，非自由文本，便于按列聚合）
        #   · `_last_event`：最后一个已转发的帧类型（`event: xxx`），回答"死在哪一步"
        #   · `_sent_any`：是否已向前端输出过任何正文帧（区分"一个字没出"与"说到一半断"）
        #   ⚠️ 只记观测到的事实，**不推测根因**（根因要靠日志/异常，不能在这里编）。
        _fail_reason = ""
        _last_event = ""
        _sent_any = False
        # ★★ 2026-10-29（用户反馈「无辜终止 + 重新打开只看到自己输入」，真库 conv 9754/9755 实证）：
        #   **转发层必须自己攒一份正文**，用于收口兜底固化。
        #   为什么不能只靠 agent 侧的 `_persist_partial_stream`：
        #     · conv 9754：8 轮工具 probe 后内部异常，**没有正文**（token 全带 key，
        #       属子任务实时输出）⇒ agent 侧 `候选字符=0` 静默跳过 ⇒ 库里 0 条；
        #     · conv 9755：客户端断开时 `async for _frames` **正常结束**（不是 GeneratorExit）
        #       ⇒ agent 侧的 except 分支一个都没命中（日志零记录）⇒ 固化从未执行。
        #   而这里（finally）**一定执行** —— span 已能记 error 就是证据。
        #   故：转发层逐帧攒一份"用户真的看到过的正文"，收口时若无终态又无 assistant 消息，
        #   就用它兜底落库。含子任务 key 的 token 也计入 —— 那正是用户在屏幕上看到的内容。
        _acc_text = []          # 本轮所有 token 的 delta（含子任务）
        _acc_len = [0]          # 已累积长度（增量计数，避免每帧 sum() 的 O(n²)）
        _acc_cap = 200000       # 上限（防异常流吃内存；约 200KB 远超单条消息实际长度）
        # ★ 2026-10-29：**执行过程也要攒**，否则兜底落的消息只有一句"未产出正文"，
        #   用户刷新后仍然看不到"这轮到底跑了哪些子任务/工具/思考"
        #   （正是用户反馈的「不清楚是什么环节输出的」）。
        #   结构对齐后端正常落库的 `card_data.exec`（见 stream.py 的 exec 构造），
        #   前端 `procBlocksHtml(cd.exec)` 据此还原时间线。
        _acc_exec = {"agent": "", "subtasks": [], "tools": [], "reasoning": [], "attempts": []}
        _acc_exec_cap = 8000   # reasoning 上限（与 stream.py 落库口径一致）

        # ★★ 2026-11-18（真库事故 conv 999999207）：**节流落盘检查点**。
        #   user 消息落了库、chat/stream 也启动了，33 秒后服务被 `taskkill /F` 强杀
        #   ⇒ 进程没有任何执行收尾代码的机会：前端 /messages/partial 来不及调，
        #     后端 GeneratorExit / CancelledError 固化分支也不会跑
        #   ⇒ 用户已看到的输出全部蒸发且不可恢复（服务端不记 SSE 正文）。
        #   既有兜底覆盖"用户点停止 / 客户端断开"，本检查点只补**进程被强杀**这一格。
        #   同步写但节流（默认 5s / 2000 字），SQLite 本地单行 upsert < 10ms。
        _ck_th = [None]

        def _ck_maybe_save():
            try:
                _n = _acc_len[0]
                if _n < 4:
                    return
                if _ck_th[0] is None:
                    from services.stream_checkpoint import Throttle
                    _ck_th[0] = Throttle()
                if not _ck_th[0].should(_n):
                    return
                from services.stream_checkpoint import save as _ck_save
                if _ck_save(conv_id, "".join(_acc_text), _acc_exec):
                    _ck_th[0].mark(_n)
            except Exception:
                pass          # 检查点失败绝不影响用户拿结果

        def _acc_frame(raw):
            """逐帧攒正文 + 执行过程。任何异常静默（绝不能影响转发）。"""
            try:
                if not (isinstance(raw, str) and raw.startswith("event: ")):
                    return
                _ei = raw.find("\n", 7)
                if _ei < 0:
                    return
                _typ = raw[7:_ei].strip()
                if _typ not in ("token", "agent", "subtask", "tool", "reasoning", "attempt"):
                    return
                _di = raw.find("data:")
                if _di < 0:
                    return
                _pl = _json.loads(raw[_di + 5:].strip())
                if _typ == "token":
                    if _acc_len[0] >= _acc_cap:
                        return
                    _d = _pl.get("delta") or ""
                    if _d:
                        _acc_text.append(_d)
                        _acc_len[0] += len(_d)
                        _ck_maybe_save()   # ★ 2026-11-18：节流落盘，防强杀丢输出
                elif _typ == "reasoning":
                    # 只收模型 CoT（kind != progress）；系统进度提示不属于"思考"
                    if _pl.get("kind") != "progress":
                        _cur = _acc_exec["reasoning"]
                        if sum(len(x) for x in _cur) < _acc_exec_cap:
                            _cur.append(_pl.get("delta") or "")
                elif _typ == "attempt":
                    # ★ 2026-11-19 P1-1：断点恢复时保住「跑过几次」的元数据。
                    #   只有 index/kind/chars（无正文）—— 正文由 stream 侧 locals 的
                    #   `_ac_attempts` 在固化时写入，两条兜底路径互补。
                    _ai = _pl.get("index")
                    if _ai is not None:
                        _item = next((x for x in _acc_exec["attempts"]
                                      if x.get("index") == _ai), None)
                        if _item is None:
                            _acc_exec["attempts"].append(
                                {"index": _ai, "kind": _pl.get("kind"),
                                 "chars": _pl.get("chars", 0)})
                elif _typ == "agent":
                    if _pl.get("status") == "done":
                        _nm = _pl.get("display_name") or _pl.get("name") or ""
                        if _nm:
                            _acc_exec["agent"] = str(_nm)
                elif _typ == "subtask":
                    _k = str(_pl.get("key") or "")
                    if not _k:
                        return
                    _item = next((x for x in _acc_exec["subtasks"]
                                  if x.get("key") == _k), None)
                    if _item is None:
                        _item = {"key": _k}
                        _acc_exec["subtasks"].append(_item)
                    for _sk, _dk in (("title", ""), ("status", ""), ("agent", "")):
                        if _pl.get(_sk):
                            _item[_sk] = _pl.get(_sk)
                    if _pl.get("latency_ms"):
                        _item["latency_ms"] = _pl.get("latency_ms")
                elif _typ == "tool":
                    # run 帧带 arguments / done 帧带 ok+result ⇒ 按 call_id 合并
                    _cid = str(_pl.get("call_id") or _pl.get("name") or "")
                    if not _cid:
                        return
                    _t = next((x for x in _acc_exec["tools"]
                               if x.get("_cid") == _cid), None)
                    if _t is None:
                        _t = {"_cid": _cid, "name": _pl.get("name") or ""}
                        _acc_exec["tools"].append(_t)
                        if len(_acc_exec["tools"]) > 60:
                            _acc_exec["tools"].pop(1)   # 只保留最近 60 条（防异常流撑爆）
                    if _pl.get("status") == "done":
                        _t["ok"] = _pl.get("ok")
                        _t["error"] = str(_pl.get("error") or "")[:200]
                        _t["arguments"] = _pl.get("arguments") or _t.get("arguments") or {}
                        _t["result"] = str(_pl.get("result") or "")[:2000]
                        if _pl.get("latency_ms"):
                            _t["elapsed_ms"] = _pl.get("latency_ms")
                    else:
                        if _pl.get("arguments"):
                            _t["arguments"] = _pl.get("arguments")
            except Exception:
                pass

        def _flush_evbuf():
            """把缓冲的 stage/tool 帧落库（幂等：刷完即清空）。

            ★ 2026-10-27（用户反馈「中途失败后之前输出的内容没有任何展示」）：
            **必须在断连路径也调用**。原实现只在收到 done/error 帧时刷，
            而客户端断开（切页/关标签/网络 reset → GeneratorExit）时：
              · 源生成器被 close，不再产出任何帧 ⇒ 永远等不到 done/error；
              · `finally` 又在 `if _client_gone: return` 处早退 ⇒ 缓冲**永久留在内存**。
            ⇒ 该轮 `orch_stream_events` **0 条**（真库 conv 9629 07:34:39 那轮实证），
              事后根本看不出"跑到哪一步、哪一步开始错" —— 断点保护丢的不只是正文，
              连归因线索一起丢了。
            """
            nonlocal _ev_flushing, _et
            if not _evbuf or _ev_flushing:
                return
            _ev_flushing = True
            try:
                from services.stream_event_recorder import record as _ser_record2
                with db_conn() as _evc:
                    for _f in _evbuf:
                        _ser_record2(_evc, conv_id, _f,
                                     run_id=int(_orch_run_id[0]),
                                     task_key="", max_per_run=_maxr)
                    _evc.commit()
            except Exception:
                pass          # 观测落库失败绝不影响主流程
            _evbuf[:] = []
            _ev_flushing = False
        # P1-1 停止生成：客户端断开（AbortController）→ Starlette 关闭生成器 → GeneratorExit
        # 在 yield 点抛出，这里放行让连接干净关闭；其余异常转为 error 事件（不中断会话）
        try:
            # P0-1：用**异步**包装器 —— 消费侧不占 anyio 线程池线程（见端点 docstring 的更正说明）
            from core.sse import iter_with_heartbeat_async
            # ══ P0 降级可见（2026-11-25）—— 让"静默兜底"在本轮执行过程中就看得见 ══
            # 架构评估实测：全仓 1361 处静默 `except`（69%），后果是失败模式对用户与
            # 开发者**同时不可见**（"结果怪怪的"但界面一切正常）。
            #
            # 为什么在这里建采集器：`iter_with_heartbeat_async` 的 worker 线程用
            # `copy_context()` 继承调用方上下文（该机制 2026-11-03 为 trace_id 修过），
            # ⇒ 只要在**调用它之前** set，`execute_stream` 内部任意深度的
            # `degrade.note()` 都会 append 到同一个 Collector 上 ——
            # 一处接入、全流生效，不必把 collector 传进 623 KB 的 stream.py。
            #
            # ⚠️ 边界：事件源自己新起的裸线程（未 copy_context）里的 note 只进全局聚合
            #   （看板可见），不进本轮的执行过程 —— 不假装覆盖全部。
            _dg_col = None
            try:
                from core import degrade as _deg
                _dg_col = _deg.collect()
            except Exception:
                _dg_col = None
            _frames = iter_with_heartbeat_async(
                _pipe.execute_stream(body.message, conv_id, work_branch,
                                     body.provider_id, body.attachments or [],
                                     # ★ 2026-10-16：前端不再发 forced_intent；澄清改选走 intent_override，
                                     #   且后端 team 分支会让主 Agent 覆盖它（用户所选主 Agent 为最高优先）。
                                     # 2026-11-07 P0-2：把「用户改选」显式透传给 stream，
                                     # 供样本回流记录真实原判（不能混用编排内部 forced_intent）
                                     ui_intent_override=body.intent_override or "",
                                     forced_intent=body.intent_override or None,
                                     skill_name=body.skill_name or None,
                                     team=body.team or None,
                                     scope_id=body.scope_id, scope_ids=body.scope_ids, scope=body.scope,
                                     # ★ 2026-10-17：澄清续答单轮化 —— 追加到原 user 消息，不新起一轮
                                     resume_of_user_msg_id=int(body.resume_of_user_msg_id or 0),
                                     resume_append=body.resume_append or "",
                                     # P0-b：会话级 tracer（M1→M2 显式传参，跨线程边界）
                                     # 2026-10-30：整轮墙钟 deadline（到点收尾、保留已产出）
                                     deadline_ts=deadline_ts,
                                     _tracer=_tracer,
                                     # 2026-11-01：只传单轮临时（会话设置由 execute 按 effective_provider 读）
                                     overrides=_turn_overrides(body),
                                     user=user),
                # P1-2：15 s —— 链路上最小 idle timeout 通常是 nginx 默认 60 s，取 1/4 留余量
                interval_s=15.0,
                # P1-33（2026-10-10）：空闲心跳改为可见 ping 事件（带当前阶段+已耗时）。
                # 实测背景：LLM 网关/embedding 故障时单步重试链达数分钟，注释帧 `: ping`
                # 前端无法展示 ⇒ 用户只看到无限转圈，以为系统死了。
                visible_ping=True,
                # ★ 2026-11-23 第二档：把断连续跑判定下沉到 SSE 包装器自身。
                #   断点：内层 finally 的 `if _client_gone: return` 会把断连异常吞成
                #   StopAsyncIteration，放在外层的断连钩子永远收不到 ⇒ 判定必须在这里
                #   （消费者退出、本生成器 finally 执行处），它是唯一稳定可见的点。
                detach_ctx={
                    "detach": lambda: _detach_decide(),
                    "on_detach": lambda task: _on_detach(task, _fr_run_id, conv_id),
                    "on_frame": lambda raw: _fr_tee.feed(raw) if _fr_tee else 0,
                    "on_done": lambda: (
                        (_fr_tee.close() if _fr_tee else None),
                        _detach_mark_done(_fr_run_id, conv_id)),
                    "on_cancel": lambda: _detach_mark_cancelled(_fr_run_id, conv_id),
                    # ★ 2026-11-24：转后台失败 ⇒ 撤销认领，让内层 finally 照常写终态。
                    #   （run 70 实证：不撤销 ⇒ 内层以为"后台接手了"而跳过，
                    #     后台其实没接 ⇒ run 永久 running。）
                    "on_detach_abort": lambda: _detach_claimed.__setitem__(0, False),
                } if (_det_enabled and _fr_run_id) else None,
            )
            async for raw in _frames:
                # ★★ P0（2026-11-25）：**转发 raw 之前**先把本轮新产生的降级事件交付出去。
                #   顺序是刻意的：done/error 一转发，前端就 `finishStream` 收口，
                #   之后再来的降级帧会被丢弃 ⇒ 那正好是"最后一步降级看不见"的盲区。
                #   先交付、再转发，保证终态帧到达时降级已经全部到手。
                #   任何异常都不得影响转发（降级可见性不能成为新的失败源）。
                if _dg_col is not None:
                    try:
                        from core.sse import to_sse_frame as _to_frame
                        for _dg in _dg_col.drain():
                            yield _to_frame({"type": "degrade", **_dg})
                    except Exception:
                        pass
                # P1-32（2026-10-10）：终态哨兵 —— 记录是否发过 done/error。
                # 实测事故（会话 9336 msg 3895/3896）：pipeline 内部吞掉 LLM 异常后
                # 生成器**正常 return**（不抛异常）⇒ 这里 except 抓不到、done 也没有
                # ⇒ 前端 _streaming 锁死、转圈到天荒地老；用户随后发的「重试」被当成
                # followup 投进已死的轮次，**永远不会被消费** —— 即"重试无任何响应"。
                # （本哨兵只认帧前缀，不解析 JSON —— 解析失败也不能影响转发。）
                if isinstance(raw, str) and raw.startswith(("event: done", "event: error")):
                    _terminal = True
                # S1：记录最后一个已转发帧的类型（失败时回答"死在哪一步"）。
                # 只取前缀，不解析 JSON —— 与上面的终态哨兵同一纪律（解析失败不能影响转发）。
                if isinstance(raw, str) and raw.startswith("event: "):
                    try:
                        _last_event = raw[7:raw.index("\n", 7)].strip()[:32]
                    except Exception:
                        _last_event = ""
                    # ★ 2026-11-25：`degrade` 与心跳同档 —— 它是**旁路通知**，
                    #   不是"已经给用户输出过正文"。若计入 `_sent_any`，
                    #   失败归因会把"一个字没出"误判成"说到一半断"。
                    if _last_event not in ("done", "error", "heartbeat", "retry",
                                           "connected", "degrade"):
                        _sent_any = True
                # ★ 2026-10-29：逐帧攒正文（收口兜底固化用；见 _acc_text 处的注释）
                #   放在事件录制**之前**且不受 `stream_event_log` 开关影响 ——
                #   这是"用户能否看到已生成内容"的问题，不是可选的观测项。
                _acc_frame(raw)
                # ── B2-11（2026-10-13）：编排关键事件落库 ──
                # 落点选这里，因为 `async for raw in _frames` 是**真正唯一的收口**：
                # 生成器内部 88 处 yield 分散、无收口（编排子任务的 _evq 队列只带子任务事件，
                # 主路径事件不经它）⇒ 改一处即可覆盖全部事件，不碰生成器语义。
                #
                # ⚠️ **run_id 只在最后一个事件（done）里才带**（`data.orch_run_id`，
                #    本次一并补上）⇒ 流中途拿不到批次号。**不缓冲的话只能落 run_id=0 的孤岛行**，
                #    那正是本项要修的"数据无法归到某次编排"的同一种毛病。
                #    故：**内存缓冲 → 收到 done 后带真 run_id 一次性刷入**。
                #    缓冲有上限（`_evbuf_max`），超了丢弃最旧的（防异常流把内存吃满）。
                # 只落 stage/tool（services/stream_event_recorder.PERSIST_TYPES）：
                # token 与 reasoning 是**逐字增量**，一次真实建模可达数百上千帧。
                # ⚠️ 落库用**独立连接**：请求级 `conn` 在流式循环里写会与主流程抢写锁。
                try:
                    from core.config import get as _cfg_get
                    if _cfg_get("stream_event_log", "enabled", True):
                        _maxr = int(_cfg_get("stream_event_log", "max_per_run", 200) or 0)
                        from services.stream_event_recorder import (
                            parse_frame as _ser_parse, record as _ser_record)
                        _et, _pl = _ser_parse(raw)
                        if _et == "done":
                            try:
                                _orch_run_id[0] = int((_pl.get("data") or {}).get("orch_run_id") or 0)
                            except Exception:
                                _orch_run_id[0] = 0
                            # P0-b：done 帧回带 intent/route ⇒ 闭 conversation span 时
                            # 写进 meta（monitor 页按 key 取；取不到留空，不编造）
                            try:
                                _d = _pl.get("data") or {}
                                for _k in ("intent", "route"):
                                    _v = str(_d.get(_k) or "").strip()
                                    if _v:
                                        _conv_meta[_k] = _v[:60]
                            except Exception:
                                pass
                        elif _et in _SER_TYPES:
                            _evbuf.append(raw)
                            if len(_evbuf) > _evbuf_max:
                                del _evbuf[:len(_evbuf) - _evbuf_max]
                except Exception:
                    pass  # 观测收集失败绝不影响用户拿结果
                # ── 缓冲刷库：收到 done/error 时执行一次 ──
                #   放在 yield **之前**：yield 之后代码要等下一次 __anext__ 才继续跑，
                #   而客户端断连（GeneratorExit）会让生成器停在 yield 处 ⇒ 缓冲永不清空。
                if _evbuf and _et in ("done", "error"):
                    _flush_evbuf()
                # ── 方案B P0（RUN_STREAM_TEE_V1）：记帧 + 给帧加 SSE `id:` 游标 ──
                # 为什么放在 `yield` 前最后一步、且用 `_out` 中转：
                #   上面所有判据（终态哨兵 / _last_event / _acc_frame / 事件录制）都
                #   依赖 `raw` **以 `event:` 开头**；加前缀后再回写 `raw` 会让它们全部
                #   静默失效（`startswith` 只是 False，不报错 —— 最难查的一类）。
                # 为什么每帧都要 `id:`：客户端游标必须跟着内容走。连续 token 会被
                #   合并成"最后一帧的序号"落库，故合并组内每个 token 的 seq 都发给
                #   客户端，游标才会停在与内容一致的位置（详见 run_frame_store 不变量 2）。
                #   `id:` 是 SSE 原生字段，旧前端按行只看 `event:`/`data:` ⇒ 忽略即兼容。
                _out = raw
                if _fr_tee is not None:
                    try:
                        _sq = _fr_tee.feed(raw)
                        if _sq:
                            _out = "id: %d-%d\n" % (_fr_run_id, _sq) + raw
                    except Exception:
                        pass        # 记帧失败不影响转发（观测旁路原则）
                yield _out
        except GeneratorExit:
            _client_gone = True
            # 断连止损：显式关闭心跳包装器 → 其内部会连带 close 事件源
            #（core/sse.py 的收尾逻辑；源生成器此时正跑在 worker 线程里，
            #  CPython 会抛 ValueError: generator already executing —— 属预期，吞掉即可）。
            try:
                if _frames is not None:
                    await _frames.aclose()
            except Exception:
                pass
            raise
        except asyncio.CancelledError:
            # ★★ 2026-11-19（conv 999999937 实证）：客户端断开/服务收尾时，
            #   ASGI 可能以 **CancelledError** 取消请求任务，而不是 GeneratorExit。
            #   CancelledError 在 Python 3.11+ 继承 BaseException ⇒ 旧代码既进不了
            #   GeneratorExit 分支（_client_gone 没置位），也进不了 except Exception
            #   ⇒ finally 把它记成 `no_terminal_frame / last_event=tool`，
            #   用户看到"服务端没发结束信号"这种似是而非的结论。
            #   这里与 GeneratorExit 同语义：标记客户端已离开、停掉事件源、原样抛出
            #   （取消语义不能吞，否则请求任务永不结束）。
            _client_gone = True
            try:
                if _frames is not None:
                    await _frames.aclose()
            except (asyncio.CancelledError, Exception):
                pass
            raise
        except Exception as _e:
            # P1-32：本分支也要置终态 —— 否则 finally 的兜底会再补一条 error，
            # 同一条流里出现**两条互相矛盾的错误提示**（门禁 I11e 实证抓到：
            # 除错分支那条 + 兜底那条）。兜底只在"从未发过终态"时才该出现。
            _terminal = True
            # ── S1（2026-10-29）：**真异常必须留下原因** ──────────────────
            # 这里补一个此前存在的语义错误：`_terminal` 的语义是"发过终态帧"，
            #   而 finally 用它决定 span 的 ok/error ⇒ **真抛出异常的一轮被记成 ok**
            #   （因为本分支把 _terminal 置了 True）。结果是"看起来成功、实际报错"。
            # ⇒ 用 `_fail_reason` 单独表达"这轮失败了"，与"是否已通知前端"解耦。
            _fail_reason = "exception:%s" % type(_e).__name__
            yield f"event: error\ndata: {_json.dumps({'message': str(_e)[:200]}, ensure_ascii=False)}\n\n"
        finally:
            # ── P0 降级可见（2026-11-25）：收尾清采集器 ────────────────────
            # 为什么在 finally 第一件事：collector 是 contextvar，不清会**泄漏到
            # 复用该 context 的下一轮**（Uvicorn 复用协程 task 时确实会），
            # 结果下一轮的执行过程中出现上一轮的降级卡 —— 比"看不见"更糟（张冠李戴）。
            # 剩余 pending 只进日志：此时已收到 done/error 或已断连，
            # **GeneratorExit 期间禁止 yield**，发不出去；但它们已在全局聚合里
            # （看板可见），不构成"静默"。
            try:
                if _dg_col is not None:
                    _dg_left = _dg_col.drain()
                    if _dg_left:
                        print("[degrade] conv=%s 收口时仍有 %d 条未交付降级：%s"
                              % (conv_id, len(_dg_left),
                                 ", ".join("%s×%s" % (x.get("where"), x.get("count"))
                                           for x in _dg_left[:8])), flush=True)
                    from core import degrade as _deg_r
                    _deg_r.reset_current()
            except Exception:
                pass
            # ── P0-b：会话 span 收口 + 落库（必须早于 _client_gone 早退）──
            # 客户端断开时本轮 span 同样有归因价值（"用户等到哪一步走的"）；
            # 且 GeneratorExit 期间禁止 yield，但**不禁止** DB 写（无 yield）。
            # 判据 _terminal：从未发过 done/error 的流（内部吞异常正常 return）⇒
            # conversation span 记 error（"哪一步开始错"的归因入口，P0-b 病灶②）。
            #
            # ── S1（2026-10-29）状态判定改为"多重事实"，不再用单一哨兵 ──────
            # 旧逻辑 `"ok" if _terminal else "error"` 有两个错误：
            #   ① 真异常被记成 ok（except 分支把 _terminal 置了 True）；
            #   ② 内部吞异常后正常 return 时记 error，但 meta 为空 ⇒ 无法归因
            #      （实测 73 条 error 的 meta_json 全是 `{}`）。
            # 新逻辑（优先级从上到下，**只表达观测到的事实，不推测根因**）：
            #   client_gone       → 用户/网络主动断开（须与"服务端故障"分开统计）
            #   _fail_reason 非空 → 真异常，带异常类型
            #   已发 done 帧      → ok
            #   其余              → no_terminal_frame：流悄悄结束，前端会一直转圈
            try:
                _m = dict(_conv_meta)
                if _client_gone:
                    _status, _reason = "error", "client_gone"
                elif _fail_reason:
                    _status, _reason = "error", _fail_reason
                elif _last_event == "done":
                    _status, _reason = "ok", "ok"
                else:
                    _status, _reason = "error", "no_terminal_frame"
                _m["reason"] = _reason
                # 三个归因维度：死在哪一步 / 有没有输出过内容 / 是否已通知前端
                _m["last_event"] = _last_event or ""
                _m["sent_any"] = 1 if _sent_any else 0
                _m["terminal_sent"] = 1 if _terminal else 0
                _tracer.end_conversation(_status, meta=_m)
                _tracer.flush()
            except Exception:
                pass   # 观测落库失败绝不阻断已完成的主流程
            # ★★ 2026-11-19 P0-C：**intent 回填**（真库实证 117/473 = 24.7% 会话 intent 为空）。
            #   根因（代码实读）：`conversations.intent` 的唯一写入点是
            #   `ConversationRepo.create_conversation()` 的 INSERT —— 由**创建方**在那一刻传入；
            #   **全仓没有任何代码在意图识别之后回填该字段**。
            #   于是凡绕过前端创建流程的会话（脚本 / API 直调 / 澄清续答新建）永远为空，
            #   哪怕它跑完了完整识别链路：117 条空值里 **103 条有消息**，title 全非空。
            #   后果：按意图归因的统计少算 1/4；按 intent 过滤排查会直接漏掉这些会话。
            #   判据：**只填空、不覆盖** —— 前端/人工显式指定过的值一律尊重。
            #   连接：独立 `db_conn()`（请求级 conn 在流式循环里抢写锁，同 _evbuf 刷库的理由）。
            #   位置：与 tracer.flush()/检查点清理同处收口，正常收口与断连路径都会执行。
            try:
                _ri = str(_conv_meta.get("intent") or "").strip()
                if _ri:
                    with db_conn() as _ic:
                        _ic.execute(
                            "UPDATE conversations SET intent=? WHERE id=? "
                            "AND (intent IS NULL OR TRIM(intent)='')",
                            (_ri[:60], conv_id))
            except Exception:
                pass   # 回填失败不影响任何用户可见结果
            # ── P0-2（2026-10-26）：上下文分块归因落库 ──
            # 与上面的 tracer.flush() 同理：观测在请求收口处统一落库（一次请求 = 一次装配），
            # 失败不阻断。`context_audit.trace_id` 与 `llm_usage_stats.trace_id` 同源 ⇒ 可 JOIN。
            try:
                from agent.context_audit import flush as _ctx_flush
                _ctx_flush()
            except Exception:
                pass
            # ★★ 2026-10-27（用户反馈「中途失败后之前输出的内容没有任何展示」）：
            #   **必须早于 `_client_gone` 早退**。断连时源生成器已 close、永远等不到
            #   done/error 帧 ⇒ 上面的"收到终态才刷"永远不会发生 ⇒ 该轮
            #   `orch_stream_events` 一条都没有（真库 conv 9629 07:34:39 那轮实证：
            #   正文 0 条 + 事件 0 条，事后无法回答"跑到哪一步、哪步开始错"）。
            #   与 `_tracer.flush()` / `_ctx_flush()` 同一位置、同一理由：
            #   GeneratorExit 期间禁止 yield，但**不禁止** DB 写。
            # ★ 2026-11-18：本轮已正常收口（含断连兜底路径）⇒ 删掉检查点。
            #   只有**进程被强杀**（finally 根本没机会执行）才会留下记录，
            #   下次启动由 services/stream_checkpoint.recover_all() 统一固化。
            #   必须早于 `_client_gone` 早退；失败静默（残留也会被启动时去重兜住）。
            try:
                from services.stream_checkpoint import clear as _ck_clear
                _ck_clear(conv_id)
            except Exception:
                pass
            _flush_evbuf()
            # ★★ 2026-10-29（用户反馈「无辜终止 + 重新打开只看到自己输入」）：
            #   **收口兜底固化** —— 这是本轮最后一道防线，必须早于 `_client_gone` 早退。
            #   触发条件（**只表达观测事实**）：本流从未发过终态帧（done/error）。
            #   覆盖两条真实事故路径（agent 侧固化都没执行）：
            #     · conv 9755：客户端断开 → `async for` 正常结束 → agent 侧 except 一个都没命中；
            #     · conv 9754：内部异常但**没有正文**（token 全带 key = 子任务输出）
            #       → agent 侧 `len<4` 静默跳过。
            #   行为：
            #     · 有攒到正文 → 落库 + 「已中断」说明后缀（内容一字不丢）；
            #     · 一个字都没有 → 落一条**如实说明**（不留"发了消息但没有任何回应"的空档）。
            #   幂等：库里最后一条已是 assistant ⇒ 跳过（正常 done 已落过 / agent 侧已固化）。
            # ★ 2026-11-23：detach 已认领 ⇒ 后台会跑完整轮并由 execute_stream 正常固化正文，
            #   内层这里绝不写「已中止」兜底消息（否则刷新后用户看到中止提示，正是本次 bug）。
            if not _terminal and not _detach_claimed[0]:
                # ★ 2026-11-19 问题2：原因分类前移，供有正文/无正文两支共用；
                #   旧实现只在无正文分支分类，有正文时写死「连接已中断」，
                #   误导为网络/输出上限（实测 conv 999999938 finish_reason 无 length）。
                try:
                    _ab_code, _ab_txt = _classify_abort(
                        _acc_exec, _client_gone, _fail_reason, _last_event)
                except Exception:
                    _ab_code, _ab_txt = "no_terminal_frame", "流在结束前中断，原因未记录"
                try:
                    _pending = "".join(_acc_text).strip()
                    with db_conn() as _pc:
                        _lastrow = _pc.execute(
                            "SELECT id, role FROM messages WHERE conversation_id=? "
                            "ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone()
                        # ★ 2026-11-06：判据从"末条是 assistant"改为"**本轮之后**新增了 assistant"。
                        #   前者会被上一轮的 assistant 骗过（详见 _start_msg_id 处的事故说明）；
                        #   `_start_msg_id=0`（基线取失败）时退回旧语义，宁可重复也不静默丢。
                        _already = bool(_lastrow and _lastrow["role"] == "assistant"
                                        and (_start_msg_id <= 0
                                             or int(_lastrow["id"]) > _start_msg_id))
                    if not _already:
                        if _pending:
                            # _ABORT_REASON_IN_TAIL_V1 文案带真实原因码，不再暗示「输出上限」。
                            # _ab_txt 若指明「工具/上游调用途中被取消」即如实呈现。
                            _tail = ("\n\n> ⏹ 本轮输出未正常收尾（以上为已生成内容，已保留）。"
                                     "\n> 原因[%s]：%s" % (_ab_code, _ab_txt) +
                                     "\n> 可直接重新发送这条消息继续。")
                            # ★ 2026-11-04：先闭合正文末尾**未配对**的 ``` 围栏 ——
                            #   否则「连接已中断」提示会落进代码块内部（真库实证 msg 5761：
                            #   21432 字正文围栏 13 个=奇数，末段 ```sysml 未闭合）。
                            try:
                                from agent.final_content import close_open_fences as _close_fences
                                _pending = _close_fences(_pending)
                            except Exception:
                                pass
                            _body = _pending + _tail
                        else:
                            # ★ 2026-11-06：不再写"连接中断或服务端异常"这种合并口径。
                            _cause, _cause_txt = _classify_abort(
                                _acc_exec, _client_gone, _fail_reason, _last_event)
                            _body = ("**本轮未产出正文，已中止**\n\n"
                                     "**原因**：%s\n\n"
                                     "**下一步**：%s" % (
                                         _cause_txt,
                                         "回到本会话直接重发这条消息即可（无需重启服务）"
                                         if _cause != "client_gone"
                                         else "确认网络/页面稳定后重发这条消息即可"))
                        # ★ 执行过程一并落库（对齐正常路径的 card_data.exec 结构）
                        #   前端 procBlocksHtml 据此还原时间线 ⇒ 刷新后仍能看到
                        #   "这轮跑了哪些子智能体/子任务/工具/思考"。
                        _exec = {}
                        _rs = "".join(_acc_exec["reasoning"])[:_acc_exec_cap]
                        if _rs.strip():
                            _exec["reasoning"] = _rs
                        if _acc_exec["agent"]:
                            _exec["agent"] = _acc_exec["agent"]
                        if _acc_exec["subtasks"]:
                            _exec["subtasks"] = _acc_exec["subtasks"]
                        if _acc_exec["tools"]:
                            _exec["tools"] = [
                                {k: v for k, v in t.items() if not k.startswith("_")}
                                for t in _acc_exec["tools"]]
                        # ★ 2026-11-06：中止原因结构化落库（复用前移结果，避免两处不一致）
                        _exec["abort_reason"] = _ab_code
                        _exec["abort_detail"] = _ab_txt
                        _card = _json.dumps({"exec": _exec}, ensure_ascii=False) if _exec else "{}"
                        # FINALIZE_WRITE_RECHECK_V1 同连接二次复查：写入前用 _wc 自己再查末条，
                        #   若本轮已有 assistant 固化消息则跳过 —— check/write 同一连接，
                        #   前端 commit_partial 的写入即时可见，消除跨连接竞态双写。
                        #   (实测 conv 999999938：前端「已停止生成」与服务端「连接已中断」同秒双写)
                        _recheck_skip = False
                        _finalize_key = ""
                        _inserted = 0
                        # ★★ 2026-11-20 修 NameError（断连兜底整段失效的真因）：
                        #   `_wc` 在本作用域**从未定义** —— ebc7f13 从 43a3f0e 搬这段时，
                        #   把 `with db_conn() as _wc:` 那两行丢了却沿用了变量名。后果是：
                        #   ① 下面复查 `_wc.execute(...)` 抛 NameError，被 `except Exception`
                        #      吞掉并把 `_recheck_skip` 置 False（看起来"复查没命中"，实则没跑）；
                        #   ② 紧接着 `_finalize_key_for_turn(_wc, ...)` 再抛一次，落到外层
                        #      `except` 只打一行"[route_persist_gone] 兜底固化失败：NameError"
                        #      ⇒ **兜底固化一次都没执行**，断连那轮的内容只剩帧日志里有。
                        #   实测：tmp/exp_disconnect2.py 中途 aclose ⇒ 该日志行稳定复现。
                        #   "check 与 write 用同一连接"的意图要成立，这条连接必须真的持有。
                        with db_conn() as _wc:
                            try:
                                _last2 = _wc.execute(
                                    "SELECT id, role, content FROM messages WHERE conversation_id=? "
                                    "ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone()
                                if _last2 and _last2["role"] == "assistant":
                                    _is_new = (_start_msg_id <= 0 or int(_last2["id"]) > _start_msg_id)
                                    _is_final = "以上为已生成内容" in ((_last2["content"] or ""))
                                    if _is_new and _is_final:
                                        _recheck_skip = True
                            except Exception:
                                _recheck_skip = False  # 复查失败则维持原行为（宁可重复也不静默丢）
                            # 根治层：唯一键 + INSERT OR IGNORE（DB 原子保证，跨连接也只落一条）
                            _finalize_key = _finalize_key_for_turn(_wc, conv_id)
                            if not _recheck_skip:
                                _cur = _wc.execute(
                                    "INSERT OR IGNORE INTO messages "
                                    "(conversation_id, role, content, msg_type, card_data, finalize_key) "
                                    "VALUES (?,?,?,?,?,?)",
                                    (conv_id, "assistant", _body, "text", _card, _finalize_key))
                                _inserted = _cur.rowcount
                                if _inserted:
                                    _wc.execute(
                                        "UPDATE conversations SET updated_at=CURRENT_TIMESTAMP "
                                        "WHERE id=?", (conv_id,))
                        if not _inserted:
                            print("[route_persist_gone] conv=%s 未写入：唯一键冲突或二次复查跳过 key=%s"
                                  % (conv_id, _finalize_key), flush=True)
                        print("[route_persist_gone] conv=%s 兜底固化 正文=%d 字 有内容=%s "
                              "子任务=%d 工具=%d 思考=%d 字"
                              % (conv_id, len(_pending), bool(_pending),
                                 len(_exec.get("subtasks") or []),
                                 len(_exec.get("tools") or []),
                                 len(_rs)), flush=True)
                    else:
                        print("[route_persist_gone] conv=%s 跳过：末条已是 assistant"
                              % conv_id, flush=True)
                except Exception as _pg_err:
                    # 兜底失败不能掩盖原始故障，但必须留痕（否则又是一次"静默丢内容"）
                    print("[route_persist_gone] conv=%s 兜底固化失败：%r"
                          % (conv_id, _pg_err), flush=True)
            # ── 方案B P0：帧日志收口（**必须早于 `_client_gone` 早退**）──────
            # 断连正是最需要帧日志的场景：早退后再收口等于"最该记的那一轮没记"。
            # 这里只做三件无 yield 的事（DB 写在 GeneratorExit 期间是允许的）：
            #   落残留帧 / 写 run 终态 / 把本轮 assistant 消息与 run 对齐。
            _fr_close()
            if _client_gone:
                return
            # P1-32：终态兜底 —— 流结束却从未发过 done/error ⇒ 必须补一条 error，
            # 让前端解锁（_streaming=false、停止按钮复位、失败横条出现）。
            # 没有这条，pipeline 内部任何"吞异常后正常返回"的路径都会让前端永久转圈。
            if not _terminal:
                # P1-36（2026-10-10）：本轮异常终止 ⇒ **生成期间投进来的补充指令不会被执行**
                #（follow-up 只在轮次边界消费，见 stream.py:1807）。用户点「重试」时看到的是
                # "已作为补充指令提交，本轮结束后并入处理"，而本轮已死 ⇒ 队列永久滞留
                # ⇒ 这正是"重发重试未有任何响应"的最后一块拼图：不告诉用户，他不知道要重发。
                _pending_fu = 0
                try:
                    from agent import followup as _fup
                    _pending_fu = int(_fup.pending_count(conv_id) or 0)
                except Exception:
                    _pending_fu = 0
                try:
                    _tail_code, _tail_txt = _classify_abort(
                        _acc_exec, _client_gone, _fail_reason, _last_event)
                except Exception:
                    _tail_code, _tail_txt = "no_terminal_frame", "未收到完成事件"
                _msg = ("执行流程异常终止（%s）：%s 本次未产出结果，"
                        "请直接重新发送消息重试；若反复出现，请联系管理员并给出该原因码。"
                        % (_tail_code, _tail_txt))
                if _pending_fu:
                    _msg += ("另检测到 %d 条生成期间提交的补充指令未被执行（本轮已终止），"
                             "请重新发送。" % _pending_fu)
                yield ("event: error\ndata: " + _json.dumps(
                    {"message": _msg}, ensure_ascii=False) + "\n\n")
            # P1-3：无论成功/失败，只要本轮发生过降级，**必须在流里显式说清楚**。
            # 对标 Manus/Dify：模型不可用或回退到非预期实现时必须在事件流里可见，
            # 而不是让用户拿着一段看起来正常的文字，误以为是目标模型的产出。
            try:
                d = _delta(_degrade_base, _degrade_snapshot())
                if d["mock_calls"] or d["fallback_calls"]:
                    yield ("event: degraded\ndata: " + _json.dumps({
                        "mock_calls": d["mock_calls"], "real_calls": d["real_calls"],
                        "fallback_calls": d["fallback_calls"],
                        "message": ("本次回答中有 %d 次调用未真实到达模型、由本地兜底（Mock）生成%s"
                                    % (d["mock_calls"],
                                       ("；另有 %d 次发生 Provider 回退" % d["fallback_calls"])
                                       if d["fallback_calls"] else "")),
                    }, ensure_ascii=False) + "\n\n")
            except Exception:
                pass   # 降级告知失败绝不阻断已完成的主流程

    async def event_stream():
        """流式入口的**语义闸**（2026-10-30，P0 缺口①②）。

        为什么在外面再包一层、而不是把 `_event_stream_inner` 整体缩进：
          · 内层是 400+ 行、承担落库/断点固化/降级告知等关键路径，
            整体缩进会让 diff 淹没真正的改动，评审时无法分辨"改了逻辑"还是"动了缩进"；
          · 薄包装让三件事一眼可见：关闭中拒流、并发名额、墙钟起点。

        ⚠️ **信号量必须在生成器内部持有**（`async with` 包住 `async for`）：
          写在端点函数里 `return StreamingResponse(gen())` 时函数已返回、信号量已释放，
          流的整个生命周期根本没被计入 —— 行业原话："Hold the semaphore inside the
          generator. Otherwise your limiter is measuring the wrong thing."

        ⚠️ **拒绝必须走 `event: error` 帧而非 HTTP 503**：
          走到这里时响应头已经发出（SSE 200 已建立），改状态码只会得到一个
          半开连接；用事件帧前端才能显示"服务忙，请稍后重试"并停止转圈。
        """
        import json as _j

        def _err_frame(msg, code, retry_after=None):
            _d = {"type": "error", "message": msg, "code": code}
            if retry_after is not None:
                _d["retry_after_s"] = retry_after
                _d["retryable"] = True
            return "event: error\ndata: %s\n\n" % _j.dumps(_d, ensure_ascii=False)

        # ① 关闭中：不再接新流。否则 lifespan 的在途计数永远归不了零。
        if _runtime_state.is_draining():
            yield _err_frame("服务正在重启，请稍后重新发送这条消息。", "draining")
            return

        # ② 同会话串行位（2026-11-26）：全局闸只限总并发，不限同一会话。
        #    带附件连发时前端会 abort 旧 SSE，但 abort 不停服务端任务 ⇒ 两轮并行、
        #    且两轮按 MAX(user id) 算出同一个 finalize_key。这里在会话维度只放一轮进来；
        #    后来的消息应通过 /queue 排队，前一轮 end() 后由前端 /queue/next 接续。
        _ticket = str(getattr(body, "queue_ticket_id", "") or "")
        if not _convq.begin(conv_id, _ticket):
            # 会话位已被占（多标签页 / 直接调 API / 前端竞态）：不拒绝、不并行，
            # 自动按原请求体排到队尾，前一轮 end() 后由 /queue/next 接续。
            _q = _convq.enqueue(conv_id, audit_user(user), body.model_dump(), body.message)
            if _q.get("ok"):
                yield "event: queued\ndata: %s\n\n" % _j.dumps({
                    "type": "queued", "ticket_id": _q["ticket_id"],
                    "position": _q["position"], "pending": _q["pending"],
                    "message": "本会话已有任务执行中，这条已自动排队，前一条完成后执行"
                }, ensure_ascii=False)
            else:
                yield _err_frame(_q.get("error", "排队失败"), "queue_full", retry_after=5)
            return

        # ③ 并发名额（排队 `runtime.queue_wait_s` 后仍无 ⇒ 快速失败）
        _gate = _runtime_state.stream_gate()
        try:
            await _gate.__aenter__()
        except _runtime_state.GateBusy:
            _convq.end(conv_id, _ticket)   # 会话位必须跟着释放，否则本会话队列永久卡死
            yield _err_frame(
                "当前并发会话已达上限（%d 路），请稍后重试。"
                % int(_runtime_state.stats().get("gate_limit") or 0),
                "busy", retry_after=5)
            return

        # ④ 整轮墙钟起点（拿到名额之后才算 —— 排队时间不该计入用户预算）
        _deadline = _runtime_state.compute_deadline()

        # ★ 2026-11-19：持有内层生成器引用，CancelledError 时主动 aclose ——
        #   取消若落在外层 `yield _f`（SSE 写出点），内层只会被 GC 延迟收尾，
        #   其 `_client_gone` 来不及置位 ⇒ span 误记 no_terminal_frame。
        #
        # ★ 2026-11-23 第二档：断连判定已下沉到 core/sse.iter_with_heartbeat_async 的
        #   detach_ctx（内层 finally 的 `if _client_gone: return` 会把异常吞成
        #   StopAsyncIteration，外层这里拿不到可靠的断连信号）。转后台、保活 worker、
        #   排空、grace 收口全部由那一层完成。这里恢复原语义，不重复处置。
        _inner = _event_stream_inner(deadline_ts=_deadline)
        try:
            async for _f in _inner:
                yield _f
        except asyncio.CancelledError:
            try:
                await _inner.aclose()
            except (asyncio.CancelledError, Exception):
                pass
            raise
        finally:
            _convq.end(conv_id, _ticket)   # 会话串行位：所有终态（含断连/取消/异常）都要释放
            await _gate.__aexit__(None, None, None)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/conversations/{conv_id}/summary")
def conversation_summary(conv_id: int, conn=Depends(db_session),
                         user=Depends(current_user)):
    """会话摘要（左侧任务列表 hover 信息卡用）。

    body: {summary, source, msg_count, updated_at, intent}
      source = "llm"（模型概括）/ "structured"（结构化概述降级）/ "empty"（无内容）

    2026-09-28 新增：此前前端 hover 卡是「取最后 1 条消息 → 去符号 → slice(0,140)」的
    **原文截断**，用户反馈"感觉像是直接截取了一段会话内容"。改为服务端真正概括，
    并带进程内缓存（按 msg_count 失效）。

    同时回传 msg_count / updated_at / intent：hover 卡的这几行此前依赖 DOM 上的
    `data-*` 属性，而**不同入口（未分组任务 / 项目分组）挂的属性并不一致**（用户反馈
    "项目下的会话 hover 展示与非项目下不一致"）。接口作为唯一真源后，前端可在属性缺失时回填，
    从机制上消除不一致。
    """
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    row = conn.execute(
        "SELECT updated_at, intent FROM conversations WHERE id=?", (conv_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "会话不存在"}, 404)
    repo = ConversationRepo(conn)
    # 取全量消息送摘要：模块内部只消费首尾若干条（首=需求背景，尾=结论），
    # 故这里不必传 limit —— 传了反而可能拿不到"首条用户请求"。
    msgs = repo.list_messages(conv_id)
    from services.conv_summary import summarize
    out = summarize(conn, conv_id, msgs)
    out["updated_at"] = row["updated_at"] or ""
    out["intent"] = row["intent"] or ""
    return out


@router.post("/api/conversations/{conv_id}/clarify-answer")
def clarify_answer(conv_id: int, body: dict = None, conn=Depends(db_session),
                   user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """内容级澄清回答：根据用户对澄清卡片（选择题/补充输入）的回答，构造续答输入并清空挂起。

    body: {answers: [{question_id, value}], note: "..."}（value=选择题选项文本或自定义补充；
          note=卡片末步「补充说明（选填）」的多行文本，**与 answers 同时生效**）
          或 {free_text: "..."}（**自由文本作答**：用户直接在主输入框打的那段话）
          或 {skip: true}（**跳过澄清**：2026-10-17 收口到本接口，此前前端直接发流
          ⇒ pending_clarify 永不清除，刷新后确认卡复活、下一条消息被当成澄清补充）
    返回 {ok, resume_text, append_text, resume_of_user_msg_id, free_text}——
      · resume_text：给 LLM 的续跑输入（含【澄清补充】标记 + 原请求复述，防循环）
      · append_text / resume_of_user_msg_id：**DB 层单轮化**用（米爸 Q1，2026-10-17）——
        前端把它们原样带回 /chat/stream，后端把 append_text 追加进触发本轮澄清的
        那条 user 消息，而不是新起一条 user 轮次（刷新后历史与直播一致）。

    2026-09-28 新增 note 字段：澄清卡改为「一次一题」向导后，末步是「补充说明（选填）」多行输入。
    此前只有 answers 一条路，note 若塞进 free_text 会把 answers **整体丢弃**（free_text 分支
    不吃 answers），故单独成字段追加在选项回答之后。

    2026-09-25 新增 free_text 分支：此前只有「选择题 answers」一条路，用户在**主输入框**
    打字提交并不构成澄清回答（既不构造 resume_text、也不清空挂起）→ 表现为"没有输入入口"
    且挂起状态永不清除（AI 会反复追问）。现支持把主输入框内容直接当作澄清补充。
    """
    import json as _j
    body = body or {}
    row = conn.execute("SELECT pending_clarify FROM conversations WHERE id=?", (conv_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "会话不存在"}, 404)
    if not (row["pending_clarify"] or ""):
        return JSONResponse({"error": "当前无待澄清问题（可能已作答或已过期）"}, 400)
    try:
        pending = _j.loads(row["pending_clarify"])
    except Exception:
        return JSONResponse({"error": "澄清状态异常，请刷新后重试"}, 400)
    questions = pending.get("questions") or []
    context = pending.get("context") or {}
    free_text = str(body.get("free_text") or "").strip()
    # ★ 2026-10-17（米爸 Q1 DB 层收口）：澄清补充的**追加文本**（进原 user 消息）。
    #   与 resume_text 的分工：resume_text 给 LLM（含"原请求"复述，防模型丢失上下文），
    #   append_text 进 DB 历史（原消息内容本身就是"原请求"，复述一遍会重复）。
    append_text = ""
    if body.get("skip"):
        # 2026-10-17：「跳过澄清」此前不走本接口 ⇒ pending_clarify 永不清除
        # （刷新后确认卡复活、下一条消息被当成澄清补充）。统一收口到本接口。
        resume_text = "【澄清补充】用户选择跳过澄清，请按现有信息直接继续执行，不要再次提问。"
        append_text = "\n\n———\n\n【澄清补充】用户选择跳过澄清，按现有信息继续执行"
    elif free_text:
        # 2026-10-27（截断清单 P2-D2）：4000 → 8000。澄清补充常是用户把整段约束/代码贴进来，
        #   4000 处腰斩后模型"接着半截话"执行（且无标记）。8000 覆盖绝大多数补充说明。
        resume_text = (
            "【澄清补充】用户在待澄清状态下直接补充了以下信息（请据此继续，无需再确认）：\n"
            + free_text[:8000]
            + f"\n\n原请求：{(context.get('input') or '')[:2000]}"
        )
        append_text = "\n\n———\n\n【澄清补充】" + free_text[:8000]
    else:
        qmap = {str(q.get("id")): q for q in questions}
        lines = []
        for a in (body.get("answers") or []):
            qid = str(a.get("question_id") or "")
            val = str(a.get("value") or "").strip()
            if not val:
                continue
            q = qmap.get(qid, {})
            lines.append(f"问题「{q.get('question') or qid}」→ 回答：{val}")
        # 2026-09-28：末步「补充说明（选填）」—— 只有 note、没选任何选项也算有效作答
        note = str(body.get("note") or "").strip()
        if note:
            lines.append("补充说明：" + note[:2000])
        if not lines and not body.get("skip"):
            return JSONResponse({"error": "请至少回答一个问题或填写补充说明"}, 400)
        resume_text = (
            "【澄清补充】用户已补充以下建模信息（请据此继续，无需再确认）：\n"
            + "\n".join(lines)
            + f"\n\n原请求：{(context.get('input') or '')[:2000]}"
        )
        append_text = "\n\n———\n\n【澄清补充】" + "\n".join(lines)
    conn.execute("UPDATE conversations SET pending_clarify='', updated_at=CURRENT_TIMESTAMP WHERE id=?",
                 (conv_id,))
    conn.commit()
    # ★ 2026-10-17：追认"本轮澄清"的消息对，供 /chat/stream 单轮化追加：
    #   澄清卡 = 本会话最后一条 msg_type='clarify'（pending 刚非空，即它）；
    #   触发user消息 = 澄清卡之前最近的一条 user 消息。
    _resume_of_uid = 0
    _card_id = 0
    try:
        _card = conn.execute(
            "SELECT id FROM messages WHERE conversation_id=? AND msg_type='clarify' "
            "ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone()
        if _card:
            _card_id = int(_card["id"])
            _u = conn.execute(
                "SELECT id FROM messages WHERE conversation_id=? AND role='user' AND id<? "
                "ORDER BY id DESC LIMIT 1", (conv_id, _card["id"])).fetchone()
            if _u:
                _resume_of_uid = int(_u["id"])
    except Exception:
        _resume_of_uid = 0     # 查不到不阻断作答：前端退回"新起一轮"的旧行为
    # ★ 2026-10-17（米爸反馈1·确认环节形态改造）：把用户的**实际回答**回写进澄清卡
    #   消息的 card_data.answered —— 历史渲染据此在「确认环节」里显示
    #   「已回答：<答案>」（含跳过/自由文本两态），不再从 user 消息追加文本反解析。
    #   ⚠️ 回写失败**不阻断作答**（挂起已清、续答照常）；下次渲染退回只读问题列表。
    if _card_id:
        try:
            import datetime as _dt
            _row = conn.execute("SELECT card_data FROM messages WHERE id=?", (_card_id,)).fetchone()
            _cd = {}
            if _row and _row["card_data"]:
                try:
                    _cd = _j.loads(_row["card_data"])
                except Exception:
                    _cd = {}
            if not isinstance(_cd, dict):
                _cd = {}
            _ans_lines = [str(a.get("value") or "").strip()
                          for a in (body.get("answers") or [])
                          if str(a.get("value") or "").strip()]
            _note_v = str(body.get("note") or "").strip()
            if _note_v:
                _ans_lines.append(_note_v)
            _ft_v = str(body.get("free_text") or "").strip()
            if _ft_v:
                _ans_lines.append(_ft_v)
            # ★ 2026-11-27：结构化答案（question_id + 原题 + 值）——多题时
            #   扁平 answers 无法对应「哪题答了什么」，去重指纹也需要题目原文。
            #   保留扁平 answers 供旧渲染兼容（05-markdown.js 的 join）。
            _qmap_ans = {str(q.get("id")): str(q.get("question") or "")
                         for q in (_cd.get("questions") or []) if isinstance(q, dict)}
            _ans_struct = []
            for _a in (body.get("answers") or []):
                _qid = str(_a.get("question_id") or "")
                _av = str(_a.get("value") or "").strip()
                if not _av:
                    continue
                _ans_struct.append({"question_id": _qid,
                                    "question": _qmap_ans.get(_qid, ""),
                                    "value": _av})
            _cd["answered"] = {
                "at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "answers": _ans_lines,          # 旧形态：扁平 value 列表
                "answers_detail": _ans_struct,  # 新形态：题目↔答案对应
                "skipped": bool(body.get("skip")),
            }
            conn.execute("UPDATE messages SET card_data=? WHERE id=?",
                         (_j.dumps(_cd, ensure_ascii=False), _card_id))
            conn.commit()
        except Exception:
            pass
    _n = len((body.get("answers") or []))
    _tail = '跳过' if body.get("skip") else (
        '自由文本' if free_text else (f"{_n} 条选项" + (f" + 补充说明" if (body.get("note") or "").strip() else "")))
    audit(audit_user(user), "clarify_answer", f"会话#{conv_id} 澄清回答（{_tail}）", conn=conn)
    return {"ok": True, "resume_text": resume_text, "append_text": append_text,
            "resume_of_user_msg_id": _resume_of_uid, "free_text": bool(free_text)}


@router.post("/api/conversations/{conv_id}/messages/partial")
def commit_partial_message(conv_id: int, body: dict = None, conn=Depends(db_session),
                           user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """固化「已生成但未完成」的 AI 输出（2026-09-25）。

    触发场景：用户点「停止生成」，或流式输出中直接提交了新消息（后者会 abort 上一轮）。
    此前两条路径都**只在浏览器 DOM 里渲染**（`renderMessage({id:0})`，无落库），
    后端在客户端断开时 `raise GeneratorExit` 直接放行 → 刷新即丢。
    现由前端在收口时调用本端点，把已生成内容写成一条 assistant 消息并返回 message_id，
    前端用真实 id 重渲染，保证「刷新后仍在」。

    body: {content: "已生成正文", stopped: true}——content 为空直接 400（不写空消息）。
    """
    body = body or {}
    content = str(body.get("content") or "").strip()
    if not content:
        return JSONResponse({"error": "无可固化内容（content 为空）"}, 400)
    repo = ConversationRepo(conn)
    if not repo.get_conversation(conv_id):
        return JSONResponse({"error": "Conversation not found"}, 404)
    suffix = "\n\n> ⏹ 已停止生成（以上为已生成内容）" if body.get("stopped", True) else ""
    # ── 去重（2026-10-10 修，实测会话 9335 出现两条几乎相同的 assistant 消息）──
    # ★根因：用户点停止时**正常完成路径可能已落过一条**，本端点又写一条
    #   ⇒ 库里两条内容相同（id=3884 len=2832 / id=3885 len=2853）。
    #   后端 `_persist_partial_stream` 已按内容去重，本端点是**另一条写入路径**，
    #   同样要防 —— 否则修了后端、前端这条路径仍会双写。
    #判据：最后一条 assistant 去掉中断后缀后，与本次内容相同 ⇒ 不重复写。
    # ⚠️2026-10-10 P0 修复（settrace 实测取证，勿回退）：
    #   ① SELECT 必须**带上 id 列** —— 原写法只 SELECT role, content，
    #      而下面 return 要取 `_last["id"]` ⇒ 命中去重时抛
    #      `IndexError: No item with that key` ⇒ 被下面 except 吞掉
    #      ⇒ **去重从未真正生效过**（会话 9336 实测：正常落库 + 停止固化 = 2 条）。
    #   ② 查重失败必须**留痕**（原来 `pass` 静默，与"兜底必须可见"相悖）。
    #      判红口径见 tools/verify/verify_dedup_and_finalize_hint.py。
    try:
        _last = conn.execute(
            "SELECT id, role, content FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1",
            (conv_id,)).fetchone()
        if _last and _last["role"] == "assistant":
            _lc = (_last["content"] or "").strip()
            _marker = "以上为已生成内容"
            if _marker in _lc:
                # 已是固化消息：本次内容若已被它覆盖则跳过
                _lc_body = _lc.split("> ⏹", 1)[0].strip()
                if _lc_body == content.strip() or _lc_body.startswith(content.strip()[:200]):
                    return {"ok": True, "id": _last["id"], "deduped": True}
            elif _lc == content.strip() or (len(_lc) >= 200
                                            and content.strip().startswith(_lc[:200])):
                return {"ok": True, "id": _last["id"], "deduped": True}
    except Exception as _dedup_err:
        # 查重失败**不阻断固化**（宁可多写一条，也不能丢内容），但必须留痕：
        # 静默 pass 会让"去重失效"这类缺陷完全不可见（2026-10-10 就是这么漏了一整天）。
        print(f"[commit_partial] 去重判据异常，会退化为写入一条：{_dedup_err!r}")
    # FINALIZE_KEY_UNIQUE_ROUTER_V1 根治层：与服务端兜底共用确定性键 + DB 唯一约束（跨请求竞态彻底消除）
    try:
        _fkey = _finalize_key_for_turn(conn, conv_id)
        _cur = conn.execute(
            "INSERT OR IGNORE INTO messages "
            "(conversation_id, role, content, msg_type, card_data, finalize_key) "
            "VALUES (?,?,?,?,?,?)",
            (conv_id, "assistant", content + suffix, "text", "{}", _fkey))
        if _cur.rowcount:
            mid = int(_cur.lastrowid)
            conn.execute("UPDATE conversations SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (conv_id,))
            # ★ 2026-11-21（conv 999999977 msg 7203 实证）：**前端停止固化的代码必须一并归档**。
            #   用户点「停止」时已完整生成的 SysML 代码此前只进 messages ⇒ 产物入口/
            #   版本链里没有这轮产出（实测 14k 字用例视图代码、产物 0 条）。
            #   与服务端兜底 `_persist_partial_stream` 同口径（两条固化路径都要归档）。
            #   ⚠️ 单独 try 包住：归档失败不连累消息固化，失败必须留痕。
            try:
                from agent.utils import _archive_artifacts as _archive
                _archive(conn, conv_id, mid, "{}", content + suffix, "chat",
                         created_by=audit_user(user))
            except Exception as _ar_err:
                print(f"[commit_partial] 固化消息归档失败（消息已保住）：{_ar_err!r}")
        else:
            # 唯一键冲突：本轮已由服务端兜底固化 ⇒ 返回那条 id，前端据此重渲染
            _exist = conn.execute(
                "SELECT id FROM messages WHERE conversation_id=? AND finalize_key=? "
                "ORDER BY id DESC LIMIT 1", (conv_id, _fkey)).fetchone()
            mid = int(_exist["id"]) if _exist else 0
            print(f"[commit_partial] 唯一键命中，复用已固化消息 id={mid} key={_fkey}")
    except Exception as _fk_err:
        # 迁移未执行/旧库无列时回退原路径（向后兼容），但留痕
        print(f"[commit_partial] 唯一键路径异常，回退 repo 写入：{_fk_err!r}")
        mid = repo.add_assistant_message(conv_id, content + suffix, msg_type="text")
    audit(audit_user(user), "conversation_partial_commit", f"会话#{conv_id} 固化已生成内容（{len(content)} 字）", conn=conn)
    return {"ok": True, "id": mid}


@router.post("/api/conversations/{conv_id}/followup")
def post_followup(conv_id: int, body: dict = None, conn=Depends(db_session),
                  user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """投递 follow-up（2026-10-07，P1-② 阶段 1）：**在生成过程中**追加指令。

    场景：Agent 还在跑（正在调工具/正在流式输出），用户发现漏说了什么，
    直接补一句 —— 不用等这一轮跑完，也不用打断它。
    当前轮结束后，ReAct 循环会在**轮次边界**取走队列并重启一轮。

    body: {message: "补充指令"}

    ⚠️ **为什么必须校验会话归属**：`agent` 是**模块级单例**、follow-up 队列按
    `conv_id` 分槽。若不校验归属，任何登录用户都能往**别人**的会话投指令，
    而那轮对话**会把这段指令当作用户本人说的**执行 ⇒ 越权注入。
    （与 MEMORY「服务端强制过滤，不信前端传参」同族。）
    """
    from agent import followup as _fup
    body = body or {}
    msg = str(body.get("message") or "").strip()
    if not msg:
        return JSONResponse({"error": "补充指令不能为空"}, 400)
    uid = None
    if isinstance(user, dict):
        uid = user.get("id")
    row = conn.execute("SELECT user_id FROM conversations WHERE id=?", (conv_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "Conversation not found"}, 404)
    owner = row["user_id"] if row["user_id"] not in (None, 0) else None
    # 口径：会话无 owner（历史数据/系统建）⇒ 不拦；有owner ⇒ 必须匹配。
    # ⚠️ `uid` 为 None（匿名/enforce_login 关闭）时也要求匹配 —— 这是安全默认：
    #    宁可"匿名投不进去"，也不可"匿名能往他人会话注入指令"。
    if owner is not None and uid != owner:
        return JSONResponse({"error": "无权向该会话投递指令"}, 403)
    if not _fup.push(conv_id, msg):
        return JSONResponse({"error": "投递失败（指令为空或会话号非法）"}, 400)
    pending = _fup.pending_count(conv_id)
    audit(audit_user(user), "conversation_followup",
          "会话#%d 投递 follow-up（%d 字，待处理 %d 条）" % (conv_id, len(msg), pending), conn=conn)
    return {"ok": True, "pending": pending}


# ── 2026-11-26 同会话串行队列：前一轮未结束 ⇒ 后续排队；未开始可撤回 ──────────
# 与 followup 的区别：followup 是「并入当前轮」的纯文本补充；这里的每条是**独立下一轮**，
# 携带完整 ChatIn（含附件、主 Agent、建模范围），1 票 = 1 条 SSE = 1 个 finalize_key。
@router.post("/api/conversations/{conv_id}/queue")
def post_turn_queue(conv_id: int, body: ChatIn, conn=Depends(db_session),
                    user=Depends(current_user)):
    _own_conv(conn, conv_id, user)
    # 纯文本为空时只有带附件才合法（前端「只传了文件」会给中性指令，但仍允许旧客户端只带附件）
    if not str(body.message or "").strip() and not (body.attachments or []):
        return JSONResponse({"error": "排队任务不能为空"}, 400)
    payload = body.model_dump()
    payload["queue_ticket_id"] = None   # 票号只由服务端发放，不接受客户端自带
    r = _convq.enqueue(conv_id, audit_user(user), payload, body.message)
    if not r.get("ok"):
        return JSONResponse({"error": r.get("error", "排队失败")}, 400)
    audit(audit_user(user), "conversation_turn_queued",
          "会话#%d 排队 %s（第 %d 位）" % (conv_id, r["ticket_id"], r["position"]), conn=conn)
    return {"ok": True, "ticket_id": r["ticket_id"], "position": r["position"],
            "pending": r["pending"]}


@router.get("/api/conversations/{conv_id}/queue")
def get_turn_queue(conv_id: int, conn=Depends(db_session), user=Depends(current_user)):
    _own_conv(conn, conv_id, user)
    return {"items": _convq.pending(conv_id), "active": _convq.is_active(conv_id)}


@router.post("/api/conversations/{conv_id}/queue/next")
def next_turn_queue(conv_id: int, conn=Depends(db_session), user=Depends(current_user)):
    """上一轮收口后取下一票；前端拿到 body 才开新的 SSE，保证 1 票 1 轮。"""
    _own_conv(conn, conv_id, user)
    if _convq.is_active(conv_id):
        return {"item": None, "reason": "active"}
    item = _convq.claim_next(conv_id)
    return {"item": item, "reason": "" if item else "empty"}


@router.delete("/api/conversations/{conv_id}/queue/{ticket_id}")
def cancel_turn_queue(conv_id: int, ticket_id: str, conn=Depends(db_session),
                      user=Depends(current_user)):
    """只撤回未开始的票；已进入执行返回 409，引导改用 /interrupt。"""
    _own_conv(conn, conv_id, user)
    r = _convq.cancel(conv_id, ticket_id, audit_user(user))
    if r.get("started"):
        return JSONResponse({"ok": False, "started": True,
                             "error": "该任务已开始执行，请使用「停止」中断"}, 409)
    if not r.get("ok"):
        return JSONResponse({"ok": False, "error": r.get("error", "任务不存在")}, 404)
    audit(audit_user(user), "conversation_turn_cancelled",
          "会话#%d 撤回排队任务 %s" % (conv_id, ticket_id), conn=conn)
    return {"ok": True, "started": False, "pending": r.get("pending", 0)}


@router.post("/api/conversations/{conv_id}/redraw-confirm")
def redraw_confirm(conv_id: int, body: dict = None, conn=Depends(db_session),
                   user=Depends(current_user)):
    """P3 replanning：应答「重画确认卡」（v2 §4.8，默认关 ⇒ 平时无此卡）。

    body: {confirm_id?: str, action: "approve"|"keep"|"supplement"}

    ⚠️ **归属校验是必须的**（同 followup 端点 B1-9）：确认卡按 conv_id 分槽，
    未校验归属则任何登录用户都能替别人"批准重画" —— 而那会**真的改动
    别人的执行计划**（越权写操作，比注入指令更严重）。

    失败一律返回"维持原计划"语义（`ok=false` + `action=keep`）：
    用户点了按钮但没生效时，若后端沉默或报错，前端无从判断该不该重试；
    而重画是可选能力，误重试的代价远大于漏重试。
    """
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验（越权写操作防线）
    body = body or {}
    action = str(body.get("action") or "keep")
    cid = str(body.get("confirm_id") or "")
    try:
        from services import replan_confirm as _rcfm
    except Exception:
        return JSONResponse({"ok": False, "error": "确认卡能力不可用", "action": "keep"}, 503)
    try:
        r = _rcfm.resolve(conv_id, cid or None, action)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:120], "action": "keep"}, 200)
    # ⚠️ 失败时 `action` 必须**归一为 keep**，不能回显请求里的值：
    #   前端 `procMarkRedrawConfirmed(confirmId, action)` 拿它决定卡片终态文案。
    #   若这里回显 "approve"，用户点了批准但后端没受理，卡片却显示
    #   "✓ 已批准重画" —— 与实际"维持原计划"相反，且完全静默。
    _eff = ((r or {}).get("action") or "keep")
    if not (r or {}).get("ok"):
        _eff = "keep"
    audit(audit_user(user), "conversation_redraw_confirm",
          "会话#%d 重画确认卡应答（%s→%s，expired=%s）"
          % (conv_id, action, _eff, bool((r or {}).get("expired"))), conn=conn)
    return {"ok": bool((r or {}).get("ok")), "action": _eff,
            "reason": (r or {}).get("reason") or "",
            "expired": bool((r or {}).get("expired"))}


def _own_message(conn, msg_id: int, user) -> int:
    """按消息 id 反查会话并校验归属（不可见即 404），返回 conversation_id。

    2026-11-29 修复（ocr scan high）：反馈/质量/摘要三类端点此前只认 msg_id 就直接写库，
    既不解析所属会话也不调 `_own_conv` ⇒ 任何登录用户都能对**他人会话**的消息
    写反馈、打 up/down、改 card_data.summary（污染质量信号与结论速览）。
    """
    row = conn.execute("SELECT conversation_id FROM messages WHERE id=?", (int(msg_id),)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="消息不存在")
    _cid = int(row["conversation_id"] or 0)
    _own_conv(conn, _cid, user)
    return _cid


@router.post("/api/messages/{msg_id}/feedback")
def message_feedback(msg_id: int, body: dict, conn=Depends(db_session),
                     user=Depends(current_user)):
    """评审动作反馈（approve/reject/modify + 兼容历史 wrong/corrected）。

    ⚠️ 2026-10-29：新增**白名单校验**（原先零校验，脏值可落库 ⇒ 污染统计口径）。
       取值域单一真源：`core/feedback_types.py`。
       ⚠️ 本端点记录的是**评审动作**（流程裁决），**不是**用户质量差评 ——
       质量信号走 `/api/messages/{msg_id}/quality`（up/down），两者分列存储。
    """
    from core.feedback_types import REVIEW_TYPES, NEGATIVE_REVIEW_TYPES
    fb_type = str(body.get("type", "") or "").strip().lower()
    _allowed = tuple(REVIEW_TYPES) + tuple(NEGATIVE_REVIEW_TYPES)
    if fb_type not in _allowed:
        raise HTTPException(status_code=400,
                            detail=f"type 取值非法：{fb_type!r}，允许 {list(_allowed)}")
    context = body.get("context", "") or ""
    actor = audit_user(user)
    _own_message(conn, msg_id, user)          # 归属校验（他人消息一律 404）
    repo = ConversationRepo(conn)
    repo.update_message_feedback(msg_id, fb_type)
    repo.create_feedback(msg_id, fb_type, context, actor)
    audit(actor, "feedback", f"消息#{msg_id} 反馈:{fb_type}", conn=conn)
    # FR-KG-12 补 G13：修正类评审反馈（含修订意见）自动回流为 v2g 候选（失败不阻断反馈主流程）
    if fb_type in ("modify", "wrong", "corrected") and context.strip():
        try:
            from services.knowledge_reflow import reflow_from_review
            rf = reflow_from_review(conn, msg_id, context, fb_type=fb_type)
            if rf.get("candidates", 0) > 0:
                audit(actor, "reflow_review",
                      f"模型评审反馈回流 v2g 候选 {rf['candidates']} 条（batch {rf.get('batch_id', '')}）",
                      conn=conn)
        except Exception:
            pass
    return {"ok": True}


@router.post("/api/messages/{msg_id}/quality")
def message_quality(msg_id: int, body: dict, conn=Depends(db_session),
                    user=Depends(current_user)):
    """用户质量信号（up/down）："这条回答好不好"。

    ★ 2026-10-29 新增。这是**显式负反馈的唯一入口** —— 在此之前
      前端没有任何可点击的反馈按钮（`05-markdown.js` 的按钮已被 V3.0 移除），
      后端 badcase/online_eval 又只认 `modify/wrong/corrected` ⇒
      **显式负反馈常年 0 条**，采样队列 0 行，进化系统没有方向信号。

    与评审动作**分列**的原因：`reject` 是"评审拒绝"（流程否决），
    若当成"用户差评"会让进化去修根本没坏的东西（misevolution）。
    """
    from core.feedback_types import QUALITY_TYPES
    q = str(body.get("quality") or body.get("type") or "").strip().lower()
    # ⚠️ 空串 = **取消评价**（前端 toggle），是合法操作 ⇒ 不进白名单校验。
    #    但**绝不能写 feedback 历史**：取消动作若留痕，会被采样器当成负反馈采走
    #    ⇒ 用户"先踩后撤"被记成两次差评，信号被放大。
    if q and q not in QUALITY_TYPES:
        raise HTTPException(status_code=400,
                            detail=f"quality 取值非法：{q!r}，允许 {list(QUALITY_TYPES)}")
    context = body.get("context", "") or ""
    actor = audit_user(user)
    repo = ConversationRepo(conn)
    row = conn.execute("SELECT conversation_id FROM messages WHERE id=?", (msg_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="消息不存在")
    conv_id = int(row[0] or 0)
    # ⚠️ 2026-11-29 修复（ocr scan high）：只查了 conversation_id 却没校验归属 ——
    #   取到 id 不等于"这个会话你有权访问"，任何登录用户仍可给他人消息打 up/down。
    _own_conv(conn, conv_id, user)
    repo.update_message_quality(msg_id, q)
    if q:
        fb_id = repo.create_quality_feedback(msg_id, q, context, actor, conversation_id=conv_id)
        audit(actor, "quality", f"消息#{msg_id} 质量信号:{q}", conn=conn)
    else:
        fb_id = None
        audit(actor, "quality", f"消息#{msg_id} 质量信号:清除", conn=conn)
    # ★ 2026-11-06 P0：回执带编号与状态，前端据此渲染可点追踪入口。
    #   取消评价（q=""）不写 feedback 历史 ⇒ fb_id 必须为 None。
    return {"ok": True, "quality": q, "feedback_id": fb_id, "state": "new" if fb_id else ""}


@router.get("/api/feedback-types")
def feedback_types():
    """反馈取值目录（单一真源下发）。

    前端据此渲染与校验，**不再硬编码**取值集合 —— 跨语言一致性的根。
    """
    from core.feedback_types import public_catalog
    return public_catalog()


# ── 2026-11-06 P0：我的反馈（把 toast 的承诺变成可追踪入口）────────
@router.get("/api/my-feedback")
def my_feedback(state: str = "", limit: int = 50, conn=Depends(db_session),
                user=Depends(current_user)):
    """当前用户的反馈处理进度。**不做全表兜底**：匿名一律返回空列表。"""
    from core.feedback_types import FEEDBACK_STATES, FEEDBACK_STATE_LABELS
    if user is None:
        return {"items": [], "total": 0, "anonymous": True, "actor": "",
                "states": list(FEEDBACK_STATES), "state_labels": FEEDBACK_STATE_LABELS}
    actor = audit_user(user)
    rows = ConversationRepo(conn).list_feedback_by_creator(
        actor, state=state, limit=min(max(int(limit or 50), 1), 200))
    return {"items": rows, "total": len(rows), "anonymous": False, "actor": actor,
            "states": list(FEEDBACK_STATES), "state_labels": FEEDBACK_STATE_LABELS}


@router.get("/api/my-feedback/{fb_id}")
def my_feedback_detail(fb_id: int, conn=Depends(db_session),
                       user=Depends(current_user)):
    """单条反馈详情 + 真实时间线；id + created_by 双条件防越权。"""
    from core.feedback_types import FEEDBACK_STATE_LABELS
    if user is None:
        raise HTTPException(status_code=401, detail="未登录")
    actor = audit_user(user)
    repo = ConversationRepo(conn)
    row = repo.get_feedback_for_creator(fb_id, actor)
    if not row:
        raise HTTPException(status_code=404, detail="反馈不存在或不属于当前用户")
    row["state_label"] = FEEDBACK_STATE_LABELS.get(row.get("state") or "new", row.get("state"))
    return {"item": row, "timeline": repo.feedback_timeline(row),
            "state_labels": FEEDBACK_STATE_LABELS}


# ── P0：消息结论速览生成（资料库与AI建模优化 §2.2）──

@router.post("/api/messages/{msg_id}/summary")
def generate_message_summary(msg_id: int, conn=Depends(db_session),
                             user=Depends(current_user)):
    """根据已有 card_data 生成「结论速览」摘要，patch 到 messages.card_data.summary 字段。

    前端在 done 事件后异步调用（不阻塞主流程）。失败兜底为空 summary + 返回 ok=True。

    ⚠️ 2026-11-29 修复（ocr scan high）：本端点原来**连鉴权依赖都没有**
    （同文件其余消息端点至少挂 current_user），任何调用方都能改写任意消息的
    card_data.summary。现补登录依赖 + 消息归属校验。
    """
    import json as _j
    _own_message(conn, msg_id, user)
    row = conn.execute(
        "SELECT id, card_data, content FROM messages WHERE id=?", (msg_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "message not found"}, 404)
    cd_raw = row["card_data"] or "{}"
    try:
        cd = _j.loads(cd_raw) if cd_raw.strip() else {}
    except Exception:
        cd = {}
    try:
        from agent.pipeline_parts.cards import CardMixin
        summary = CardMixin.build_message_summary(cd, row["content"] or "")
        cd["summary"] = summary
        conn.execute(
            "UPDATE messages SET card_data=? WHERE id=?",
            (_j.dumps(cd, ensure_ascii=False), msg_id))
        conn.commit()
        return {"ok": True, "summary": summary}
    except Exception as e:
        # 兜底：返回规则法生成的 summary（不入库）；前端可显示降级版本
        try:
            from agent.pipeline_parts.cards import CardMixin
            return {"ok": True, "summary": CardMixin.build_message_summary(cd, row["content"] or ""),
                    "persist_error": str(e)[:120]}
        except Exception:
            return {"ok": True, "summary": {}, "error": str(e)[:120]}


# ── P2-1 知识回流：会话产出 → 提炼知识候选 → 人工确认入图谱 ──
@router.post("/api/conversations/{conv_id}/reflow")
def conversation_reflow(conv_id: int, body: dict = None, conn=Depends(db_session),
                        user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """知识回流闭环：从会话最近消息提炼候选知识 → v2g_candidates（pending）→ 人工确认入图谱。

    body: {limit_messages?} 取最近 N 条（默认 20）。
    对齐 Siemens 数字线程 / visuresolutions「知识层是活资产」——分析结论不流失，回流知识库。
    """
    body = body or {}
    conv = ConversationRepo(conn).get_conversation(conv_id)
    if not conv:
        return JSONResponse({"error": "会话不存在"}, 404)
    from services.knowledge_reflow import reflow_from_conversation
    result = reflow_from_conversation(conn, conv_id, int(body.get("limit_messages", 20) or 20))
    if result.get("error"):
        return JSONResponse({"error": result["error"]}, 400)
    audit(audit_user(user), "knowledge_reflow",
          f"会话#{conv_id} 提炼知识候选 {result.get('candidates', 0)} 条（batch {result.get('batch_id', '')}）",
          conn=conn)
    result["ok"] = True
    result["hint"] = "候选已进入待确认队列，可到知识库「向量转图谱」面板人工确认入库"
    return result



# ── 文档片段驱动 AI 建模：建模范围（文件管理=全局数据，不分分支）──
@router.get("/api/scopes")
def list_scopes(conn=Depends(db_session), user=Depends(current_user)):
    """列出已保存建模范围。"""
    from services.scope_service import list_scopes as _ls
    return _ls(conn)

@router.post("/api/scopes")
def add_scope(body: dict, conn=Depends(db_session), user=Depends(current_user)):
    """保存建模范围：body {name, mode, doc_names, fragment_text, chunk_ids}。同名幂等覆盖。"""
    from services.scope_service import save_scope
    actor = audit_user(user)
    b = body or {}
    r = save_scope(conn, b.get('name') or '', b.get('mode') or 'doc',
                    doc_names=b.get('doc_names'), fragment_text=b.get('fragment_text') or '',
                    chunk_ids=b.get('chunk_ids'), created_by=actor)
    audit(actor, 'modeling_scope', f"保存建模范围 [{r.get('name')}] (mode={r.get('mode')})", conn=conn)
    return r

@router.delete("/api/scopes/{scope_id}")
def remove_scope(scope_id: int, conn=Depends(db_session), user=Depends(current_user)):
    from services.scope_service import delete_scope
    delete_scope(conn, scope_id)
    audit(audit_user(user), 'modeling_scope', f"删除建模范围#{scope_id}", conn=conn)
    return {"ok": True}

@router.post("/api/scopes/preview")
def preview_scope(body: dict, conn=Depends(db_session)):
    """范围预览：{scope_id?} 或内联 scope。返回文档数/片段数/样例。"""
    from services.scope_service import scope_preview
    b = body or {}
    return scope_preview(conn, scope_id=b.get('scope_id'), scope=b.get('scope'))

@router.post("/api/scopes/from-text")
def scope_from_text_api(body: dict, conn=Depends(db_session)):
    """自然语言圈定：body {text} → 草稿 scope（预览用，未入库）。"""
    from services.scope_service import scope_from_text
    return scope_from_text((body or {}).get('text') or '', conn)

@router.get("/api/scopes/docs/{doc_id}/chunks")
def doc_scope_sections(doc_id: int, conn=Depends(db_session)):
    """文档切片树（section→chunk 预览），供可视圈定。"""
    from services.scope_service import doc_sections
    return doc_sections(conn, doc_id)

# ── P0-1 归一校验报告（2026-09-08）：AI 建模消息生成 V2 后的归一/消歧报告（只读）──
def _register_discoveries(conn, report: dict, source_ref: str = ""):
    """P2-10 AI 建议流：归一报告未命中(matching_status=none)的实体名自动登记发现池。

    轻量操作：不调 LLM、不建概念；幂等（同词 freq+1）；通用词/已忽略词过滤在登记端。
    任何异常不阻断报告返回。
    """
    try:
        from routers.glossary import _register_discovery
        for r in (report.get("rows") or []):
            if r.get("matching_status") == "none" and (r.get("kind") or "entity") == "entity":
                _register_discovery(conn, r.get("name") or "",
                                    context=str(r.get("instance_display") or "")[:200],
                                    source_ref=source_ref)
        conn.commit()
    except Exception:
        pass


def _msg_code_text(conn, mid: int) -> str:
    """V2 源码兜底：从消息正文抽 ```sysml 代码块（与前端 extractSysmlCode 对齐）。"""
    import re as _re
    t = conn.execute("SELECT content FROM messages WHERE id=?", (mid,)).fetchone()
    if not (t and t["content"]):
        return ""
    m = _re.search(r"```(?:sysml|kerml|SysML|SysMLv2|sysmlv2|kerml2|sysml_v2|sysmlv1)?\s*\n"
                   r"([\s\S]*?)```", t["content"] or "", _re.IGNORECASE)
    return (m.group(1).strip() if m else "")


def _load_norm_report(conn, conv_id: int, msg_id: int):
    """归一报告的**取数与构建**（2026-10-10 从 normalize_report 主体**纯搬运**抽出，行为逐字不变）。

    来源策略：优先 sysml_versions.content（带 view 元数据），回退 messages.card_data.sysml_views。
    返回 (report, None) 成功 / (None, JSONResponse) 失败。

    ⚠️ 本函数**不做任何写操作**。发现池登记（_register_discoveries）交由**调用方**决定：
       · POST /normalize-report → 登记（P2-10 AI 建议流）
       · GET  /normalize-summary → **不登记**（只读统计，会被卡片渲染反复调用）
    """
    from services.sysml_importer import build_normalize_report
    import json as _json

    # 1) 优先 sysml_versions（更纯，含 V2 源码）
    ver = conn.execute(
        "SELECT id, content, code_text FROM sysml_versions "
        "WHERE conversation_id=? AND message_id=? ORDER BY id DESC LIMIT 1",
        (conv_id, msg_id)).fetchone()
    if ver:
        try:
            content = _json.loads(ver["content"] or "{}")
        except Exception:
            content = {}
        # 版本记录未落 code_text 时回退到消息正文（否则 V2 定位/证据无源码可依）
        _code = (ver["code_text"] or "").strip() or _msg_code_text(conn, msg_id)
        report = build_normalize_report(
            conn, content, code_text=_code,
            version_id=ver["id"], message_id=msg_id)
        return report, None
    # 2) 回退 messages.card_data.sysml_views（UI 渲染用的视图）
    msg = conn.execute(
        "SELECT id, card_data FROM messages "
        "WHERE conversation_id=? AND id=? LIMIT 1",
        (conv_id, msg_id)).fetchone()
    if not msg:
        return None, JSONResponse({"error": "Message not found"}, 404)
    try:
        cd = _json.loads(msg["card_data"] or "{}")
    except Exception:
        cd = {}
    sysml_views = cd.get("sysml_views") or {}
    if not sysml_views.get("views"):
        return None, JSONResponse(
            {"error": "该消息不含 SysML 视图（card_data.sysml_views.views 为空）"}, 400)
    # V2 源码从 messages.content 中抽取（与前端 extractSysmlCode 逻辑对齐）
    code_text = _msg_code_text(conn, msg_id)
    report = build_normalize_report(
        conn, {"views": sysml_views.get("views") or {}}, code_text=code_text,
        version_id=0, message_id=msg_id)
    return report, None


@router.post("/api/conversations/{conv_id}/messages/{msg_id}/normalize-report")
def normalize_report(conv_id: int, msg_id: int, conn=Depends(db_session),
                     user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """对一条 AI 消息生成的 V2 产物做归一/消歧/校验报告。

    来源策略：优先取 sysml_versions.content（带 view 元数据），回退取 messages.card_data.sysml_views。
    返回结构见 sysml_importer.build_normalize_report 注释。
    副作用：把未命中（matching_status=none）的实体名登记进发现池（P2-10 AI 建议流）。
    """
    report, err = _load_norm_report(conn, conv_id, msg_id)
    if err:
        return err
    _register_discoveries(conn, report, source_ref=f"msg:{msg_id}")   # P2-10：AI 建议流·自动收集（非阻断）
    return report


# 前端 `_NR_BLOCKING`（static/js/mods/06-cards.js）的**后端镜像** —— 两边必须逐项一致，
# 否则按钮徽标上的数字会与清单卡头的「待确认 N 项」对不上。
# 校验见 tools/verify/verify_norm_summary.py（D3 用例：grep 两端常量比对）。
# ⚠️ 这是与前端 `_NR_BLOCKING`（static/js/mods/06-cards.js）的**镜像常量**，改一处必须改另一处
#    （`tools/verify/verify_norm_summary.py` 的 D3 断言按**运行时属性**比对，漏改立刻判红）。
# ⚠️ 本行的字面量还被 verify_norm_summary 的变异自证当**锚点**用（ANCHOR），
#    它的变异体正是"故意漏掉 dup_suspect"那个 5 项元组。
#    ⇒ **跑该脚本时若被强杀（SIGTERM/超时），变异体会残留在本文件里**，
#      表现为 D3/D4 判红且 `assert ANCHOR in ORIG` 报「锚点未找到，自证中止」。
#      2026-10-12 实测踩过：沙箱里被 SIGTERM 打断后文件留在变异态，
#      一度被误判成"加 related 时误删了 dup_suspect"的产品缺陷。
_NR_BLOCKING_STATUSES = ('matched_low', 'dup_high', 'dup_suspect', 'none', 'related', 'rejected')


@router.get("/api/conversations/{conv_id}/messages/{msg_id}/normalize-summary")
def normalize_summary(conv_id: int, msg_id: int, conn=Depends(db_session),
                      user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """归一校验的**只读统计**：供代码卡「归一校验」按钮在**点开前**显示待确认数量与构成。

    与 POST /normalize-report 的三点区别（重要）：
      ① 只返回统计数字，**不返回 rows**（传输量小，够按钮徽标用）；
      ② **不调 _register_discoveries** —— 那会把未命中词写进发现池（freq+1）。
         本接口由卡片渲染触发、会**被反复调用**，必须严格只读；
      ③ 判定口径与前端 `_nrIsBlocking` 完全一致（见 _NR_BLOCKING_STATUSES）。
    """
    report, err = _load_norm_report(conn, conv_id, msg_id)
    if err:
        try:
            detail = (getattr(err, "body", b"") or b"").decode("utf-8", "ignore")
        except Exception:
            detail = ""
        return {"ok": False, "msg_id": msg_id, "reason": detail or "无可用 SysML 视图"}
    rows = report.get("rows") or []
    by_kind, need_by_kind = {}, {}
    for r in rows:
        k = r.get("kind") or "entity"
        by_kind[k] = by_kind.get(k, 0) + 1
        if (r.get("matching_status") or "") in _NR_BLOCKING_STATUSES:
            need_by_kind[k] = need_by_kind.get(k, 0) + 1
    cons = report.get("consistency") or {}
    return {"ok": True, "msg_id": msg_id,
            "total": len(rows),
            "need_decide": sum(need_by_kind.values()),
            "by_kind": by_kind,
            "need_by_kind": need_by_kind,
            "consistency": {"batch_dups": len(cons.get("batch_dups") or []),
                            "dangling": len(cons.get("dangling") or [])},
            "error": report.get("error") or ""}


# ── P0-2 归一确认应用（2026-09-08 闸口①）：人工决策 → 更新 V2 代码与视图（新版本，不覆盖）──
@router.post("/api/conversations/{conv_id}/messages/{msg_id}/normalize-apply")
def normalize_apply(conv_id: int, msg_id: int, body: dict = None,
                    conn=Depends(db_session), user=Depends(current_user)):
    _own_conv(conn, conv_id, user)   # ★ B1-9 归属校验
    """应用人工归一决策：改写 V2 代码与视图 → 写 sysml_versions 新版本 → 可选同步词库。

    body: {decisions: {"<row_idx>": {action: accept|reject|rename|merge, new_name?, merge_to?}},
           write_glossary: bool（默认 false，仅本次生效，不污染全局词典）,
           use_ai: bool（默认 true，提交后由 AI 续写 V2 代码；不可用时自动回退确定性替换）}
    """
    from services.norm_apply import apply_normalization
    b = body or {}
    decisions = b.get("decisions") or {}
    if not isinstance(decisions, dict) or not decisions:
        return JSONResponse({"error": "decisions 为空"}, 400)
    actor = audit_user(user)
    try:
        res = apply_normalization(conn, conv_id, msg_id, decisions,
                                  write_glossary=bool(b.get("write_glossary")),
                                  actor=actor,
                                  use_ai=b.get("use_ai", True) is not False)
    except Exception as e:
        return JSONResponse({"error": f"归一应用失败: {e}"}, 500)
    if res.get("error"):
        return JSONResponse({"error": res["error"], "changes": res.get("changes", {})}, 400)
    audit(actor, "normalize_apply",
          f"会话#{conv_id} 消息#{msg_id} 归一确认应用 → {res.get('version_label')} "
          f"（改名 {res['changes']['renamed']} · 合并 {res['changes']['merged']} · "
          f"接受 {res['changes']['accepted']} · 拒绝 {res['changes']['rejected']}"
          f"{' · 词库 +%d' % res['glossary'].get('written', 0) if res.get('glossary') else ''}）",
          conn=conn)
    return res
