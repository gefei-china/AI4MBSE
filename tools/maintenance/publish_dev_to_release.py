"""dev → release 发布：先隔离测试残留，再走治理通道发布，最后自证结果。

背景（2026-12-04 实测）
----------------------
`release` 是 AI 建模消费侧的唯一权威基线（`agent/rag.py::_release_branches`），
但它停在 2026-09-22。`dev` 已领先 24 个实体，其中：
  · 6 个是 12-03 的真业务实体（B1 窄带/导航链路，reviewed，互有 4 条关系）；
  · 17 个是 12-02 AI 建模/OCR 的**测试残留**（OCR3Live/Flow/a/b/开始/结束/Fin/F）；
  · 1 个是 `宽带载荷` 的重复实体（`S-c451d024`，已是 deprecated，但未记别名）。

全部 24 个都是 `reviewed` —— 发布门禁（未评审禁止进 release）**不会拦**这些垃圾。
故发布前必须在 dev 上把测试残留标 deprecated，否则一次 dev→release 就把
`Flow`/`开始`/`结束` 这类占位名写进"权威基线"，AI 检索会拿它们当领域素材。

设计约束
--------
1. **白名单 + 身份校验**：只处理硬编码 id，且逐个校验 name/entity_type 与预期一致；
   任一条对不上 → 整体中止（防 id 漂移导致误删真数据）。
2. **不静默放过**：dev 独有的实体若既不在白名单、也不在业务白名单 → 中止并列出，
   避免"以为清完了"实际上把未知实体一起发布。
3. **走既有治理通道**：创建/审批走 `BranchRepo.create_merge_request` /
   `resolve_merge`（含发布门禁、`prev_release_snapshot` 快照、版本号、commit 记账），
   不自行拼 SQL 往 release 插行。
4. **幂等**：已 deprecated 的跳过；已有 open 的 dev→release MR 则复用。

用法
----
    .venv/Scripts/python.exe tools/maintenance/publish_dev_to_release.py            # dry-run
    .venv/Scripts/python.exe tools/maintenance/publish_dev_to_release.py --apply
"""
import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# ── 白名单：17 个测试残留（id → 期望的 name / entity_type；不符即中止）──
TEST_RESIDUE = {
    "S-89c4c1b5": ("OCR3Live", "部件"),
    "S-7fbde65b": ("OCR3Live2", "部件"),
    "S-008bc2c9": ("Flow", "功能"),
    "S-a2ca8a47": ("Flow2", "功能"),
    "S-aa2d7ce7": ("a", "功能"),
    "S-d066abb7": ("a", "功能"),
    "S-2f57a351": ("a", "功能"),
    "S-ca8f711c": ("b", "功能"),
    "S-6f094daf": ("b", "功能"),
    "S-94d383a2": ("开始", "部件"),
    "S-2e510acb": ("开始", "部件"),
    "S-69500b94": ("开始", "部件"),
    "S-50e7a303": ("结束", "部件"),
    "S-cb295ab3": ("结束", "部件"),
    "S-07200fb6": ("结束", "部件"),
    "S-21da25ac": ("Fin", "部件"),
    "S-44895bbf": ("F", "功能"),
}

# ── 重复实体：dup → (keep, 期望 name) ──
DUP_ENTITIES = {
    "S-c451d024": ("S-f6499a05", "宽带载荷"),
}

# ── 业务白名单前缀（真数据，允许发布）──
BUSINESS_PREFIX = ("E-B1-",)

OPERATOR = "发布脚本·贾维斯"


def _q(conn, sql, params=()):
    cur = conn.execute(sql, params)
    return [dict(r) for r in cur.fetchall()]


def _one(conn, sql, params=()):
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def _counts(conn):
    return {
        "release_entities": _one(conn, "SELECT COUNT(*) c FROM entities WHERE branch='release'")["c"],
        "release_relations": _one(conn, "SELECT COUNT(*) c FROM relations WHERE branch='release'")["c"],
        "release_live_entities": _one(
            conn, "SELECT COUNT(*) c FROM entities WHERE branch='release' AND status!='deprecated'")["c"],
        "dev_entities": _one(conn, "SELECT COUNT(*) c FROM entities WHERE branch='dev'")["c"],
        "dev_relations": _one(conn, "SELECT COUNT(*) c FROM relations WHERE branch='dev'")["c"],
    }


