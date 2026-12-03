# -*- coding: utf-8 -*-
"""术语桥候选生成（2026-12-03，方案一 B 段，米爸拍板路径）。

## 为什么存在（A 段实证结论）
机械词表匹配（chunk_link_backfill）用建模实体名回填 linked_entity_ids，
三轮假阳性证伪后真重叠 = **0**（62 个建模实体名 vs 规范/方法论文档语料
是两个世界）。而 **glossary_terms 与语料真重叠 691/7079 块（9.8%）**——
术语才是文档里真正出现的知识词汇。

## 本模块做什么
术语（概念）不是实体，不能直接写 linked_entity_ids。正确路径是：
  术语命中 chunk → 生成**带 chunk 溯源**的实体候选（进审核队列，pending）
  → 人工审核确认 → confirm 路径自动回填 linked_entity_ids（既有代码，
  vector2graph.confirm_candidates 的 align/create 分支）
这正是审核队列该收的"真知识候选"（与已堵死的 SYSM 建模垃圾相反）。

## 防线（全部确定性，继承 A 段三轮证伪成果）
① DF 背景词剔除（命中块数 > max(20, 总块数×1%) 的术语是背景词）；
② 嵌套吸收（"SysML_V2" 命中后同 chunk 的 "SysML" 不再单独计）；
③ 短词剔除（len<3 或纯字母数字组合 alias，如 "v2"）；
④ 泛词黑名单复用 chunk_link_backfill._GENERIC_NAMES。

## 用法
  from services.glossary_candidates import generate_glossary_candidates
  generate_glossary_candidates(conn)            # 生成 pending 候选（不确认）
"""
import json
import logging
import re
import uuid

logger = logging.getLogger(__name__)

#: 术语候选默认置信度（确定性词表匹配，低于人工高于猜测）
CONFIDENCE = 0.8

#: 每概念候选的溯源 chunk 上限（properties.hit_chunks）
MAX_HIT_CHUNKS = 10

#: 短词/无区分度术语剔除（"v2" 这类 alias 会撞全部 "V2" 字样）
_MIN_TERM_LEN = 3


def _ok_term(t: str) -> bool:
    t = (t or "").strip()
    if len(t) < _MIN_TERM_LEN:
        return False
    if t in _generic():
        return False
    return True


def _generic():
    from services.chunk_link_backfill import _GENERIC_NAMES
    return _GENERIC_NAMES


def build_concept_vocab(conn) -> dict:
    """概念词表：{term: {concept_id, pref_label, definition, domain}}。
    同概念多个术语都指向同一 concept；pref_label 是候选实体名。"""
    concepts = {}
    for r in conn.execute(
            "SELECT concept_id, pref_label, definition, domain FROM glossary_concepts "
            "WHERE concept_status='approved'"):
        concepts[r["concept_id"]] = {
            "concept_id": r["concept_id"], "pref_label": str(r["pref_label"]).strip(),
            "definition": r["definition"] or "", "domain": r["domain"] or ""}
    vocab = {}
    for r in conn.execute(
            "SELECT concept_id, term, term_kind FROM glossary_terms "
            "WHERE term_kind IN ('preferred','synonym')"):
        t = str(r["term"]).strip()
        if r["concept_id"] not in concepts or not _ok_term(t):
            continue
        vocab[t] = concepts[r["concept_id"]]
    return vocab


def _match(name: str, text: str) -> bool:
    pat = r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])"
    return re.search(pat, text) is not None


