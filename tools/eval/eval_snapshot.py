# -*- coding: utf-8 -*-
"""快照检索评测（2026-12-03，方案三 CI 接线）。

## 为什么存在（verify_rag_eval_gate 判据写明的既有约束）
PR CI 上没有真库 mbse.db ⇒ 检索评测跑不了（跑出来 recall 全 0）。
本评测器用**语料快照**（corpus_snapshot.jsonl）+ 内存 SQLite +
bigram 确定性检索路径（无 embedding 服务时 vector_search_embed 自动降级，
行为与真机同构）——CI 上测的是**检索逻辑是否塌陷**（确定性），
真库数据质量归本机 tier（verify_rag_eval_gate 不动）。

## 用法
  python tools/eval/eval_snapshot.py                    # 评测（快照不存在则先导出）
  python tools/eval/eval_snapshot.py --export           # 从真库导出快照
"""
import json
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DB = os.path.join(_ROOT, "mbse.db")
SNAPSHOT = os.path.join(_ROOT, "tools", "eval", "corpus_snapshot.jsonl")
QRELS = os.path.join(_ROOT, "tools", "eval", "qrels.jsonl")

#: hyde 层 recall@5 守卫下限。
#: ⚠️ 定标依据（2026-12-03 实测，不许拍脑袋）：bigram 纯内容匹配路径实测
#: hyde recall@5 = 0.141（27/192）。取 0.10（基线 −4pct）防逻辑塌陷；
#: 待 real 源人工标注完成后，按「基线 −8pct」重标定并迁入 core/config eval_gates。
#: section 层（26 条）**只观测不守卫**：抽检证实其 gold 与 query 无语义关系
#: （build_qrels 自注"需人工确认"的候选标注，非确认金标）——拿它守卫会把
#: 评测集噪声当成检索塌陷（实测全 0 miss 的就是这层）。
HYDE_MIN_RECALL_AT_5 = 0.10

#: 旧常量保留给 CI step 注释引用位（不再作为总体守卫）
SNAPSHOT_MIN_RECALL_AT_5 = 0.30

#: hyde 守卫层样本量下界（2026-12-03 变异实测后补）。
#: 为什么需要它：原实现 `ok=True` 且只有遍历到 `src=="hyde"` 的行才 `ok &=`，
#: 把 qrels 里 192 条 hyde 全部删掉后 `by_src` 里没有 hyde ⇒ 循环不执行 ⇒
#: 仍打印 PASS / exit 0，且照样打印「守卫层=hyde」误导读者。
#: 实测基线：hyde 192 条；取 150（约 −22%）作下界，只防「删薄守卫样本」，
#: 不干涉正常分层波动。样本量不足必须红，与 recall 守卫是两道独立防线。
HYDE_MIN_SAMPLES = 150


def export_snapshot() -> int:
    conn = sqlite3.connect("file:%s?mode=ro" % DB, uri=True)
    n = 0
    with open(SNAPSHOT, "w", encoding="utf-8") as f:
        for r in conn.execute(
                "SELECT id, document_id, chunk_index, content, source_doc, section "
                "FROM document_chunks WHERE content != '' ORDER BY id"):
            f.write(json.dumps({
                "id": r[0], "document_id": r[1], "chunk_index": r[2],
                "content": r[3], "source_doc": r[4], "section": r[5],
            }, ensure_ascii=False) + "\n")
            n += 1
    conn.close()
    print("快照导出:", n, "块 →", os.path.relpath(SNAPSHOT, _ROOT))
    return 0


def _load_snapshot(conn) -> int:
    if not os.path.exists(SNAPSHOT):
        raise SystemExit("快照不存在，先跑 --export")
    conn.executescript(
        "CREATE TABLE document_chunks (id INTEGER PRIMARY KEY, document_id INTEGER, "
        "chunk_index INTEGER, content TEXT, source_doc TEXT, section TEXT, "
        "embedding TEXT DEFAULT '[]', embed_version TEXT DEFAULT 'bigram-tf', "
        "branch TEXT DEFAULT 'global', lifecycle_status TEXT, domain TEXT, "
        "bm25_text TEXT, hyde_questions TEXT DEFAULT '[]', hyde_embedding TEXT, "
        "origin TEXT, linked_entity_ids TEXT DEFAULT '[]');"
        "CREATE INDEX idx_snap_doc ON document_chunks(document_id);")
    n = 0
    with open(SNAPSHOT, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            conn.execute(
                "INSERT INTO document_chunks (id, document_id, chunk_index, content, "
                "source_doc, section) VALUES (?,?,?,?,?,?)",
                (r["id"], r["document_id"], r["chunk_index"], r["content"],
                 r["source_doc"], r["section"]))
            n += 1
    conn.commit()
    return n


def main() -> int:
    if "--export" in sys.argv:
        return export_snapshot()
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    n = _load_snapshot(conn)
    qrels = [json.loads(l) for l in open(QRELS, encoding="utf-8") if l.strip()]
    from knowledge_pipeline.search import search_chunks  # bigram 确定性路径

    def _key(hit: dict) -> str:
        did, idx = hit.get("document_id"), hit.get("chunk_index")
        return "%s:%s" % (did, idx) if did is not None and idx is not None else ""

    by_src = {}
    unscored = 0
    for q in qrels:
        # 无 gold 的行（note="相关集待人工补"）不是"答错的样本"，而是**不可评分**的样本。
        # 原来它会被算进分母、结构性 miss，把 section 层的 0.000 再压低一截，
        # 看起来像检索更差 —— 与"假阳性写进库"同族的口径污染。
        if not q.get("relevant_keys") and not q.get("relevant"):
            unscored += 1
            continue
        hits = search_chunks(conn, q["query"], top_k=20)  # 无真向量 → 自动 bigram
        keys = [_key(h) for h in hits]
        rel = set(q.get("relevant_keys") or
                  ["%s" % x for x in q.get("relevant", [])])
        src = q.get("src", "section")
        m = by_src.setdefault(src, {"hit5": 0, "n": 0})
        m["n"] += 1
        if any(k in rel for k in keys[:5]):
            m["hit5"] += 1

    print("快照语料:", n, "块 | qrels:", len(qrels),
          "条（其中无 gold 不评分 %d 条）" % unscored)
    ok = True
    # 守卫层样本量：与 recall 守卫独立。缺 hyde 行时不能"没守卫=绿"。
    hyde_n = by_src.get("hyde", {}).get("n", 0)
    sample_ok = hyde_n >= HYDE_MIN_SAMPLES
    print("  hyde 守卫层样本量 %d ≥ %d %s"
          % (hyde_n, HYDE_MIN_SAMPLES, "PASS" if sample_ok else
             "FAIL（守卫样本被删薄/分层标记丢失，缺守卫不得判绿）"))
    ok &= sample_ok
    for src, m in sorted(by_src.items()):
        rate = m["hit5"] / max(m["n"], 1)
        guarded = (src == "hyde")
        print("  src=%-8s recall@5 = %.3f (%d/%d) %s"
              % (src, rate, m["hit5"], m["n"],
                 "【守卫 ≥%.2f】" % HYDE_MIN_RECALL_AT_5 if guarded else "【观测（金标未人工确认）】"))
        if guarded:
            ok &= rate >= HYDE_MIN_RECALL_AT_5
    print("守卫层=hyde（gold 与 query 强相关的唯一自洽层）")
    print("PASS" if ok else "FAIL")
    conn.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
