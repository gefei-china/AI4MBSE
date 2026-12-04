#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""B1 窄带/导航两条链挂接到系统层：GEO 宽带通信卫星系统 --CONTAINS--> 两个载荷分系统。

背景（2026-12-04）：
  B1 两条链（窄带 3 节点 / 导航 3 节点）是独立连通分量，以 B1 为变更源的 CIA 报告
  覆盖率恒为 3.0%（真实拓扑隔离）。本脚本补 2 条 CONTAINS 关系把两条链挂到主图。

治理通道（与 publish_dev_to_release 同一纪律）：
  1) 关系写 dev（写侧纪律：AI/运维不直写 release）；
  2) 走 BranchRepo.create_merge_request + resolve_merge（含发布门禁、
     prev_release_snapshot 快照、版本号、commit 记账）同步到 release；
  3) resolve_merge 发布语义会复制 dev 全部关系（两端实体均在 dev 即可，L895-897），
     因此无需直写 release。

幂等性：关系按 (source,target,type,branch) 判重，已存在则跳过；
        MR 复用已存在的 draft/open dev→release 请求。
安全：默认 dry-run，--apply 才真正写库；写前须已做全库备份。

用法：
  python tools/maintenance/link_b1_to_system.py          # dry-run
  python tools/maintenance/link_b1_to_system.py --apply  # 真正写库
