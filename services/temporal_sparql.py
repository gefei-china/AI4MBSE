"""P3-②（2026-09-11）时态 SPARQL 扩展：as-of 查询代理。"""
from __future__ import annotations

import re
import sqlite3
import uuid
from typing import Optional

logger = __import__("logging").getLogger(__name__)

_ASOF_VAR = re.compile(r"\?asOf\b", re.IGNORECASE)
_NOW_VAR = re.compile(r"\?now\b", re.IGNORECASE)


def asOfProxy(sparql: str, as_of: str) -> str:
    if not as_of:
        return sparql
    if "T" not in as_of:
        as_of = as_of + "T00:00:00"
    lit = '"' + as_of + '"^^<http://www.w3.org/2001/XMLSchema#dateTime>'
    sparql = _ASOF_VAR.sub(lit, sparql)
    return sparql


def nowProxy(sparql: str, now=None) -> str:
    if now is None:
        from datetime import datetime
        now = datetime.utcnow().isoformat() + "Z"
    if "T" not in now:
        now = now + "T00:00:00"
    lit = '"' + now + '"^^<http://www.w3.org/2001/XMLSchema#dateTime>'
    return _NOW_VAR.sub(lit, sparql)


#: 时态三元组常量（全量导出与写后增量投影**共用同一份**，禁止各写一份）。
RDF_TYPE = "<http://www.w3.org/1999/02/22-rdf-syntax-ns#type>"
XSD_DT = "<http://www.w3.org/2001/XMLSchema#dateTime>"
T_INTERVAL = "<http://www.w3.org/2006/time#Interval>"
T_INSTANT = "<http://www.w3.org/2006/time#Instant>"
T_BEGIN = "<http://www.w3.org/2006/time#hasBeginning>"
T_END = "<http://www.w3.org/2006/time#hasEnd>"
T_INXSD = "<http://www.w3.org/2006/time#inXSDDateTime>"
HAS_VALID = "<http://mbse/ontology/hasValidInterval>"


def interval_iri(eid: str) -> str:
    """实体 id → 时态区间 IRI（命名 IRI，不是 bnode，可作差量删除锚点）。"""
    return "<http://mbse/ontology/" + eid + "/interval>"


def bnode_labels(eid: str) -> tuple:
    """实体 id → 该实体时态 bnode 的确定性 label（增量删除反查区间用）。"""
    safe = re.sub(r"[^A-Za-z0-9_]", "_", eid)[:20]
    return "_:" + safe + "_ba", "_:" + safe + "_bb"


def entity_interval_lines(row) -> list:
    """单实体时态 → 8 条严格 N-Triples；全量与增量共用，杜绝两套公式漂移。"""
    d = dict(row) if hasattr(row, "keys") else {"id": row[0], "valid_from": row[1], "valid_to": row[2]}
    eid = d.get("id", "")
    if not eid:
        return []
    ent = "<http://mbse/ontology/" + eid + ">"
    inv = interval_iri(eid)
    # N-Triples bnode label 只允许 [A-Za-z0-9_]；实体 id 常含 '-中文' 等 → 清洗
    ba, bb = bnode_labels(eid)
    vf = (d.get("valid_from") or "").replace(" ", "T") or "1970-01-01T00:00:00Z"
    vt = (d.get("valid_to") or "").replace(" ", "T") or "9999-12-31T23:59:59Z"
    return [
        ent + " " + HAS_VALID + " " + inv + " .",
        inv + " " + RDF_TYPE + " " + T_INTERVAL + " .",
        inv + " " + T_BEGIN + " " + ba + " .",
        ba + " " + RDF_TYPE + " " + T_INSTANT + " .",
        ba + " " + T_INXSD + " " + '"' + vf + '"^^' + XSD_DT + " .",
        inv + " " + T_END + " " + bb + " .",
        bb + " " + RDF_TYPE + " " + T_INSTANT + " .",
        bb + " " + T_INXSD + " " + '"' + vt + '"^^' + XSD_DT + " .",
    ]


def build_valid_intervals_ttl(conn) -> str:
    """实体时态 → 严格 N-Triples（W3C Time Ontology，真实 bnode）。"""
    rows = conn.execute(
        "SELECT id, valid_from, valid_to FROM entities "
        "WHERE is_current=1 AND status<>'deprecated' "
        "AND (valid_from IS NOT NULL OR valid_to IS NOT NULL)"
    ).fetchall()
    lines = []
    for r in rows:
        lines.extend(entity_interval_lines(r))
    return "\n".join(lines)


