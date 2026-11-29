# -*- coding: utf-8 -*-
"""P2-①/② + P3-②（2026-09-11）SPARQL 1.1 Endpoint 代理 + 同步 API + 时态扩展。"""
import re as _re
from typing import Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.deps import db_session, require_permission
# ★ B2-1（2026-11-18）：SPARQL 端点此前只挂 db_session，完全匿名。
#   复用既有 kb_ontology 域（设计师 view / 知识工程师 edit；admin 域非空者超管放行），
#   不新增 domain ⇒ 零 roles 迁移。require_permission 对匿名一律 401（与 enforce_login 无关），
#   语句白名单（_ALLOWED_UPDATE_OPS）保留，二者管的是不同维度。

router = APIRouter(prefix="/api/sparql", tags=["SPARQL 1.1"])


class SyncRequest(BaseModel):
    base_url: Optional[str] = None
    dataset: Optional[str] = None
    project_id: Optional[str] = None
    with_time: bool = True  # P3-①：是否附加 W3C Time Ontology 完整导出


@router.get("/dependency")
def dependency(user=Depends(require_permission("kb_ontology", "view"))):
    from services.sparql_sync import dependency_status
    return dependency_status()


@router.get("/freshness")
def freshness(conn=Depends(db_session),
              user=Depends(require_permission("kb_ontology", "view"))):
    """P0-0 第八批：Fuseki 是 SQLite 的派生镜像 —— 查询前先能看见它是否陈旧。

    四态：fresh / stale / unknown / skipped。stale 时才应调用 POST /sync；
    unknown（回读异常）不要盲目重灌 —— 没验成不等于验出旧了。
    """
    from services.fuseki_freshness import check_freshness
    from core.config import get as _cfg_get
    out = check_freshness(conn)
    out["autosync_enabled"] = bool(_cfg_get("graph_db", "fuseki_autosync"))
    return out


@router.get("/replay")
def replay_queue(conn=Depends(db_session),
                 user=Depends(require_permission("kb_ontology", "view"))):
    """P0-0 第十批：写后投影失败队列可见性（降级必须可见，不能只打日志）。"""
    from services.fuseki_projection import queue_status
    return queue_status(conn)


@router.post("/replay")
def replay_now(conn=Depends(db_session),
               user=Depends(require_permission("kb_ontology", "edit"))):
    """手动重放队列；每项按当前 DB 重算 after，重复调用不产生副作用。"""
    from services.fuseki_projection import replay
    return replay(conn)


@router.post("/sync")
def sync(req: SyncRequest, conn=Depends(db_session),
         user=Depends(require_permission("kb_ontology", "edit"))):
    if req.with_time:
        from services.temporal_sparql import sync_to_fuseki_with_time
        return sync_to_fuseki_with_time(
            conn,
            base_url=req.base_url or "http://localhost:3030",
            dataset=req.dataset or "mbse",
            project_id=req.project_id,
        )
    from services.sparql_sync import sync_to_fuseki
    return sync_to_fuseki(
        conn,
        base_url=req.base_url or "http://localhost:3030",
        dataset=req.dataset or "mbse",
        project_id=req.project_id,
    )


@router.get("/query")
def sparql_query_get(q: str, as_of: Optional[str] = None, conn=Depends(db_session),
                     user=Depends(require_permission("kb_ontology", "view"))):
    return _do_query(q, as_of)


@router.post("/query")
def sparql_query_post(body: dict, conn=Depends(db_session),
                      user=Depends(require_permission("kb_ontology", "view"))):
    q = body.get("query") or body.get("sparql") or ""
    as_of = body.get("as_of") or body.get("asOf")
    if not q:
        return JSONResponse({"error": "query 不能为空"}, 400)
    return _do_query(q, as_of)


_AS_OF_RE = _re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")


def _valid_as_of(v) -> bool:
    """`as_of` 会被拼进 `"<as_of>"^^xsd:dateTime` 字面量，含 `"` 即可闭合字面量注入 SPARQL。
    只接受 `YYYY-MM-DD[ HH:MM[:SS]]` 形态（2026-11-29 修复）。"""
    return bool(_AS_OF_RE.match(str(v or "").strip()))


def _do_query(sparql: str, as_of: Optional[str] = None):
    from services.sparql_sync import FusekiClient, FusekiUnavailable, FusekiQueryError
    if as_of:
        if not _valid_as_of(as_of):
            return JSONResponse({"error": "as_of 格式非法，应为 YYYY-MM-DD 或 YYYY-MM-DD HH:MM[:SS]"}, 400)
        from services.temporal_sparql import asOfProxy
        sparql = asOfProxy(sparql, str(as_of).strip())
    cli = FusekiClient()
    try:
        return cli.query(sparql)
    except FusekiUnavailable as e:
        return JSONResponse(
            {"error": "Fuseki 不可达", "detail": str(e),
             "hint": "请先运行 `docker-compose -f docker-compose.fuseki.yml up -d` 或调用 POST /api/sparql/sync"},
            503,
        )
    except FusekiQueryError as e:
        return JSONResponse({"error": "查询失败", "detail": str(e)}, 400)