def precheck(conn):
    """发布前置体检。返回 (ok, 报告dict, 阻塞原因list)。"""
    report, blockers = {}, []

    # ① 门禁前置：dev 不得有未评审实体
    gate = _q(conn, "SELECT id,name,status FROM entities WHERE branch='dev' "
                    "AND status NOT IN ('reviewed','deprecated') ORDER BY id")
    report["gate_blocked"] = gate
    if gate:
        blockers.append(f"dev 有 {len(gate)} 条未评审实体，发布门禁会拦截")

    # ② dev 独有实体分类
    dev_only = _q(conn, """
        SELECT d.id, d.name, d.entity_type, d.status, COALESCE(d.graph_source,'') gs
        FROM entities d WHERE d.branch='dev' AND NOT EXISTS (
            SELECT 1 FROM entities x WHERE x.id=d.id AND x.branch='release')
        ORDER BY d.id""")
    report["dev_only_total"] = len(dev_only)

    residue, business, dupes, unknown = [], [], [], []
    for e in dev_only:
        eid = e["id"]
        if eid in TEST_RESIDUE:
            want_name, want_type = TEST_RESIDUE[eid]
            if e["name"] != want_name or e["entity_type"] != want_type:
                blockers.append(
                    f"白名单身份不符 {eid}: 期望 {want_name}/{want_type}，实为 {e['name']}/{e['entity_type']}")
            residue.append(e)
        elif eid in DUP_ENTITIES:
            dupes.append(e)
        elif str(e["id"]).startswith(BUSINESS_PREFIX):
            business.append(e)
        else:
            unknown.append(e)

    report.update(residue=residue, business=business, dupes=dupes, unknown=unknown)
    if unknown:
        blockers.append(f"dev 独有中有 {len(unknown)} 个未分类实体（既非测试残留白名单、也非业务前缀）："
                        + "、".join(f"{u['id']}({u['name']})" for u in unknown[:6]))
    if len(residue) != len(TEST_RESIDUE):
        blockers.append(f"测试残留白名单命中 {len(residue)}/{len(TEST_RESIDUE)} 条，"
                        f"缺失：{sorted(set(TEST_RESIDUE) - {r['id'] for r in residue})}")

    # ③ 待发布关系（两端都是将要进 release 的 dev 实体）
    rels = _q(conn, """
        SELECT r.source_id, r.relation_type, r.target_id FROM relations r
        WHERE r.branch='dev' AND r.status!='deprecated' AND NOT EXISTS (
            SELECT 1 FROM relations t WHERE t.branch='release'
              AND t.source_id=r.source_id AND t.target_id=r.target_id AND t.relation_type=r.relation_type)""")
    report["pending_relations"] = rels

    # ④ 空发布防护：没有待隔离、没有业务新增、没有待同步关系 ⇒ 无内容可发。
    #    否则 `--apply` 会建一个"67→67"的空合并请求，污染发布历史与版本号序列。
    report["nothing_to_publish"] = (
        not [r for r in residue if r["status"] != "deprecated"]
        and not business
        and not rels)
    return (not blockers), report, blockers


def deprecate_residue(conn, rows, dry_run):
    """测试残留标 deprecated（软删除留痕）。已 deprecated 的跳过（幂等）。"""
    from services.entity_resolver import _log_graph_edit
    done = 0
    for e in rows:
        if e["status"] == "deprecated":
            continue
        if dry_run:
            print(f"  [dry] deprecate {e['id']:12s} {e['name']}")
            done += 1
            continue
        n = conn.execute(
            "UPDATE entities SET status='deprecated' WHERE id=? AND branch='dev' AND status!='deprecated'",
            (e["id"],)).rowcount
        _log_graph_edit(conn, "deprecate_entity", e["id"],
                        {"reason": "AI建模/OCR 测试残留，发布前隔离（publish_dev_to_release）",
                         "prev_status": e["status"], "name": e["name"],
                         "graph_source": e["gs"]}, OPERATOR)
        done += n
    return done


