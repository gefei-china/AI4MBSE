"""B1-1 三示范场景最小实体集（幂等，显式 --apply 才写库）。

政策：只新增两个示范项目与最小实体/关系，**不迁 release 演示种子、不改默认项目**。
口径：2026-12-03 实施；执行前已有备份 `mbse_preimpl_20261203_1244.db`。
"""
import argparse
import sqlite3
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DB = REPO / "mbse.db"
NOW = "2026-12-03 12:50:00"

SCENARIOS = [
    {
        "id": "project-satnet-narrowband",
        "name": "窄带卫星通信示范",
        "code": "satnet-narrowband-demo",
        "domain": "卫星通信",
        "description": "B1-1 最小示范：窄带通信载荷与地面终端的最小实体/关系，仅用于三场景验收。",
        "entities": [
            ("E-B1-NB-01", "窄带通信载荷", "通信载荷分系统"),
            ("E-B1-NB-02", "地面接收终端", "地面设备"),
            ("E-B1-NB-03", "窄带链路", "通信链路"),
        ],
        "relations": [("E-B1-NB-01", "E-B1-NB-03", "transmits"),
                      ("E-B1-NB-03", "E-B1-NB-02", "received_by")],
    },
    {
        "id": "project-satnet-navigation",
        "name": "导航增强示范",
        "code": "satnet-navigation-demo",
        "domain": "卫星导航",
        "description": "B1-1 最小示范：导航增强信号与用户接收机的最小实体/关系，仅用于三场景验收。",
        "entities": [
            ("E-B1-NAV-01", "导航增强载荷", "导航载荷分系统"),
            ("E-B1-NAV-02", "用户接收机", "用户设备"),
            ("E-B1-NAV-03", "增强服务链路", "服务链路"),
        ],
        "relations": [("E-B1-NAV-01", "E-B1-NAV-03", "provides"),
                      ("E-B1-NAV-03", "E-B1-NAV-02", "serves")],
    },
]


def apply(con):
    added = {"projects": 0, "entities": 0, "relations": 0}
    for s in SCENARIOS:
        exists = con.execute("SELECT 1 FROM projects WHERE id=?", (s["id"],)).fetchone()
        if not exists:
            con.execute(
                "INSERT INTO projects (id,name,code,domain,description,status,created_at,updated_at,source)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (s["id"], s["name"], s["code"], s["domain"], s["description"],
                 "active", NOW, NOW, "local"))
            added["projects"] += 1
        for eid, name, etype in s["entities"]:
            if con.execute("SELECT 1 FROM entities WHERE id=?", (eid,)).fetchone():
                continue
            con.execute(
                "INSERT INTO entities (id,name,entity_type,properties,status,branch,project_id,"
                "source_doc,source_type,confidence,created_by,created_at,valid_from,is_current,tx_from)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, name, etype,
                 '{"kind":"part","aliases":[],"origin":"B1-1 最小示范"}',
                 "reviewed", "dev", s["id"], "", "manual", 1.0,
                 "B1-1 实施脚本", NOW, NOW, 1, NOW))
            added["entities"] += 1
        for src, tgt, rtype in s["relations"]:
            dup = con.execute(
                "SELECT 1 FROM relations WHERE source_id=? AND target_id=? "
                "AND relation_type=? AND project_id=?", (src, tgt, rtype, s["id"])).fetchone()
            if dup:
                continue
            con.execute(
                "INSERT INTO relations (source_id,target_id,relation_type,properties,status,"
                "branch,project_id,confidence,created_at,created_by)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (src, tgt, rtype, "{}", "reviewed", "dev", s["id"], 1.0, NOW,
                 "B1-1 实施脚本"))
            added["relations"] += 1
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(str(DB))
    try:
        if args.apply:
            added = apply(conn)
            conn.commit()
            print("新增：", added)
        print("projects =", conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0])
        print("by project =", list(conn.execute(
            "SELECT project_id,COUNT(*) FROM entities GROUP BY 1 ORDER BY 2 DESC")))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
