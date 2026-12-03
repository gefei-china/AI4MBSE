"""B1-2 入库采纳闭环：只回放 confirmed 候选，幂等，显式 --apply 才写库。

不做：不回填 rejected 368 条，不改候选 status / review_status，不编造人工确认记录。

★ 2026-12-03 open-code-review 修复（#12/#13/#17/#21/#22/#23/#24）：
  - sysml_versions.status 只允许 draft|current|committed|superseded（database/schema.py），
    此前误写 'adopted' ⇒ 改为 'current'，采纳语义由 adopted=1 布尔列承载；
  - content 必须是 JSON（routers/sysml_versions.py:102 json.loads 后传
    services/sysml_importer.sysml_to_candidates），此前写裸 SysML 文本 ⇒ 改为
    {"views":{"BDD":{nodes,edges}}} 视图快照格式，可被既有一致化管线解析；
  - project_id：候选实体归属的 'project-satnet-broadband' 是历史上已删除的种子项目
    （verify_context_scope_guard 明令防硬编码），不再回填 ⇒ 置 ''，不制造孤儿引用；
  - v2g_candidates.review_status 状态机为 ''→submitted→approved（core/statemachine.py:184），
    此前误写 'adopted' ⇒ 不再触碰该列；
  - ontology_drafts.status 枚举 pending|applied|rejected（此前误写 'draft' 不可被 apply），
    type_kind 枚举 entity|relation|attribute（此前误写领域标签 '部件'）⇒ status='pending'、
    type_kind='entity'。

--repair（2026-12-03 追加）：把此前 --apply 已写入的不合规格式就地修到上述口径
  （按 version_label='adopt-v2g-%' / batch_id='b1-adopt-%' / review_status='adopted' 定位）。
"""
import argparse
import json
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "mbse.db"
NOW = "2026-12-03 12:55:00"
ACTOR = "B1-2 采纳回放脚本"