def sync_to_fuseki_with_time(
    conn,
    base_url: str = "http://localhost:3030",
    dataset: str = "mbse",
    project_id=None,
    timeout: float = 30.0,
) -> dict:
    import time as _time
    from services.sparql_sync import (  # noqa: F401
        FusekiClient, FusekiUnavailable, FusekiQueryError,
        build_ontology_ttl, build_entities_ttl,
        _build_insert_graph,
        _strip_turtle_prefixes,
        _chunk_lines,
    )
    started = _time.time()
    cli = FusekiClient(base_url=base_url, dataset=dataset)
    if not cli.ping(timeout=5.0):
        return {"ok": False, "error": "Fuseki 不可达: " + base_url,
                "duration_ms": int((_time.time() - started) * 1000)}
    if not cli.dataset_exists():
        if not cli.create_dataset(timeout=timeout):
            return {"ok": False, "error": "无法创建 dataset: " + dataset,
                    "duration_ms": int((_time.time() - started) * 1000)}
    ttl = (
        "@prefix time: <http://www.w3.org/2006/time#> .\n"
        + build_ontology_ttl(conn)
        + "\n" + build_entities_ttl(conn, project_id)
        + "\n" + build_valid_intervals_ttl(conn)
    )
    ntriples = _strip_turtle_prefixes(ttl)
    # P0-0 第九批④：base_ttl 不含时态三元组 —— 它们会由本次重灌重新生成，
    # 若被当成"手工"重插，旧 bnode label 会造出第二套时态图。
    from services import fuseki_manual as _manual
    base_ttl = (build_ontology_ttl(conn) + "\n" + build_entities_ttl(conn, project_id))
    preserved = (_manual.collect_manual(cli, base_ttl, timeout=timeout)
                 if _manual.preserve_enabled() else set())
    # ★★ 2026-12-01（services 定向扫描 high）：整库重灌改为**原子交换**。
    #   原实现 `CLEAR DEFAULT` 之后逐块 INSERT DATA 直写默认图：
    #     · 第 k 块失败（网络抖动/超时/HTTP 400）⇒ 默认图只剩前 k-1 块，
    #       连本体和实体都缺，整库图查询从此是残缺结果；
    #     · 且只捕 FusekiUnavailable，而 update() 对 400 抛的是
    #       FusekiQueryError ⇒ 异常直接冒泡到调用方，图已被清空、还没有任何
    #       回滚或"已损坏"提示；
    #     · 手工三元组在最后重插，失败即"用户手写数据被重灌吃掉"。
    #   现流程：写唯一命名的暂存图（写入期线上默认图一字未动）→ 手工三元组写进
    #   同一暂存图 → 最后一条 `MOVE GRAPH <stage> TO DEFAULT`（SPARQL Update
    #   单请求 = 单个事务，TDB2 下要么整体生效要么整体不生效）。任一步失败就
    #   DROP 暂存图并回报 ok:False，默认图仍是重灌前的完整内容。
    stage = "urn:mbse:staging:time:" + uuid.uuid4().hex[:10]
    try:
        cli.update("DROP SILENT GRAPH <%s>" % stage, timeout=timeout)
        for chunk in _chunk_lines(ntriples):
            if chunk.strip():
                cli.update(_build_insert_graph(chunk, stage), timeout=timeout)
        if preserved:
            _manual.reinsert_manual(cli, preserved, timeout=timeout, graph=stage)
        # 原子交换点：此前所有写入都落在暂存图，默认图一条未动
        cli.update("MOVE GRAPH <%s> TO DEFAULT" % stage, timeout=timeout)
    except (FusekiUnavailable, FusekiQueryError) as e:
        _drop_stage(cli, stage, timeout)
        return {"ok": False,
                "error": "写入失败（默认图未改动）: " + str(e),
                "stage_graph": stage,
                "duration_ms": int((_time.time() - started) * 1000)}
    except Exception as e:  # noqa: BLE001
        # 任何意外异常同样不能把未完成的数据留在线上
        _drop_stage(cli, stage, timeout)
        return {"ok": False,
                "error": "写入失败（默认图未改动）: %s: %s" % (type(e).__name__, e),
                "stage_graph": stage,
                "duration_ms": int((_time.time() - started) * 1000)}
    return {
        "ok": True,
        "triples": ttl.count("\n") // 5,
        "duration_ms": int((_time.time() - started) * 1000),
        "fuseki_url": base_url,
        "dataset": dataset,
        "has_time_ontology": True,
        "preserved_manual": len(preserved),
        "atomic_swap": True,
        "stage_graph": stage,
    }


def _drop_stage(cli, stage: str, timeout: float = 30.0) -> None:
    """清掉暂存图（失败路径必须调；MOVE 成功后源图已被移除，再 DROP 无害）。"""
    try:
        cli.update("DROP SILENT GRAPH <%s>" % stage, timeout=timeout)
    except Exception:
        pass
