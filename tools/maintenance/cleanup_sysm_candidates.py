# -*- coding: utf-8 -*-
"""一次性维护脚本（2026-12-03，米爸拍板）：清理 SYSM- 批次滞留候选。

## 背景（真库实测 2026-12-02）
v2g_candidates 中 368 条 status='pending' 全部来自 AI 建模 SysML 提交
（batch_id LIKE 'SYSM-%'，source_doc='AI建模·...'，chunk_id=0，无文档溯源）。
图谱里已有同源的 sysml_import 正式实体 ⇒ 这些候选是建模中间产物，
确认入库只会产生重复垃圾实体，且无 chunk 溯源、填不了 linked_entity_ids。
入口已在同日堵住（sysml_importer.py，sysml.candidates_policy=discard 默认丢弃），
本脚本只处理存量。

## 处置语义（与端点 POST /api/knowledge/v2g/reject 一致）
UPDATE v2g_candidates SET status='rejected', reject_reason=<留痕>
WHERE status='pending' AND batch_id LIKE 'SYSM-%'
可逆性：按 reject_reason 精确圈定本批改动，置回 'pending' 即完整回滚；
执行前另导出全量 JSON 备份（tmp/sysm_candidates_backup_<ts>.json）。

## 用法
  python tools/maintenance/cleanup_sysm_candidates.py            # dry-run（默认）
  python tools/maintenance/cleanup_sysm_candidates.py --apply    # 真正执行
"""
import json
import os
import sys
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DB = os.path.join(_ROOT, "mbse.db")
REASON = "SYSM批次存量清理（2026-12-03）：AI建模中间产物无文档溯源，入口已堵（candidates_policy=discard）"


def main() -> int:
    apply_mode = "--apply" in sys.argv
    import sqlite3
    # 真库 591MB 且服务进程常驻：默认 5s 超时会撞 database is locked（2026-12-03 实测），
    # 用 30s + BEGIN IMMEDIATE 抢写锁，避免"备份写了、UPDATE 没写成"的半截状态。
    conn = sqlite3.connect(DB, timeout=30)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        "SELECT id, batch_id, entity_name, entity_type, status, source_doc, created_at "
        "FROM v2g_candidates WHERE status='pending' AND batch_id LIKE 'SYSM-%' "
        "ORDER BY batch_id, id").fetchall()
    # 防御：若入口堵住后又有新 pending 涌入（说明有非 SYSM 的 pending 不在本次范围）
    other_pending = conn.execute(
        "SELECT COUNT(*) FROM v2g_candidates WHERE status='pending' "
        "AND (batch_id NOT LIKE 'SYSM-%' OR batch_id IS NULL)").fetchone()[0]

    batches = {}
    for r in rows:
        batches.setdefault(r["batch_id"], []).append(dict(r))
    print(("== APPLY ==" if apply_mode else "== DRY-RUN =="),
          f"待清理 {len(rows)} 条，跨 {len(batches)} 个批次；"
          f"非 SYSM 的 pending {other_pending} 条（不动）")
    top = sorted(batches, key=lambda b: -len(batches[b]))[:10]
    for bid in top:
        print(f"   {bid}: {len(batches[bid])} 条，样例 {batches[bid][0]['entity_name']!r}")
    if len(batches) > 10:
        # 修正：原先"前 10"按大小排序、"其余"却按 dict 插入序过滤，两批不是同一组，
        # 打印的条数范围与上面列出的批次对不上。统一用同一个 top 集合。
        rest_sizes = [len(v) for k, v in batches.items() if k not in set(top)]
        print(f"   ...其余 {len(rest_sizes)} 个批次各 {min(rest_sizes)}~{max(rest_sizes)} 条")
    if not apply_mode:
        print("dry-run 结束，加 --apply 执行（执行前自动导出 JSON 备份）")
        conn.close()
        return 0
    if not rows:
        # 幂等重跑：没有待清理行时不写空备份、不改库，直接判 PASS。
        # 原实现会写一个 0 行备份并因 marked(历史累计)≠rowcount(0) 假红。
        print("无待清理 SYSM pending（已幂等），跳过备份与 UPDATE → PASS")
        conn.close()
        return 0

    # 1) 备份（完整行，保证可逆性不依赖 reject_reason 约定）
    ts = time.strftime("%Y%m%d_%H%M%S")
    all_rows = conn.execute(
        "SELECT * FROM v2g_candidates WHERE status='pending' AND batch_id LIKE 'SYSM-%'").fetchall()
    bak = os.path.join(_ROOT, "tmp", f"sysm_candidates_backup_{ts}.json")
    os.makedirs(os.path.dirname(bak), exist_ok=True)
    with open(bak, "w", encoding="utf-8") as f:
        json.dump([dict(r) for r in all_rows], f, ensure_ascii=False, indent=1)
    print(f"备份: {bak}（{len(all_rows)} 行完整字段）")

    # 2) 执行（语义与 v2g/reject 端点一致：置 rejected + reject_reason 留痕）
    # 先记录同 REASON 的历史留痕数：重跑时 marked 累计不归零，直接拿它和本次
    # rowcount 比会假红（本次 0 条、历史 368 条 ⇒ 判 FAIL）。用增量判据才幂等。
    marked_before = conn.execute(
        "SELECT COUNT(*) FROM v2g_candidates WHERE reject_reason=?", (REASON,)).fetchone()[0]
    conn.execute("BEGIN IMMEDIATE")
    cur = conn.execute(
        "UPDATE v2g_candidates SET status='rejected', reject_reason=? "
        "WHERE status='pending' AND batch_id LIKE 'SYSM-%'", (REASON,))
    conn.commit()
    print(f"已更新 {cur.rowcount} 条")

    # 3) 自证（幂等版）
    #   ① 范围 pending 归零——只圈 SYSM，不动非 SYSM 的正常业务候选；
    #   ② 本次新增留痕 == UPDATE 行数——抓"UPDATE 静默少写/没写"。
    left_sysm = conn.execute(
        "SELECT COUNT(*) FROM v2g_candidates WHERE status='pending' "
        "AND batch_id LIKE 'SYSM-%'").fetchone()[0]
    marked_after = conn.execute(
        "SELECT COUNT(*) FROM v2g_candidates WHERE reject_reason=?", (REASON,)).fetchone()[0]
    new_marked = marked_after - marked_before
    print(f"自证: SYSM pending 余量={left_sysm}（期望 0）| "
          f"本次新增留痕={new_marked}（期望 {cur.rowcount}）| "
          f"非 SYSM pending={other_pending}（不动）")
    ok = left_sysm == 0 and new_marked == cur.rowcount
    conn.close()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