def _version_content(cid: int, name: str, source_doc: str, confidence) -> str:
    """版本快照 content：视图格式 JSON，可被 sysml_importer 一致化管线解析。"""
    return json.dumps({
        "views": {
            "BDD": {
                "nodes": [{
                    "name": name,
                    "entity_type": "部件",
                    "properties": {
                        "origin": "b1-adoption-replay",
                        "candidate_id": cid,
                        "source_doc": source_doc,
                        "confidence": round(float(confidence or 0.0), 4),
                    },
                }],
                "edges": [],
            }
        }
    }, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--repair", action="store_true",
                    help="就地修复此前 --apply 写入的不合规格式（幂等）")
    args = ap.parse_args()

    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    try:
        if args.repair:
            if not args.apply:
                n1 = con.execute(
                    "SELECT COUNT(*) FROM sysml_versions WHERE version_label LIKE 'adopt-v2g-%'"
                    " AND (status!='current' OR content NOT LIKE '{%}')").fetchone()[0]
                n2 = con.execute(
                    "SELECT COUNT(*) FROM ontology_drafts WHERE batch_id LIKE 'b1-adopt-%'"
                    " AND (status!='pending' OR type_kind='部件')").fetchone()[0]
                n3 = con.execute(
                    "SELECT COUNT(*) FROM v2g_candidates WHERE review_status='adopted'").fetchone()[0]
                print("待修复：sysml_versions=%d ontology_drafts=%d v2g_review_status=%d"
                      % (n1, n2, n3))
                return 0

            rows = list(con.execute(
                "SELECT * FROM sysml_versions WHERE version_label LIKE 'adopt-v2g-%'"))
            fixed = {"sysml_versions": 0, "ontology_drafts": 0, "review_status": 0}
            for r in rows:
                label = r["version_label"]
                cid = int(label.rsplit("-", 1)[-1])
                cand = con.execute("SELECT * FROM v2g_candidates WHERE id=?", (cid,)).fetchone()
                name = (cand["normalized_name"] or cand["entity_name"]) if cand else r["subject"]
                doc = cand["source_doc"] if cand else ""
                conf = cand["confidence"] if cand else 0.0
                con.execute(
                    "UPDATE sysml_versions SET status='current', content=?, project_id='' "
                    "WHERE id=?",
                    (_version_content(cid, name, doc, conf), r["id"]))
                fixed["sysml_versions"] += 1
            fixed["ontology_drafts"] = con.execute(
                "UPDATE ontology_drafts SET status='pending', type_kind='entity' "
                "WHERE batch_id LIKE 'b1-adopt-%' AND (status!='pending' OR type_kind='部件')"
            ).rowcount
            fixed["review_status"] = con.execute(
                "UPDATE v2g_candidates SET review_status='' WHERE review_status='adopted'"
            ).rowcount
            con.commit()
            print("已修复：", fixed)
            return 0

        rows = list(con.execute(
            "SELECT * FROM v2g_candidates WHERE status='confirmed' ORDER BY id"))
        print("confirmed candidates =", len(rows))

        if not args.apply:
            for r in rows:
                print("  #%s %s <- %s" % (r["id"], r["entity_name"], r["source_doc"]))
            return 0

        added = {"sysml_versions": 0, "entity_aliases": 0, "ontology_drafts": 0}
        for r in rows:
            cid = r["id"]
            label = "adopt-v2g-%d" % cid
            if con.execute("SELECT 1 FROM sysml_versions WHERE version_label=?",
                           (label,)).fetchone():
                continue

            ent = con.execute("SELECT * FROM entities WHERE id=?",
                              (r["match_entity_id"] or "",)).fetchone()
            branch = (ent["branch"] if ent else "dev") or "dev"
            name = r["normalized_name"] or r["entity_name"]
            content = _version_content(cid, name, r["source_doc"], r["confidence"])
            summary = json.dumps({
                "source": "v2g_candidates", "candidate_id": cid,
                "entity_id": r["match_entity_id"], "source_doc": r["source_doc"],
                "check": "confirmed-only replay",
            }, ensure_ascii=False)

            cur = con.execute(
                "INSERT INTO sysml_versions (artifact_id,conversation_id,message_id,"
                "version_label,content,diff,element_summary,parent_id,status,adopted,"
                "created_by,created_at,project_id,subject) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (0, 0, 0, label, content, "", summary, None, "current", 1,
                 ACTOR, NOW, "", r["entity_name"]))
            vid = cur.lastrowid
            added["sysml_versions"] += 1

            # review_status 是 ''→submitted→approved 状态机，回放不触碰；
            # 候选本身 status='confirmed' 已承载人工确认语义。只记 sysml_version_id 溯源。
            con.execute("UPDATE v2g_candidates SET sysml_version_id=? WHERE id=?", (vid, cid))

            if ent and not con.execute(
                    "SELECT 1 FROM entity_aliases WHERE entity_id=? AND alias_name=?",
                    (ent["id"], r["entity_name"])).fetchone():
                con.execute(
                    "INSERT INTO entity_aliases (entity_id,alias_name,branch,source_doc,"
                    "source_type,created_by,created_at) VALUES (?,?,?,?,?,?,?)",
                    (ent["id"], r["entity_name"], branch, r["source_doc"],
                     "v2g_replay", ACTOR, NOW))
                added["entity_aliases"] += 1

            batch = "b1-adopt-%d" % cid
            if not con.execute("SELECT 1 FROM ontology_drafts WHERE batch_id=?",
                               (batch,)).fetchone():
                con.execute(
                    "INSERT INTO ontology_drafts (batch_id,name,type_kind,evidence,status,"
                    "created_by,created_at,profile_source) VALUES (?,?,?,?,?,?,?,?)",
                    (batch, r["entity_name"], "entity",
                     json.dumps({"candidate_id": cid, "source_doc": r["source_doc"]},
                                ensure_ascii=False),
                     "pending", ACTOR, NOW, "v2g_replay"))
                added["ontology_drafts"] += 1

        con.commit()
        print("新增：", added)
        print("adopted =", con.execute(
            "SELECT COUNT(*) FROM sysml_versions WHERE adopted=1").fetchone()[0])
        print("entity_aliases =", con.execute(
            "SELECT COUNT(*) FROM entity_aliases").fetchone()[0])
        print("ontology_drafts =", con.execute(
            "SELECT COUNT(*) FROM ontology_drafts").fetchone()[0])
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
