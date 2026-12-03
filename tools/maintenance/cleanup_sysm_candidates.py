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
    conn = sqlite3.connect(DB)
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
    for bid in sorted(batches, key=lambda b: -len(batches[b]))[:10]:
        print(f"   {bid}: {len(batches[bid])} 条，样例 {batches[bid][0]['entity_name']!r}")
    if len(batches) > 10:
        print(f"   ...其余 {len(batches) - 10} 个批次各 {min(len(v) for k, v in batches.items() if k not in dict(list(batches.items())[:10]))}~ 条")
    if not apply_mode:
        print("dry-run 结束，加 --apply 执行（执行前自动导出 JSON 备份）")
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
    cur = conn.execute(
        "UPDATE v2g_candidates SET status='rejected', reject_reason=? "
        "WHERE status='pending' AND batch_id LIKE 'SYSM-%'", (REASON,))
    conn.commit()
    print(f"已更新 {cur.rowcount} 条")

    # 3) 自证
    left = conn.execute("SELECT COUNT(*) FROM v2g_candidates WHERE status='pending'").fetchone()[0]
    marked = conn.execute(
        "SELECT COUNT(*) FROM v2g_candidates WHERE reject_reason=?", (REASON,)).fetchone()[0]
    print(f"自证: pending 余量={left}（期望 0）| 本次留痕={marked}（期望 {cur.rowcount}）")
    ok = left == 0 and marked == cur.rowcount
    conn.close()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
