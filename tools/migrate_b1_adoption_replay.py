"""B1-2 入库采纳闭环：只回放 6 条 confirmed 候选，幂等，显式 --apply 才写库。

不做：不回填 rejected 368 条，不改候选 status，不编造人工确认记录。
口径：2026-12-03；`sysml_versions.adopted` 从 0 变为 6，`entity_aliases` / `ontology_drafts`
有可追溯生成点（候选 id 写入 evidence/alias 源）。
"""
import argparse
import json
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "mbse.db"
NOW = "2026-12-03 12:55:00"
ACTOR = "B1-2 采纳回放脚本"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    try:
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
            project_id = (ent["project_id"] if ent else "project-satnet-broadband") or ""
            branch = (ent["branch"] if ent else "dev") or "dev"
            content = ("part def %s {\n"
                       "    # B1-2 采纳回放：来自 v2g_candidates#%d（%s，confidence=%.2f）\n"
                       "}\n" % (r["normalized_name"] or r["entity_name"], cid,
                                r["source_doc"], r["confidence"] or 0.0))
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
                (0, 0, 0, label, content, "", summary, None, "adopted", 1,
                 ACTOR, NOW, project_id, r["entity_name"]))
            vid = cur.lastrowid
            added["sysml_versions"] += 1

            con.execute(
                "UPDATE v2g_candidates SET sysml_version_id=?,review_status='adopted' "
                "WHERE id=?", (vid, cid))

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
                    (batch, r["entity_name"], r["entity_type"],
                     json.dumps({"candidate_id": cid, "source_doc": r["source_doc"]},
                                ensure_ascii=False),
                     "draft", ACTOR, NOW, "v2g_replay"))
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