def dedup_entities(conn, rows, dry_run):
    """重复实体：补记别名（dup 已 deprecated，只需保证 mention 能召回 canonical）。

    ⚠️ 2026-12-04 实测纠偏：dup 与 keep **同名**时（本库 `宽带载荷` 即两行同名），
    `write_entity_alias` 按「别名≠本名」规则必然返回 False ⇒ 什么也不写。
    旧版 dry-run 却无条件计数 +1，报「1 条」，与 apply 实际「0 条」不符 ——
    dry-run 的价值全在"预测 apply 的结果"，两者不一致就是假报告。
    故把「是否会写」的判定提到 dry/apply 共用路径，dry 只打印判定结果。
    """
    from services.entity_resolver import write_entity_alias
    done, skipped = 0, 0
    for e in rows:
        keep_id, want_name = DUP_ENTITIES[e["id"]]
        keep = _one(conn, "SELECT id,name FROM entities WHERE id=? AND branch='dev'", (keep_id,))
        if not keep:
            return -1, f"canonical {keep_id} 在 dev 不存在，拒绝去重"
        if keep["name"] != want_name:
            return -1, f"canonical {keep_id} 名字为 {keep['name']}，期望 {want_name}"
        # 同名 ⇒ 不需要别名映射（mention 本就命中 canonical 本名）
        need_alias = (e["name"] != keep["name"]) and (e["status"] != "deprecated")
        if dry_run:
            print(f"  [dry] {e['id']} '{e['name']}' → {keep_id}"
                  f"（{'写别名 + 软删除' if need_alias else '同名，无需别名；' + e['status'] + '，不动作'}）")
            done += 1 if need_alias else 0
            skipped += 0 if need_alias else 1
            continue
        if need_alias:
            write_entity_alias(conn, keep_id, e["name"], branch="dev",
                               source_type="entity_merge", created_by=OPERATOR)
            conn.execute("UPDATE entities SET status='deprecated' WHERE id=? AND branch='dev'", (e["id"],))
            done += 1
        else:
            skipped += 1
    if skipped:
        print(f"     （{skipped} 条与 canonical 同名且已 deprecated，无需别名映射）")
    return done, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    ap.add_argument("--db", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "mbse.db"))
    args = ap.parse_args()
    dry = not args.apply

    print(f"{'DRY-RUN' if dry else 'APPLY'}  db={args.db}")
    conn = sqlite3.connect(args.db, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    before = _counts(conn)
    print("发布前：", json.dumps(before, ensure_ascii=False))

    ok, rep, blockers = precheck(conn)
    print(f"\n[1] 前置体检：dev 独有 {rep['dev_only_total']} 个 = "
          f"测试残留 {len(rep['residue'])} + 重复 {len(rep['dupes'])} + 业务 {len(rep['business'])} "
          f"+ 未分类 {len(rep['unknown'])}；待同步关系 {len(rep['pending_relations'])} 条")
    for b in blockers:
        print("  ✗ 阻塞：", b)
    if not ok:
        print("\n中止：前置体检未通过，未做任何写操作。")
        return 2
    if rep["nothing_to_publish"]:
        print("\n无待发布内容（无待隔离残留、无业务新增、无待同步关系）——"
              "release 已同步，不创建空合并请求。")
        return 0

    try:
        conn.execute("BEGIN IMMEDIATE")
        # [2] 隔离测试残留
        n_dep = deprecate_residue(conn, rep["residue"], dry)
        print(f"\n[2] 隔离测试残留：{n_dep} 条 -> deprecated")
        # [3] 重复实体别名
        n_dup, err = dedup_entities(conn, rep["dupes"], dry)
        if err:
            conn.rollback()
            print("中止：", err)
            return 2
        print(f"[3] 重复实体补别名：{n_dup} 条")

        # [4] 走治理通道发布
        from repositories.branch_repo import BranchRepo
        repo = BranchRepo(conn)
        existing = _one(conn, "SELECT id,status FROM merge_requests "
                              "WHERE source_branch='dev' AND target_branch='release' "
                              "AND status IN ('draft','open')")
        if dry:
            print(f"\n[4] [dry] 创建 dev→release 合并请求"
                  f"{'（复用 #%d）' % existing['id'] if existing else ''}，随后 approve")
            conn.rollback()
        else:
            if existing:
                mr_id = existing["id"]
                print(f"\n[4] 复用已存在的合并请求 #{mr_id}（{existing['status']}）")
            else:
                r = repo.create_merge_request(
                    "dev", "release", "[]",
                    detail=json.dumps({"note": "12-04 发布：隔离 17 条测试残留后同步 B1 业务实体"},
                                      ensure_ascii=False),
                    release_version="", actor=OPERATOR,
                    title="12-04 发布：B1 窄带/导航链路 + 隔离测试残留")
                if not r.get("ok"):
                    conn.rollback()
                    print("中止：创建合并请求失败 ->", r)
                    return 3
                mr_id = r["id"]
                print(f"\n[4] 创建合并请求 #{mr_id}，冲突 {r.get('conflicts', 0)} 处")

            mr = _one(conn, "SELECT * FROM merge_requests WHERE id=?", (mr_id,))
            pending = repo.pending_conflicts(mr)
            if pending:
                conn.rollback()
                print(f"中止：{len(pending)} 处冲突未解决：",
                      [(p.get("entity_id"), p.get("field")) for p in pending[:5]])
                return 3
            res = repo.resolve_merge(mr_id, "merged", actor=OPERATOR,
                                     review_note="12-04 发布：17 条测试残留已在 dev 标 deprecated；"
                                                 "同步 B1 窄带/导航实体及 4 条关系")
            if not res.get("ok"):
                conn.rollback()
                print("中止：审批合并失败 ->", res)
                return 3
            conn.commit()
            print(f"[4] 合并完成 #{mr_id}：{json.dumps(res, ensure_ascii=False)[:300]}")
    except Exception as e:
        conn.rollback()
        print("异常回滚：", type(e).__name__, e)
        return 4

    # [5] 自证
    after = _counts(conn)
    print("\n[5] 发布后：", json.dumps(after, ensure_ascii=False))
    print("     release 有效实体 %d→%d，关系 %d→%d" % (
        before["release_live_entities"], after["release_live_entities"],
        before["release_relations"], after["release_relations"]))
    if not dry:
        left = _q(conn, "SELECT id,name FROM entities WHERE branch='release' AND status='deprecated'")
        print("     release 内 deprecated 行：", [f"{r['id']}({r['name']})" for r in left] or "无")
        mr = _one(conn, "SELECT id,status,release_version,resolved_at,"
                        "length(COALESCE(prev_release_snapshot,'')) snap_len "
                        "FROM merge_requests WHERE source_branch='dev' AND target_branch='release' "
                        "ORDER BY id DESC LIMIT 1")
        print("     发布留痕：", mr)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