"""
import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

OPERATOR = "挂接脚本·贾维斯"
NOTE = "B1 窄带/导航链挂接系统层（CIA 覆盖率修复，2026-12-04）"

# 挂接清单：系统层 -> 载荷分系统（与既有 GEO CONTAINS 行同向：source=系统，target=子节点）
LINKS = [
    ("S-9cba2973", "E-B1-NB-01", "CONTAINS"),   # GEO 宽带通信卫星系统 -> 窄带通信载荷
    ("S-9cba2973", "E-B1-NAV-01", "CONTAINS"),  # GEO 宽带通信卫星系统 -> 导航增强载荷
]


def _one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def rel_exists(conn, branch, s, t, typ):
    return _one(conn, "SELECT id FROM relations WHERE branch=? AND source_id=? "
                      "AND target_id=? AND relation_type=?", (branch, s, t, typ)) is not None


def precheck(conn):
    """三重身份校验（对照 publish 脚本纪律）：两端实体必须存在、分支齐全、状态合规。"""
    errs = []
    for s, t, typ in LINKS:
        for eid, role in ((s, "source"), (t, "target")):
            e = _one(conn, "SELECT id,name,entity_type,status FROM entities WHERE id=? AND branch='dev'", (eid,))
            if not e:
                errs.append(f"{role} {eid} 在 dev 不存在")
                continue
            if e["status"] != "reviewed":
                errs.append(f"{role} {eid}({e['name']}) 状态 {e['status']}，非 reviewed")
            rel = _one(conn, "SELECT id,name,entity_type,status FROM entities WHERE id=? AND branch='release'", (eid,))
            if not rel:
                errs.append(f"{role} {eid} 在 release 缺行（挂接后 CIA 读 release 仍会断链）")
            elif (rel["name"], rel["entity_type"]) != (e["name"], e["entity_type"]):
                errs.append(f"{role} {eid} dev/release 身份不一致："
                            f"{e['name']}/{e['entity_type']} vs {rel['name']}/{rel['entity_type']}")
        if rel_exists(conn, "dev", s, t, typ):
            print(f"  · dev 已存在 {s} --{typ}--> {t}（幂等跳过写入）")
    # 既有 GEO CONTAINS 同型行（确认方向口径一致）
    geo = conn.execute("SELECT target_id, relation_type FROM relations "
                       "WHERE branch='release' AND source_id='S-9cba2973' "
                       "AND relation_type='CONTAINS'").fetchall()
    print(f"  · GEO 既有 CONTAINS 子节点（release）：{[dict(r) for r in geo]}")
    return errs


def insert_links(conn):
    from services.entity_resolver import _log_graph_edit
    n = 0
    for s, t, typ in LINKS:
        if rel_exists(conn, "dev", s, t, typ):
            continue
        conn.execute(
            "INSERT INTO relations (source_id, target_id, relation_type, properties, status,"
            " branch, project_id, confidence, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
            (s, t, typ, json.dumps({"note": NOTE}, ensure_ascii=False),
             "reviewed", "dev", "project-satnet-broadband", 1.0, OPERATOR))
        _log_graph_edit(conn, "create_relation", f"{s}->{t}",
                        {"relation_type": typ, "branch": "dev", "reason": NOTE}, OPERATOR)
        n += 1
        print(f"  + dev: {s} --{typ}--> {t}")
    return n


def publish_via_mr(conn, dry):
    """走治理通道：dev→release MR + resolve_merge（复用 publish 脚本的流程骨架）。"""
    from repositories.branch_repo import BranchRepo
    repo = BranchRepo(conn)
    existing = _one(conn, "SELECT id,status FROM merge_requests "
                          "WHERE source_branch='dev' AND target_branch='release' "
                          "AND status IN ('draft','open')")
    title = "12-04 发布②：B1 窄带/导航链挂接 GEO 系统层"
    if dry:
        print(f"[dry] 将创建/复用 dev→release 合并请求并 approve（新增关系 2 条）")
        conn.rollback()
        return 0
    if existing:
        mr_id = existing["id"]
        print(f"[3] 复用已存在的合并请求 #{mr_id}（{existing['status']}）")
    else:
        r = repo.create_merge_request(
            "dev", "release", "[]",
            detail=json.dumps({"note": NOTE}, ensure_ascii=False),
            release_version="", actor=OPERATOR, title=title)
        if not r.get("ok"):
            conn.rollback()
            print("中止：创建合并请求失败 ->", r)
            return 3
        mr_id = r["id"]
        print(f"[3] 创建合并请求 #{mr_id}，冲突 {r.get('conflicts', 0)} 处")
    mr = _one(conn, "SELECT * FROM merge_requests WHERE id=?", (mr_id,))
    pending = repo.pending_conflicts(mr)
    if pending:
        conn.rollback()
        print("中止：冲突未解决：", [(p.get("entity_id"), p.get("field")) for p in pending[:5]])
        return 3
    res = repo.resolve_merge(mr_id, "merged", actor=OPERATOR,
                             review_note="B1 两条链挂接 GEO 宽带通信卫星系统：+2 CONTAINS，消除拓扑隔离")
    if not res.get("ok"):
        conn.rollback()
        print("中止：审批合并失败 ->", res)
        return 3
    conn.commit()
    print(f"[3] 合并完成 #{mr_id}：{json.dumps(res, ensure_ascii=False)[:300]}")
    return 0


def counts(conn):
    return {
        "dev_relations": conn.execute("SELECT COUNT(*) FROM relations WHERE branch='dev'").fetchone()[0],
        "release_relations": conn.execute("SELECT COUNT(*) FROM relations WHERE branch='release'").fetchone()[0],
        "release_entities": conn.execute(
            "SELECT COUNT(*) FROM entities WHERE branch='release' AND status!='deprecated'").fetchone()[0],
    }


def verify(conn):
    print("\n[4] 自证：")
    for s, t, typ in LINKS:
        for br in ("dev", "release"):
            row = _one(conn, "SELECT id,status FROM relations WHERE branch=? AND source_id=? "
                             "AND target_id=? AND relation_type=?", (br, s, t, typ))
            print(f"    {br}: {s} --{typ}--> {t} -> {'OK id=%s status=%s' % (row['id'], row['status']) if row else '缺失 ✗'}")
    mr = _one(conn, "SELECT id,status,release_version,length(COALESCE(prev_release_snapshot,'')) snap "
                    "FROM merge_requests WHERE source_branch='dev' AND target_branch='release' "
                    "ORDER BY id DESC LIMIT 1")
    print(f"    发布留痕：MR #{mr['id']} {mr['status']} v{mr['release_version']} 快照 {mr['snap']} 字符")
    c = counts(conn)
    print(f"    计数：release 实体 {c['release_entities']}，关系 {c['release_relations']}，dev 关系 {c['dev_relations']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--db", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "mbse.db"))
    args = ap.parse_args()
    dry = not args.apply
    print(f"{'DRY-RUN' if dry else 'APPLY'}  db={args.db}")
    conn = sqlite3.connect(args.db, timeout=30)
    conn.row_factory = sqlite3.Row
    before = counts(conn)
    print("写前：", json.dumps(before, ensure_ascii=False))
    errs = precheck(conn)
    if errs:
        for e in errs:
            print("  ✗", e)
        print("\n中止：前置校验未通过，未做任何写操作。")
        return 2
    try:
        conn.execute("BEGIN IMMEDIATE")
        n = insert_links(conn)
        print(f"\n[2] dev 新增关系：{n} 条")
        rc = publish_via_mr(conn, dry)
        if rc:
            return rc
    except Exception as e:
        conn.rollback()
        print("异常回滚：", type(e).__name__, e)
        return 4
    if dry:
        print("\n[dry] 未写库。")
        return 0
    verify(conn)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
