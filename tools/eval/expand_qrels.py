# -*- coding: utf-8 -*-
"""qrels 扩集（2026-12-03，方案三，米爸拍板）：26 → 200+，src 分层。

## 来源与分层纪律（防弱标注混进金标拉高指标）
- src=section：现有 build_qrels.py 产物（人工可抽检的强标注）——保留原样；
- src=hyde：Reverse HyDE 反向配对（chunk 的 hyde_questions[0] 当 query、
  该 chunk 当 gold）。确定性生成、零人工，测的是"措辞对齐"而非真实问法，
  指标必须与 real 分层报告；抽样每文档 ≤15 条、按 id 均匀采样保证覆盖 13 篇；
- src=real_todo：query_routing_stats 里 no_hit_corpus_gap 的**真实用户原话**
  （最有价值——它们是"改进后必须能命中"的回归集）。gold 需人工标注，
  未标注前**不进** qrels.jsonl，落 qrels_real_todo.jsonl 待标。

## 验收
qrels.jsonl 总行数 ≥200（样本量守卫由 verify_rag_eval_gate 新判据执行）。
"""
import json
import os
import re
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
DB = os.path.join(_ROOT, "mbse.db")
QRELS = os.path.join(_ROOT, "tools", "eval", "qrels.jsonl")
REAL_TODO = os.path.join(_ROOT, "tools", "eval", "qrels_real_todo.jsonl")

#: hyde 源每文档抽样上限（13 文档 × 22 候选，剔除低质/去重后 ≥200）
HYDE_PER_DOC = 22

#: 弱 query 剔除（过短/纯符号/指令式开头——与 build_qrels 的低信息量口径一致）
_LOW_INFO = re.compile(r"^[\s\d\W]+$")
_DIRECTIVE = re.compile(r"^(请|帮我|生成|给出|列出|写|翻译|总结|澄清|介绍下)")


def _norm_q(q: str) -> str:
    return re.sub(r"\s+", "", str(q or "")).lower()


def main() -> int:
    conn = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    conn.row_factory = sqlite3.Row

    # 1) 保留 section 源（现有金标，原样不动）。
    # ⚠️ 幂等纪律：本脚本可重复执行——src=hyde 的旧行**必须丢弃重新生成**
    # （否则旧键格式残留、且去重会让新生成行为 0，重跑变成空转）。
    section_rows = []
    if os.path.exists(QRELS):
        with open(QRELS, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    r = json.loads(line)
                    if r.get("src") not in (None, "section"):
                        continue
                    r.setdefault("src", "section")
                    section_rows.append(r)
    seen_q = {_norm_q(r["query"]) for r in section_rows}

    # 2) hyde 源：每文档均匀采样（按 chunk_id 排序取等距样本，覆盖全文而非只取开头）
    hyde_rows = []
    docs = [r[0] for r in conn.execute(
        "SELECT DISTINCT document_id FROM document_chunks WHERE content != '' ORDER BY document_id")]
    for did in docs:
        rows = conn.execute(
            "SELECT id, document_id, chunk_index, source_doc, section, hyde_questions "
            "FROM document_chunks WHERE document_id=? AND content != '' "
            "AND hyde_questions IS NOT NULL AND hyde_questions NOT IN ('','[]') "
            "ORDER BY id", (did,)).fetchall()
        if not rows:
            continue
        step = max(1, len(rows) // HYDE_PER_DOC)
        picked = rows[::step][:HYDE_PER_DOC]
        for r in picked:
            try:
                qs = json.loads(r["hyde_questions"])
            except Exception:
                continue
            q = str(qs[0]).strip() if qs else ""
            if not q or len(q) < 6 or _LOW_INFO.match(q) or _DIRECTIVE.match(q):
                continue
            if _norm_q(q) in seen_q:
                continue
            seen_q.add(_norm_q(q))
            hyde_rows.append({
                "query": q, "relevant": [r["id"]], "self": r["id"],
                "section": r["section"] or "", "doc": r["source_doc"],
                "src": "hyde",
                "note": "Reverse HyDE 反向配对（弱标注，指标须与 real 分层报告）",
                # 稳定键 = document_id:chunk_index（chunk_hits 无 id 字段，见 eval_retrieval._key 踩坑注释）
                "relevant_keys": ["%d:%d" % (r["document_id"], r["chunk_index"])],
            })

    # 3) real 源：真实用户原话（no_hit_corpus_gap）→ 待标注清单，不进金标
    real_rows = []
    seen_r = set()
    for r in conn.execute(
            "SELECT id, query FROM query_routing_stats "
            "WHERE reason='no_hit_corpus_gap' ORDER BY id"):
        q = str(r["query"]).strip()
        key = _norm_q(q)
        if not q or len(q) < 4 or key in seen_r or key in seen_q:
            continue
        if _LOW_INFO.match(q) or _DIRECTIVE.match(q):
            continue
        seen_r.add(key)
        real_rows.append({"stat_id": r["id"], "query": q, "gold_chunk_ids": [],
                          "src": "real", "note": "真实用户原话，待人工标注 gold（改进后必须能命中的回归集）"})

    with open(QRELS, "w", encoding="utf-8") as f:
        for r in section_rows + hyde_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(REAL_TODO, "w", encoding="utf-8") as f:
        for r in real_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    total = len(section_rows) + len(hyde_rows)
    print("section（金标，保留）:", len(section_rows))
    print("hyde（弱标注，分层报告）:", len(hyde_rows))
    print("qrels.jsonl 总计:", total, "（守卫线 200）", "PASS" if total >= 200 else "FAIL")
    print("real 待人工标注:", len(real_rows), "→", os.path.relpath(REAL_TODO, _ROOT))
    conn.close()
    return 0 if total >= 200 else 1


if __name__ == "__main__":
    sys.exit(main())