# ── /update 语句白名单（2026-09-22 安全加固）─────────────────────────────
# 背景：/update 原实现把 body 内 SPARQL 原样交给 Fuseki 执行，无语句类型管控；
# 且鉴权依赖可伪造的 X-User-Id（P0 鉴权落地前）→ 一旦 Fuseki 起来等于开放任意图写
# （DROP 可清空整个数据集）。ExtInfR-DD-3 只要求"创建/查询/修改"数据，不要求图管理。
_ALLOWED_UPDATE_OPS = {"INSERT", "DELETE", "LOAD", "CLEAR", "COPY", "MOVE", "ADD"}
# 图/服务管理类一律拒绝：DROP（删图删数据集）、CREATE（建图）不在白名单；
# Prologue 中的 FROM/NAMED 不受影响（只对 UPDATE 的实际操作首词判型）。


def _strip_sparql_comments(s: str) -> str:
    """剥掉 SPARQL 注释，但**只在 IRI 与字符串字面量之外**认 `#`。

    2026-11-29 修复：原实现用 `#[^\\n]*` 直接截断到行尾，而 `#` 在 `<...>` IRI 里
    是合法的片段标识符且极常见（如 `PREFIX prov: <http://www.w3.org/ns/prov#>`），
    截断后 IRI 残缺，`_classify_update` 找不到以 `>` 结尾的 token → 返回空串 →
    合法 PREFIX 前缀的 UPDATE 被 403 误杀。
    """
    out: list = []
    i, n = 0, len(s)
    in_iri, quote = False, ""
    while i < n:
        ch = s[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if in_iri:
            out.append(ch)
            if ch == ">":
                in_iri = False
            i += 1
            continue
        if ch == "<":
            in_iri = True
            out.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and s[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_update_ops(s: str) -> list:
    """按 `;` 切分 SPARQL 1.1 Update 的多个操作（跳过 IRI / 字符串内的分号）。

    SPARQL 1.1 Update 允许 `op1 ; op2 ; ...` 串联。只判第一个操作首词等于放行整段，
    所以 `INSERT DATA { ... } ; DROP ALL` 会绕过白名单（2026-11-29 修复的 critical）。
    """
    parts, buf = [], []
    i, n = 0, len(s)
    in_iri, quote = False, ""
    while i < n:
        ch = s[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if in_iri:
            buf.append(ch)
            if ch == ">":
                in_iri = False
            i += 1
            continue
        if ch == "<":
            in_iri = True
            buf.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == ";":
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p for p in (x.strip() for x in parts) if p]


def _classify_update(sparql: str) -> str:
    """提取 SPARQL UPDATE 语句的实际操作首词（剥注释与 prologue：PREFIX/BASE 行）。"""
    s = _strip_sparql_comments(sparql or "")
    tokens = s.split()
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i].upper()
        if t == "PREFIX" and i + 1 < n:
            # PREFIX name: <iri...> —— IRI 理论上可含空格（unicode 转义后拆 token），
            # 跳到第一个以 '>' 结尾的 token（首 token 是名称，从 i+2 起找 IRI 收尾）
            j = i + 2
            while j < n and not tokens[j].rstrip().endswith(">"):
                j += 1
            i = j + 1
            continue
        if t == "BASE" and i + 1 < n:
            # BASE <iri> —— 同理跳到 IRI 收尾
            j = i + 1
            while j < n and not tokens[j].rstrip().endswith(">"):
                j += 1
            i = j + 1
            continue
        return t
    return ""


def _classify_update_ops(sparql: str) -> list:
    """逐段（按 `;` 切分）判型，返回每个操作的首词。"""
    return [_classify_update(part) for part in _split_update_ops(sparql or "")]


@router.post("/update")
def sparql_update(body: dict, conn=Depends(db_session),
                  user=Depends(require_permission("kb_ontology", "edit"))):
    from services.sparql_sync import FusekiClient, FusekiUnavailable, FusekiQueryError
    s = body.get("update") or body.get("sparql") or ""
    if not s:
        return JSONResponse({"error": "update 不能为空"}, 400)
    op = _classify_update(s)
    _ops = _classify_update_ops(s)
    # 逐个操作判型：任一不在白名单即整段拒绝（`;` 串联不能只看第一段）
    _bad = [o for o in _ops if o not in _ALLOWED_UPDATE_OPS]
    if _bad:
        return JSONResponse(
            {"error": f"不允许的 SPARQL 更新操作: {_bad[0] or '(空)'}"
                      + (f"（该语句共 {len(_ops)} 个操作，全部需在白名单内）" if len(_ops) > 1 else ""),
             "ops": _ops,
             "allowed": sorted(_ALLOWED_UPDATE_OPS),
             "hint": "仅允许数据级更新（INSERT/DELETE/LOAD/CLEAR/COPY/MOVE/ADD）；DROP/CREATE 等图管理操作被禁用"},
            403,
        )
    cli = FusekiClient()
    try:
        status = cli.update(s)
        return {"ok": True, "status": status}
    except FusekiUnavailable as e:
        return JSONResponse({"error": "Fuseki 不可达", "detail": str(e)}, 503)
    except FusekiQueryError as e:
        return JSONResponse({"error": "更新失败", "detail": str(e)}, 400)