def generate_glossary_candidates(conn, doc_ids=None, dry_run=False,
                                 disambiguate=True) -> dict:
    """扫描文档 chunks，为命中的概念生成 pending 实体候选（每概念 1 条）。

    doc_ids：限定文档；None=全库。
    dry_run：只统计不写。
    返回 {concepts_hit, candidates, by_doc, sample, batch_id?}。
    """
    vocab = build_concept_vocab(conn)
    if not vocab:
        return {"error": "概念词表为空", "candidates": 0, "sample": []}
    where, params = "", []
    if doc_ids:
        where = " AND document_id IN (%s)" % ",".join("?" * len(doc_ids))
        params = list(doc_ids)
    chunks = conn.execute(
        "SELECT c.id, c.document_id, c.content, d.filename FROM document_chunks c "
        "JOIN documents d ON d.id=c.document_id WHERE c.content != ''" + where +
        " ORDER BY c.id", params).fetchall()

    # ① DF 背景词剔除
    bg_threshold = max(20, int(len(chunks) * 0.01))
    hit_count = {}
    for c in chunks:
        text = str(c["content"])
        for t, info in vocab.items():
            if t in text:
                hit_count[t] = hit_count.get(t, 0) + 1
    background = {t for t, k in hit_count.items() if k > bg_threshold}

    # ② 逐 chunk 收集命中（同款边界正则 + 嵌套吸收：同 chunk 长词吸收其为子串的短词）
    concept_hits = {}   # concept_id -> {"info":…, "chunks":[(cid, doc, fname)], "terms":set()}
    for c in chunks:
        text = str(c["content"])
        hits = [(t, info) for t, info in vocab.items()
                if t not in background and t in text and _match(t, text)]
        hits.sort(key=lambda h: -len(h[0]))
        kept = []
        for t, info in hits:
            if any(t in ot for ot, _ in kept):
                continue
            kept.append((t, info))
        for t, info in kept:
            rec = concept_hits.setdefault(info["concept_id"], {
                "info": info, "chunks": [], "terms": set()})
            if len(rec["chunks"]) < 200:
                rec["chunks"].append((c["id"], c["document_id"], c["filename"]))
            rec["terms"].add(t)

    result = {
        "vocab_size": len(vocab),
        "background_words_filtered": sorted(background),
        "concepts_hit": len(concept_hits),
        "by_doc": {},
        "sample": [],
    }
    if dry_run:
        for cid, rec in sorted(concept_hits.items(),
                               key=lambda kv: -len(kv[1]["chunks"])):
            first = rec["chunks"][0]
            result["by_doc"][first[2]] = result["by_doc"].get(first[2], 0) + 1
        return result

    # ③ 写候选（每概念 1 条，chunk_id=首个命中块，properties 带全部溯源与消歧参考）
    from services.vector2graph import _disambiguate_many, _AI_INGEST_BRANCH
    batch = f"GLOSS-{uuid.uuid4().hex[:8]}"
    names = [rec["info"]["pref_label"] for rec in concept_hits.values()]
    disamb = _disambiguate_many(conn, names, branch=_AI_INGEST_BRANCH) if (
        disambiguate and names) else {}
    inserted = 0
    for cid_key, rec in sorted(concept_hits.items(),
                               key=lambda kv: -len(kv[1]["chunks"])):
        info = rec["info"]
        first_cid, first_doc, first_fname = rec["chunks"][0]
        m_status, m_eid = disamb.get(info["pref_label"], ("none", ""))
        props = {
            "concept_id": info["concept_id"],
            "definition": info["definition"][:300],
            "domain": info["domain"],
            "matched_terms": sorted(rec["terms"]),
            "hit_chunks": [c[0] for c in rec["chunks"][:MAX_HIT_CHUNKS]],
            "hit_chunk_total": len(rec["chunks"]),
            "source": "glossary_bridge",
        }
        cur = conn.execute(
            "INSERT INTO v2g_candidates (batch_id, chunk_id, source_doc, entity_name, "
            "entity_type, properties, status, confidence, matching_status, match_entity_id, "
            "normalized_name, candidate_kind, source_type) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (batch, first_cid, first_fname, info["pref_label"][:80], "",
             json.dumps(props, ensure_ascii=False), "pending", CONFIDENCE,
             m_status, m_eid, info["pref_label"], "entity", "glossary"))
        inserted += 1
        result["by_doc"][first_fname] = result["by_doc"].get(first_fname, 0) + 1
        if len(result["sample"]) < 10:
            result["sample"].append({
                "cid": cur.lastrowid, "name": info["pref_label"],
                "definition": info["definition"][:60],
                "chunk_id": first_cid, "doc": first_fname,
                "hit_chunks": len(rec["chunks"]),
                "matching": m_status,
            })
    conn.commit()
    result["batch_id"] = batch
    result["candidates"] = inserted
    return result
